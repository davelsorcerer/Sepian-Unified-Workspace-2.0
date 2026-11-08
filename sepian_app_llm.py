"""SepianApp mixin: the send path -- prompt assembly, the LLM
call loop, tool execution (with face-mood calls forced last),
and the system prompt.
"""

import json
import os
import threading

from ambient_journal import append_unanswered

from llm_utils import _trim_leading_non_user, _truncate_messages_for_persistence, convert_messages_for_server, parse_tool_calls
from sepian_env import (    MEMORY_AVAILABLE, PIL_AVAILABLE, PROMPTS_AVAILABLE, _prompts,
    build_prompt_extras,
)
from sepian_llm import stream_llm_response
from sepian_text import (    _reply_claims_action_without_call, convert_messages_for_server,
    image_to_base64,
)

class AppLLM:
    """SepianApp mixin: the send path -- prompt assembly, the LLM
    call loop, tool execution (with face-mood calls forced last),
    and the system prompt.
    """
    def _send(self):
        # Update emotional state in context before processing the turn
        if hasattr(self, 'mood_controller'):
            self.mood_controller.update_mood_context()
        text = self.input_entry.get().strip()
        if not text and not self._pending_image and not self._pending_files:
            return
        if self._turn_active:
            return  # Query already in progress, ignore duplicate send

        # Any real user turn resets the Supervisor's silence clock, so the
        # countdown only ever runs while nobody is talking to Adam.
        try:
            self.supervisor.mark_user_turn(text)
        except Exception:
            pass

        # Terminal chat (menu toggle): a line beginning with "T>" runs as
        # a shell command instead of going to the model. Everything else
        # still goes to the LLM — the chat stays a chat.
        if self.terminal_chat and text.startswith("T>"):
            # Interactive programs need a TTY: those open the embedded
            # terminal pane; everything else runs as a batch one-liner
            # whose result lands in the chat and in the history.
            if self._is_interactive_command(text[2:]):
                self._run_interactive_terminal(text)
            else:
                self._run_terminal_line(text)
            self.input_entry.delete(0, "end")
            return

        # Dev-mode chat commands: /approve <id>, /reject <id>, /restart
        if text.startswith("/"):
            low = text.split(maxsplit=1)[0].lower()
            if low in ("/approve", "/reject"):
                # If a shell-approval is pending, /approve /reject resolve it.
                if low in ("/approve", "/reject") and self._handle_shell_chat_command(low):
                    self.input_entry.delete(0, "end")
                    return
                if self._handle_dev_chat_command(text):
                    self.input_entry.delete(0, "end")
                return
            if low == "/sticky":
                if self._handle_shell_chat_command("/sticky"):
                    self.input_entry.delete(0, "end")
                return
            if low == "/restart":
                self._dev_restart()
                self.input_entry.delete(0, "end")
                return

        # Boundary commands. Deliberately handled before the gate: you
        # have to be able to say who you are even when nobody is
        # identified yet.
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            low = parts[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            if low == "/whoami":
                # Identity is required to be answered at all, so this is
                # the one command an unknown speaker may run.
                if arg:
                    name = self.boundary.identify(arg)
                    self._save_config()
                    self._display("User", text)
                    self.input_entry.delete(0, "end")
                    self._say(f"Alright, {name}. I will answer you.")
                    return
                source, name = self.boundary.identity_state()
                self._display("User", text)
                self.input_entry.delete(0, "end")
                if name:
                    self._say(f"You are {name} (source: {source}). "
                              f"Use /whoami <name> to change it.")
                else:
                    self._say("Nobody is identified. "
                              "Use /whoami <your name>, or set it in "
                              "Menu -> Settings.")
                return
            if low in ("/boundary", "/affinity"):
                self._display("User", text)
                self.input_entry.delete(0, "end")
                self._display("System", self.boundary.snapshot(), system=True)
                return
            if low == "/pardon":
                self.boundary.clear_refusals(arg or None)
                self._display("User", text)
                self.input_entry.delete(0, "end")
                who = arg or "everyone"
                self._say(f"Forgiven. {who} may speak again.")
                return
            if low in ("/supervisor", "/strategy"):
                # "/supervisor now" forces one evaluation (ignoring the
                # silence and cooldown gates) so the machinery can be
                # seen working without waiting half an hour.
                self._display("User", text)
                self.input_entry.delete(0, "end")
                if arg.lower() in ("now", "force", "tick"):
                    result = self.supervisor.tick(force=True)
                    if result.get("acted"):
                        # Say which of the two happened: a note behind
                        # the scenes looks identical to nothing at all
                        # unless the app says so.
                        if result.get("spoke"):
                            self._say("I said it out loud, and kept the "
                                      "note in mind.")
                        else:
                            self._say("I have left myself a note "
                                      "(the odds said note this time).")
                    else:
                        self._say("Nothing worth saying: %s."
                                  % result.get("skipped", "no action"))
                self._display("System", self.supervisor.snapshot(),
                              system=True)
                return

        # --- Boundary Layer (the right to refuse) ---
        # Runs BEFORE the mood classifier and before the model is asked
        # for anything: an unidentified or unwelcome speaker never gets a
        # generated reply, only Adam's own "no".
        if self._boundary_gate(text):
            self.input_entry.delete(0, "end")
            return
        # --------------------------
        # --- Mood Engine Update ---
        if text:
            emotions = self.emotion_classifier.analyze(text)
            for vector, value in emotions.items():
                self.emotion_engine.update_emotion(vector, value)
            # Phase 1 of the Boundary Layer: fold this person's tone into
            # their affinity record (roadmap: sentiment -> trust_score).
            self.boundary.record_interaction(
                self.boundary.current_user(), vectors=emotions)

            self._update_emotion_visuals()
            # Physical cues are handled by the engine's internal state
            # and applied during the response generation phase.
        # --------------------------

        files = list(self._pending_files)
        content = text
        block = self._build_file_block(files)
        if block:
            content = (content + "\n\n" if content else "") + block
        if not content:
            content = "(image attached)"
        user_msg = {"role": "user", "content": content}

        # Reset the lie-refusal retry budget for the new turn.
        self._claim_retry_used = 0
        # Reset the empty-reply counter too — a fresh user turn starts
        # with a clean budget for catching a wedged cloud endpoint.
        self._empty_replies = 0

        if self._pending_image:
            if not PIL_AVAILABLE:
                self._say("Cannot attach image: Pillow not installed.")
                return
            max_size = int(self.cfg.get("image_max_size", 1024))
            quality = int(self.cfg.get("image_jpeg_quality", 85))
            b64 = image_to_base64(self._pending_image, max_size=max_size, quality=quality)
            if not b64:
                self._say("Failed to encode image.")
                return
            user_msg["images"] = [b64]
            shown = text
            if files:
                note = "[attached: " + ", ".join(f["name"] for f in files) + "]"
                shown = (shown + "\n" + note) if shown else note
            self._display_user_with_image(shown or "(image attached)",
                                          self._pending_image)
        else:
            shown = text
            if files:
                note = "[attached: " + ", ".join(f["name"] for f in files) + "]"
                shown = (shown + "\n" + note) if shown else note
            self._display("User", shown)

        self.input_entry.delete(0, "end")
        self.messages.append(user_msg)
        self._save_chat_history()
        self._clear_pending_image()
        self._query_llm()

    def _boundary_gate(self, text):
        """Decide whether this turn is allowed to reach the model.

        Returns True when the turn must STOP: nobody is identified, the
        speaker was turned away, or they were already turned away today.
        In every one of those cases the model is never called, so a
        stranger cannot borrow the LLM by just typing.

        Runs on the Tk thread and stays quick: the affinity map is a
        small JSON file, and the face hook (once the Xeon server is
        back) is expected to answer from a cache.
        """
        try:
            status, message = self.boundary.gate(text)
        except Exception as e:
            # A broken boundary must never lock David out of his own box.
            print(f"[BOUNDARY] gate error, allowing turn: {e}", flush=True)
            return False

        if status == "PROCEED":
            return False

        user = self.boundary.current_user() or "someone"
        print(f"[BOUNDARY] {status} for '{user}'", flush=True)

        if status == "ALREADY_REFUSED":
            # Already said no today. Stay silent in chat rather than
            # repeating the refusal, which is what the spammer wants.
            self._set_status("Ignored (boundary)")
            return True

        # IDENTITY_REQUIRED or REJECTION_TRIGGERED: show what was said,
        # then Adam's own answer -- spoken, because a refusal nobody
        # hears is not a boundary, it is a mute button.
        if text:
            self._display("User", text)
        self._display("System", message, system=True)
        self._say(message)
        self._set_status("Refused (boundary)")
        return True

    def _boundary_score_quietly(self, text, user_id=None):
        """Score a turn for the affinity map without touching the UI.

        Used by the voice path and for peer-relayed notes, neither of
        which has a classifier pass of its own. ``user_id`` defaults to
        whoever is currently recognized; pass the peer's name to score a
        peer against the peer. Any failure is logged and swallowed:
        sentiment is a slow opinion, never a reason to drop what the
        user asked for.
        """
        try:
            vectors = self.emotion_classifier.analyze(text)
            self.boundary.record_interaction(
                user_id or self.boundary.current_user(), vectors=vectors)
        except Exception as e:
            print(f"[BOUNDARY] background score failed: {e}", flush=True)


    # ------------------------------------------------------------------
    # Conversation Supervisor: who is talking to whom right now
    # ------------------------------------------------------------------
    def _conversation_speaker_name(self, speaker=None):
        """Prefer the speaker captured with a voice clip; fall back to the
        Boundary Layer's current identity."""
        name = ""
        if isinstance(speaker, dict):
            name = str(speaker.get("name") or "").strip()
        if not name:
            try:
                _source, name = self.boundary.identity_state()
            except Exception:
                name = ""
        return name or "unknown"

    def _conversation_gate_enabled(self):
        sup = getattr(self, "supervisor", None)
        return bool(sup is not None and
                    getattr(sup, "conversation_enabled", False))

    @staticmethod
    def _conversation_verdict(decision):
        """Render the contextual verdict for logs and the Internal line."""
        data = decision or {}
        verdict = ("probably for Adam" if data.get("respond")
                   else "probably not for Adam")
        likelihood = data.get("likelihood")
        if (isinstance(likelihood, (int, float))
                and not isinstance(likelihood, bool)):
            verdict += " (%d%%)" % round(likelihood * 100)
        return verdict

    def _observe_conversation(self, text, speaker=None, source="typed",
                              direct=True):
        """Append one turn to the Supervisor's map and return its decision.

        A direct turn is recorded without another model call. Ambient voice
        is judged by the Supervisor; if that judgement cannot be made, the
        safe answer is silence unless the turn actually names Adam.
        """
        sup = getattr(self, "supervisor", None)
        name = self._conversation_speaker_name(speaker)
        if sup is None or not hasattr(sup, "observe_turn"):
            decision = {
                "respond": True, "addressed_to": "Adam", "topic": "",
                "clue": "Supervisor unavailable; answer a direct turn.",
                "reason": "supervisor unavailable",
            }
        else:
            try:
                decision = sup.observe_turn(
                    text, speaker=name, source=source, direct=direct)
            except Exception as e:
                print(f"[SUPERVISOR] conversation map failed: {e}", flush=True)
                decision = {
                    "respond": bool(direct),
                    "addressed_to": "Adam" if direct else "not Adam",
                    "topic": "",
                    "clue": ("Direct turn; answer normally." if direct else
                             "Conversation check unavailable; stay quiet."),
                    "reason": "map failed",
                }
        self._conversation_decision = decision
        if not direct and not bool(decision.get("respond")):
            try:
                saved = append_unanswered(
                    getattr(self, "cfg", None) or {},
                    text=text, speaker=name, source=source,
                    decision=decision)
                if saved:
                    print(f"[DREAM] journalled ignored ambient turn -> "
                          f"{saved}", flush=True)
            except Exception as e:
                print(f"[DREAM] ambient journal failed: {e}", flush=True)
        print(f"[SUPERVISOR] conversation: {name} via {source} -> "
              f"{self._conversation_verdict(decision)} "
              f"({decision.get('clue', '')[:90]})", flush=True)
        return decision

    def _conversation_context_note(self):
        """Return the private per-request map block, or an empty string."""
        sup = getattr(self, "supervisor", None)
        if sup is None or not hasattr(sup, "conversation_context"):
            return ""
        try:
            return sup.conversation_context(
                getattr(self, "_conversation_decision", None))
        except Exception as e:
            print(f"[SUPERVISOR] conversation context failed: {e}", flush=True)
            return ""

    def _show_supervisor_clue(self, decision):
        """Show an ambient decision as an Internal line, never as speech."""
        try:
            clue = str((decision or {}).get("clue") or "").strip()
            if not clue:
                return
            verdict = self._conversation_verdict(decision)
            self._display_internal_chunk(
                f"[supervisor] {verdict}; {clue}")
        except Exception as e:
            print(f"[SUPERVISOR] clue display failed: {e}", flush=True)


    # ------------------------------------------------------------------
    # Supervisor (Actonmyown.md): the meta-cognitive layer
    # ------------------------------------------------------------------
    def _supervisor_notebook(self):
        """Notebook text for the Context Auditor. Never raises.

        The notebook already records what was meant to happen, so the
        supervisor only has to read it -- there is no second memory store
        to keep in sync.
        """
        try:
            path = ""
            try:
                from memory import resolve_notebook_path
                path = resolve_notebook_path(self.cfg)
            except Exception:
                path = ""
            if not path:
                path = (self.cfg.get("notebook_path")
                        or os.path.join("docs", "notebook.md"))
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            return ""

    def _supervisor_inject(self, whisper):
        """Leave the whisper where Adam will see it, as internal context.

        Appended as a system message so it travels with the conversation
        without pretending to be something David said. Older supervisor
        notes are pruned: an idle session must not grow the context
        without bound, and a stale note is worse than none.
        """
        try:
            msgs = getattr(self, "messages", None)
            if msgs is None:
                return
            msgs.append({"role": "system",
                         "content": f"[supervisor] {whisper}"})
            notes = [i for i, m in enumerate(msgs)
                     if m.get("role") == "system"
                     and str(m.get("content", "")).startswith("[supervisor]")]
            drop = notes[:-3]
            for i in reversed(drop):
                del msgs[i]
            # _save_chat_history tails self.messages from a stored index,
            # so removing k messages ahead of that mark has to move it
            # back by k -- otherwise the mark points past the end of the
            # conversation and new turns are never logged.
            if drop:
                _idx = getattr(self, "_last_logged_index", None)
                if isinstance(_idx, int):
                    self._last_logged_index = max(0, _idx - len(drop))
        except Exception as e:
            print(f"[SUPERVISOR] could not inject: {e}", flush=True)

    def _supervisor_notify(self, whisper):
        """Show the whisper in chat, on the Tk thread."""
        try:
            self._after(0, self._display, "Supervisor", whisper, True)
        except Exception:
            pass

    def _supervisor_speak(self, whisper):
        """Adam takes the floor because the supervisor drew the odds.

        Called from the supervisor's own thread, so the actual work is
        hopped onto the Tk thread: _query_llm touches status and head
        state, and Tk may only be touched from there.
        """
        try:
            self._after(0, self._supervisor_take_turn, whisper)
        except Exception as e:
            print(f"[SUPERVISOR] could not speak: {e}", flush=True)

    def _supervisor_take_turn(self, whisper):
        """Tk thread: generate the unprompted turn and let him say it.

        The whisper is already in context (inject ran first). What Adam
        cannot infer from it is that nobody asked, so that is the one
        line added here; the reply itself is streamed and spoken like
        any other.
        """
        if getattr(self, "_shutting_down", False):
            return
        # A reply already in flight wins. An unprompted whisper must
        # never barge into an answer someone is waiting for.
        if getattr(self, "_turn_active", False):
            print("[SUPERVISOR] turn in flight, whisper left as a note",
                  flush=True)
            return
        if not str(whisper or "").strip():
            return
        try:
            self.messages.append({
                "role": "system",
                "content": "[supervisor] Nobody has spoken. You are "
                           "speaking first, on your own initiative: say "
                           "this in your own words, briefly."})
        except Exception:
            pass
        self._query_llm()

    def _query_llm(self):
        if self._turn_active:
            print("[QUERY] Query already in progress, ignoring duplicate call",
                  flush=True)
            return
        self.cancel_event.clear()
        self._turn_active = True
        self._relay_followup = False
        self._set_status("Thinking...")
        self._set_head_state("THINKING")
        print(f"\n[QUERY] ====== NEW QUERY to {self.model_name} ======", flush=True)

        opts = {
            "num_ctx": self.cfg.get("num_ctx", 4096),
            "temperature": self.cfg.get("temperature", 0.7),
            "stability": getattr(self.emotion_engine, 'stability', 1.0),
            "keep_alive": self.cfg.get("keep_alive", "30m"),
            "stream_fallback": self.cfg.get("stream_fallback", True),
            "suppress_thinking": self.cfg.get("suppress_thinking", True),
            "stream_chunk_timeout": self.cfg.get("stream_chunk_timeout", 60),
            "force_non_streaming": self.cfg.get("force_non_streaming", False),
            "max_retries": self.cfg.get("max_retries", 2),
            "retry_backoff": self.cfg.get("retry_backoff", 2.0),
        }

        def do_query():
            try:
                try:
                    full_reply = ""
                    thinking_block = ""
                    chunk_count = 0
                    tool_calls = 0
                    max_tools = int(self.cfg.get("max_tool_calls_per_turn", 3))
                except Exception:
                    pass
                # Convert messages for the active server (handles images for OpenAI format)
                cap_cfg = {
                    "enable_context_capping": bool(self.cfg.get("enable_context_capping", True)),
                    "max_history_messages": int(self.cfg.get("max_history_messages", 24)),
                    "max_history_chars": int(self.cfg.get("max_history_chars", 50_000)),
                }
                # PLAN.md: inject persistent-notebook system messages ahead
                # of the conversation so the model sees its curated notes
                # and the load-bearing Don't Forget facts every turn.
                # Done inside do_query (not __init__) so live edits to
                # notebook.md show up on the next turn. The injection is
                # idempotent: the count of leading notebook messages is
                # tracked so we don't keep prepending new copies, and
                # _last_logged_index is kept aligned to the first real
                # conversation message so injected system blocks never
                # end up in docs/chat_log/.
                if MEMORY_AVAILABLE and build_prompt_extras is not None:
                    try:
                        # Pull the current user message (last entry)
                        # so build_prompt_extras can fire the
                        # always-on auto_recall() against it.
                        _cur_query = ""
                        try:
                            if self.messages and                                     self.messages[-1].get("role") == "user":
                                _cur_query = self.messages[-1].get(
                                    "content", "") or ""
                                if not isinstance(_cur_query, str):
                                    _cur_query = str(_cur_query)
                        except Exception:
                            _cur_query = ""
                        extras = build_prompt_extras(
                            self.cfg, query=_cur_query) or []
                        if extras:
                            n_existing = getattr(
                                self, "_notebook_injected_count", 0)
                            if n_existing and len(self.messages) >= n_existing \
                                    and self.messages[:n_existing] == extras:
                                # Already injected this exact notebook; skip.
                                pass
                            else:
                                # Drop any prior leading notebook system
                                # messages (they may have changed since
                                # the last turn) and prepend the fresh ones.
                                drop = getattr(
                                    self, "_notebook_injected_count", 0)
                                if drop:
                                    self.messages = self.messages[drop:]
                                    self._last_logged_index = max(
                                        0, self._last_logged_index - drop)
                                self.messages = extras + self.messages
                                self._notebook_injected_count = len(extras)
                                self._last_logged_index = len(extras)
                    except Exception as _nb_err:
                        print(f"[Sepian] notebook injection failed: {_nb_err}",
                              flush=True)
                msgs_to_send = convert_messages_for_server(
                    self.messages, self.server_type, cap_cfg)

                # DEBUG: dump exact request summary so we can see what the
                # model actually receives. Logs msg count, total char count,
                # and the role sequence. Remove once the history/tool-output
                # bug is resolved.
                try:
                    roles = [m.get("role", "?") for m in msgs_to_send]
                    chars = sum(len(str(m.get("content", ""))) for m in msgs_to_send)
                    print(
                        f"[QUERY-DEBUG] >>> sending {len(msgs_to_send)} msgs "
                        f"({chars} chars) to {self.model_name} via "
                        f"{self.server_type} | roles: {roles}",
                        flush=True,
                    )
                    if roles and roles[-1] != "user":
                        print(
                            f"[QUERY-DEBUG] !!! WARNING: last msg is "
                            f"{roles[-1]}, not user. Model will see a "
                            f"dangling turn and may respond as if first "
                            f"prompt.",
                            flush=True,
                        )
                except Exception as e:
                    print(f"[QUERY-DEBUG] log failed: {e}", flush=True)

                # Stop any current TTS playback before starting a new response
                self.tts.stop()

                for text_chunk, chunk_type in stream_llm_response(
                    self.server_url, self.model_name, self.server_type,
                    msgs_to_send, self.system_prompt,
                    int(self.cfg.get("request_timeout", 300)),
                    self.cancel_event,
                    opts,
                ):
                    chunk_count += 1
                    if chunk_type == "cancelled":
                        self._after(0, self._flush_chunks)
                        self._after(0, self._set_status, "Interrupted")
                        return
                    elif chunk_type == "thinking":
                        thinking_block += text_chunk
                        if self.cfg.get("show_thinking_to_user", False):
                            # Buffer and flush so a streaming response of
                            # "We need to call X" doesn't render as
                            # "[Thinking] We [Thinking] need [Thinking] to
                            # [Thinking] call [Thinking] X" on screen.
                            self._after(0, self._display_thinking_chunk, text_chunk)
                    elif chunk_type == "content":
                        full_reply += text_chunk
                        self._after(0, self._display_chunk, text_chunk)
                    elif chunk_type == "error":
                        self._after(0, self._flush_chunks)
                        self._after(0, self._say, text_chunk)
                        return

                if not full_reply.strip():
                    if thinking_block:
                        # The cloud model (minimax-m3, Nemotron) sometimes
                        # emits its entire response inside the thinking
                        # field with content="" for every chunk. When that
                        # happens we lose everything if we discard
                        # thinking. Fall back to using the thinking text
                        # as the reply so tool_call parsing can still find
                        # any blocks the model emitted.
                        #
                        # Truncate to a reasonable size to keep the
                        # history from bloating (full thinking can be tens
                        # of KB), but keep it large enough that tool_call
                        # blocks near the end of the response survive.
                        fallback = thinking_block
                        if len(fallback) > 8000:
                            fallback = fallback[:8000]
                        full_reply = (
                            f"[No content stream; using thinking field "
                            f"({len(thinking_block)}c)]\n\n{fallback}"
                        )
                        # Mark this so downstream history/TTS paths know
                        # the reply was synthesized from reasoning, not
                        # from an actual content stream. We must NOT save
                        # the raw reasoning into chat history (it would
                        # poison the next turn: the model reads its own
                        # reasoning as conversation and hallucinates
                        # tool calls that never happened), and we must
                        # NOT TTS-read 4KB of model musing aloud.
                        self._used_thinking_fallback = True
                        print(
                            f"[QUERY] No content from stream; fell back "
                            f"to thinking field ({len(thinking_block)}c).",
                            flush=True,
                        )
                    else:
                        # Genuinely nothing from the model. Mark this so
                        # the empty-reply guard below can detect a stuck
                        # loop if we recurse without making progress.
                        full_reply = ""
                        self._empty_replies += 1

                print(f"[QUERY] Done. Chunks: {chunk_count}, Reply: {len(full_reply)} chars", flush=True)

                # Hard guard: if the model has now produced two or more
                # empty replies in a row, the cloud endpoint is wedged.
                # Stop recursing — finalise the turn with a clear error
                # so the user sees what happened instead of a hang.
                if self._empty_replies >= 2:
                    print(
                        f"[QUERY] ABORT: {self._empty_replies} consecutive empty "
                        f"replies from model. Bailing out of recursion.",
                        flush=True,
                    )
                    self._after(0, self._flush_chunks)
                    self._after(
                        0, self._say,
                        "The model returned no content multiple times in a "
                        "row. The cloud endpoint may be having issues. Try "
                        "again or switch models in Settings.",
                    )
                    return

                clean, calls = parse_tool_calls(full_reply)
                # Log what we found so dev-mode issues are debuggable
                if calls:
                    print(f"[QUERY] Detected {len(calls)} tool call(s): "
                          f"{[c['plugin']+'.'+c['command'] for c in calls]}",
                          flush=True)
                elif full_reply.strip():
                    # Heuristic: model claimed it did something but emitted no
                    # call. Refuse to finalize the lie — replace the reply
                    # with a clear system note, do NOT TTS it, and force
                    # one retry so the model can correct itself. If the
                    # model lies again, accept the second reply as-is
                    # (recursion-safe: we tag the next call with
                    # _claim_retry_used so we only retry once).
                    if _reply_claims_action_without_call(full_reply):
                        snippet = full_reply.replace("\n", " ")[:240]
                        print(f"[QUERY] WARNING: model claims action but "
                              f"emitted no tool call. Reply: {snippet!r}",
                              flush=True)
                        if self._claim_retry_used >= 1:
                            # Already retried once and the model lied again.
                            # Accept the second reply as-is and let the
                            # user see the truth (it'll be spoken and
                            # logged). Don't loop — just continue to the
                            # normal finalization code below.
                            print(f"[QUERY] Model lied again after retry; "
                                  f"accepting as-is.", flush=True)
                            # NOTE: _after() takes positional args;
                            # the final True becomes system=True on _display.
                            self._after(0, self._display, "System",
                                        "⚠ Model repeated a claim without "
                                        "a tool call. Showing the reply as-is.",
                                        True)
                            # (No return — falls through to the
                            # normal append + TTS finalization.)
                        else:
                            self._claim_retry_used += 1
                            # Record the lie in chat history (so the user sees
                            # what the model actually said) but replace the
                            # live reply text with a refusal note that won't
                            # be spoken aloud.
                            self.messages.append(
                                {"role": "assistant", "content": full_reply})
                            refusal = (
                                "⚠ I described taking an action but didn't "
                                "actually call a tool, so nothing was done. "
                                "Re-issuing with the proper tool_call format."
                            )
                            self._after(0, self._display, "System", refusal, True)
                            # Ask the model to try again with a real tool call.
                            self.messages.append({
                                "role": "system",
                                "content": (
                                    "Your previous reply claimed to save/edit/"
                                    "run something but contained no tool_call "
                                    "block. That action did NOT happen. You MUST "
                                    "either emit a proper tool_call now "
                                    "(SelfDevPlugin.propose_edit with "
                                    "create_if_missing=True for new files, "
                                    "or run_command on ApprovedShellPlugin "
                                    "for shell ops, etc.) or tell the user "
                                    "plainly that you cannot do it. Do not "
                                    "claim the file is saved unless you "
                                    "actually called a tool and the tool "
                                    "returned ok=true."
                                ),
                            })
                            self._save_chat_history()
                            # Re-flush the streamed chunks (the lie is already
                            # on screen from the streaming phase; the system
                            # note we just queued will appear beneath it).
                            self._after(0, self._flush_chunks)
                            # Skip TTS of the lie; speak a short status instead.
                            self._after(0, self._display, "System",
                                        "(refused — retrying)", system=True)
                            self._after(0, self._query_llm)
                            return
                if calls and tool_calls < max_tools:
                    tool_calls += 1
                    # Only append the assistant turn if it has content.
                    # An empty full_reply (model stream returned 0
                    # chars AND no thinking) adds nothing to the
                    # conversation — saving it just pollutes history
                    # and triggers the empty-reply loop on the next
                    # turn. The tool result below is what matters.
                    #
                    # IMPORTANT: if the reply was synthesized from the
                    # cloud model's thinking field (no content stream),
                    # do NOT save the raw reasoning here — it would
                    # poison the next turn. Save a short marker so the
                    # conversation still has continuity for the model,
                    # but history doesn't grow by 4KB of "I will wait
                    # for the system to provide the result" text.
                    if full_reply.strip() and not getattr(self,
                            "_used_thinking_fallback", False):
                        self.messages.append({"role": "assistant", "content": full_reply})
                    elif getattr(self, "_used_thinking_fallback", False):
                        marker = "[model emitted thinking only; tool call dispatched]"
                        self.messages.append({"role": "assistant", "content": marker})
                        self._used_thinking_fallback = False  # reset for next turn
                    # Tool-wait head turn starts here: default -> 1 -> 2
                    # -> 3 like he's looking toward the chat while the
                    # calls below block. Cleared when the turn
                    # finalizes (or on interrupt). Cosmetic face-mood
                    # tools are excluded — a round that only changes his
                    # expression must not start the chair animation.
                    try:
                        if not self._mood_only_calls(calls):
                            self.head.begin_tool_wait()
                    except Exception:
                        pass
                    # A facial expression is the LAST thing that happens in
                    # the turn: real work first, mood as the final beat.
                    calls = self._mood_calls_last(calls)
                    for tc in calls:
                        self._after(0, self._display, "System", f"Tool: {tc['plugin']}.{tc['command']}", True)
                        # --- Auto-enable hint for SelfDevPlugin when off ---
                        if (tc.get("plugin") == "SelfDevPlugin"
                                and not bool(self.cfg.get("dev_mode_enabled", False))):
                            hint = (
                                "Dev mode is OFF. Click the 'Dev Mode: OFF' "
                                "button in the toolbar (or open Settings → "
                                "Self-Development Mode) to enable it, then "
                                "ask me again. The SelfDevPlugin refused this "
                                "request so I can keep you in control."
                            )
                            res = {"ok": False, "error": hint,
                                   "dev_mode_required": True}
                            self._after(0, self._display, "System", hint, True)
                        else:
                            res = self.plugin_manager.execute_command(
                                tc["plugin"], tc["command"], tc.get("args", {}))
                        # Format shell command results as readable text so
                        # the model can interpret them as actual command
                        # output. Other plugins keep their JSON structure.
                        if (tc["plugin"] == "ApprovedShellPlugin"
                                and tc["command"] == "run_command"
                                and isinstance(res, dict)):
                            if res.get("ok"):
                                out = res.get("stdout", "") or ""
                                err = res.get("stderr", "") or ""
                                ec = res.get("exit_code", 0)
                                content = out
                                if err:
                                    sep = "" if (content and content.endswith("\n")) else "\n"
                                    content = content + sep + err
                                if res.get("truncated"):
                                    content = (content.rstrip("\n") +
                                               "\n[output truncated]")
                                content = content + f"\n[exit {ec}]"
                            else:
                                err = res.get("error", "command failed")
                                if res.get("denied"):
                                    content = f"[denied by user] {err}"
                                else:
                                    out = res.get("stdout", "") or ""
                                    eout = res.get("stderr", "") or ""
                                    content = f"[command failed: {err}]"
                                    if out:
                                        content = content + f"\nstdout:\n{out}"
                                    if eout:
                                        content = content + f"\nstderr:\n{eout}"
                        else:
                            content = json.dumps(res)

                        # Send the result in a way that survives the round-trip
                        # to whatever model is on the other end. Three things
                        # matter:
                        #   (a) Ollama's /api/chat spec uses `tool_name` (not
                        #       `name`) on a role=tool message. We write both
                        #       so callers that read either still bind the
                        #       result to the prior tool call.
                        #   (b) Many chat models (especially chat-tuned /
                        #       instruct ones) only read content on
                        #       role=user/assistant/system. An orphan role=tool
                        #       message with no preceding structured
                        #       tool_calls on the assistant turn looks like
                        #       a dangling message to those models and is
                        #       effectively dropped from their context. So
                        #       we ALSO embed the result inside the
                        #       reinforcement user message that follows -
                        #       a model that ignores role=tool will still
                        #       see the data as part of a user turn.
                        #   (c) If the result is small we inline the full
                        #       content; if it is large we truncate to a
                        #       head/tail window so the context doesn't
                        #       blow up. The full content is still in
                        #       self.messages for the in-turn consumption
                        #       path; the user-facing copy is what we
                        #       hand to the model.
                        tool_call_label = f"{tc['plugin']}.{tc['command']}"
                        self.messages.append({
                            "role": "tool",
                            "name": tool_call_label,        # legacy / parser-side
                            "tool_name": tool_call_label,   # native Ollama spec
                            "content": content,
                        })
                        # Show the raw tool result to the user BEFORE the LLM
                        # gets a chance to hallucinate around it. This is a
                        # debug/transparency feature: if the plugin returns
                        # real data but the user still sees fake contents in
                        # the assistant reply, we know the LLM (not the
                        # plugin) is the problem.
                        try:
                            preview = content
                            if len(preview) > 2000:
                                preview = preview[:2000] + "...[truncated for display]"
                            self._after(0, self._display, "Tool Result",
                                        f"{tool_call_label}:\n{preview}",
                                        True)
                        except Exception:
                            pass
                        # Build the user-side reinforcement. We embed the
                        # actual result inline (truncated for size) so any
                        # model that ignores role=tool still gets the data
                        # in a role it will read. Without this, models that
                        # don't natively parse role=tool see the tool call
                        # happen but receive no result and either
                        # hallucinate one or refuse to answer.
                        INLINE_LIMIT = 6000
                        if isinstance(content, str) and len(content) > INLINE_LIMIT:
                            head = content[: INLINE_LIMIT // 2]
                            tail = content[-INLINE_LIMIT // 2 :]
                            inline = (
                                f"{head}\n"
                                f"... [truncated {len(content) - INLINE_LIMIT} chars] ...\n"
                                f"{tail}"
                            )
                        else:
                            inline = content if isinstance(content, str) else str(content)
                        self.messages.append({
                            "role": "user",
                            "content": (
                                f"[system note] The tool `{tool_call_label}` "
                                f"completed. Its actual output is below - "
                                f"quote or summarise it faithfully; do NOT "
                                f"invent different contents. If the result is "
                                f"an error, surface the error to the user "
                                f"verbatim.\n\n"
                                f"<tool_result name=\"{tool_call_label}\">\n"
                                f"{inline}\n"
                                f"</tool_result>"
                            ),
                        })
                        # If this tool result is a SelfDevPlugin apply that
                        # touched the running script, surface the restart offer.
                        try:
                            if (tc.get("plugin") == "SelfDevPlugin"
                                    and isinstance(res, dict)
                                    and res.get("restart_recommended")):
                                self._after(0, self._dev_restart_offer,
                                            res.get("path"))
                        except Exception:
                            pass
                    self._save_chat_history()

                    # --- Expression + speech ---
                    # A cosmetic round (wink, shrug, surprised, ...) used
                    # to fall through to the re-query below, which threw
                    # away every word the model wrote alongside the
                    # expression: the face changed, then the model
                    # answered AGAIN from scratch (or returned nothing at
                    # all), and the prose that came with the wink was
                    # never spoken. For a mood-only round that prose IS
                    # the answer -- the expression is only the beat it was
                    # delivered on. The face has already been swapped by
                    # the loop above (mood calls are ordered last), so we
                    # speak the prose that came with it, in the order the
                    # model wrote it: expression first, then the words
                    # placed after it. Real tool rounds still re-query,
                    # because there it is the TOOL'S result the model has
                    # to answer to.
                    if self._mood_only_calls(calls) and clean.strip():
                        print(f"[QUERY] Mood-only round: speaking "
                              f"{len(clean)} chars that accompanied the "
                              f"expression (no re-query).", flush=True)
                        self._after(0, self._flush_chunks)
                        self._after(0, self._speak_reply, clean)
                        return

                    self._after(0, self._query_llm)
                    return

                # His next turn is starting (final answer, no more
                # tool calls) — drop the tool-wait head turn back to
                # the default face.
                try:
                    self.head.end_tool_wait()
                except Exception:
                    pass

                # Final reply path (no tool calls). If the model
                # produced nothing, refuse to save an empty assistant
                # turn — it pollutes history. Finalise with a clear
                # message so the user knows what happened.
                if not full_reply.strip():
                    print(
                        f"[QUERY] Final reply empty (chunks={chunk_count}, "
                        f"thinking={len(thinking_block)}c). Not appending.",
                        flush=True,
                    )
                    self._after(0, self._flush_chunks)
                    self._after(
                        0, self._say,
                        "The model returned an empty response. Try again "
                        "or switch to a different model in Settings.",
                    )
                    return

                # If this final reply was synthesized from the cloud
                # model's thinking field (no content stream), do NOT
                # save the raw reasoning into history or TTS-read it
                # aloud — it would pollute the next turn and speak
                # 4KB of model musing. Save a short marker instead, and
                # surface a one-line system note so the user knows what
                # happened.
                if getattr(self, "_used_thinking_fallback", False):
                    tc = len(thinking_block)
                    msg = ("[model returned reasoning only ("
                           f" {tc} chars), no visible reply]")
                    # NOTE: _after() only takes positional args; the
                    # final `True` becomes system=True on _display.
                    self._after(0, self._display, "System", msg, True)
                    self.messages.append({"role": "assistant",
                                          "content": msg})
                    self._used_thinking_fallback = False
                    self._save_chat_history()
                    self._after(0, self._flush_chunks)
                    return
                # A peer-relay turn that concluded there was nothing worth
                # passing on must stay silent — otherwise the node says
                # "NOTHING TO ADD" out loud, which is worse than saying
                # nothing at all.
                if (getattr(self, "_relay_followup", False)
                        and full_reply.strip().upper().rstrip(".!")
                        == "NOTHING TO ADD"):
                    print("[QUERY] Peer relay had nothing to add; staying "
                          "silent.", flush=True)
                    if self.messages and self.messages[-1].get("role") == \
                            "assistant":
                        self.messages.pop()
                    self._relay_followup = False
                    self._after(0, self._flush_chunks)
                    return

                self.messages.append({"role": "assistant", "content": full_reply})
                self._save_chat_history()
                self._after(0, self._flush_chunks)
                self._after(0, self._speak_reply, full_reply)
            except Exception as e:
                import traceback
                print(f"[QUERY] EXCEPTION: {e}", flush=True)
                traceback.print_exc()
                try:
                    self.head.end_tool_wait()
                except Exception:
                    pass
                self._after(0, self._say, f"Query error: {e}")
            finally:
                self._turn_active = False
                self._after(0, self._set_status, "Ready")

        threading.Thread(target=do_query, daemon=True).start()

    # ------------------------------------------------------------------
    # Face-mood tools (sepianfacemood/) are cosmetic: they only swap a
    # face overlay — a still picture or a folder's frame sequence — so
    # they must never start the tool-wait chair animation. A round counts
    # as "mood only" when every parsed call in it is one of these — mix in
    # a real tool and the animation runs as usual, triggered by the real
    # tool.
    # ------------------------------------------------------------------
    _FACE_MOOD_PLUGIN_NAMES = frozenset({
        "facemoodplugin", "facemood", "face mood", "moodplugin",
    })

    def _is_face_mood_call(self, tc):
        try:
            plugin = str(tc.get("plugin") or "").lower()
            plugin = plugin.replace("_", "").strip()
            if plugin in self._FACE_MOOD_PLUGIN_NAMES:
                return True
            if not plugin:
                # Bare-command form ({"command": "smile"}) — match the
                # picture names and the animation folders the head
                # actually has loaded.
                cmd = os.path.splitext(
                    str(tc.get("command") or "").strip())[0].lower()
                head = getattr(self, "head", None)
                if head is not None and cmd:
                    if cmd in set(head.mood_names()):
                        return True
                    anims = getattr(head, "anim_names", None)
                    if callable(anims) and cmd in set(anims()):
                        return True
        except Exception:
            return False
        return False

    def _mood_only_calls(self, calls):
        return bool(calls) and all(self._is_face_mood_call(c)
                                   for c in calls)

    def _mood_calls_last(self, calls):
        """Reorder a tool round so facial-expression calls run last.

        The model can emit a mood call alongside real work (search, note,
        shell, ...). Executing the expression first would have it swallowed
        by the chair animation and the tool chatter that follows, so the
        mood is moved to the end of the round instead: real work happens,
        the animation it triggered plays out, and the new face is the last
        thing the turn does before he answers. Order is preserved inside
        each group and a mood-only round is returned unchanged (it's
        already all-mood, so nothing to move)."""
        try:
            mood = [c for c in calls if self._is_face_mood_call(c)]
            if not mood or len(mood) == len(calls):
                return calls
            return [c for c in calls
                    if not self._is_face_mood_call(c)] + mood
        except Exception:
            return calls

    def _after_result(self, fn, *args):
        """Run fn on the Tk thread and return its result.

        Worker threads use this when they need a widget answer (e.g.
        the video frame's screen geometry); _after alone is fire-and-
        forget and cannot return values.
        """
        done = threading.Event()
        box = []

        def run():
            try:
                box.append(fn(*args))
            except Exception as e:
                box.append(e)
            finally:
                done.set()

        self._after(0, run)
        done.wait(3.0)
        if box and isinstance(box[0], Exception):
            raise box[0]
        return box[0] if box else None

    def _rebuild_system_prompt(self):
        """
        All static content (persona, tool format, Home Assistant routing,
        memory tools, dev workflow, available commands, example tool calls)
        is assembled by prompts.build_system_prompt(cfg, plugins). The
        cfg["system_prompt"] key, if non-empty, is appended as a custom
        suffix so users who want to extend the built-in prompt can still
        do so.

        Per-turn dynamic content (do not forget, notebook, recent context,
        auto-recall) is injected by memory.build_prompt_extras at LLM call
        time, not here.

        Called once from __init__ after plugins are registered, and from
        the Dev Mode toggle to pick up the new workflow paragraph.
        """
        try:
            if not PROMPTS_AVAILABLE or _prompts is None:
                # Fall back to whatever cfg has so the app still starts.
                self.system_prompt = self.cfg.get("system_prompt") or ""
                return
            plugins = self.plugin_manager.get_all_plugins()
            self.system_prompt = _prompts.build_system_prompt(
                self.cfg, plugins)
            custom = (self.cfg.get("system_prompt") or "").strip()
            if custom:
                self.system_prompt += "\n\n" + custom
        except Exception as e:
            print(f"[Sepian] _rebuild_system_prompt error: {e}", flush=True)
