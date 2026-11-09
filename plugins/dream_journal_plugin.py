#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dream_journal_plugin.py -- dream replay, status, and retention.

The ambient journal is intentionally kept out of the normal chat log.  This
plugin gives that private store a small visible surface: how many ignored
turns are waiting to be dreamed, a button to replay them in a private dream,
how long they are kept, and a button to remove days older than that.  It
owns no journal entries itself; the writer and reader live in
``ambient_journal.py`` so the replay can run without depending on Tk.

Commands:
  open       Open the dream-journal status window (or describe it on web).
  status     Return the pending count and retention summary.
  retention  Set retention days; args: days (0 keeps every day).
  prune      Delete journal days older than the current retention.
  dream      Replay waiting entries in a private dream and mark them dreamed.
"""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import simpledialog, ttk
from typing import Any, Dict, Optional

import ambient_journal
import dream_replay
from ambient_journal import MAX_RETENTION_DAYS

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import for tests
    SepianPlugin = object


PLUGIN_NAME = "DreamJournalPlugin"


class DreamJournalPlugin(SepianPlugin):
    """A tiny status view and retention control for the ambient journal."""

    def __init__(self) -> None:
        super().__init__()
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = self.get_default_config()
        self._app = None
        self._menu = None
        self._window = None
        self._window_status = None
        self._window_detail = None
        self._window_days = None
        self._window_dream = None
        self._dream_thread = None
        self._dreaming = False
        self._dream_error = ""
        self._last_dream = None
        self._cancel_event = threading.Event()
        self._dream_lock = threading.Lock()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin surface
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Status, private replay, and retention for ambient turns "
                "Adam heard but did not answer. The journal is separate from "
                "chat and recall; this menu shows how many are waiting and "
                "can dream them into a separate store.")

    def dream_all(self, *args, **kwargs) -> Dict[str, Any]:
        """Batch process all pending ambient fragments into dreams."""
        if self._dreaming:
            return {"ok": False, "error": "Already dreaming"}

        def batch_worker():
            with self._dream_lock:
                self._dreaming = True
            
            try:
                while True:
                    count = ambient_journal.pending_count(self._cfg())
                    if count == 0:
                        break
                    
                    # We call the internal dream logic
                    # Since start_dream handles its own thread, we need a way to 
                    # run the core logic synchronously here in the worker thread.
                    # I'll use the internal _run_dream method if it exists, 
                    # or implement a synchronous call to dream_replay.
                    self._run_dream_sync()
            except Exception as e:
                self._dream_error = str(e)
            finally:
                with self._dream_lock:
                    self._dreaming = False
                self._dream_thread = None

        self._dream_thread = threading.Thread(target=batch_worker, daemon=True)
        self._dream_thread.start()
        return {"ok": True}

    def _run_dream_sync(self) -> None:
        """Synchronous wrapper for the dream generation process."""
        try:
            # This mimics the logic inside start_dream's thread
            cfg = self._cfg()
            entries = ambient_journal.get_pending(cfg)
            if not entries:
                return
            
            dream_text = dream_replay.generate_dream(self._app, entries)
            ambient_journal.save_dream(cfg, dream_text, entries)
            ambient_journal.mark_dreamed(cfg, entries)
            
            self._last_dream = {"text": dream_text}
            self._dream_error = ""
        except dream_replay.DreamCancelled:
            self._dream_error = "Dream cancelled."
        except Exception as e:
            self._dream_error = str(e)

    def get_default_config(self) -> Dict[str, Any]:
        return {}

    def on_config_update(self) -> None:
        # Retention lives in the host's main config, alongside the journal
        # enable/directory settings, so there is nothing plugin-local to load.
        return None

    def set_app(self, app) -> None:
        self._app = app
        # This also cleans up an old journal even if the user never opens the
        # status view during this run.
        try:
            ambient_journal.prune(self._cfg())
        except Exception as exc:
            print(f"[DreamJournal] startup prune failed: {exc}", flush=True)
        try:
            self._last_dream = ambient_journal.last_dream(self._cfg())
        except Exception as exc:
            print(f"[DreamJournal] last dream load failed: {exc}", flush=True)
        if not self._is_web():
            self._schedule_ui(self._install_menu)

    def execute(self, command: str,
                args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        cmd = str(command or "").strip().lower()
        if cmd in ("open", "status", "view"):
            if cmd == "open" and not self._is_web():
                if self._app is None:
                    return {"ok": False,
                            "error": "plugin is not bound to the app"}
                if not self._schedule_ui(self._show_status_window):
                    return {"ok": False,
                            "error": "could not open the dream journal"}
                return {"ok": True, "message": "Opening the dream journal."}
            return self._status()
        if cmd == "retention":
            raw = args.get("days")
            if raw is None:
                raw = args.get("retention_days")
            return self.web_save(raw)
        if cmd == "prune":
            return self.web_prune()
        if cmd in ("dream", "replay", "dream_now", "dream-now"):
            return self.start_dream()
        return {"ok": False, "error": f"unknown command: {command!r}"}

    def handle_voice_command(self, text: str) -> Optional[str]:
        t = (text or "").strip().lower().rstrip(" .!?")
        if t in ("dream journal", "open dream journal",
                 "show dream journal", "show the dream journal"):
            self.execute("open", {})
            return "Opening the dream journal."
        if t in ("how many ambient turns are waiting",
                 "how many turns are waiting to be dreamed",
                 "how many dreams are waiting"):
            state = self._status()
            count = int(state.get("pending") or 0)
            if not count:
                return "No ignored ambient turns are waiting to be dreamed."
            return (f"{count} ignored ambient turn"
                    f"{'' if count == 1 else 's'} waiting to be dreamed.")
        if t in ("dream now", "have a dream", "replay the dream journal",
                 "dream about what you heard",
                 "dream about the ambient turns"):
            result = self.start_dream()
            if result.get("ok") is False:
                return result.get("error") or "I could not dream right now."
            return result.get("message") or "I'm dreaming about what I heard."
        return None

    # ------------------------------------------------------------------
    # State and retention
    # ------------------------------------------------------------------

    def _cfg(self) -> Dict[str, Any]:
        cfg = getattr(self._app, "cfg", None)
        return cfg if isinstance(cfg, dict) else {}

    def _is_web(self) -> bool:
        return bool(getattr(self._app, "web_ui", False))

    def _status(self) -> Dict[str, Any]:
        state = ambient_journal.status(self._cfg())
        state["ok"] = True
        state["dreaming"] = bool(self._dreaming)
        state["last_dream"] = self._last_dream
        state["dream_error"] = self._dream_error
        return state

    def _coerce_days(self, value: Any) -> Optional[int]:
        if value is None or isinstance(value, bool):
            return None
        try:
            days = int(float(str(value).strip()))
        except (TypeError, ValueError):
            return None
        if days < 0:
            return None
        return min(MAX_RETENTION_DAYS, days)

    def _save_app_config(self) -> bool:
        app = self._app
        save = getattr(app, "_save_config", None) if app is not None else None
        if not callable(save):
            return False
        try:
            save()
            return True
        except Exception as exc:
            print(f"[DreamJournal] config save failed: {exc}", flush=True)
            return False

    def web_state(self) -> Dict[str, Any]:
        """JSON-safe state for the web toolbar and status dialog."""
        return self._status()

    def web_save(self, days: Any) -> Dict[str, Any]:
        """Save retention and immediately prune anything now too old."""
        value = self._coerce_days(days)
        if value is None:
            return {"ok": False,
                    "error": "retention days must be a whole number from 0 "
                             f"to {MAX_RETENTION_DAYS}"}
        if self._app is None:
            return {"ok": False, "error": "plugin is not bound to the app"}
        cfg = self._cfg()
        cfg["ambient_journal_retention_days"] = value
        saved = self._save_app_config()
        pruned = ambient_journal.prune(cfg)
        state = self._status()
        state["saved"] = saved
        state["pruned"] = pruned
        state["retention_days"] = value
        if value == 0:
            state["message"] = "Dream journal retention is off; every day is kept."
        else:
            state["message"] = f"Dream journal retention set to {value} day(s)."
        if not saved:
            state["ok"] = False
            state["error"] = "retention changed for this run but could not be saved"
        self._announce(state["message"])
        return state

    def start_dream(self) -> Dict[str, Any]:
        """Start a background replay of all waiting ambient entries."""
        if self._app is None:
            return {"ok": False, "error": "plugin is not bound to the app"}
        if getattr(self._app, "_shutting_down", False):
            return {"ok": False, "error": "the app is shutting down"}
        with self._dream_lock:
            if self._dreaming:
                state = self._status()
                state["ok"] = False
                state["error"] = "A dream is already in progress."
                return state
            entries = ambient_journal.pending_entries(
                self._cfg(), max_entries=ambient_journal.MAX_DREAM_ENTRIES)
            if not entries:
                state = self._status()
                state["ok"] = False
                state["error"] = "No ignored ambient turns are waiting to be dreamed."
                return state
            self._dreaming = True
            self._dream_error = ""
            self._cancel_event.clear()
            thread = threading.Thread(
                target=self._dream_worker, args=(entries,),
                name="sepian-dream", daemon=True)
            self._dream_thread = thread
        thread.start()
        state = self._status()
        state["started"] = True
        state["dream_entry_count"] = len(entries)
        state["message"] = (
            f"Dreaming about {len(entries)} ignored ambient "
            f"turn{'' if len(entries) == 1 else 's'}…")
        return state

    def web_dream(self) -> Dict[str, Any]:
        """Browser bridge for starting a replay."""
        return self.start_dream()

    def _generate_dream(self, entries) -> str:
        """Model call kept separate so tests can provide a fake dream."""
        return dream_replay.generate_dream(
            self._app, entries, cancel_event=self._cancel_event)

    def _dream_worker(self, entries) -> None:
        """Generate, store, and only then mark the source entries dreamed."""
        cfg = self._cfg()
        try:
            text = self._generate_dream(entries)
            if not text or not str(text).strip():
                raise RuntimeError("the model returned no dream text")
            stored = ambient_journal.append_dream(
                cfg, text, entry_count=len(entries))
            if not stored:
                raise RuntimeError("the dream could not be saved")
            marked = ambient_journal.mark_dreamed(cfg, entries)
            if marked <= 0:
                raise RuntimeError(
                    "the dream was saved, but its source turns could not be marked")
            self._last_dream = ambient_journal.last_dream(cfg) or {
                "text": str(text), "entries": len(entries)}
            self._dream_error = ""
            print(f"[DreamJournal] dreamed {marked} ambient turn(s) "
                  f"-> {stored}", flush=True)
        except dream_replay.DreamCancelled:
            self._dream_error = "Dream cancelled."
        except Exception as exc:
            self._dream_error = str(exc) or "dream replay failed"
            print(f"[DreamJournal] replay failed: {exc}", flush=True)
        finally:
            with self._dream_lock:
                self._dreaming = False
                self._dream_thread = None
            if not self._is_web():
                self._schedule_ui(self._refresh_window)

    def web_prune(self) -> Dict[str, Any]:
        """Remove whole journal days older than the configured retention."""
        if self._app is None:
            return {"ok": False, "error": "plugin is not bound to the app"}
        pruned = ambient_journal.prune(self._cfg())
        state = self._status()
        state["pruned"] = pruned
        removed = int(pruned.get("removed") or 0)
        if removed:
            state["message"] = (
                f"Pruned {removed} old journal day"
                f"{'' if removed == 1 else 's'}.")
        else:
            state["message"] = "No journal days are older than the retention."
        if not pruned.get("ok", True):
            state["ok"] = False
            state["error"] = pruned.get("error") or "some journal files could not be removed"
        self._announce(state["message"])
        return state

    # ------------------------------------------------------------------
    # Tk status view
    # ------------------------------------------------------------------

    def _schedule_ui(self, callback, *args) -> bool:
        app = self._app
        if app is None:
            return False
        after = getattr(app, "_after", None)
        if callable(after):
            try:
                after(0, callback, *args)
                return True
            except Exception:
                pass
        try:
            app.master.after(0, callback, *args)
            return True
        except Exception:
            return False

    def _install_menu(self) -> None:
        if self._is_web() or self._menu is not None:
            return
        app = self._app
        menubar = getattr(app, "menubar", None) if app is not None else None
        if menubar is None:
            try:
                app.master.after(100, self._install_menu)
            except Exception:
                pass
            return
        menu = tk.Menu(menubar, tearoff=0)
        menu.add_command(label="Status…", command=self._show_status_window)
        menu.add_command(label="Dream now", command=self._menu_dream)
        menu.add_command(label="Dream all", command=self._menu_dream_all)
        menu.add_command(label="Retention…", command=self._ask_retention)
        menu.add_command(label="Prune old days", command=self._menu_prune)
        menubar.add_cascade(label="Dream Journal", menu=menu)
        self._menu = menu
        print("[DreamJournal] menu installed", flush=True)

    def _show_status_window(self) -> None:
        app = self._app
        if app is None or self._is_web():
            return
        if self._window is not None:
            try:
                if self._window.winfo_exists():
                    self._refresh_window()
                    self._window.deiconify()
                    self._window.lift()
                    return
            except Exception:
                pass
            self._window = None
        try:
            win = tk.Toplevel(app.master)
            win.title("Dream journal")
            win.transient(app.master)
            win.resizable(False, False)
            win.protocol("WM_DELETE_WINDOW", self._close_window)
            win.bind("<Escape>", lambda _event: self._close_window())
            win.columnconfigure(0, weight=1)

            self._window_status = tk.StringVar(master=win)
            self._window_detail = tk.StringVar(master=win)
            self._window_days = tk.StringVar(master=win)

            ttk.Label(
                win,
                textvariable=self._window_status,
                font=("Segoe UI", 12, "bold"),
            ).grid(row=0, column=0, columnspan=2, sticky="w",
                   padx=14, pady=(14, 3))
            ttk.Label(
                win,
                text="These are side conversations Adam heard and let pass. "
                     "They are kept apart from chat and normal recall.",
                wraplength=390,
            ).grid(row=1, column=0, columnspan=2, sticky="w",
                   padx=14, pady=(0, 8))
            ttk.Label(
                win,
                textvariable=self._window_detail,
                wraplength=390,
            ).grid(row=2, column=0, columnspan=2, sticky="w",
                   padx=14, pady=(0, 10))

            ttk.Label(win, text="Keep for").grid(
                row=3, column=0, sticky="e", padx=(14, 6), pady=4)
            spin = ttk.Spinbox(
                win, from_=0, to=MAX_RETENTION_DAYS, increment=1, width=7,
                textvariable=self._window_days)
            spin.grid(row=3, column=1, sticky="w", padx=(0, 14), pady=4)
            ttk.Label(win, text="days (0 = forever)").grid(
                row=4, column=1, sticky="w", padx=(0, 14))

            ttk.Label(win, text="Last dream").grid(
                row=5, column=0, columnspan=2, sticky="w",
                padx=14, pady=(8, 3))
            self._window_dream = tk.Text(
                win, height=7, width=52, wrap="word",
                relief="solid", borderwidth=1, state="disabled")
            self._window_dream.grid(row=6, column=0, columnspan=2,
                                    sticky="ew", padx=14, pady=(0, 8))

            buttons = ttk.Frame(win)
            buttons.grid(row=7, column=0, columnspan=2, sticky="e",
                         padx=14, pady=(10, 14))
            ttk.Button(buttons, text="Dream now",
                       command=self._dream_from_window).pack(side="left", padx=5)
            ttk.Button(buttons, text="Dream all",
                       command=self._menu_dream_all).pack(side="left", padx=5)
            ttk.Button(buttons, text="Save retention",
                       command=self._save_from_window).pack(side="left",
                                                             padx=6)
            ttk.Button(buttons, text="Prune now",
                       command=self._prune_from_window).pack(side="left")
            ttk.Button(buttons, text="Close",
                       command=self._close_window).pack(side="left", padx=6)

            self._window = win
            self._refresh_window()
            spin.focus_set()
        except Exception as exc:
            print(f"[DreamJournal] status window failed: {exc}", flush=True)
            self._window = None

    def _refresh_window(self) -> None:
        if self._window is None or self._window_status is None:
            return
        state = self._status()
        count = int(state.get("pending") or 0)
        noun = "turn" if count == 1 else "turns"
        if state.get("dreaming"):
            self._window_status.set("Dreaming about what Adam overheard…")
        else:
            self._window_status.set(
                f"{count} ignored ambient {noun} waiting to be dreamed.")
        days = int(state.get("retention_days") or 0)
        if days:
            detail = (f"Keeping {days} day{'s' if days != 1 else ''}. "
                      "Older day files are removed when you save or prune.")
        else:
            detail = "Retention is off; every journal day is kept."
        if state.get("oldest"):
            detail += f"\nOldest day: {state['oldest']}."
        if state.get("dream_error"):
            detail += f"\nDream error: {state['dream_error']}"
        self._window_detail.set(detail)
        try:
            self._window_days.set(str(days))
        except Exception:
            pass
        dream = (state.get("last_dream") or {}).get("text") or "No dream yet."
        widget = self._window_dream
        if widget is not None:
            try:
                widget.configure(state="normal")
                widget.delete("1.0", "end")
                widget.insert("1.0", dream)
                widget.configure(state="disabled")
            except Exception:
                pass

    def _dream_from_window(self) -> None:
        result = self.start_dream()
        self._refresh_window()
        if result.get("ok") is False:
            self._announce(result.get("error") or "could not start a dream")

    def _menu_dream(self) -> None:
        result = self.start_dream()
        self._refresh_window()
        if result.get("ok") is False:
            self._announce(result.get("error") or "could not start a dream")

    def _menu_dream_all(self) -> None:
        result = self.dream_all()
        self._refresh_window()
        if result.get("ok") is False:
            self._announce(result.get("error") or "could not start batch dream")

    def _save_from_window(self) -> None:
        raw = self._window_days.get() if self._window_days else ""
        days = self._coerce_days(raw)
        if days is None:
            if self._window_detail is not None:
                self._window_detail.set(
                    f"Enter a whole number from 0 to {MAX_RETENTION_DAYS}.")
            return
        result = self.web_save(days)
        self._refresh_window()
        if not result.get("ok"):
            self._announce(result.get("error") or "retention was not saved")

    def _prune_from_window(self) -> None:
        result = self.web_prune()
        self._refresh_window()
        if result.get("ok") is False:
            self._announce(result.get("error") or "prune failed")

    def _ask_retention(self) -> None:
        app = self._app
        if app is None or self._is_web():
            return
        current = int(ambient_journal.retention_days(self._cfg()))
        value = simpledialog.askinteger(
            "Dream journal",
            "Keep journal days (0 = keep forever):",
            parent=app.master,
            initialvalue=current,
            minvalue=0,
            maxvalue=MAX_RETENTION_DAYS,
        )
        if value is None:
            return
        result = self.web_save(value)
        self._refresh_window()
        if not result.get("ok"):
            self._announce(result.get("error") or "retention was not saved")

    def _menu_prune(self) -> None:
        result = self.web_prune()
        self._refresh_window()
        if result.get("ok") is False:
            self._announce(result.get("error") or "prune failed")

    def _close_window(self) -> None:
        win = self._window
        self._window = None
        self._window_status = None
        self._window_detail = None
        self._window_days = None
        self._window_dream = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _announce(self, text: str) -> None:
        app = self._app
        if app is None or not text:
            return
        try:
            app._display("System", f"[Dream Journal] {text}", system=True)
        except Exception:
            pass

    def shutdown(self) -> None:
        self._cancel_event.set()
        self._close_window()
