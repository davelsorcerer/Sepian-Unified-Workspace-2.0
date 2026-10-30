#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import time
import subprocess
import threading
import sys
import json


class ManagerPlugin:
    """
    Plugin to manage the external person detector and trigger greetings/wake.
    Automatically binds to the main app via set_app() OR by importing the main module
    if the plugin system doesn't call set_app().
    """

    name = "manager"
    version = "0.1.0"

    def __init__(self):
        self.enabled = True
        # These may be set by the main app via set_app() or via import fallback
        self._app = None
        self._tts = None
        self._voice = None
        self._head = None
        self._late_bound_logged = False
        # Camera vision plugin for auto-description on person detection
        self._camera_vision = None

        # Sub-process that runs the external detector
        self._detector_proc = None

        # Path to the signal file written by the detector
        self._signal_file = (
            "/home/davel/Sepian-Unified-Workspace/sepian_person_signal"
        )
        # Expression signal file (for avatar expressions like happy)
        self._expression_signal_file = (
            "/home/davel/Sepian-Unified-Workspace/sepian_expression_signal"
        )

        # Control flags for the monitor thread
        self._running = False
        self._monitor_thread = None
        # Throttle for detector auto-restart (see _maybe_restart_detector)
        self._last_detector_restart = 0.0

        # State that prevents repeated greetings for the same detection
        self._greeted = False
        self._pending_detection = False  # True if we saw a detection while unbound
        self._last_gaze = None
        self._lock = threading.Lock()
        # Expression state
        self._last_expression = None

        # Detector mode:
        #   "wake"   -> a detected person greets, wakes the voice into
        #               active listen and triggers a camera description
        #               (the original behaviour).
        #   "follow" -> no wake, no greeting, no voice/camera side effects;
        #               he only tracks the person with his eyes/head.
        # The eyes/head follow the person in BOTH modes.
        self._mode = "wake"

        # Track when we last tried to bind via import (to avoid spamming)
        self._last_bind_attempt = 0
        self._bind_attempt_interval = 5.0  # seconds

        # On/off is a standing user decision (Detector menu -> "Person
        # detector"), persisted in cfg["person_detector_enabled"]. It is
        # read straight from disk here because __init__ runs before
        # set_app() can hand us the app's cfg — starting the camera only
        # to stop it a second later is a visible glitch (the detector
        # takes seconds to open the device).
        self._user_enabled = self._load_saved_enabled()
        if self._user_enabled:
            self._start_detector()
            print("[MANAGER] Person detector enabled by default")
        else:
            print("[MANAGER] detector OFF (saved setting)", flush=True)
        self._start_monitor()

    # ------------------------------------------------------------------ #
    # Detector mode: "wake" (original behaviour) vs "follow"
    # ------------------------------------------------------------------ #
    MODES = ("wake", "follow")

    def get_mode(self):
        """Current detector mode: 'wake' or 'follow'."""
        return self._mode if self._mode in self.MODES else "wake"

    def set_mode(self, mode):
        """Switch between the two modes and persist the choice.

        wake   -> a person detected greets, wakes the voice into active
                  listen and triggers a camera description.
        follow -> he only tracks the person with his eyes/head; nothing
                  is spoken, the voice is never touched.
        Eyes/head follow in both modes."""
        mode = str(mode or "").strip().lower()
        if mode not in self.MODES:
            return {"ok": False,
                    "error": f"unknown mode '{mode}'",
                    "modes": list(self.MODES),
                    "mode": self.get_mode()}
        changed = mode != self._mode
        self._mode = mode
        # Persist through the app's config so it survives a restart.
        try:
            app = self._app
            cfg = getattr(app, "cfg", None)
            if app is not None and cfg is not None:
                cfg["person_mode"] = mode
                saver = getattr(app, "_save_config", None)
                if callable(saver):
                    saver()
        except Exception as e:
            print(f"[MANAGER] could not persist mode: {e}", flush=True)
        if changed:
            print(f"[MANAGER] mode -> {mode}", flush=True)
            if mode == "wake" and self._greeted:
                # Fresh start so re-entering wake greets the next person.
                with self._lock:
                    self._greeted = False
        return {"ok": True, "mode": self.get_mode(), "changed": changed}

    # ------------------------------------------------------------------ #
    # Required by plugin_manager.py
    # ------------------------------------------------------------------ #
    def get_description(self):
        return ("Manage the external person detector: wake and greet on "
                "detection (mode 'wake') or only follow the person with "
                "the avatar's eyes/head (mode 'follow')")

    def get_commands(self):
        return ["manager:status", "manager:reset_greet", "manager:stop", "manager:describe_camera", "manager:get_last_description", "manager:set_mode", "manager:get_mode", "manager:set_enabled", "manager:get_enabled"]

    def execute(self, command, args=None):
        """Main entry point for plugin commands."""
        if args is None:
            args = {}

        if command == "manager:status":
            return self._get_status()
        elif command == "manager:stop":
            success = self._stop_detector()
            return {"ok": True, "message": "Detector stopped" if success else "Detector was not running"}
        elif command == "manager:reset_greet":
            with self._lock:
                self._greeted = False
                self._pending_detection = False
            return {"ok": True, "message": "Greeting state reset"}
        elif command == "manager:describe_camera":
            self._describe_camera_scene()
            return {"ok": True, "message": "Camera description triggered"}
        elif command == "manager:get_last_description":
            desc = getattr(self._app, 'last_camera_description', 'No description available') if self._app else 'App not bound'
            return {"ok": True, "description": desc}
        elif command == "manager:set_mode":
            return self.set_mode((args or {}).get("mode"))
        elif command == "manager:get_mode":
            return {"ok": True, "mode": self.get_mode(),
                    "modes": list(self.MODES)}
        else:
            return {"ok": False, "error": f"Unknown command: {command}"}

    def _get_status(self):
        """Internal helper to get status."""
        status = "Running" if self._detector_proc and self._detector_proc.poll() is None else "Stopped"
        return {"ok": True, "status": status}

    def _stop_detector(self):
        """Stop the external detector process."""
        if self._detector_proc:
            print("[MANAGER] Stopping detector process...", flush=True)
            self._detector_proc.terminate()
            self._detector_proc = None
            # SIGTERM skips person_detector's own `finally` cleanup, so
            # the presence file it wrote stays on disk. Left there the
            # monitor reads a phantom "person is still standing in front
            # of him" forever: gaze frozen, greeting state stuck, and
            # (in wake mode) the voice held in ACTIVE_LISTEN. Deleting
            # it here is what makes OFF actually mean "no person".
            try:
                if os.path.exists(self._signal_file):
                    os.remove(self._signal_file)
            except OSError:
                pass
            return True
        return False

    # ------------------------------------------------------------------ #
    # On/off switch (Detector menu -> "Person detector")
    # ------------------------------------------------------------------ #
    def _load_saved_enabled(self):
        """Read cfg["person_detector_enabled"] from disk without an app.

        Runs in __init__, before set_app() has a reference to the app.
        Failure to read the file means "keep today's behaviour": on.
        """
        try:
            from sepian_env import CONFIG_FILE
            if CONFIG_FILE.exists():
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f).get("person_detector_enabled", True)
                return bool(saved)
        except Exception:
            pass
        return True

    def set_enabled(self, on):
        """Turn the person detector process on/off (the menu toggle).

        Off is a STANDING DECISION, not a crash: _maybe_restart_detector
        checks _user_enabled first, so the watchdog that otherwise
        revives a dead detector every 15s respects the menu instead of
        silently relaunching it. Returns a dict like every other
        plugin command so the UI can report failures.
        """
        self._user_enabled = bool(on)
        if self._user_enabled:
            if self._detector_proc is None or self._detector_proc.poll() is not None:
                self._start_detector()
            print("[MANAGER] detector ON (via set_enabled)", flush=True)
            return {"ok": True, "enabled": True}
        stopped = self._stop_detector()
        print("[MANAGER] detector OFF (via set_enabled; watchdog "
              "will not revive it)", flush=True)
        return {"ok": True, "enabled": False,
                "was_running": stopped}

    def get_enabled(self):
        return bool(getattr(self, "_user_enabled", True))

    def execute(self, command, args=None):
        """Execute a plugin command."""
        if args is None:
            args = {}

        try:
            if command == "manager:status":
                return self._get_status()
            elif command == "manager:reset_greet":
                return self._reset_greet()
            elif command == "manager:stop":
                return self._stop_detector()
            elif command == "manager:describe_camera":
                self._describe_camera_scene()
                return {"ok": True, "message": "Camera description triggered in background."}
            elif command == "manager:get_last_description":
                return self._get_last_description()
            elif command == "manager:set_enabled":
                return self.set_enabled((args or {}).get("enabled", True))
            elif command == "manager:get_enabled":
                return {"ok": True, "enabled": self.get_enabled()}
            elif command == "manager:set_mode":
                return self.set_mode((args or {}).get("mode"))
            elif command == "manager:get_mode":
                return {"ok": True, "mode": self.get_mode(),
                        "modes": list(self.MODES)}
            else:
                return {"ok": False, "error": f"Unknown command: {command}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ------------------------------------------------------------------ #
    # Optional helpers called by the main SepianApp
    # ------------------------------------------------------------------ #
    def register(self, app):
        self.set_app(app)

    def set_app(self, app):
        """Called by the main app once the plugin is loaded."""
        self._app = app
        self._tts = getattr(app, "tts", None)
        self._voice = getattr(app, "voice", None)
        self._head = getattr(app, "head", None)

        # Pick up the persisted detector mode (cfg["person_mode"]).
        try:
            saved = (getattr(app, "cfg", None) or {}).get("person_mode")
            if saved in self.MODES:
                self._mode = saved
                print(f"[MANAGER] mode from config -> {saved}", flush=True)
        except Exception:
            pass

        # Get CameraVisionPlugin for auto-description on person detection
        if hasattr(app, "plugin_manager"):
            self._camera_vision = app.plugin_manager.get_plugin("CameraVisionPlugin")
            if self._camera_vision:
                print("[MANAGER] CameraVisionPlugin linked for auto-description")
            else:
                print("[MANAGER] CameraVisionPlugin not found")

        print(
            f"[MANAGER] Bound to Sepian (tts={self._tts is not None}, "
            f"voice={self._voice is not None})"
        )

        if os.environ.get("SEPIAN_ENABLE_PERSON_DETECTOR") != "1":
            return

        # Only revive on bind if the user actually wants the detector on.
        if not getattr(self, "_user_enabled", True):
            return

        # If the detector died while we were waiting for the app, restart it.
        if (
            self._detector_proc is None
            or self._detector_proc.poll() is not None
        ):
            print("[MANAGER] Detector not running, restarting...")
            self._start_detector()

        # If we had a detection while we were unbound, handle it now.
        if self._pending_detection:
            self._pending_detection = False
            self._greet_and_listen()

    def get_all_commands(self):
        return self.get_commands()

    def try_voice_command(self, text):
        return None

    def execute_command(self, plugin, command, args):
        if plugin != "manager":
            return {"ok": False, "error": "Unknown plugin"}

        try:
            if command == "status":
                return {
                    "ok": True,
                    "running": self._running,
                    "detector_pid": (
                        self._detector_proc.pid if self._detector_proc else None
                    ),
                    "detector_alive": (
                        self._detector_proc.poll() is None
                        if self._detector_proc
                        else False
                    ),
                    "signal_file": self._signal_file,
                    "signal_exists": os.path.exists(self._signal_file),
                    "greeted": self._greeted,
                    "sepian_bound": self._app is not None,
                }
            if command == "reset_greet":
                with self._lock:
                    self._greeted = False
                    self._pending_detection = False
                return {"ok": True, "msg": "Greet flag reset"}
            if command == "stop":
                self.shutdown()
                return {"ok": True, "msg": "Stopped"}
            if command == "describe_camera":
                return self._cmd_describe_camera(args)
            if command == "get_last_description":
                return self._cmd_get_last_description(args)
            if command == "set_mode":
                return self.set_mode((args or {}).get("mode"))
            if command == "get_mode":
                return {"ok": True, "mode": self.get_mode(),
                        "modes": list(self.MODES)}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"Unknown command: {command}"}

    def _cmd_get_last_description(self, args):
        """Get the last auto-captured camera description."""
        if self._app and hasattr(self._app, "last_camera_description"):
            desc = self._app.last_camera_description
            if desc:
                return {"ok": True, "description": desc, "source": "auto"}
            return {"ok": False, "error": "No camera description available yet"}
        return {"ok": False, "error": "No camera description available"}

    def _cmd_describe_camera(self, args):
        """Manually trigger a camera description (callable by model)."""
        if not self._camera_vision:
            return {"ok": False, "error": "CameraVisionPlugin not available"}
        try:
            return self._camera_vision.execute("describe_camera", args)
        except Exception as e:
            return {"ok": False, "error": f"Camera description failed: {e}"}

    # ------------------------------------------------------------------ #
    # Detector lifecycle
    # ------------------------------------------------------------------ #
    def _start_detector(self):
        script_path = os.path.join(os.path.dirname(__file__), "person_detector.py")
        python_path = "/home/davel/anaconda3/bin/python3"

        if not os.path.isfile(script_path):
            print(f"[MANAGER] ERROR: {script_path} not found")
            return
        if not os.path.isfile(python_path):
            print(f"[MANAGER] ERROR: {python_path} not found")
            return

        # Clean up any existing process first
        if self._detector_proc and self._detector_proc.poll() is None:
            try:
                self._detector_proc.terminate()
            except Exception:
                pass

        # Log detector output to a file so we can see what it's doing
        try:
            log_path = os.path.join(os.path.dirname(__file__), "detector.log")
            log_file = open(log_path, "a")
            self._detector_proc = subprocess.Popen(
                [python_path, script_path],
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
            print(f"[MANAGER] Detector started (PID {self._detector_proc.pid})")
        except Exception as e:
            print(f"[MANAGER] Failed to start detector: {e}")
            self._detector_proc = None

    def _start_monitor(self):
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._running = True
        self._monitor_thread = threading.Thread(
            target=self._monitor_signal, daemon=True
        )
        self._monitor_thread.start()

    def _maybe_restart_detector(self):
        """Bring back a detector process that has exited (max once/15s).

        The detector calls sys.exit() when it can't load the cascade or
        can't open a camera, and nothing else in the app notices — person
        detection would quietly stay off for the rest of the session.
        poll() also reaps the dead child so it doesn't linger as a zombie."""
        proc = self._detector_proc
        if not getattr(self, "_user_enabled", True):
            # Deliberate off via the Detector menu. The watchdog exists
            # to revive a dead detector, never to override the user —
            # without this line, switching the menu off would be undone
            # within 15s by a 'helpful' restart.
            return
        if proc is None or proc.poll() is None:
            return
        now = time.time()
        if now - self._last_detector_restart < 15.0:
            return
        self._last_detector_restart = now
        code = proc.returncode
        print(f"[MANAGER] detector exited (code {code}) — restarting",
              flush=True)
        self._detector_proc = None
        self._start_detector()

    # ------------------------------------------------------------------ #
    # Helpers: try to bind to the main app
    # ------------------------------------------------------------------ #
    def _attempt_bind_via_import(self):
        """Try to bind to the main app by importing the main module.
        Only safe to call if the main module is already loaded (avoids import loops)."""
        if self._app is not None and self._tts is not None and self._voice is not None:
            return True

        now = time.time()
        if now - self._last_bind_attempt < self._bind_attempt_interval:
            return False
        self._last_bind_attempt = now

        # Try the named module first, then __main__ (when script run directly)
        for module_name in ("sepanai", "__main__"):
            if module_name in sys.modules:
                try:
                    mod = sys.modules[module_name]
                    if hasattr(mod, "app"):
                        app = mod.app
                        self._app = app
                        self._tts = getattr(app, "tts", None)
                        self._voice = getattr(app, "voice", None)
                        self._head = getattr(app, "head", None)

                        bound_success = self._tts is not None and self._voice is not None
                        if bound_success:
                            print(
                                f"[MANAGER] Bound to Sepian via {module_name} "
                                f"(tts={self._tts is not None}, voice={self._voice is not None})"
                            )
                            if self._pending_detection:
                                self._pending_detection = False
                                self._greet_and_listen()
                        return bound_success
                except Exception as e:
                    print(f"[MANAGER] Error binding via {module_name}: {e}")
        return False

    def _ensure_app_bound(self):
        """Keep trying to get tts/voice from the app until they're available.
        Handles the case where set_app() runs before TTSManager is constructed,
        and where VoiceManager is only created when the user clicks 'Listen'."""
        # First try the import fallback if we don't have the app yet
        if self._app is None:
            if self._attempt_bind_via_import():
                return True
            return False

        # We have the app reference. Refresh tts/voice in case they just appeared.
        if self._tts is None:
            self._tts = getattr(self._app, "tts", None)
        if self._voice is None:
            self._voice = getattr(self._app, "voice", None)
        if self._head is None:
            self._head = getattr(self._app, "head", None)

        # tts must exist before we can do anything
        if self._tts is None:
            return False

        # If we just got tts (and maybe voice), log it and flush pending detection
        if not self._late_bound_logged:
            print(
                f"[MANAGER] Late-bound to tts/voice "
                f"(tts={self._tts is not None}, voice={self._voice is not None})"
            )
            self._late_bound_logged = True
            if self._pending_detection:
                self._pending_detection = False
                self._greet_and_listen()

        return True

    # ------------------------------------------------------------------ #
    # Core monitoring loop – watches the signal file
    # ------------------------------------------------------------------ #
    def _monitor_signal(self):
        print("[MANAGER] Monitor active – watching signal file")
        last_exists = None
        last_expr_exists = None
        while self._running:
            try:
                # Keep the detector alive: it exits on its own when the
                # cascade or the camera can't be opened, and nothing else
                # notices (this is also what reaps the zombie child).
                self._maybe_restart_detector()
                # Check person detector signal
                exists = os.path.exists(self._signal_file)

                # Only log on transitions (no per-tick spam)
                if exists != last_exists:
                    if exists:
                        print("[MONITOR] signal file appeared", flush=True)
                    else:
                        print("[MONITOR] signal file gone", flush=True)
                    last_exists = exists

                if not exists:
                    # No signal → person left. Reset state; in wake mode
                    # also drop the voice back to wake loop. Follow mode
                    # never owns the voice, so it is left alone.
                    with self._lock:
                        was_active = self._greeted or self._pending_detection
                        self._greeted = False
                        self._pending_detection = False
                    self._set_gaze("center")
                    # Never drop the voice mid-call: set_in_call put it
                    # in ACTIVE_LISTEN precisely so the caller never
                    # needs the wake word, and the signal file vanishes
                    # for two unrelated reasons now — the person walked
                    # out of frame while still on the phone, or the
                    # detector was switched off from the Detector menu.
                    # Either way "person gone" must not end conversation
                    # mode (see set_in_call).
                    if (self.get_mode() == "wake" and self._voice
                            and not getattr(self._voice, "_in_call", False)
                            and self._voice.get_mode()
                            == self._voice.ACTIVE_LISTEN):
                        print("[MONITOR] person left → dropping voice to WAKE_LOOP", flush=True)
                        self._voice.set_mode(self._voice.WAKE_LOOP)
                    if was_active:
                        print("[MONITOR] state cleared", flush=True)
                    time.sleep(0.4)
                    continue

                # File exists → make sure we're bound to tts/voice and head.
                if not self._ensure_app_bound():
                    if not self._pending_detection:
                        print("[MONITOR] not bound → pending detection", flush=True)
                    self._pending_detection = True
                    time.sleep(0.4)
                    continue

                # We are bound and person is here
                # Eyes/head follow the person in BOTH modes — only the
                # wake-up side effects belong to "wake".
                self._set_gaze(self._read_gaze())
                with self._lock:
                    greeted = self._greeted

                if not greeted:
                    with self._lock:
                        self._greeted = True
                    if self.get_mode() == "follow":
                        print("[MONITOR] NEW detection → follow mode: "
                              "tracking only (no wake)", flush=True)
                    else:
                        print("[MONITOR] NEW detection → greeting", flush=True)
                        self._greet_and_listen()
                elif self.get_mode() == "wake" and self._voice and \
                        self._voice.get_mode() == self._voice.WAKE_LOOP:
                    # Voice might have just come online - try to put it in active listen
                    print("[MONITOR] re-entering ACTIVE_LISTEN", flush=True)
                    self._voice.set_mode(self._voice.ACTIVE_LISTEN)

                # Check expression signal (independent of person detection)
                self._check_expression_signal()

                time.sleep(0.4)

            except Exception as e:
                print(f"[MANAGER] monitor error: {e}", flush=True)
                time.sleep(1)

    def _check_expression_signal(self):
        """Check for expression signal file and trigger expression on head."""
        try:
            expr_exists = os.path.exists(self._expression_signal_file)
            if not expr_exists:
                # Expression signal gone - clear if we had one
                with self._lock:
                    if self._last_expression is not None:
                        self._last_expression = None
                return

            # Read expression signal
            with open(self._expression_signal_file, encoding="utf-8") as f:
                payload = json.load(f)
            expression = payload.get("expression")
            duration = payload.get("duration", 60.0)
            
            # Only act if expression changed
            with self._lock:
                if expression == self._last_expression:
                    return
                self._last_expression = expression
            
            if expression and expression != "neutral":
                head = self._head or (getattr(self._app, "head", None) if self._app else None)
                if head and hasattr(head, "set_expression"):
                    print(f"[MONITOR] Expression trigger: {expression} for {duration}s", flush=True)
                    head.set_expression(expression, duration)
            elif expression == "neutral":
                # Neutral means clear expression
                head = self._head or (getattr(self._app, "head", None) if self._app else None)
                if head and hasattr(head, "set_expression"):
                    print(f"[MONITOR] Expression cleared: neutral", flush=True)
                    head.set_expression("neutral", 0)
        except (OSError, ValueError, TypeError) as e:
            print(f"[MONITOR] Expression signal error: {e}", flush=True)

    def _read_gaze(self):
        try:
            with open(self._signal_file, encoding="utf-8") as signal:
                payload = json.load(signal)
            return payload.get("gaze", "center")
        except (OSError, ValueError, TypeError):
            return "center"

    def _set_gaze(self, gaze):
        if gaze not in ("center", "middleleft", "middleright", "left", "right"):
            gaze = "center"
        head = self._head or (getattr(self._app, "head", None) if self._app else None)
        if head is None or not hasattr(head, "set_gaze"):
            return
        if gaze == self._last_gaze:
            return
        self._last_gaze = gaze
        head.set_gaze(gaze)
        print(f"[MONITOR] avatar gaze -> {gaze}", flush=True)

    # ------------------------------------------------------------------ #
    # What happens when we see a fresh signal
    # ------------------------------------------------------------------ #
    def _greet_and_listen(self):
        """Speak a greeting and kick the voice engine into active command mode."""
        print("[HANDLE] _greet_and_listen entered", flush=True)

        # "follow" mode only watches: no greeting, no camera description,
        # and the voice is never touched.
        if self.get_mode() == "follow":
            with self._lock:
                self._pending_detection = False
            print("[HANDLE] follow mode → tracking only, not greeting",
                  flush=True)
            return

        # If we aren't bound to tts yet, just remember that we saw a person.
        if not (self._app and self._tts):
            print("[HANDLE] TTS not ready yet â storing detection", flush=True)
            self._pending_detection = True
            return

        # Don't speak if TTS is already busy (e.g., mid-sentence)
        if self._tts.busy.is_set():
            print("[HANDLE] TTS is busy â skipping", flush=True)
            return

        # Trigger camera description in background (non-blocking)
        self._describe_camera_scene()

        greeting = ""
        print(f"[HANDLE] Speaking: {greeting}", flush=True)

        def on_end():
            try:
                # Voice might not be ready yet (no Listen button clicked).
                # The monitor loop will set ACTIVE_LISTEN once voice appears.
                if self._voice is not None:
                    self._voice.set_mode(self._voice.ACTIVE_LISTEN)
                    self._voice._call("on_wake_word", "[manager] person detected")
                    print("[HANDLE] wake-word triggered, ACTIVE_LISTEN engaged", flush=True)
                else:
                    print("[HANDLE] voice not ready yet, will set ACTIVE_LISTEN later", flush=True)
            except Exception as e:
                print(f"[HANDLE] wake-trigger error: {e}", flush=True)

        try:
            self._tts.speak(greeting, on_end=on_end)
            print("[HANDLE] TTS speak call succeeded", flush=True)
        except Exception as e:
            print(f"[HANDLE] TTS speak error: {e}", flush=True)
            with self._lock:
                self._greeted = False
                self._pending_detection = True

    def _describe_camera_scene(self):
        """Capture camera frame and send to moonbeam for description (non-blocking)."""
        if not self._camera_vision:
            print("[CAMERA] CameraVisionPlugin not available", flush=True)
            return

        def _do_describe():
            try:
                print("[CAMERA] Capturing frame for description...", flush=True)
                result = self._camera_vision.execute("describe_camera", {})
                if result.get("ok"):
                    description = result.get("description", "")
                    print(f"[CAMERA] Scene description: {description}", flush=True)
                    # Store description for potential use by the model
                    if self._app:
                        self._app.last_camera_description = description
                else:
                    print(f"[CAMERA] Description failed: {result.get('error')}", flush=True)
            except Exception as e:
                print(f"[CAMERA] Error describing scene: {e}", flush=True)

        # Run in background thread to not block greeting
        threading.Thread(target=_do_describe, daemon=True).start()
    # ------------------------------------------------------------------ #
    # Clean-up
    # ------------------------------------------------------------------ #
    def shutdown(self):
        """Called when the plugin is unloaded or the app exits."""
        print("[MANAGER] Shutdown requested", flush=True)
        self._running = False
        if self._detector_proc:
            try:
                self._detector_proc.terminate()
                self._detector_proc.wait(timeout=2)
            except Exception:
                try:
                    self._detector_proc.kill()
                except Exception:
                    pass
            self._detector_proc = None
        if os.path.exists(self._signal_file):
            try:
                os.remove(self._signal_file)
            except Exception:
                pass
        self._set_gaze("center")


# ---------------------------------------------------------------------- #
# Optional: allow running the file directly for a quick manual test
# ---------------------------------------------------------------------- #
if __name__ == "__main__":
    mp = ManagerPlugin()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        mp.shutdown()
