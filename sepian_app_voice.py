"""SepianApp mixin: voice input -- wake word, push-to-talk,
barge-in/interrupt, and speaking replies aloud.
"""

import threading
import time

from sepian_text import find_self_identification
from sepian_tts import VoiceManager
from sepian_turn_session import NO_ORIGIN


def _wake_mode_of(cfg):
    """The configured wake mode, normalized; 'command' when unset/unknown."""
    mode = str(cfg.get("wake_mode", "command") or "").strip().lower()
    return mode if mode in VoiceManager.WAKE_MODES else "command"

class AppVoice:
    """SepianApp mixin: voice input -- wake word, push-to-talk,
    barge-in/interrupt, and speaking replies aloud.
    """
    def _start_voice(self):
        self.tts.stop()
        time.sleep(0.3)
        if not self.voice:
            self.voice = VoiceManager(self.cfg, {
                "on_wake_word": lambda text: self._after(0, self._on_wake, text),
                "on_command":   lambda text, speaker=None, direct=True: self._after(
                    0, self._on_command, text, speaker, direct),
                "on_status":    lambda msg:  self._after(0, self._set_status, msg),
                "on_error":     lambda msg:  self._after(0, self._say, f"Voice Error: {msg}"),
            })
            self.tts.add_speaking_listener(self.voice.on_tts_event)
        if not self.voice.initialized:
            ok, msg = self.voice.initialize_hardware()
            if not ok:
                self._say(f"Voice init failed: {msg}")
                return
        if not self.voice.running:
            self.voice.start()
        # Where the listener starts is the wake mode's call. 'conversation'
        # listens continuously (the old behaviour); anything else waits for
        # the wake word, so he does not open a conversation by himself.
        if _wake_mode_of(self.cfg) == "conversation":
            self.voice.set_mode(self.voice.ACTIVE_LISTEN)
            self.voice._active_idle_start = time.time()
            self._set_status("Listening...")
        else:
            self.voice.set_mode(self.voice.WAKE_LOOP)
            self._set_status(f"Say '{self.wake_word}' to wake me up...")

    def _on_wake(self, text):
        self._display("System", f"Wake word heard: '{text}'", system=True)
        # A silent background run must never keep the user waiting after
        # they say the wake word. Cancel it now and answer the command next.
        if (getattr(self, "_turn_active", False)
                and (getattr(self, "_camera_silent_turn", False)
                     or getattr(self, "_subconscious_turn", False))):
            try:
                self.cancel_event.set()
            except Exception:
                pass
            print("[VOICE] wake word stops the silent background run",
                  flush=True)
        if _wake_mode_of(self.cfg) == "acknowledge":
            # The chime is the whole acknowledgement -- nothing is being
            # recorded, so the status must not promise a command.
            self._set_status(f"Heard you. Say '{self.wake_word}' when you "
                             f"want to talk.")
            self._set_head_state("IDLE")
            return
        self._set_status("Listening for command...")
        self._set_head_state("LISTENING")

    def _on_command(self, cmd_text, speaker=None, direct=True, observed=False,
                    origin=NO_ORIGIN, chat=""):
        if not cmd_text: return
        voice = getattr(self, "voice", None)
        # A web recording passes its own speaker explicitly. Hardware speech
        # leaves speaker=None and consumes the result captured alongside the
        # transcript, so a late browser clip can never inherit the last
        # hardware speaker (or vice versa).
        if speaker is None:
            speaker = getattr(voice, "last_speaker", None) or {}
            if voice is not None:
                try:
                    voice.last_speaker = None
                except Exception:
                    pass
        else:
            speaker = speaker or {}
            # An explicitly supplied (browser) result supersedes any pending
            # hardware result; discard it so it cannot surface on a later turn.
            if voice is not None:
                try:
                    voice.last_speaker = None
                except Exception:
                    pass
        # A reply may still be playing when the user speaks into the app.
        # Words that match Adam's own reply are his echo: drop them so he
        # never answers himself. Anything else is the user talking over
        # him, so keep it and answer it as soon as the reply finishes. The
        # old code dropped every one of these, which is why a sentence
        # spoken during a reply was silently lost.
        if voice is not None and voice._tts_active.is_set():
            if self._is_tts_echo(cmd_text):
                print(f"[VOICE] ignored TTS echo: {cmd_text[:70]!r}",
                      flush=True)
                return
            self._pending_voice_prompt = (cmd_text, dict(speaker or {}),
                                          bool(direct), origin, chat)
            print(f"[VOICE] reply still speaking; kept command for next: "
                  f"{cmd_text[:70]!r}", flush=True)
            return
        # The manager may be waiting for the name of an unknown face.  This
        # runs before the Boundary Layer and the model, which would otherwise
        # refuse or answer the stranger instead of enrolling them.
        enrollment_reply = getattr(self, "_handle_enrollment_reply", None)
        if callable(enrollment_reply) and enrollment_reply(cmd_text, speaker):
            print("[VOICE] enrollment reply handled", flush=True)
            return
        if self._turn_active:
            # A silent background reflection or camera check can be stopped
            # by a spoken prompt. Keep the prompt and replay it once the
            # cancelled run has unwound, so the user's words get answered
            # next. A normal reply in flight is still protected here.
            silent_camera = getattr(self, "_camera_silent_turn", False)
            if getattr(self, "_subconscious_turn", False) or silent_camera:
                label = ("camera check" if silent_camera
                         else "silent background run")
                print(f"[VOICE] spoken prompt stops the {label}; "
                      "answering it next", flush=True)
                self._pending_voice_prompt = (cmd_text,
                                              dict(speaker or {}),
                                              bool(direct), origin, chat)
                try:
                    self.cancel_event.set()
                except Exception:
                    pass
                return
            print(f"[Sepian] Query already in progress, ignoring voice command",
                  flush=True)
            return
        # A local voiceprint match becomes this turn's speaker. The
        # BoundaryLayer's per-turn override is deliberately not persisted;
        # it only tells the gate and the web identity badge who just spoke.
        try:
            self.boundary.clear_speaker()
        except Exception:
            pass
        # A tentative voiceprint must not overrule the speaker's own words.
        # Alex's voice and David's can land close together; when the match
        # is not high-confidence, an explicit "I'm Alex" is stronger
        # evidence than a 0.6 cosine score.
        known_names = []
        try:
            if voice is not None and hasattr(voice, "known_speaker_names"):
                known_names = voice.known_speaker_names()
        except Exception:
            known_names = []
        if not known_names:
            known_names = [speaker.get("name"), speaker.get("best_name"),
                           speaker.get("second_name")]
        claimed = find_self_identification(cmd_text, known_names)
        current_name = str(speaker.get("name") or "")
        current_confidence = str(speaker.get("confidence") or "").lower()
        default_name = str(
            (getattr(self, "cfg", None) or {}).get("boundary_user", "") or ""
        ).strip()
        same_as_voice = bool(current_name) and (
            claimed.casefold() == current_name.casefold())
        claiming_default = bool(default_name) and (
            claimed.casefold() == default_name.casefold())
        can_override = bool(claimed)
        if current_name and current_confidence == "high" and not same_as_voice:
            # A high-confidence voiceprint is stronger than a claim of a
            # different name.
            can_override = False
        if claiming_default and not (
                same_as_voice and current_confidence == "high"):
            # Never let "I'm David" create or upgrade the default identity
            # on its own; Alex can say exactly those words.
            can_override = False
        if same_as_voice and current_confidence != "high":
            # Repeating a tentative name does not turn it into a fact.
            can_override = False
        if claimed and not can_override:
            print(f"[VOICE] self-identification {claimed!r} not used "
                  f"(voice match: {current_name or 'none'}, "
                  f"confidence={current_confidence or 'none'})", flush=True)
        elif claimed:
            print(f"[VOICE] explicit self-identification: {claimed} "
                  f"(voice match: {current_name or 'none'}, "
                  f"confidence={current_confidence or 'none'})", flush=True)
            speaker = dict(speaker or {})
            speaker.update({"name": claimed, "source": "self_id",
                            "confidence": "stated", "available": True})
        if speaker.get("name"):
            try:
                self.boundary.for_user(
                    speaker["name"],
                    source=speaker.get("source") or "turn",
                    confidence=speaker.get("confidence"))
            except TypeError:
                self.boundary.for_user(speaker["name"])
            except Exception:
                pass
            print(f"[VOICE] speaker identified: {speaker['name']} "
                  f"(score={float(speaker.get('score') or 0):.2f}, "
                  f"confidence={speaker.get('confidence') or 'unknown'}, "
                  f"source={speaker.get('source') or 'voice'})",
                  flush=True)
        elif speaker.get("available"):
            # Voice ID ran and rejected every profile. That is not
            # evidence that the speaker is the configured user; keep the
            # turn unidentified so Alex cannot be answered as David.
            try:
                self.boundary.for_unknown_speaker()
            except Exception:
                pass
            best = float(speaker.get("score") or 0)
            second = float(speaker.get("second_score") or 0)
            margin = float(speaker.get("margin") or 0)
            print(f"[VOICE] speaker unknown "
                  f"(best={best:.2f} {speaker.get('best_name') or '?'}, "
                  f"second={second:.2f} {speaker.get('second_name') or 'none'}, "
                  f"margin={margin:.2f}, "
                  f"threshold={float(speaker.get('threshold') or 0):.2f}); "
                  f"treating as unidentified",
                  flush=True)
        elif bool(getattr(self, "cfg", {}).get("voice_id_enabled", True)):
            # Voice ID was enabled but produced no result at all: the clip
            # was too short, the model was unavailable, or no profiles were
            # loaded. Do not silently inherit boundary_user here; that is
            # how an unidentifiable Alex turns into David.
            try:
                self.boundary.for_unknown_speaker()
            except Exception:
                pass
            print("[VOICE] speaker unavailable; treating as unidentified",
                  flush=True)
        # Ambient voice in conversation mode is not automatically a request
        # for Adam. The Supervisor maps the turn off the Tk thread; only an
        # addressed turn comes back through this path.
        if not direct:
            if not self._conversation_gate_enabled():
                direct = True
            else:
                self._queue_ambient_command(cmd_text, speaker, origin, chat)
                return
        # Boundary Layer: a stranger at the mic gets the same "no" a
        # stranger at the keyboard would. Voice used to be the way straight
        # past every check, so it is gated first, before the text is even
        # added to the conversation.
        if self._boundary_gate(cmd_text):
            return
        if direct and not observed:
            try:
                self._observe_conversation(
                    cmd_text, speaker=speaker, source="voice-direct",
                    direct=True)
            except Exception as e:
                print(f"[SUPERVISOR] direct map failed: {e}", flush=True)
        try:
            if direct:
                self.supervisor.mark_user_turn(cmd_text)
            else:
                self.supervisor.mark_user_active()
        except Exception:
            pass
        # Accepted (not swallowed by _turn_active or the boundary gate) —
        # timestamped proof the utterance entered the pipeline at all.
        print(f"[VOICE] command accepted: {cmd_text[:70]!r}", flush=True)
        # A clip sent by a browser page names the chat it is watching, so
        # the spoken turn and its reply land in that same transcript.
        if chat:
            normalize = getattr(self, "_normalize_chat", None)
            self._turn_chat = normalize(chat) if callable(normalize) else chat
        # Show who actually spoke when voice ID recognised them; an
        # unidentified voice still reads as "User".
        self._display(self._user_label(speaker), cmd_text, from_user=True)
        # Score the voice turn too: without this, a person who only ever
        # speaks would never move their affinity record, and the trust
        # map would quietly only describe people who type. Runs on its
        # own thread — the classifier is warm after the first turn, but
        # it must never sit between a spoken word and the reply.
        threading.Thread(
            target=self._boundary_score_quietly,
            args=(cmd_text,), daemon=True).start()
        # A spoken request is still a request: close any unprompted turn
        # before it, or the duplicate guard could swallow the answer.
        try:
            self._begin_user_turn()
        except Exception:
            pass
        self._mark_person_turn()
        self.messages.append({"role": "user", "content": cmd_text})
        self._save_chat_history()
        # Offer the peer a copy of what David just said, so it can step in
        # if it holds something relevant. Fire and forget.
        relay = getattr(self, "peer_relay", None)
        if relay is not None:
            try:
                relay.on_user_speech(cmd_text)
            except Exception as e:
                print(f"[Sepian] peer relay failed: {e}", flush=True)
        # Hardware speech is the local owner; a browser clip brings the
        # identity of whoever uploaded it.
        self._pending_turn_origin = None if origin is NO_ORIGIN else origin
        self._query_llm()

    @staticmethod
    def _speech_words(text):
        """Lower-case words only, for comparing a clip with a reply."""
        import re
        return re.findall(r"[a-z0-9']+", str(text or "").lower())

    def _is_tts_echo(self, cmd_text):
        """True when a transcript is only Adam's own voice coming back.

        The page pauses its microphone while the reply plays, but a clip
        sent just before playback starts can still overlap it, and other
        pages or room speakers can feed the reply back into a mic. Compare
        the words with the reply text: the same phrase, or most of its
        words, means echo. A different sentence is the user, so it is kept.
        """
        spoken = ""
        head = getattr(self, "head", None)
        if head is not None:
            getter = getattr(head, "get_tts_text", None)
            if callable(getter):
                try:
                    spoken = str(getter() or "")
                except Exception:
                    spoken = ""
            if not spoken:
                spoken = str(getattr(head, "_tts_text", "") or "")
        if not spoken:
            try:
                for message in reversed(self.messages[-4:]):
                    if message.get("role") == "assistant":
                        spoken = str(message.get("content") or "")
                        break
            except Exception:
                spoken = ""
        said = self._speech_words(cmd_text)
        heard = self._speech_words(spoken)
        if not said or not heard:
            return False
        spoken_phrase = " ".join(heard)
        if len(said) >= 2 and " ".join(said) in spoken_phrase:
            return True
        if len(said) < 4:
            return False
        pool = {}
        for word in heard:
            pool[word] = pool.get(word, 0) + 1
        hits = 0
        for word in said:
            if pool.get(word, 0) > 0:
                hits += 1
                pool[word] -= 1
        return hits >= max(4, int(len(said) * 0.7))

    def _queue_ambient_command(self, cmd_text, speaker, origin=NO_ORIGIN,
                               chat=""):
        """Map one conversation-mode utterance without blocking Tk.

        The Supervisor is a separate cloud call. It must never freeze the
        window or the voice loop, so the check runs on a daemon thread and
        the result is handed back through ``_after``.
        """
        if getattr(self, "_conversation_pending", False):
            queue = getattr(self, "_conversation_queue", None)
            if queue is None:
                queue = []
                self._conversation_queue = queue
            if len(queue) < 8:
                queue.append((cmd_text, speaker, origin, chat))
            else:
                print("[SUPERVISOR] conversation queue full; dropping "
                      "ambient turn", flush=True)
            return
        self._conversation_pending = True

        def worker():
            try:
                decision = self._observe_conversation(
                    cmd_text, speaker=speaker, source="voice-ambient",
                    direct=False)
            except Exception as e:
                print(f"[SUPERVISOR] conversation check failed: {e}",
                      flush=True)
                decision = {
                    "respond": False, "addressed_to": "not Adam",
                    "topic": "", "clue": "Conversation check failed; "
                    "stay quiet.", "reason": "check failed",
                }
            self._after(0, self._resume_ambient_command, cmd_text,
                        speaker, decision, origin, chat)

        threading.Thread(target=worker, name="sepian-conversation",
                         daemon=True).start()

    def _resume_ambient_command(self, cmd_text, speaker, decision,
                                origin=NO_ORIGIN, chat=""):
        """Tk thread: show the clue, then answer only if Adam was addressed."""
        self._conversation_pending = False
        self._conversation_decision = decision
        try:
            try:
                self.supervisor.mark_user_active()
            except Exception:
                pass
            # The clue is an Internal chat line. Put it in the chat the clip
            # came from, so the phone or browser that spoke sees the
            # supervisor's decision. Without this target it went to the
            # shared "main" chat and vanished from the speaker's transcript.
            target = ""
            if chat:
                normalize = getattr(self, "_normalize_chat", None)
                target = normalize(chat) if callable(normalize) else chat
                self._turn_chat = target
            self._show_supervisor_clue(decision)
            if not decision.get("respond"):
                if target:
                    self._turn_chat = None
                    self._turn_user = ""
                print(f"[VOICE] supervisor: not addressed to Adam "
                      f"({cmd_text[:60]!r})", flush=True)
                return
            if target:
                # _on_command sets this chat again once its gates pass.
                self._turn_chat = None
                self._turn_user = ""
            # Re-enter the normal voice path as an explicitly observed turn,
            # so the map is not appended twice and boundary/TTS checks still
            # run.
            self._on_command(cmd_text, speaker, direct=True, observed=True,
                             origin=origin, chat=chat)
        finally:
            queue = getattr(self, "_conversation_queue", None)
            if queue:
                self._queue_ambient_command(*queue.pop(0))

    def _speak_reply(self, full):
        # Reply body was already streamed into the chat via _display_chunk/_flush_chunks.
        # Emit only a small status marker (no body) so the user can see who is speaking
        # without duplicating the reply text.
        # This runs ONLY via `self._after(0, ...)` — i.e. on the Tk main
        # loop. Its presence (or absence) in the log is the proof of
        # whether Tk was processing callbacks at the time: replies
        # generated during a Messenger call that appear here only AFTER
        # hang-up mean the main loop was stalled, not that the LLM was
        # slow.
        print(f"[Sepian] _speak_reply len={len(full or '')}", flush=True)
        try:
            self.supervisor.record_reply(full)
        except Exception:
            pass
        # This is the end of a turn: if it stopped mid-job -- no tool call
        # followed, and the reply neither asks a question nor requests
        # approval -- the Supervisor nudges him to finish it and starts the
        # continuation (supervisor.note_stopped). A round whose tool call
        # the parser could not read is already being retried by the app, so
        # that reply is not a stalled job and must not be nudged.
        try:
            if not getattr(self, "_incomplete_tool_round", False):
                self.supervisor.note_stopped(full)
            self._incomplete_tool_round = False
        except Exception:
            pass
        # The reply may already have been spoken, sentence by sentence, while
        # it streamed. Then the only thing left is to close the speech run so
        # the face and the microphone come back once, at the real end.
        if getattr(self, "_stream_speech", False):
            self._stream_speech = False
            self.tts.finish_parts()
            return

        self._display("System", "(speaking)", system=True)
        self._set_status("Speaking...")
        self._set_head_state("SPEAKING")
        try:
            self.head.set_tts_text(full)
            # Small sleep to ensure the text is registered in the Head object
            # before the TTS manager triggers the 'start' event on another thread.
            import time
            time.sleep(0.05)
        except Exception as e:
            print(f"[DEBUG] Error setting TTS text: {e}", flush=True)
        self._speak_host(full)

    def _speak_host(self, full):
        """Say the reply through the computer's own speakers."""
        self.tts.speak(full, on_end=lambda: self._after(0, self._on_speech_end))

    # ---- end of the reply stream ---------------------------------------

    def _speak_stream_flush(self):
        """End-of-stream hook. Nothing to say: the whole reply is spoken
        once it is complete, by _speak_reply."""
        self._speech_stream = None
        if not getattr(self, "_stream_speech", False):
            return
        # A streamed speech run is open (older callers still start one):
        # close it here so the watchdog is not the only thing that can.
        try:
            self.tts.finish_parts()
        except Exception as e:
            print(f"[TTS] finish_parts failed: {e}", flush=True)

    def _speech_started_ui(self):
        """The first sentence of a reply is playing: show that once."""
        self._display("System", "(speaking)", system=True)
        self._set_status("Speaking...")
        self._set_head_state("SPEAKING")

    def _head_say_text(self, text):
        try:
            self.head.set_tts_text(text)
        except Exception:
            pass

    def _on_speech_end(self):
        self._set_status(f"Say '{self.wake_word}' to wake me up...")
        try:
            self.head.clear_tts_text()
            self.head.set_state("IDLE")
        except: pass
        # A command kept while Adam was speaking is answered now.
        try:
            self._replay_pending_voice_prompt()
        except Exception as e:
            print(f"[VOICE] queued prompt replay failed: {e}", flush=True)

    def _bind_push_to_talk(self):
        """Bind the push-to-talk hotkeys.

        Barge-in used to trigger on any voice activity, but the microphone
        hears the node's own TTS at full volume (AEC gives ~0.2 dB of
        suppression in this setup), so the node kept interrupting itself.
        Barge-in is now wake-word-only, and these keys give a guaranteed
        instant stop that needs no audio recognition at all.

          Ctrl+Space / Ctrl+period : tap to interrupt (stop the reply)
          Ctrl+Shift+Space        : hold to talk, release to send
        """
        if getattr(self, "_ptt_bound", False):
            return

        def _on_tap(event):
            self._interrupt()
            self._say("Interrupted.")
            return "break"

        def _ptt_down(event):
            # _tts_active lives on the VoiceManager, not the app.
            if not self.voice or not self.voice._tts_active.is_set():
                return None          # nothing speaking; let it fall through
            self._interrupt()
            self._ptt_held = True
            self._set_status("Listening — release to send")
            return "break"

        def _ptt_up(event):
            if not getattr(self, "_ptt_held", False):
                return None
            self._ptt_held = False
            self._set_status("Listening — release to send")
            # Wait for the echo buffer to clear so the reply does not
            # transcribe the tail of our own playback.
            self._after(300, self._capture_and_send_ptt)
            return "break"

        for seq, fn in (
            ("<Control-space>", _on_tap),
            ("<Control-period>", _on_tap),
            ("<Control-Shift-space>", _ptt_down),
        ):
            try:
                self.root.bind_all(seq, fn)
            except Exception as e:
                print(f"[Sepian] push-to-talk bind failed for {seq}: {e}",
                      flush=True)
        self._ptt_bound = True
        print("[Sepian] Push-to-talk: Ctrl+Space to interrupt, "
              "Ctrl+Shift+Space to hold-to-talk", flush=True)

    def _capture_and_send_ptt(self):
        """Record one utterance after a push-to-talk release."""
        try:
            if getattr(self, "_shutting_down", False):
                return
            self._set_status("Listening...")
            self._after(0, self._record_one_command_and_send)
        except Exception as e:
            print(f"[Sepian] push-to-talk capture failed: {e}", flush=True)

    def _record_one_command_and_send(self):
        try:
            if not self.voice:
                return
            text = self.voice._record_one_command()
            if text and text.strip():
                dispatch = getattr(self.voice, "_dispatch_command", None)
                if dispatch is not None:
                    dispatch(text.strip())
                else:
                    self.voice._call("on_command", text.strip())
            self.voice.set_mode(self.voice.WAKE_LOOP)
        except Exception as e:
            print(f"[Sepian] push-to-talk record failed: {e}", flush=True)

    def _interrupt(self):
        self.cancel_event.set()
        self.tts.stop()
        # If Adam was speaking a whisper he chose to voice himself, a stop
        # is feedback that the interruption landed: record it as interrupted.
        try:
            supervisor = getattr(self, "supervisor", None)
            if (supervisor is not None
                    and supervisor.has_pending_feedback()):
                supervisor.record_feedback("interrupted",
                                           text="user interrupted")
        except Exception:
            pass
        # Stop free-radio playback too; otherwise the Stop button silences
        # Adam but leaves the ffplay stream running in the background.
        try:
            _pm = getattr(self, "plugin_manager", None)
            _music = _pm.get_plugin("MusicPlugin") if _pm is not None else None
            if _music is not None:
                _music.stop()
        except Exception:
            pass
        # Reset to the wake prompt right away so the status bar doesn't
        # get stuck on "Interrupted" if the voice listener was paused in
        # COMMAND_RECORD / ACTIVE_LISTEN and never naturally cycles back
        # to WAKE_LOOP. _on_speech_end would normally do this, but
        # tts.stop() (called here) bypasses the speak callback, so we
        # have to do it ourselves. Using the same string as the
        # wake-listener / _on_speech_end keeps the bar consistent.
        self._set_status(f"Say '{self.wake_word}' to wake me up...")
        try:
            self.head.clear_tts_text()
            self.head.set_state("IDLE")
            self.head.end_tool_wait()
        except: pass

    def _toggle_barge_mode(self):
        """Toggle wake-word barge-in on or off.

        Writes to the APP config (~/sepian_server_mount/config.json), never
        to plugins/plugin_config.json — an earlier version of this method
        dumped the app config over the plugin config and destroyed every
        plugin's settings.
        """
        self.barge_mode = not self.barge_mode
        self.cfg["barge_mode"] = self.barge_mode
        self._save_config()
        # Only the plugin's wake check is the kill switch. Do NOT touch
        # voice._barge_in_enabled: that flag drives the safety drain that
        # discards TTS-era audio in the voice loop, and turning it off
        # lets WAKE_LOOP transcribe our own echo and self-trigger.
        barge_in = bool(self.cfg.get("barge_in_enabled", False))
        _barge_on = self.barge_mode and barge_in
        try:
            self._barge_mode_btn.config(
                text="Barge: " + ("On" if _barge_on else "Off"),
                state=("normal" if barge_in else "disabled"))
        except Exception:
            pass
        if self.voice is not None:
            self.voice.barge_mode = self.barge_mode
        plug = self.plugin_manager.get_plugin("AecVadPlugin")
        if plug is not None:
            plug.barge_wake_check = self.barge_mode and barge_in
        if self.barge_mode and barge_in:
            self._set_status(f"Barge mode active — say '{self.wake_word}' to stop TTS")
        elif self.barge_mode:
            self._set_status("Barge mode is on, but barge-in is disabled in Settings.")
        else:
            self._set_status(f"Say '{self.wake_word}' to wake me up...")
        print(f"[Sepian] Barge mode {'enabled' if self.barge_mode else 'disabled'} "
              f"(barge-in {'enabled' if barge_in else 'disabled'})", flush=True)
