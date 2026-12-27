"""SepianApp mixin: Tk construction (theme, panes, menus), the
setup wizard, the settings dialog, and file attachments.
"""

import os
import subprocess
import threading
import tkinter as tk

import chat_time
from sepian_audio import _safe_enumerate_microphones
from sepian_env import (    BASE_DIR, Image, ImageGrab, ImageTk, PIL_AVAILABLE, WHISPER_AVAILABLE,
    load_whisper_model, whisper, whisper_fp16,
)
from sepian_documents import (
    DOCUMENT_EXTENSIONS, decode_text_bytes, read_document,
)
from sepian_head import VisualHead
from sepian_llm import (    _scan_for_ollama, list_models, non_streaming_request,
    test_server_connection,
)
from tkinter import ttk, scrolledtext, font, messagebox, filedialog

class AppUI:
    """SepianApp mixin: Tk construction (theme, panes, menus), the
    setup wizard, the settings dialog, and file attachments.
    """
    def _setup_theme(self):
        self.bg = "#F5F5F5"
        self.panel = "#0f0f3f"
        self.user_col = "#ff3333"
        self.ai_col = "#0000ff"
        self.sys_col = "#ff0030"
        self.fg = "#f5f5f5"
        self.master.configure(bg=self.bg)
        self.font_chat = font.Font(family="Segoe UI", size=11)
        style = ttk.Style()
        try: style.theme_use("clam")
        except: pass

    def _build_ui(self):
        self.menubar = tk.Menu(self.master)
        self.master.config(menu=self.menubar)
        
        # Main Menu
        m = tk.Menu(self.menubar, tearoff=0)
        self.menubar.add_cascade(label="Menu", menu=m)
        m.add_command(label="Test Connection", command=self._test_connection)
        m.add_command(label="Test Model", command=self._test_model)
        m.add_command(label="Test TTS (blocking)", command=self._test_tts_blocking)
        m.add_command(label="Test Mic (3s)", command=self._test_mic)
        m.add_command(label="Settings", command=self._show_settings)
        m.add_command(label="Identity & Boundary", command=self._show_boundary)
        # Desktop mode: his body alone on the desktop, on a clear background.
        self._desktop_var = tk.BooleanVar(
            value=bool(self.cfg.get("desktop_mode", False)))
        m.add_checkbutton(
            label="Desktop mode  (body only, clear background)",
            variable=self._desktop_var, command=self._toggle_desktop_mode)
        # Supervisor settings live in their own menu: they are all the
        # same kind of thing (how often, and how readily, Adam speaks
        # first) and the Menu above is already long.
        self.supervisor_menu = tk.Menu(self.menubar, tearoff=0)
        self.menubar.add_cascade(label="Supervisor", menu=self.supervisor_menu)
        self.supervisor_menu.add_command(
            label="Silence before speaking…",
            command=self._prompt_supervisor_silence)
        self.supervisor_menu.add_command(
            label="Chance of speaking first…",
            command=self._prompt_supervisor_speak_chance)
        m.add_command(label="Clear Chat", command=self._clear_chat)

        # Quick Settings Menu
        qs = tk.Menu(self.menubar, tearoff=0)
        self.menubar.add_cascade(label="Quick Settings", menu=qs)
        
        # Server URL: a tk.Menu cannot host a text entry, so the field
        # stays in the Settings dialog — only the toggles live here.
        self._var_qs_dev = tk.BooleanVar(value=bool(self.cfg.get("dev_mode_enabled", False)))
        qs.add_checkbutton(label="Dev Mode", variable=self._var_qs_dev, command=self._toggle_dev_mode_quick)
        # Game Mode uses the same tools, with a prompt that makes Adam
        # plan, build, test and fix a complete game.
        self._var_qs_game = tk.BooleanVar(value=bool(self.cfg.get("game_mode_enabled", False)))
        qs.add_checkbutton(label="Game Mode  (build and test games)",
                           variable=self._var_qs_game,
                           command=self._toggle_game_mode_quick)
        qs.add_separator()
        qs.add_command(label="Save All Settings", command=self._save_settings_quick)
        # Terminal chat: while enabled, chat lines beginning with "T>"
        # run as shell commands instead of going to the model.
        self._terminal_chat_var = tk.BooleanVar(
            value=bool(self.cfg.get("terminal_chat", False)))
        m.add_checkbutton(
            label="Terminal Chat  (T> runs a command)",
            variable=self._terminal_chat_var,
            command=self._toggle_terminal_chat)
        m.add_separator()
        # /restart used to be a toolbar button; it lives in the menu now
        # (the chat command "/restart" still works too).
        m.add_command(label="Restart Sepian  (/restart)", command=self._dev_restart)
        m.add_command(label="Exit", command=self._on_close)

        # Person detector: two modes. "wake" is the original behaviour
        # (someone shows up → greet, wake the voice, describe the scene);
        # "follow" just tracks them with his eyes/head and stays quiet.
        # Persisted in cfg["person_mode"] by ManagerPlugin.set_mode().
        _pm = str(self.cfg.get("person_mode", "wake") or "wake").lower()
        if _pm not in ("wake", "follow"):
            _pm = "wake"
        self._person_mode_var = tk.StringVar(value=_pm)
        self.detector_menu = tk.Menu(self.menubar, tearoff=0)
        self.menubar.add_cascade(label="Detector", menu=self.detector_menu)
        # On/off is the master switch: the OpenCV detector is the single
        # biggest CPU consumer on this box (~150% of a core at 15fps),
        # and that load is what pushes whisper transcription past
        # realtime — replies then land only after a Messenger call ends.
        # Persisted in cfg["person_detector_enabled"]; ManagerPlugin
        # honors it at boot and its revive-watchdog stands down while off.
        self._person_det_var = tk.BooleanVar(
            value=bool(self.cfg.get("person_detector_enabled", True)))
        self.detector_menu.add_checkbutton(
            label="Person detector",
            variable=self._person_det_var,
            command=self._toggle_person_detector)
        self.detector_menu.add_separator()
        self.detector_menu.add_radiobutton(
            label="Wake when person detected",
            variable=self._person_mode_var, value="wake",
            command=lambda: self._set_person_mode("wake"))
        self.detector_menu.add_radiobutton(
            label="Just follow (eyes + head)",
            variable=self._person_mode_var, value="follow",
            command=lambda: self._set_person_mode("follow"))

        # ---- Messenger (video calls) ----
        # Facebook exposes no call API, so VideoCallPlugin drives the real
        # messenger.com page in Chrome. This menu is the switchboard: the
        # auto-answer toggle is the one that matters — off means every
        # ring is announced in chat and Adam waits for "answer the call",
        # on means he picks up by himself (the caller still only ever sees
        # the virtual camera, never the real webcam).
        self._video_auto_var = tk.BooleanVar(
            value=bool(self.cfg.get("video_auto_answer", False)))
        self.video_menu = tk.Menu(self.menubar, tearoff=0)
        self.menubar.add_cascade(label="Messenger", menu=self.video_menu)
        self.video_menu.add_checkbutton(
            label="Auto-answer calls",
            variable=self._video_auto_var,
            command=self._toggle_video_auto_answer)
        self.video_menu.add_separator()
        self.video_menu.add_command(
            label="Listen for calls", command=self._video_listen)
        self.video_menu.add_command(
            label="Stop watching", command=self._video_stop_listening)
        self.video_menu.add_separator()
        self.video_menu.add_command(
            label="Answer call now", command=self._video_answer_now)
        self.video_menu.add_command(
            label="Decline call now", command=self._video_decline_now)
        self.video_menu.add_separator()
        self.video_menu.add_command(
            label="Sync contacts from Messenger",
            command=self._video_sync_contacts)
        self.video_menu.add_command(
            label="Call a contact…", command=self._video_call_contact)

        self.main_pane = tk.PanedWindow(self.master, orient="horizontal", sashwidth=4, sashrelief="flat", bg="#222222", borderwidth=0)
        self.main_pane.pack(fill="both", expand=True)
        self.left_panel = tk.Frame(self.main_pane, bg=self.bg)
        self.main_pane.add(self.left_panel, minsize=420, sticky="nsew")
        self.head_canvas = tk.Canvas(self.left_panel, width=400, height=450, bg=self.bg, highlightthickness=0)
        self.head_canvas.pack(pady=(5, 5))
        self.head = VisualHead(self.head_canvas, cfg=self.cfg)
        # The desktop body is a second window driven by this same head.
        self.desktop_avatar = None
        if self._desktop_var.get():
            self.master.after(1200, self._start_desktop_avatar)
        self.status_label = tk.Label(self.left_panel, text="Status: Ready", fg=self.user_col, bg=self.bg, font=("Segoe UI", 10, "bold"))
        self.status_label.pack(pady=(0, 5), fill="x")
        self.right_panel = tk.Frame(self.main_pane, bg=self.bg)
        self.main_pane.add(self.right_panel, minsize=500, sticky="nsew")
        # Use grid for precise layout: devbar, chat (expands), bottom input
        # row. Avoids pack side issues that could push input/buttons off
        # the visible area.
        #
        # Row 0 used to hold the Server URL field, the wake word field and
        # a Save button. Removed at David's request: both settings live in
        # Menu -> Settings (and the Dev Mode / Save shortcuts are in Quick
        # Settings), so the main screen keeps only the dev bar, the chat
        # and the input row. Row 0 is left unused — grid collapses it.
        self.right_panel.grid_rowconfigure(2, weight=1)  # chat row expands
        self.right_panel.grid_columnconfigure(0, weight=1)
        self.chat = scrolledtext.ScrolledText(self.right_panel, wrap="word", font=self.font_chat, bg=self.panel, fg=self.fg, padx=12, pady=12, state="disabled")
        self.chat.grid(row=2, column=0, sticky="nsew", padx=10, pady=5)
        self.chat.tag_config("user", foreground=self.user_col)
        self.chat.tag_config("ai", foreground=self.ai_col)
        self.chat.tag_config("system", foreground=self.sys_col)
        self.chat.tag_config("thinking", foreground="#888888")
        # Private model notes: visible to David, never spoken by TTS.
        self.chat.tag_config("internal", foreground="#6fa8dc")
        # Terminal chat output: monospace green, like a console.
        self.chat.tag_config("terminal", foreground="#4af626",
                             font=("monospace", 9))
        bottom = ttk.Frame(self.right_panel)
        bottom.grid(row=3, column=0, sticky="ew", padx=10, pady=10)
        self._bottom_frame = bottom

        # Image preview row (only shown when an image is attached)
        self._image_preview_frame = ttk.Frame(bottom)
        self._image_preview_label = ttk.Label(self._image_preview_frame)
        self._image_preview_label.pack(side="left", padx=(0, 5))
        ttk.Button(self._image_preview_frame, text="X Remove",
                   command=self._clear_pending_image).pack(side="left")
        self._image_preview_caption = ttk.Label(self._image_preview_frame, text="")
        self._image_preview_caption.pack(side="left", padx=(8, 0))
        self._image_preview_frame.grid(row=0, column=0, columnspan=5, sticky="w", pady=(0, 4))
        self._image_preview_frame.grid_remove()

        # Chat input sits on its own full-width row ABOVE the button row
        # (row 1), so it gets the whole width instead of sharing it with
        # Attach/Listen/Barge/Send/Stop.
        self.input_entry = ttk.Entry(bottom)
        self.input_entry.grid(row=1, column=0, columnspan=5, sticky="ew",
                              ipady=5, padx=(0, 4), pady=(0, 4))
        self.input_entry.bind("<Return>", lambda e: self._send())
        # Ctrl+V: paste image from clipboard if present, else default text paste
        self.input_entry.bind("<Control-v>", self._on_ctrl_v)
        ttk.Button(bottom, text="Attach", command=self._attach_from_file).grid(row=2, column=0, padx=1)
        ttk.Button(bottom, text="Listen", command=self._start_voice).grid(row=2, column=1, padx=1)
        # Barge Mode: ON = the node stops when you say its wake word during
        # a reply. OFF = only Stop / Ctrl+Space interrupt. (The separate
        # one-shot "Barge" button was removed: Stop already does exactly
        # that, and six buttons pushed Stop off the edge of the window.)
        _barge_in = bool(self.cfg.get("barge_in_enabled", False))
        _barge_on = bool(self.barge_mode) and _barge_in
        self._barge_mode_btn = ttk.Button(
            bottom, text="Barge: " + ("On" if _barge_on else "Off"),
            command=self._toggle_barge_mode,
            state=("normal" if _barge_in else "disabled"))
        self._barge_mode_btn.grid(row=2, column=2, padx=2)
        ttk.Button(bottom, text="Send",   command=self._send).grid(row=2, column=3, padx=1)
        ttk.Button(bottom, text="Stop",   command=self._interrupt).grid(row=2, column=4, padx=1)

        # ---- Dev/Approval toolbar row (above the input row) ----
        # Removed at David's request: the Dev Mode on/off button (Menu ->
        # Quick Settings -> Dev Mode, or Menu -> Settings, owns that now)
        # and the /restart button (Menu -> Restart Sepian owns that).
        devbar = ttk.Frame(self.right_panel)
        devbar.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 0))
        # Pending approvals badge. Click action is decided dynamically:
        # if an approval modal is registered but hidden (the classic
        # "stuck pending" symptom), clicking raises the modal; otherwise
        # it opens the Pending Approvals list.
        def _pending_btn_click():
            try:
                state = self._approval_modal_visible()
            except Exception:
                state = "none"
            if state == "hidden":
                self._raise_pending_modal()
            else:
                self._show_pending_approvals()
        self._pending_btn = tk.Button(
            devbar, text=self._pending_button_label(),
            command=_pending_btn_click,
            bg="#1a1a1a", fg="#cccccc",
            activebackground="#dd4444", activeforeground="#ffffff",
            relief="flat", padx=10, pady=4,
            font=("Segoe UI", 9, "bold"),
        )
        self._pending_btn.pack(side="left", padx=(0, 6))
        # Shell quick-test
        ttk.Button(devbar, text="Shell: list_approvals",
                   command=self._shell_quick_list).pack(side="left", padx=(0, 6))
        # Restart hint label (right side, only shown when restart recommended)
        self._restart_hint_label = tk.Label(
            devbar, text="", fg="#ffcc66", bg=self.bg,
            font=("Segoe UI", 9, "italic"),
        )
        self._restart_hint_label.pack(side="right", padx=(6, 0))
        # Periodic badge refresh
        self._refresh_pending_badge()

        bottom.columnconfigure(0, weight=1)

    def _setup_emotion_ui(self):
        """Creates a Mood menu in the menubar for emotion values."""
        try:
            self.mood_menu = tk.Menu(self.menubar, tearoff=0)
            self.menubar.add_cascade(menu=self.mood_menu, label="Mood")
            
            self.emotion_labels = {}
            emotions = [
                ("stability", "Stability (Zen)"),
                ("valence", "Valence (Warmth)"),
                ("arousal", "Arousal (Energy)"),
                ("curiosity", "Curiosity (Explore)"),
                ("trust", "Trust (Openness)"),
                ("love", "Love (Affection)"),
            ]
            
            for key, label_text in emotions:
                # We use a variable to track the label text for the menu item
                self.emotion_labels[key] = label_text
                self.mood_menu.add_command(label=f"{label_text}: 0.00", command=lambda k=key: print(f"Mood {k} selected"))
        except Exception as e:
            print(f"[UI] Error setting up emotion menu: {e}")

    def _update_emotion_visuals(self):
        """Updates the Mood menu items based on the current emotion engine state."""
        if self._shutting_down: return
        if not hasattr(self, 'mood_menu'): return
        try:
            state = self.emotion_engine.get_current_state()
            # Clear and rebuild the menu to update values
            self.mood_menu.delete(0, 'end')
            
            emotions = [
                ("stability", "Stability (Zen)"),
                ("valence", "Valence (Warmth)"),
                ("arousal", "Arousal (Energy)"),
                ("curiosity", "Curiosity (Explore)"),
                ("trust", "Trust (Openness)"),
                ("love", "Love (Affection)"),
            ]
            
            for key, label_text in emotions:
                val = state.get(key, 0.0)
                self.mood_menu.add_command(label=f"{label_text}: {val:.2f}", command=lambda k=key: print(f"Mood {k} selected"))
        except Exception as e:
            print(f"[UI] Error updating emotion menu: {e}")
        
        # Schedule next update in 500ms
        self.master.after(500, self._update_emotion_visuals)

    def _check_connectivity_and_setup(self):
        """
        Tries to reach the configured server. If reachable, emits the normal
        "Sepian ready" message and stops. If not reachable, pops the setup
        wizard so the user can either fix the URL, scan the LAN, or proceed
        anyway with the chat-only / approval-gated features.
        """
        if self._shutting_down: return
        url = self.server_url
        try:
            ok, msg = test_server_connection(
                url, self.server_type, options=self.cfg)
        except Exception as e:
            ok, msg = False, str(e)
        if ok:
            self._display(
                "System",
                f"Sepian ready. Server: {self.server_type} @ {self.server_url}",
                system=True,
            )
            self._set_status("Ready")
            return
        # Server unreachable. Show the wizard.
        print(f"[Sepian] Server unreachable at {url}: {msg}", flush=True)
        self._set_status("Server unreachable — opening setup wizard")
        self._show_setup_wizard(reason=msg, attempted_url=url)

    def _show_setup_wizard(self, reason="", attempted_url=""):
        """
        Lets the user:
          * Confirm/edit the server URL
          * Auto-scan the local network for an Ollama server (port 11434)
          * Pick a microphone device
          * Test the connection before committing
          * Skip setup and proceed with offline / chat-only features
        """
        if self._shutting_down: return
        win = tk.Toplevel(self.master)
        win.title("Sepian Setup")
        win.geometry("560x520")
        win.configure(bg=self.bg)
        win.transient(self.master)
        win.grab_set()

        title = ttk.Label(
            win,
            text="Sepian couldn't reach the LLM server.",
            font=("Segoe UI", 12, "bold"),
        )
        title.pack(pady=(12, 4))
        if reason:
            ttk.Label(
                win,
                text=f"Reason: {reason}",
                foreground="#aa3333",
                wraplength=520,
                justify="center",
            ).pack(pady=(0, 8))

        # --- Server URL ---
        url_frame = ttk.LabelFrame(win, text="LLM Server")
        url_frame.pack(fill="x", padx=10, pady=6)
        ttk.Label(url_frame, text="URL:").grid(row=0, column=0, padx=5, pady=4, sticky="w")
        url_var = tk.StringVar(value=attempted_url or self.cfg.get("server_url", ""))
        ttk.Entry(url_frame, textvariable=url_var, width=40).grid(
            row=0, column=1, padx=5, pady=4, sticky="ew"
        )

        type_frame = ttk.Frame(url_frame)
        type_frame.grid(row=1, column=0, columnspan=2, padx=5, pady=4, sticky="w")
        ttk.Label(type_frame, text="Type:").pack(side="left", padx=(0, 5))
        type_var = tk.StringVar(value=self.cfg.get("server_type", "ollama"))
        ttk.Combobox(
            type_frame, textvariable=type_var, width=14, state="readonly",
            values=("ollama", "openai"),
        ).pack(side="left")

        result_var = tk.StringVar(value="")
        ttk.Label(
            url_frame, textvariable=result_var, foreground="#888888"
        ).grid(row=2, column=0, columnspan=2, padx=5, pady=(2, 4), sticky="w")

        def do_test():
            url = url_var.get().strip()
            stype = type_var.get().strip()
            result_var.set("Testing...")
            win.update_idletasks()
            try:
                ok, msg = test_server_connection(url, stype, options=self.cfg)
            except Exception as e:
                ok, msg = False, str(e)
            if ok:
                result_var.set(f"OK — {msg}")
            else:
                result_var.set(f"Failed — {msg}")

        def do_scan():
            result_var.set("Scanning local network...")
            win.update_idletasks()
            found = _scan_for_ollama(timeout_per_host=0.4)
            if found:
                url_var.set(found[0])
                result_var.set(f"Found: {found[0]}  (also: {', '.join(found[1:3])})")
            else:
                result_var.set(
                    "No Ollama server found on the local network. "
                    "Enter the URL manually if your server is elsewhere."
                )

        ttk.Button(url_frame, text="Test", command=do_test, width=10).grid(
            row=0, column=2, padx=5, pady=4
        )
        ttk.Button(url_frame, text="Scan network", command=do_scan, width=14).grid(
            row=1, column=2, padx=5, pady=4
        )
        url_frame.columnconfigure(1, weight=1)

        # --- Mic device ---
        mic_frame = ttk.LabelFrame(win, text="Microphone (optional)")
        mic_frame.pack(fill="x", padx=10, pady=6)
        ttk.Label(mic_frame, text="Device:").grid(row=0, column=0, padx=5, pady=4, sticky="w")
        mic_var = tk.StringVar(value=self.cfg.get("mic_device", "default"))
        mic_combo = ttk.Combobox(mic_frame, textvariable=mic_var, width=40)
        mic_combo.grid(row=0, column=1, padx=5, pady=4, sticky="ew")
        # Populate using safe enumeration (pactl/arecord) to avoid PyAudio segfaults.
        if os.environ.get("SEPIAN_SKIP_AUDIO_ENUM") != "1":
            try:
                names = _safe_enumerate_microphones()
                mic_combo["values"] = names
            except Exception:
                mic_combo["values"] = ("default",)
        else:
            mic_combo["values"] = ("default",)
        def do_test_mic():
            if os.environ.get("SEPIAN_SKIP_AUDIO_ENUM") == "1":
                result_var.set("Mic test skipped (SEPIAN_SKIP_AUDIO_ENUM=1)")
                return
            name = mic_var.get().strip()
            result_var.set(f"Testing mic '{name}'...")
            win.update_idletasks()
            try:
                import pyaudio
                pa = pyaudio.PyAudio()
                if name == "default":
                    idx = None
                else:
                    idx = None
                    for i in range(pa.get_device_count()):
                        if pa.get_device_info_by_index(i).get("name") == name:
                            idx = i
                            break
                kwargs = {"format": pyaudio.paInt16, "channels": 1, "rate": 16000,
                          "input": True, "frames_per_buffer": 1024}
                if idx is not None:
                    kwargs["input_device_index"] = idx
                stream = pa.open(**kwargs)
                data = stream.read(1024, exception_on_overflow=False)
                stream.stop_stream()
                stream.close()
                pa.terminate()
                # Rough RMS so we know it isn't silence.
                import struct
                samples = struct.unpack(f"{len(data)//2}h", data)
                rms = (sum(s * s for s in samples) / max(1, len(samples))) ** 0.5
                result_var.set(f"Mic OK — RMS {rms:.0f}")
            except Exception as e:
                result_var.set(f"Mic test failed — {e}")

        ttk.Button(mic_frame, text="Test mic", command=do_test_mic, width=12).grid(
            row=0, column=2, padx=5, pady=4
        )
        mic_frame.columnconfigure(1, weight=1)

        # --- Actions ---
        actions = ttk.Frame(win)
        actions.pack(fill="x", padx=10, pady=(10, 12))

        def do_save_and_close():
            self.cfg["server_url"] = url_var.get().strip() or self.cfg["server_url"]
            self.cfg["server_type"] = type_var.get().strip() or "ollama"
            self.cfg["mic_device"] = mic_var.get().strip() or "default"
            self.server_url = self.cfg["server_url"]
            self.server_type = self.cfg["server_type"]
            if self.voice is not None:
                self.voice._mic_device = self.cfg["mic_device"]
            self._save_config()
            self._display(
                "System",
                f"Sepian ready. Server: {self.server_type} @ {self.server_url}",
                system=True,
            )
            self._set_status("Ready")
            win.destroy()

        def do_skip():
            self._display(
                "System",
                f"Setup skipped. Server still set to {self.server_url}. "
                "You can change it later via Menu > Settings.",
                system=True,
            )
            self._set_status("Setup skipped — server unreachable")
            win.destroy()

        ttk.Button(actions, text="Save & Continue", command=do_save_and_close).pack(
            side="left", padx=5
        )
        ttk.Button(actions, text="Skip (offline mode)", command=do_skip).pack(
            side="left", padx=5
        )
        ttk.Button(actions, text="Open full Settings", command=lambda: (win.destroy(), self._show_settings())).pack(
            side="right", padx=5
        )

        win.protocol("WM_DELETE_WINDOW", do_skip)
        # Center on main window.
        try:
            self.master.update_idletasks()
            x = self.master.winfo_x() + 60
            y = self.master.winfo_y() + 60
            win.geometry(f"+{x}+{y}")
        except Exception:
            pass

    def _test_tts_blocking(self):
        self._set_status("Testing TTS...")
        def do_test():
            self.tts.speak("Audio test successful.", blocking=True)
            self._after(0, self._set_status, "Ready")
        threading.Thread(target=do_test, daemon=True).start()

    def _test_mic(self):
        self._set_status("Testing mic...")
        def do_test():
            try:
                cmd = ["arecord", "-D", self.cfg.get("mic_device", "pulse"), "-f", "S16_LE", "-r", str(self.cfg.get("sample_rate", 16000)), "-c", str(self.cfg.get("channels", 1)), "-d", "3", "/tmp/sepiantest.wav"]
                subprocess.run(cmd, capture_output=True, timeout=10)
                if WHISPER_AVAILABLE:
                    # Reuse the listener's loaded model; loading a second copy
                    # costs seconds and another slice of VRAM for no gain.
                    model = getattr(getattr(self, "voice", None),
                                    "whisper_model", None)
                    if model is None:
                        model, _device = load_whisper_model(
                            self.cfg.get("whisper_model", "base"),
                            self.cfg.get("whisper_device", "auto"))
                    result = model.transcribe("/tmp/sepiantest.wav",
                                              fp16=whisper_fp16(model))
                    self._after(0, self._say, f"Heard: '{result['text']}'")
                os.unlink("/tmp/sepiantest.wav")
            except Exception as e: self._after(0, self._say, f"Mic test error: {e}")
            self._after(0, self._set_status, "Ready")
        threading.Thread(target=do_test, daemon=True).start()

    def _test_connection(self):
        self._set_status("Testing...")
        def do_test():
            ok, msg = test_server_connection(
                self.server_url, self.server_type, options=self.cfg)
            self._after(0, self._say, f"Connection {'OK' if ok else 'FAILED'}: {msg}")
            if ok:
                models = list_models(self.server_url, self.server_type,
                                     options=self.cfg)
                if models:
                    self._after(0, self._say, f"Available models: {', '.join(models[:10])}")
            self._after(0, self._set_status, "Ready")
        threading.Thread(target=do_test, daemon=True).start()

    def _test_model(self):
        self._set_status(f"Testing {self.model_name}...")
        def do_test():
            try:
                opts = {
                    "num_ctx": self.cfg.get("num_ctx", 4096),
                    "temperature": self.cfg.get("temperature", 0.7),
                    "keep_alive": self.cfg.get("keep_alive", "30m"),
                    "stream_fallback": True,
                    "suppress_thinking": False,
                    "api_key_env": self.cfg.get("api_key_env", ""),
                    "api_key_file": self.cfg.get("api_key_file", ""),
                }
                content, thinking = non_streaming_request(
                    self.server_url, self.model_name, self.server_type,
                    [{"role": "user", "content": "Reply with exactly: MODEL_OK"}],
                    self.system_prompt,
                    int(self.cfg.get("request_timeout", 300)),
                    opts,
                )
                msg = f"Model test reply: '{content[:200]}'"
                if thinking:
                    msg += f"\nThinking: {thinking[:200]}"
                self._after(0, self._say, msg)
            except Exception as e:
                self._after(0, self._say, f"Model test FAILED: {e}")
            self._after(0, self._set_status, "Ready")
        threading.Thread(target=do_test, daemon=True).start()

    def _save_settings(self):
        """Persist the current config.

        The Server URL / wake word entries that used to sit in the top bar
        are gone (Menu -> Settings owns them now), so there is no widget to
        read back from: cfg already holds the live values and this writes
        them to disk.
        """
        self.server_url = self.cfg.get(
            "server_url", getattr(self, "server_url", ""))
        self.wake_word = self.cfg.get(
            "wake_word", getattr(self, "wake_word", ""))
        self._save_config()
        self._say("Settings saved.")

    def _launch_eva(self):
        """Triggers the launch script for the configured Eva (peer) node."""
        try:
            script_path = os.path.join(BASE_DIR, "adamtoeva", "launch_eva.sh")
            subprocess.Popen(["bash", script_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._say("Launching Eva on the configured peer node...")
        except Exception as e:
            self._say(f"Failed to launch Eva: {e}")

    def _clear_chat(self):
        try:
            self.chat.configure(state="normal")
            self.chat.delete("1.0", "end")
            self.chat.configure(state="disabled")
            self.messages = []
            self._untimed_history_ids = set()
            self._chat_stream_open = False
            self._chat_image_refs = []
            self._last_user_image_b64 = None
            self._last_editable_image_b64 = None
            self._save_chat_history()
            self._clear_pending_image()
        except: pass

    def _show_settings(self):
        win = tk.Toplevel(self.master)
        win.title("Settings")
        # Height is set to fit a 1080p laptop screen (~720 px of usable
        # space below the taskbar). The content is wrapped in a Canvas +
        # Scrollbar so any overflow remains reachable by scrolling.
        win.geometry("540x720")
        win.resizable(True, True)
        win.configure(bg=self.bg)

        # --- Scrollable body ------------------------------------------------
        # Outer frame holds the canvas (which holds the scrollable area)
        # plus the always-visible Save button row beneath it.
        body_frame = ttk.Frame(win)
        body_frame.pack(fill="both", expand=True)
        body_frame.columnconfigure(0, weight=1)
        body_frame.columnconfigure(1, weight=0)
        body_frame.rowconfigure(0, weight=1)

        canvas = tk.Canvas(body_frame, highlightthickness=0, bg=self.bg)
        canvas.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(body_frame, orient="vertical",
                               command=canvas.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=scroll.set)

        # `container` is what every body widget is grid()ed onto. It lives
        # inside the canvas window and matches the canvas width so widgets
        # stretch to the window width.
        container = ttk.Frame(canvas)
        win_id = canvas.create_window((0, 0), window=container, anchor="nw")

        def _fit_canvas_width(_event=None):
            # Keep the inner frame as wide as the canvas itself.
            canvas.itemconfigure(win_id, width=canvas.winfo_width())

        def _update_scrollregion(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        container.bind("<Configure>", _update_scrollregion)
        canvas.bind("<Configure>", _fit_canvas_width)

        def _on_mousewheel(event):
            # Cross-platform mouse-wheel scrolling (Windows/ macOS delta
            # values differ).
            try:
                if event.delta:
                    canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
                else:
                    canvas.yview_scroll(-1 if event.num == 5 else 1, "units")
            except Exception:
                pass

        canvas.bind_all("<MouseWheel>", _on_mousewheel)
        canvas.bind_all("<Button-4>", _on_mousewheel)
        canvas.bind_all("<Button-5>", _on_mousewheel)

        # Helper: alias `win` -> `container` so all the existing
        # `ttk.Label(win, ...).grid(...)` and `ttk.Entry(win, ...)` calls
        # below render inside the scrollable area without further edits.
        win = container
        win.columnconfigure(0, weight=0)
        win.columnconfigure(1, weight=1)
        row = 0

        # ---- Dev mode (visually distinct, sits at the top) ----
        dev_frame = ttk.LabelFrame(win, text="Self-Development Mode")
        dev_frame.grid(row=row, column=0, columnspan=2, padx=5, pady=(8, 12),
                       sticky="ew")
        row += 1
        self._var_dev_mode_enabled = tk.BooleanVar(
            value=bool(self.cfg.get("dev_mode_enabled", False)))
        ttk.Checkbutton(dev_frame,
                        text="Enable SelfDevPlugin (Sepian can read files and "
                             "propose edits; EVERY edit/test requires your "
                             "approval)",
                        variable=self._var_dev_mode_enabled).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=6, pady=4)
        ttk.Label(dev_frame, text="Allowed paths (one per line):").grid(
            row=1, column=0, sticky="nw", padx=6, pady=(4, 0))
        self._var_dev_allowed_paths = tk.StringVar(
            value="\n".join(self.cfg.get("dev_allowed_paths") or []))
        # Multi-line Text widget so users can actually edit more than one
        # path. The StringVar acts as the load/save handle: we push its
        # value into the Text on show, and pull the Text contents back
        # into the StringVar in save().
        self._dev_paths_text = tk.Text(
            dev_frame, height=4, width=40, wrap="word",
            font=("Segoe UI", 10), bg="#ffffff", fg="#111111",
            insertbackground="#111111", relief="sunken", bd=1,
        )
        self._dev_paths_text.grid(row=1, column=1, sticky="ew", padx=6, pady=(4, 0))
        self._dev_paths_text.insert("1.0", self._var_dev_allowed_paths.get())
        self._var_dev_chat_fallback = tk.BooleanVar(
            value=bool(self.cfg.get("dev_chat_fallback_enabled", True)))
        ttk.Checkbutton(dev_frame,
                        text="Allow /approve and /reject in chat as fallback "
                             "approval (when no GUI modal is available)",
                        variable=self._var_dev_chat_fallback).grid(
            row=2, column=0, columnspan=2, sticky="w", padx=6, pady=4)
        ttk.Separator(win, orient="horizontal").grid(
            row=row, column=0, columnspan=2, sticky="ew", pady=4)
        row += 1

        # ---- Identity (required) ----
        # The Boundary Layer will not answer an unidentified speaker, so
        # this is the one field Sepian genuinely needs. Face recognition
        # will fill it automatically once the Xeon server is back; until
        # then it is typed here or claimed with "/whoami <name>".
        id_frame = ttk.LabelFrame(win, text="Identity (required)")
        id_frame.grid(row=row, column=0, columnspan=2, padx=5, pady=(8, 12),
                      sticky="ew")
        row += 1
        ttk.Label(id_frame, text="Your name").grid(
            row=0, column=0, sticky="w", padx=6, pady=4)
        self._var_boundary_user = tk.StringVar(
            value=str(self.cfg.get("boundary_user", "") or ""))
        self._boundary_user_entry = ttk.Entry(
            id_frame, textvariable=self._var_boundary_user, width=40)
        self._boundary_user_entry.grid(row=0, column=1, sticky="ew",
                                       padx=6, pady=4)
        self._var_boundary_require_identity = tk.BooleanVar(
            value=bool(self.cfg.get("boundary_require_identity", True)))
        ttk.Checkbutton(
            id_frame,
            text="Require a name before answering "
                 "(unidentified speakers are asked who they are)",
            variable=self._var_boundary_require_identity).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=6, pady=4)
        ttk.Label(
            id_frame,
            text="Sepian answers people it knows. A name can also be set "
                 "in chat with: /whoami <name>",
            foreground="#666666").grid(
            row=2, column=0, columnspan=2, sticky="w", padx=6, pady=(0, 4))

        keys = ["server_url", "model", "server_type", "wake_word", "tts_voice", "tts_backend",
                "whisper_model", "energy_threshold", "pause_threshold", "wake_sensitivity",
                "wake_check_interval", "phrase_time_limit_cmd", "mic_device", "sample_rate",
                "wake_mode", "wake_ack_tone", "wake_ack_volume",
                "channels", "tts_debug", "echo_suppression", "echo_buffer_seconds",
                "barge_in_enabled",
                "tts_audio_latency_offset",
                "num_ctx", "temperature", "keep_alive", "stream_fallback", "suppress_thinking",
                "request_timeout", "stream_chunk_timeout", "force_non_streaming",
                "preload_on_start", "max_retries",
                "image_max_size", "image_jpeg_quality", "save_images_in_history",
                "send_images_to_model", "camera_context_enabled",
                "camera_context_interval_s", "camera_context_history",
                "camera_context_max_chars", "camera_react_enabled",
                "camera_react_cooldown_s", "camera_react_repeat_s"]
        for key in keys:
            ttk.Label(win, text=key).grid(row=row, column=0, padx=5, pady=2, sticky="w")
            v = tk.StringVar(value=str(self.cfg.get(key, "")))
            ttk.Entry(win, textvariable=v, width=40).grid(row=row, column=1, padx=5, pady=2)
            setattr(self, f"_var_{key}", v)
            row += 1
        def save():
            # Identity first: it is the one required field, so validate
            # before anything else is written.
            name = self._var_boundary_user.get().strip()
            require = bool(self._var_boundary_require_identity.get())
            if require and not name:
                # Don't wipe the user's other edits over a missing name —
                # put the name back into the field and stop.
                self._say("A name is required. Sepian answers people it "
                          "knows — type your name, or untick 'Require a "
                          "name' to allow strangers.")
                try:
                    self._boundary_user_entry.focus_set()
                except Exception:
                    pass
                return
            self.cfg["boundary_user"] = name
            self.cfg["boundary_require_identity"] = require
            for key in keys:
                v = getattr(self, f"_var_{key}").get().strip()
                if key in ("energy_threshold", "sample_rate", "channels", "phrase_time_limit_cmd",
                           "wake_ack_volume",
                           "num_ctx", "request_timeout", "stream_chunk_timeout", "max_retries",
                           "image_max_size", "image_jpeg_quality",
                           "camera_context_interval_s", "camera_context_history",
                           "camera_context_max_chars",
                           "camera_react_cooldown_s", "camera_react_repeat_s"):
                    try: self.cfg[key] = int(v)
                    except: pass
                elif key in ("pause_threshold", "wake_sensitivity", "echo_buffer_seconds",
                             "wake_check_interval", "temperature", "retry_backoff"):
                    try: self.cfg[key] = float(v)
                    except: pass
                elif key in ("tts_debug", "echo_suppression", "barge_in_enabled", "stream_fallback", "suppress_thinking",
                             "force_non_streaming", "preload_on_start", "save_images_in_history",
                             "send_images_to_model", "camera_context_enabled",
                             "camera_react_enabled"):
                    self.cfg[key] = v.lower() in ("true", "1", "yes")
                else:
                    self.cfg[key] = v
            # Dev-mode settings
            self.cfg["dev_mode_enabled"] = bool(self._var_dev_mode_enabled.get())
            # Pull from the multi-line Text widget so edits round-trip.
            try:
                paths_text = self._dev_paths_text.get("1.0", "end")
            except Exception:
                paths_text = self._var_dev_allowed_paths.get()
            paths = [p.strip() for p in paths_text.splitlines() if p.strip()]
            self.cfg["dev_allowed_paths"] = paths or [
                "/home/davel/Sepian-Unified-Workspace"]
            self.cfg["dev_chat_fallback_enabled"] = bool(
                self._var_dev_chat_fallback.get())
            # Apply live. Game Mode uses the same plugin, so either mode
            # keeps the tools enabled.
            self._apply_dev_plugin_state()
            self._save_config()
            self.server_url = self.cfg["server_url"]
            self.model_name = self.cfg["model"]
            self.server_type = self.cfg["server_type"]
            self.wake_word = self.cfg["wake_word"]
            self.tts.voice = self.cfg["tts_voice"]
            barge_in = bool(self.cfg.get("barge_in_enabled", False))
            if self.voice:
                self.voice._mic_device = self.cfg.get("mic_device", "pulse")
                self.voice._energy_threshold = int(self.cfg.get("energy_threshold", 300))
                self.voice.barge_mode = self.barge_mode
                self.voice._barge_in_enabled = barge_in
            plug = self.plugin_manager.get_plugin("AecVadPlugin")
            if plug is not None:
                plug.barge_wake_check = self.barge_mode and barge_in
            _barge_on = self.barge_mode and barge_in
            self._barge_mode_btn.config(
                text="Barge: " + ("On" if _barge_on else "Off"),
                state=("normal" if barge_in else "disabled"))
            state = ("ENABLED" if self.cfg["dev_mode_enabled"] else "disabled")
            self._say(f"Settings saved. SelfDevPlugin {state}.")
            # `win` was reassigned to the inner `container` frame above so
            # every existing grid() call would render inside the
            # scrollable canvas area. The real Toplevel we want to close
            # is its ancestor; use win.master to grab it.
            try:
                win.master.destroy()
            except Exception:
                pass
        # Save button lives on the outer body_frame (NOT the scrollable
        # container) so it is always visible even when content overflows.
        ttk.Button(body_frame, text="Save", command=save).grid(
            row=1, column=0, columnspan=2, pady=10, sticky="ew", padx=5)

    def _show_boundary(self):
        """Menu -> Identity & Boundary: who Adam thinks is in front of
        him, and the trust map behind the refusals."""
        self._display("System", self.boundary.snapshot(), system=True)
        source, name = self.boundary.identity_state()
        if not name:
            self._say("Nobody is identified. Set your name in Menu -> "
                      "Settings, or say /whoami <name> in chat.")
        else:
            who = f"You are {name}"
            if source == "face":
                who += " (recognized)"
            self._say(f"{who}. Trust map written to social_affinity.json.")

    def _prompt_supervisor_silence(self):
        """Menu -> Supervisor: how long a silence there must be before
        Adam may speak first.

        The supervisor re-reads ``supervisor_silence_s`` from cfg on every
        tick, so a value saved here applies on the next 60-second loop --
        no restart, and no hand-editing config.json. Minutes are asked for
        because 1800 is not a number anyone reasons about.
        """
        if getattr(self, "_shutting_down", False):
            return
        sup = getattr(self, "supervisor", None)
        if sup is None:
            self._say("The supervisor is not running, so there is no "
                      "silence to change.")
            return

        def describe(seconds):
            if seconds % 60 == 0:
                return "%d min" % (seconds // 60)
            return "%.1f min" % (seconds / 60.0)

        current_s = max(0.0, float(sup.silence_s))
        win = tk.Toplevel(self.master)
        win.title("Supervisor — silence")
        win.configure(bg=self.bg)
        win.transient(self.master)
        win.grab_set()

        ttk.Label(
            win,
            text="How long a silence before the supervisor may\n"
                 "decide Adam should speak first?",
            justify="center",
        ).pack(padx=18, pady=(14, 8))

        row = ttk.Frame(win)
        row.pack(padx=18)
        var = tk.StringVar(value="%g" % (current_s / 60.0))
        entry = ttk.Entry(row, textvariable=var, width=8)
        entry.pack(side="left")
        ttk.Label(row, text="minutes").pack(side="left", padx=(6, 0))
        entry.focus_set()
        entry.select_range(0, "end")

        ttk.Label(
            win,
            text="5 is talkative, 30 is the default, 120 is rare.",
            foreground="#666666",
        ).pack(padx=18, pady=(6, 10))

        def apply():
            raw = var.get().strip().replace(",", ".")
            try:
                minutes = float(raw)
            except ValueError:
                messagebox.showerror("Supervisor",
                                     "Not a number: %r" % raw, parent=win)
                return
            if not 0.1 <= minutes <= 1440:
                messagebox.showerror(
                    "Supervisor",
                    "Choose between 0.1 and 1440 minutes (24 hours).",
                    parent=win)
                return
            seconds = int(round(minutes * 60))
            self.cfg["supervisor_silence_s"] = seconds
            self._save_config()
            win.destroy()
            note = "I may speak first after %s of silence." % describe(seconds)
            self._display("System", "[supervisor] " + note, system=True)
            self._say(note)

        buttons = ttk.Frame(win)
        buttons.pack(padx=18, pady=(0, 14))
        ttk.Button(buttons, text="Save", command=apply).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel",
                   command=win.destroy).pack(side="left", padx=4)
        entry.bind("<Return>", lambda _e: apply())
        win.bind("<Escape>", lambda _e: win.destroy())

    def _prompt_supervisor_speak_chance(self):
        """Menu -> Supervisor: how often an accepted whisper is spoken.

        Two bounds rather than one number, because the odds are drawn
        inside the range for every whisper: sometimes he is certain,
        sometimes as reluctant as one in four. Asked in percent because
        "0.25" is not how anyone thinks about "one time in four".
        """
        if getattr(self, "_shutting_down", False):
            return
        sup = getattr(self, "supervisor", None)
        if sup is None:
            self._say("The supervisor is not running, so there are no "
                      "odds to change.")
            return

        win = tk.Toplevel(self.master)
        win.title("Supervisor — speaking first")
        win.configure(bg=self.bg)
        win.transient(self.master)
        win.grab_set()

        ttk.Label(
            win,
            text="When the supervisor decides there is something worth\n"
                 "saying, how often should Adam actually say it?",
            justify="center",
        ).pack(padx=18, pady=(14, 8))

        grid = ttk.Frame(win)
        grid.pack(padx=18)
        lo_var = tk.StringVar(value="%d" % round(sup.speak_chance_min * 100))
        hi_var = tk.StringVar(value="%d" % round(sup.speak_chance_max * 100))
        ttk.Label(grid, text="at least").grid(row=0, column=0, sticky="e", pady=3)
        lo_entry = ttk.Entry(grid, textvariable=lo_var, width=6)
        lo_entry.grid(row=0, column=1, padx=6, pady=3)
        ttk.Label(grid, text="% of the time").grid(row=0, column=2, sticky="w")
        ttk.Label(grid, text="at most").grid(row=1, column=0, sticky="e", pady=3)
        hi_entry = ttk.Entry(grid, textvariable=hi_var, width=6)
        hi_entry.grid(row=1, column=1, padx=6, pady=3)
        ttk.Label(grid, text="% of the time").grid(row=1, column=2, sticky="w")

        ttk.Label(
            win,
            text="25–100 is the default: sometimes certain, sometimes one\n"
                 "in four. Both at 100 speaks every accepted whisper; both\n"
                 "at 0 only ever leaves a note.",
            foreground="#666666",
            justify="center",
        ).pack(padx=18, pady=(8, 10))

        def apply():
            vals = []
            for label, var in (("at least", lo_var), ("at most", hi_var)):
                raw = var.get().strip().replace(",", ".")
                try:
                    pct = float(raw)
                except ValueError:
                    messagebox.showerror(
                        "Supervisor",
                        "Not a number for %s: %r" % (label, raw), parent=win)
                    return
                if not 0 <= pct <= 100:
                    messagebox.showerror(
                        "Supervisor",
                        "Percentages run from 0 to 100, not %s." % raw,
                        parent=win)
                    return
                vals.append(pct)
            lo, hi = vals
            if lo > hi:
                messagebox.showerror(
                    "Supervisor",
                    "'At least' cannot be above 'at most'.", parent=win)
                return
            self.cfg["supervisor_speak_chance_min"] = round(lo / 100.0, 4)
            self.cfg["supervisor_speak_chance_max"] = round(hi / 100.0, 4)
            self._save_config()
            win.destroy()
            if lo >= 100:
                note = ("When I decide to speak, I will actually say it "
                        "every time.")
            else:
                note = ("When I decide to speak, I will actually say it "
                        "between %d%% and %d%% of the time."
                        % (round(lo), round(hi)))
            self._display("System", "[supervisor] " + note, system=True)
            self._say(note)

        buttons = ttk.Frame(win)
        buttons.pack(padx=18, pady=(0, 14))
        ttk.Button(buttons, text="Save", command=apply).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel",
                   command=win.destroy).pack(side="left", padx=4)
        lo_entry.bind("<Return>", lambda _e: apply())
        hi_entry.bind("<Return>", lambda _e: apply())
        win.bind("<Escape>", lambda _e: win.destroy())
        lo_entry.focus_set()
        lo_entry.select_range(0, "end")

    def _toggle_video_auto_answer(self):
        """Messenger -> Auto-answer calls: the standing consent switch.

        On means a ringing call is picked up by itself; off means every
        ring is announced in chat and Adam waits for "answer the call".
        Either way the caller only ever sees the virtual camera — this
        toggle never exposes the real webcam, it only decides whether
        Adam picks up unattended.
        """
        on = bool(self._video_auto_var.get())
        self.cfg["video_auto_answer"] = on
        self._save_config()
        plug = self._video_plugin()
        if plug is None:
            self._say("Video call plugin is not loaded, so that setting "
                      "will apply once it is.")
            return
        try:
            plug.config["auto_answer"] = on
            plug._auto_answer = on
        except Exception:
            pass
        note = ("auto-answer ON — I will pick up calls by myself"
                if on else
                "auto-answer OFF — I will announce each call and wait "
                "for you to say 'answer the call'")
        self._display("System", f"[video] {note}", system=True)
        self._say(note)

    def _video_plugin(self):
        """The VideoCallPlugin, or None if it is not loaded."""
        pm = getattr(self, "plugin_manager", None)
        if pm is None or not hasattr(pm, "get_plugin"):
            return None
        plug = pm.get_plugin("VideoCallPlugin")
        if plug is None and hasattr(pm, "get_all_plugins"):
            plug = next((p for p in pm.get_all_plugins()
                         if getattr(p, "name", "") == "VideoCallPlugin"),
                        None)
        return plug

    def _video_run(self, command, args=None):
        """Run a VideoCallPlugin command on a worker thread.

        The plugin's listen/pickup paths block (they wait on Chrome's
        DevTools and on Tk geometry), so they must never run on the Tk
        thread — that is the deadlock the approval dialog used to have.
        The result is reported in chat when it arrives.
        """
        plug = self._video_plugin()
        if plug is None:
            self._display("System",
                          "[video] the video call plugin is not loaded.",
                          system=True)
            return
        args = args or {}

        def work():
            try:
                res = plug.execute(command, args)
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            if isinstance(res, dict) and not res.get("ok"):
                err = res.get("error") or "unknown failure"
                self._after(0, self._display, "System",
                            f"[video] {command} failed: {err}", True)

        threading.Thread(target=work, daemon=True).start()

    def _video_listen(self):
        self._video_run("listen_for_calls", {})

    def _video_stop_listening(self):
        plug = self._video_plugin()
        if plug is not None:
            try:
                plug.shutdown()
            except Exception:
                pass
        self._display("System",
                      "[video] stopped watching for calls; the browser "
                      "is closed.", system=True)

    def _video_answer_now(self):
        self._video_run("answer_incoming_call", {})

    def _video_decline_now(self):
        self._video_run("decline_incoming_call", {})

    def _video_sync_contacts(self):
        self._video_run("sync_video_contacts", {})

    def _video_call_contact(self):
        self._video_run("open_video_contacts", {})

    def _toggle_dev_mode_quick(self):
        """Quick Settings -> Dev Mode. This is now the only on-screen
        toggle (the toolbar button is gone), so it does the full job the
        button used to do: live-apply to SelfDevPlugin, rebuild the dev
        workflow paragraph in the system prompt, persist.
        """
        val = bool(self._var_qs_dev.get())
        self.cfg["dev_mode_enabled"] = val
        # Game Mode may still need the same tools.
        self._apply_dev_plugin_state()
        self._rebuild_dev_workflow_prompt()
        self._save_config()
        self._refresh_dev_mode_button()   # no-op now, guarded
        self._say(f"Dev Mode {'enabled' if val else 'disabled'}.")

    def _toggle_game_mode_quick(self, value=None):
        """Quick Settings -> Game Mode, and the /game chat command.

        Game Mode uses the same SelfDevPlugin and shell tools as Dev Mode,
        with a prompt that makes Adam plan, build, test and fix a complete
        game. Every write and command still opens the approval dialog.
        """
        if value is None:
            value = bool(self._var_qs_game.get())
        value = bool(value)
        self.cfg["game_mode_enabled"] = value
        try:
            self._var_qs_game.set(value)
        except Exception:
            pass
        self._apply_dev_plugin_state()
        self._rebuild_system_prompt()
        self._save_config()
        self._refresh_dev_mode_button()   # no-op now, guarded
        if value:
            self._say("Game Mode on. I will plan, build, test and fix a "
                      "complete game. Every edit and command still needs "
                      "your approval.")
        else:
            self._say("Game Mode off.")

    def _save_settings_quick(self):
        self._save_config()
        self._say("Settings saved.")

    # ---- desktop mode ------------------------------------------------ #
    def _toggle_desktop_mode(self):
        """Show or hide the body-only window on the desktop."""
        if self.desktop_avatar is not None:
            self._stop_desktop_avatar()
        else:
            self._start_desktop_avatar()

    def _start_desktop_avatar(self):
        if self.desktop_avatar is not None:
            return
        try:
            from desktop_avatar import DesktopAvatar
            self.desktop_avatar = DesktopAvatar(
                self.master, self.cfg, self.head,
                on_close=self._on_avatar_closed)
        except Exception as exc:
            self.desktop_avatar = None
            self._desktop_var.set(False)
            print(f"[DESKTOP] avatar failed: {exc}", flush=True)
            return
        self._desktop_var.set(True)
        self.cfg["desktop_mode"] = True
        self._save_config()

    def _stop_desktop_avatar(self):
        avatar, self.desktop_avatar = self.desktop_avatar, None
        if avatar is not None:
            avatar.close()
        self._desktop_var.set(False)
        self.cfg["desktop_mode"] = False
        self._save_config()

    def _on_avatar_closed(self):
        """The body hid itself (a double tap, or the server went away).

        Sync the menu check and the saved setting so the next start of the
        app does not think Adam is still on the desktop.
        """
        if self.desktop_avatar is None:
            return
        self.desktop_avatar = None
        self._desktop_var.set(False)
        self.cfg["desktop_mode"] = False
        self._save_config()

    def _on_ctrl_v(self, event=None):
        if not PIL_AVAILABLE:
            return None
        try:
            img = ImageGrab.grabclipboard()
        except Exception:
            img = None
        if isinstance(img, Image.Image):
            self._set_pending_image(img)
            return "break"  # suppress default text paste
        return None  # allow default text paste

    def _attach_from_file(self):
        """Attach an image OR a regular (text/PDF) file to the next message.

        Images go through the existing vision path unchanged. Anything
        else is read as text at attach time and inlined into the message
        at send time, so the model sees the file content without any API
        or codec changes.
        """
        paths = filedialog.askopenfilenames(
            title="Select file(s) to attach",
            filetypes=[
                ("All files", "*.*"),
                ("Images", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"),
                ("Documents", "*.pdf *.docx *.odt *.rtf *.pptx *.xlsx"),
                ("Text / code", "*.txt *.md *.py *.js *.ts *.json *.csv "
                                "*.log *.html *.css *.xml *.yaml *.yml *.sh"),
            ],
        )
        if not paths:
            return
        if isinstance(paths, str):
            paths = [paths]
        for path in paths:
            self._attach_one(path)

    def _attach_one(self, path):
        name = os.path.basename(path)
        # 1) Image? Let Pillow sniff the content, not the extension.
        if PIL_AVAILABLE:
            try:
                img = Image.open(path)
                img.load()
                self._set_pending_image(img)
                return {"ok": True, "kind": "image", "name": name}
            except Exception:
                pass  # not an image — fall through
        ext = os.path.splitext(name)[1].lower()
        # 2) Documents: PDF, Word, OpenDocument, RTF, PowerPoint, Excel.
        if ext in DOCUMENT_EXTENSIONS:
            try:
                text = read_document(path, name)
            except Exception as e:
                label = "PDF" if ext == ".pdf" else "document"
                msg = f"Could not read {label} '{name}': {e}"
                self._say(msg)
                return {"ok": False, "error": msg, "name": name}
            self._append_text_file(name, text, path, kind="document")
            return {"ok": True, "kind": "document", "name": name}
        if ext == ".doc":
            msg = (f"Could not read document '{name}': old Word .doc files "
                   "are not supported; save it as .docx or PDF.")
            self._say(msg)
            return {"ok": False, "error": msg, "name": name}
        # 3) Regular file: read bytes, reject binary, decode as text.
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except Exception as e:
            msg = f"Could not read '{name}': {e}"
            self._say(msg)
            return {"ok": False, "error": msg, "name": name}
        try:
            text = decode_text_bytes(raw)
        except ValueError:
            msg = (f"'{name}' is a binary file — only images, PDFs, "
                   f"Word/OpenDocument/RTF documents and text can be attached.")
            self._say(msg)
            return {"ok": False, "error": msg, "name": name}
        self._append_text_file(name, text, path)
        return {"ok": True, "kind": "file", "name": name}

    def _append_text_file(self, name, text, path, kind="file"):
        limit = int(self.cfg.get("attach_max_bytes", 30000))
        try:
            size = os.path.getsize(path)
        except Exception:
            size = len(text)
        truncated = False
        if len(text) > limit:
            text = text[:limit] + "\n...[truncated]"
            truncated = True
        # Re-attaching the same name replaces the old entry.
        self._pending_files = [f for f in self._pending_files
                               if f["name"] != name]
        self._pending_files.append({"name": name, "size": size,
                                    "kind": kind, "text": text,
                                    "truncated": truncated})
        self._update_attach_preview()
        if truncated:
            self._say(f"'{name}' truncated to {limit} chars for the "
                      f"context window.")

    def _build_file_block(self, files):
        """Render attached text files as an inline block for the model."""
        parts = []
        for f in files:
            head = f"[Attached file: {f['name']} \u2014 {f['size']} bytes"
            if f.get("truncated"):
                head += ", TRUNCATED"
            head += "]"
            parts.append(f"{head}\n<<<begin>>>\n{f['text']}\n<<<end>>>")
        return "\n\n".join(parts)

    def _update_attach_preview(self):
        parts = []
        if self._pending_image is not None:
            try:
                w, h = self._pending_image.size
                parts.append(f"Image ({w}x{h})")
            except Exception:
                parts.append("Image")
        for f in self._pending_files:
            mark = " [truncated]" if f.get("truncated") else ""
            parts.append(f"{f['name']} ({f['size'] / 1024:.1f} KB){mark}")
        try:
            if not parts:
                self._image_preview_frame.grid_remove()
                return
            self._image_preview_caption.configure(
                text="Attached: " + ", ".join(parts))
            self._image_preview_frame.grid()
        except Exception:
            pass

    def _set_pending_image(self, img):
        if not PIL_AVAILABLE or img is None:
            return
        self._pending_image = img
        try:
            thumb = img.copy()
            thumb.thumbnail((80, 80))
            self._pending_image_thumb = ImageTk.PhotoImage(thumb)
            self._image_preview_label.configure(image=self._pending_image_thumb)
            self._update_attach_preview()
        except Exception as e:
            print(f"[Vision] preview error: {e}", flush=True)

    def _clear_pending_image(self):
        self._pending_image = None
        self._pending_image_thumb = None
        self._pending_files = []
        try:
            self._image_preview_label.configure(image="")
            self._image_preview_caption.configure(text="")
            self._image_preview_frame.grid_remove()
        except Exception:
            pass

    def _display_user_with_image(self, text, img):
        if self._shutting_down:
            return
        try:
            self._chat_stream_open = False
            self.chat.configure(state="normal")
            tag = "user"
            stamp = chat_time.format_display()
            self.chat.insert(
                "end", f"[{stamp}] [User] {text or '(image attached)'}\n", tag)
            if PIL_AVAILABLE and img is not None:
                thumb = img.copy()
                thumb.thumbnail((220, 220))
                photo = ImageTk.PhotoImage(thumb)
                self._chat_image_refs.append(photo)  # keep alive
                self.chat.image_create("end", image=photo)
            self.chat.insert("end", "\n\n")
            self.chat.configure(state="disabled")
            self.chat.see("end")
        except Exception as e:
            print(f"[DISPLAY] user+image error: {e}", flush=True)

    def _show_generated_image(self, path, prompt="", edited=False, caption=""):
        """Show an image created, captured, or edited by a plugin in chat.

        The model's tool result contains the path; this is the human-facing
        half of that result. PIL failures still leave the saved path visible
        rather than making the image disappear silently.
        """
        if self._shutting_down:
            return
        prefix = "Edited image: " if edited else "Generated image: "
        label = (str(caption).strip()[:240] if caption else
                 (prefix + str(prompt).strip()[:240]
                  if prompt else ("Edited image" if edited else "Generated image")))
        if not PIL_AVAILABLE:
            self._display("Adam", f"{label} (saved at {path})")
            return
        try:
            with Image.open(path) as source:
                source.load()
                thumb = source.copy()
            thumb.thumbnail((480, 480))
            photo = ImageTk.PhotoImage(thumb)
            self._chat_image_refs.append(photo)
            self._chat_stream_open = False
            self.chat.configure(state="normal")
            stamp = chat_time.format_display()
            self.chat.insert("end", f"[{stamp}] [Adam] {label}\n", "ai")
            self.chat.image_create("end", image=photo)
            self.chat.insert("end", "\n\n")
            self.chat.configure(state="disabled")
            self.chat.see("end")
        except Exception as e:
            print(f"[DISPLAY] generated image error: {e}", flush=True)
            self._display("Adam", f"{label} (saved at {path})")
