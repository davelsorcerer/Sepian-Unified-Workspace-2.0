"""SepianApp mixin: voice input -- wake word, push-to-talk,
barge-in/interrupt, and speaking replies aloud.
"""

import threading
import time

from sepian_tts import VoiceManager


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
                "on_command":   lambda text: self._after(0, self._on_command, text),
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
        if _wake_mode_of(self.cfg) == "acknowledge":
            # The chime is the whole acknowledgement -- nothing is being
            # recorded, so the status must not promise a command.
            self._set_status(f"Heard you. Say '{self.wake_word}' when you "
                             f"want to talk.")
            self._set_head_state("IDLE")
            return
        self._set_status("Listening for command...")
        self._set_head_state("LISTENING")

    def _on_command(self, cmd_text):
        if not cmd_text: return
        if self._turn_active:
            print(f"[Sepian] Query already in progress, ignoring voice command",
                  flush=True)
            return
        # Boundary Layer: a stranger at the mic gets the same "no" a
        # stranger at the keyboard would. Voice used to be the way straight
        # past every check, so it is gated first, before the text is even
        # added to the conversation.
        if self._boundary_gate(cmd_text):
            return
        # Accepted (not swallowed by _turn_active or the boundary gate) —
        # timestamped proof the utterance entered the pipeline at all.
        print(f"[VOICE] command accepted: {cmd_text[:70]!r}", flush=True)
        self._display("User", cmd_text)
        # Score the voice turn too: without this, a person who only ever
        # speaks would never move their affinity record, and the trust
        # map would quietly only describe people who type. Runs on its
        # own thread — the classifier is warm after the first turn, but
        # it must never sit between a spoken word and the reply.
        threading.Thread(
            target=self._boundary_score_quietly,
            args=(cmd_text,), daemon=True).start()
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
        self._query_llm()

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
        self.tts.speak(full, on_end=lambda: self._after(0, self._on_speech_end))

    def _on_speech_end(self):
        self._set_status(f"Say '{self.wake_word}' to wake me up...")
        try:
            self.head.clear_tts_text()
            self.head.set_state("IDLE")
        except: pass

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
                self.voice._call("on_command", text.strip())
            self.voice.set_mode(self.voice.WAKE_LOOP)
        except Exception as e:
            print(f"[Sepian] push-to-talk record failed: {e}", flush=True)

    def _interrupt(self):
        self.cancel_event.set()
        self.tts.stop()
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
        # Push live so no restart is needed.
        try:
            self._barge_mode_btn.config(
                text="Barge: " + ("On" if self.barge_mode else "Off"))
        except Exception:
            pass
        # Only the plugin's wake check is the kill switch. Do NOT touch
        # voice._barge_in_enabled: that flag drives the safety drain that
        # discards TTS-era audio in the voice loop, and turning it off
        # lets WAKE_LOOP transcribe our own echo and self-trigger.
        if self.voice is not None:
            self.voice.barge_mode = self.barge_mode
        plug = self.plugin_manager.get_plugin("AecVadPlugin")
        if plug is not None:
            plug.barge_wake_check = self.barge_mode
        if self.barge_mode:
            self._set_status(f"Barge mode active — say '{self.wake_word}' to stop TTS")
        else:
            self._set_status(f"Say '{self.wake_word}' to wake me up...")
        print(f"[Sepian] Barge mode {'enabled' if self.barge_mode else 'disabled'}", flush=True)
