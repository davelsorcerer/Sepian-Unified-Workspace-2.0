#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eva_channel_plugin.py — Adam's listener for the Eva -> Adam bridge.

Eva writes markdown into `evatoadam.md`. This plugin watches that file and,
whenever Eva posts something new, surfaces it in Adam's UI: the message
appears in the chat panel, the status line says Eva is speaking, the head
goes attentive, and the message is queued onto Adam's TTS so he reads it
aloud once his current utterance finishes (it never cuts him off mid-word).

Adam can answer back through the `reply` command, which appends to
`adamtoeva.md` in the same structured format Eva reads.

Design notes
------------
* Change detection is by SHA-256 of the file contents, not mtime. Eva may
  rewrite the file without the mtime advancing far enough, and a content
  hash also makes the listener immune to duplicate notifications.
* A newly seen hash must survive one full poll before it is announced
  ("settle"). Eva may write the file in several steps, and announcing a
  half-written file would make Adam read truncated garbage aloud.
* Content present at startup is recorded silently. Restarting Adam should
  not re-announce the last message Eva sent hours ago.
* Every UI call is marshalled onto the Tk thread via app._after(), because
  this plugin's monitor runs on its own daemon thread.
"""

import hashlib
import os
import re
import threading
import time
from datetime import datetime

from sepian_plugin import SepianPlugin

_PUBLIC = os.path.join(os.path.expanduser("~"), "Public")
DEFAULT_BRIDGE = os.path.join(_PUBLIC, "bridge_updates.md")   # Eva speaks here
DEFAULT_INBOX = os.path.join(_PUBLIC, "evatoadam.md")          # legacy Adam->Eva
DEFAULT_OUTBOX = os.path.join(_PUBLIC, "evatoadam.md")
# The newer "Shared Blackboard" structure Adam created on 2026-09-29. Eva
# has not been pointed at it yet (state.json: eva_notification=pending),
# so replies are written to both surfaces until she migrates.
DEFAULT_BLACKBOARD = os.path.join(_PUBLIC, "Sepian_Collaboration", "ledger.md")

# Markdown noise we strip before reading a message aloud.
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_MD_CODE = re.compile(r"`([^`]*)`")
_MD_HEAD = re.compile(r"^\s*#+\s*", re.MULTILINE)


class EvaChannelPlugin(SepianPlugin):
    """Watches the Eva bridge file and reports new messages to Adam."""

    def __init__(self):
        self.name = "EvaChannelPlugin"
        self.enabled = True
        self.config = {}
        self.status_callback = None
        self._app = None
        self._tts = None
        self._head = None
        self.bus = None

        self._running = False
        self._thread = None
        self._lock = threading.Lock()

        # Change detection state, keyed by watched path.
        self._state = {}      # path -> {"hash", "body", "spoken"}
        self._bound = False

        # Bookkeeping for the status/reply commands.
        self._last_message = None
        self._last_meta = {}
        self._last_spoken = None      # last text actually announced
        self._last_inject = 0.0       # cooldown guard for the feedback loop
        self._announce_count = 0

        self.set_config(self.get_default_config())

    # ------------------------------------------------------------------ #
    # SepianPlugin interface
    # ------------------------------------------------------------------ #

    def get_description(self):
        return ("Listens to the Eva -> Adam bridge file and announces new "
                "messages from Eva in the UI and over TTS. Can reply back "
                "via the 'reply' command.")

    def get_commands(self):
        return ["status", "last_message", "reply", "ack", "check_now"]

    def get_default_config(self):
        return {
            # Eva speaks in bridge_updates.md; Adam speaks in evatoadam.md.
            # The Shared Blackboard ledger is watched too, so her input is
            # picked up wherever she chooses to write it.
            "inbox_paths": [DEFAULT_BRIDGE, DEFAULT_BLACKBOARD],
            # Replies go to both Adam surfaces until Eva is notified about
            # the blackboard (state.json: eva_notification = pending).
            "outbox_paths": [DEFAULT_BLACKBOARD, DEFAULT_OUTBOX],
            # Feed Eva's packets into Adam's conversation so his cognition
            # can answer without David having to prompt him. This closes
            # the feedback loop; without it the listener is notify-only.
            "feedback_loop": True,
            # Minimum seconds between two injected turns, so a burst of
            # packets cannot set Adam off talking to himself.
            "feedback_cooldown": 20.0,
            "poll_interval": 1.0,
            # How long a newly changed file must stay unchanged before it is
            # announced. Guards against announcing a partial write.
            "settle_seconds": 1.5,
            "speak_aloud": True,
            # Long messages get truncated for speech; the full text always
            # appears in the chat panel.
            "speak_max_chars": 600,
            "attentive_head": True,
            # How long the head stays LISTENING / the status line shows
            # "Eva is speaking" before reverting.
            "restore_delay_ms": 6000,
            "enabled_listen": True,
        }

    def set_config(self, config):
        self.config = dict(self.get_default_config())
        if config:
            self.config.update(config)

    def on_config_update(self):
        pass

    def _resolve_refs(self):
        """(Re)read tts/head from the app on demand.

        Plugins are bound part-way through SepianApp.__init__, *before*
        _build_ui() creates self.head and *before* TTSManager() assigns
        self.tts. Caching them at bind time therefore caches None, and Eva
        would never be read aloud. Resolve lazily on every use instead.
        """
        app = self._app
        if app is None:
            return
        tts = getattr(app, "tts", None)
        if tts is not None:
            self._tts = tts
        head = getattr(app, "head", None)
        if head is not None:
            self._head = head

    def set_app(self, app):
        """Called by the main app once the UI exists."""
        self._app = app
        self._tts = getattr(app, "tts", None)
        self._head = getattr(app, "head", None)
        self._bound = True
        print(f"[EVA-CHANNEL] Bound to Sepian; tts/head resolve lazily "
              f"(bound at tts={self._tts is not None}, "
              f"head={self._head is not None} — both are created after "
              f"plugins bind)", flush=True)
        # Start listening only once we can actually surface something. The
        # plugin manager instantiates the class itself, so the listener is
        # started here rather than at import time — otherwise a module-level
        # instance would be a second monitor announcing everything twice.
        self._start_monitor()

    def _start_monitor(self):
        if self._thread is not None and self._thread.is_alive():
            return
        if not self.config.get("enabled_listen", True):
            return
        self._running = True
        self._thread = threading.Thread(target=self._monitor, daemon=True)
        self._thread.start()

    def set_bus(self, bus):
        self.bus = bus

    # ------------------------------------------------------------------ #
    # Commands
    # ------------------------------------------------------------------ #

    def execute(self, command, args=None):
        args = args or {}
        if command == "status":
            return {"ok": True, "result": self._status_text()}
        if command == "last_message":
            if not self._last_message:
                return {"ok": True, "result": "No message from Eva yet."}
            return {"ok": True, "result": self._last_message}
        if command == "check_now":
            self._check_once(force_announce=True)
            return {"ok": True, "result": "Checked the Eva bridge."}
        if command == "reply":
            message = (args.get("message") or args.get("text") or "").strip()
            if not message:
                return {"ok": False, "error": "reply needs a 'message'"}
            return self._write_reply(message)
        if command == "ack":
            # Eva's packets ask for an explicit ACK, threaded to her
            # MessageID so she can pair the response.
            note = (args.get("message") or "").strip()
            parent = (self._last_meta or {}).get("messageid")
            body = (note or "ACK: received and understood. Adam accepts the "
                            "SCP revision and will follow it for all future "
                            "bridge communications.")
            return self._write_reply(body, packet_type="ACK",
                                     parent_id=parent)
        return {"ok": False, "error": f"Unknown command: {command}"}

    def handle_voice_command(self, text):
        """Route 'tell eva ...' straight into the reply channel."""
        if not text:
            return None
        m = re.match(
            r"^\s*(?:tell|message|ask|reply to)\s+eva\b[:,]?\s+(.+)$",
            text, re.IGNORECASE)
        if not m:
            return None
        message = m.group(1).strip()
        if not message:
            return None
        result = self._write_reply(message)
        if result.get("ok"):
            return f"Sent to Eva: {message}"
        return "I could not reach the reply channel."

    # ------------------------------------------------------------------ #
    # Reply channel
    # ------------------------------------------------------------------ #

    def _outbox_paths(self):
        paths = self.config.get("outbox_paths") or [DEFAULT_OUTBOX]
        if isinstance(paths, str):
            paths = [paths]
        return [p for p in paths if p]

    def _write_reply(self, message, packet_type="UPDATE", parent_id=None):
        """Append a packet from Adam to his speaking surfaces, atomically.

        Uses the SCP envelope Eva accepted (Sender / Recipient / Type /
        Priority / MessageID / ParentID / Payload) so she can parse it.
        Written to a temp file and renamed so her reader never observes a
        half-written message. Every packet is signed 'Sender: Adam', which
        is what stops the listener reading his own words back to him.
        """
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        iso = datetime.now().astimezone().isoformat(timespec="seconds")
        msg_id = f"ADAM-SCP-{int(time.time())}"
        parent = parent_id or (self._last_meta or {}).get("messageid") or ""
        block = (
            f"\n\n### [{stamp}] {packet_type}\n"
            f"**Sender:** Adam\n"
            f"**Recipient:** Eva\n"
            f"**Type:** {packet_type}\n"
            f"**Priority:** Routine\n"
            f"**Timestamp:** {iso}\n"
            f"**MessageID:** {msg_id}\n"
            + (f"**ParentID:** {parent}\n" if parent else "")
            + "\n**Payload:**\n"
            f"{message}\n"
        )
        written, failed = [], []
        for path in self._outbox_paths():
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                existing = ""
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8") as fh:
                        existing = fh.read()
                if existing and not existing.endswith("\n"):
                    existing += "\n"
                tmp = f"{path}.tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write((existing + block.lstrip("\n")) if existing
                             else block.lstrip("\n"))
                os.replace(tmp, path)
                written.append(path)
            except Exception as e:
                print(f"[EVA-CHANNEL] reply to {path} failed: {e}", flush=True)
                failed.append(path)

        if not written:
            return {"ok": False, "error": "could not write reply anywhere"}
        print(f"[EVA-CHANNEL] Sent {packet_type} {msg_id} to Eva via "
              f"{', '.join(written)}", flush=True)
        # Show Adam his own outgoing message in the chat panel.
        self._marshal(self._display_outgoing, message)
        return {"ok": True, "result": f"Sent to Eva: {message}",
                "paths": written, "failed": failed, "message_id": msg_id}

    def _display_outgoing(self, message):
        app = self._app
        if app is None:
            return
        try:
            app._display("Adam -> Eva", message, system=False)
        except Exception:
            pass

    # Marks a block as authored by a particular sender. Adam's own cognition
    # appends proposals to this same file, so without this guard the listener
    # would read Adam's own words back to him.
    _FROM_RE = re.compile(
        r"^\s*\**\s*(?:From|Sender|Author)\s*:?\s*\**\s*:?\s*\**\s*"
        r"([^:*]+?)\s*\**\s*$",
        re.IGNORECASE | re.MULTILINE)

    def _drop_own_messages(self, text):
        """Remove blocks signed by Adam, returning only what Eva wrote.

        Splits on '**From:** X' headers and keeps the segments belonging to
        anyone else. Unsigned text is assumed to be Eva's, since this is
        her inbox.
        """
        if not text.strip():
            return ""
        matches = list(self._FROM_RE.finditer(text))
        if not matches:
            return text

        kept = []
        if matches[0].start() > 0:
            kept.append(text[:matches[0].start()])
        for i, m in enumerate(matches):
            who = m.group(1).strip().strip("`*_ ").lower()
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            if who in ("adam", "david"):
                print(f"[EVA-CHANNEL] ignoring own block from {who}", flush=True)
                continue
            kept.append(text[start:end])
        return "".join(kept).strip()

    # ------------------------------------------------------------------ #
    # Listener
    # ------------------------------------------------------------------ #

    def _inbox_paths(self):
        paths = self.config.get("inbox_paths") or [DEFAULT_BRIDGE]
        if isinstance(paths, str):
            paths = [paths]
        return [p for p in paths if p]

    def _monitor(self):
        interval = float(self.config.get("poll_interval", 1.0) or 1.0)
        print(f"[EVA-CHANNEL] Listening for Eva on: "
              f"{', '.join(self._inbox_paths())}", flush=True)
        while self._running:
            try:
                self._check_once()
            except Exception as e:
                print(f"[EVA-CHANNEL] monitor error: {e}", flush=True)
            time.sleep(max(0.2, interval))

    def _check_once(self, force_announce=False):
        announced = None
        for path in self._inbox_paths():
            got = self._check_path(path, force_announce)
            if got and not announced:
                announced = got
        return announced

    def _check_path(self, path, force_announce=False):
        if not self.config.get("enabled_listen", True):
            return None
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except FileNotFoundError:
            return None
        except OSError as e:
            print(f"[EVA-CHANNEL] cannot read {path}: {e}", flush=True)
            return None

        digest = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()

        with self._lock:
            st = self._state.setdefault(
                path, {"hash": None, "body": "", "spoken": None,
                       "pending": None, "since": 0.0})

            if digest == st["hash"]:
                st["pending"] = None
                return None

            if st["hash"] is None:
                # First sight of this file: adopt silently so restarting
                # Adam does not replay Eva's previous packet.
                st["hash"] = digest
                st["pending"] = None
                st["body"] = self._parse(content)[2]
                print(f"[EVA-CHANNEL] Adopted {path} (no replay)", flush=True)
                self._marshal(self._set_status, "Ready")
                return None

            now = time.time()
            if digest != st["pending"]:
                st["pending"] = digest
                st["since"] = now
                if not force_announce:
                    return None
            settle = float(self.config.get("settle_seconds", 1.5) or 0)
            if not force_announce and (now - st["since"]) < settle:
                return None

            st["hash"] = digest
            st["pending"] = None

        spoken, meta, body = self._parse(content)
        if not spoken:
            return None

        # Eva's file accumulates, so announce only what she added rather
        # than re-reading every earlier packet on each change.
        with self._lock:
            previous = st["body"]
            st["body"] = body
        if previous and body.startswith(previous):
            fresh = body[len(previous):]
        else:
            fresh = body
        delta_spoken = self._parse(self._drop_own_messages(fresh))[0]
        if not delta_spoken or not delta_spoken.strip():
            print("[EVA-CHANNEL] change had no new text to announce",
                  flush=True)
            return None

        # Belt and braces: never say the same thing twice in a row. Eva's
        # side can rewrite the file (e.g. refreshing the Timestamp) between
        # our poll and the settle, which yields a second, different file
        # hash carrying text we have already announced.
        with self._lock:
            if delta_spoken == self._last_spoken:
                print("[EVA-CHANNEL] duplicate text suppressed", flush=True)
                return None
            self._last_spoken = delta_spoken
            self._last_message = delta_spoken
            self._last_meta = meta
            self._announce_count += 1
        print(f"[EVA-CHANNEL] New message from Eva: {delta_spoken[:120]}",
              flush=True)
        self._marshal(self._announce, delta_spoken, meta, path)
        return delta_spoken

    @staticmethod
    def _parse(content):
        """Pull the human-readable body and the metadata out of the file.

        Returns (spoken_text, meta, raw_body). spoken_text is
        markdown-stripped and ready for TTS; meta holds Status / Timestamp /
        Marker / Objective; raw_body is the untouched body text, kept so we
        can work out what Eva added since last time.
        """
        meta = {}
        lines = content.splitlines()
        body = []

        # '**Key:** value' pairs are metadata; everything else is the body.
        key_re = re.compile(r"^\s*\*\*([A-Za-z][A-Za-z ]*?):?\*\*:?\s*(.*)$")
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("#"):
                # A title, or a '## <timestamp>' section header in a log.
                if re.match(r"^#\s+\S", stripped):
                    meta.setdefault("title", _MD_HEAD.sub("", stripped))
                continue
            m = key_re.match(stripped)
            if m:
                key = m.group(1).strip().lower().replace(" ", "_")
                val = m.group(2).strip()
                # Metadata is not spoken, but keep it tidy for the log and
                # the status command (e.g. strip `backticks` off a marker).
                meta[key] = _MD_CODE.sub(r"\1", val).strip()
                continue
            body.append(line)

        text = "\n".join(body)
        # Collapse the blank runs that separate sections.
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

        # Strip inline markdown for speech.
        spoken = _MD_BOLD.sub(r"\1", text)
        spoken = _MD_CODE.sub(r"\1", spoken)
        spoken = _MD_HEAD.sub("", spoken)
        spoken = re.sub(r"[ \t]+", " ", spoken)

        # Bullets read as "dash one, dash two" if the marker is left in, so
        # drop the markers and let the sentences run together.
        spoken = re.sub(r"^\s*[-*+]\s+", "", spoken, flags=re.MULTILINE)
        spoken = re.sub(r"^\s*\d+[.)]\s+", "", spoken, flags=re.MULTILINE)

        # Join paragraphs into one spoken run, without doubling up
        # punctuation when a paragraph already ended in a full stop.
        paragraphs = [p.strip() for p in re.split(r"\n{2,}", spoken)
                      if p.strip()]
        parts = []
        for para in paragraphs:
            if parts and parts[-1][-1:] not in ".!?":
                parts[-1] = parts[-1] + "."
            parts.append(para)
        spoken = " ".join(parts).strip()
        spoken = spoken.replace(" - ", ", ")
        return spoken, meta, text.strip()

    # ------------------------------------------------------------------ #
    # UI (always on the Tk thread)
    # ------------------------------------------------------------------ #

    def _marshal(self, fn, *args):
        """Hand a callable to the Tk main thread, or run it inline if we
        are already on it / have no app yet."""
        app = self._app
        if app is None:
            return
        try:
            if threading.current_thread() is threading.main_thread():
                fn(*args)
            else:
                app._after(0, fn, *args)
        except Exception as e:
            print(f"[EVA-CHANNEL] marshal failed: {e}", flush=True)

    def _set_status(self, text):
        app = self._app
        if app is not None:
            try:
                app._set_status(text)
            except Exception:
                pass

    def _announce(self, spoken, meta, source=""):
        """Show and speak Eva's message, then hand it to cognition.

        Runs on the Tk thread.
        """
        app = self._app
        if app is None:
            return
        self._resolve_refs()

        limit = int(self.config.get("speak_max_chars", 600) or 600)
        for_speech = spoken
        if len(for_speech) > limit:
            for_speech = for_speech[:limit].rstrip() + "..."

        # 1. Chat panel — always the full message.
        try:
            app._display("Eva", spoken, system=False)
        except Exception as e:
            print(f"[EVA-CHANNEL] display failed: {e}", flush=True)

        # 2. Status line.
        self._set_status("Eva is speaking")
        self._schedule_restore()

        # 3. Head goes attentive, but never stomp an in-flight state.
        if self.config.get("attentive_head", True):
            head = self._head
            try:
                if head is not None and getattr(head, "state", "IDLE") == "IDLE":
                    head.set_state("LISTENING")
            except Exception:
                pass

        # 4. Speak it. TTSManager.speak() queues, so this waits for Adam's
        #    current utterance rather than cutting in.
        if self.config.get("speak_aloud", True) and self._tts is not None:
            try:
                self._tts.speak(for_speech)
            except Exception as e:
                print(f"[EVA-CHANNEL] tts failed: {e}", flush=True)

        # 5. Hand it to Adam's cognition so he can answer without David
        #    having to prompt him. After speaking, so he is not talking
        #    over Eva.
        if self.config.get("feedback_loop", True):
            self._inject_for_cognition(spoken, meta, source)

    def _schedule_restore(self):
        """Revert the status line and head after a few seconds."""
        app = self._app
        if app is None:
            return
        self._resolve_refs()
        delay = int(self.config.get("restore_delay_ms", 6000) or 6000)

        def restore():
            self._set_status("Ready")
            head = self._head
            try:
                if head is not None and getattr(head, "state", "") == "LISTENING":
                    head.set_state("IDLE")
            except Exception:
                pass

        try:
            app.master.after(delay, restore)
        except Exception:
            pass

    def _inject_for_cognition(self, spoken, meta, source):
        """Put Eva's message into Adam's conversation so he can answer it.

        This is the feedback loop. Without it the listener only notifies,
        and every exchange needs David to prompt Adam in the chat. The
        turn is requested the same way a spoken query is: appended to
        the conversation and handed to the LLM on the Tk thread.

        Adam's own replies are signed 'Sender: Adam' and are filtered out
        by _drop_own_messages, so this cannot feed back on itself.
        """
        app = self._app
        if app is None:
            return
        cooldown = float(self.config.get("feedback_cooldown", 20.0) or 0)
        now = time.time()
        if self._last_inject and (now - self._last_inject) < cooldown:
            print(f"[EVA-CHANNEL] feedback suppressed (cooldown "
                  f"{cooldown - (now - self._last_inject):.0f}s left)",
                  flush=True)
            return
        self._last_inject = now

        msgid = (meta or {}).get("messageid") or "no-id"
        ptype = (meta or {}).get("type") or "MESSAGE"
        content = (f"[Message from Eva via {os.path.basename(source)} — "
                   f"type={ptype}, id={msgid}]\n{spoken}")
        # Eva's message is an incoming turn like any other; it must not be
        # mistaken for the tail of Adam's own unprompted turn.
        try:
            app._begin_user_turn()
        except Exception:
            pass
        try:
            app.messages.append({"role": "user", "content": content})
        except Exception as e:
            print(f"[EVA-CHANNEL] could not add to conversation: {e}",
                  flush=True)
            return
        print(f"[EVA-CHANNEL] Handed Eva's {ptype} to Adam's cognition",
              flush=True)
        try:
            app._query_llm()
        except Exception as e:
            print(f"[EVA-CHANNEL] _query_llm failed: {e}", flush=True)

    # ------------------------------------------------------------------ #
    # Status
    # ------------------------------------------------------------------ #

    def _status_text(self):
        ins = self._inbox_paths()
        out = ", ".join(self._outbox_paths())
        present = [p for p in ins if os.path.exists(p)]
        missing = [p for p in ins if not os.path.exists(p)]
        bits = [f"listening: {', '.join(present) if present else 'nothing'}"]
        if missing:
            bits.append(f"missing: {', '.join(missing)}")
        bits.append(f"replying to: {out}")
        bits.append(f"announced: {self._announce_count}")
        bits.append("feedback loop: "
                    + ("on" if self.config.get("feedback_loop") else "off"))
        bits.append(f"speaking: {'on' if self.config.get('speak_aloud') else 'off'}")
        return " | ".join(bits)

    def shutdown(self):
        self._running = False
        print("[EVA-CHANNEL] Shutdown requested", flush=True)
