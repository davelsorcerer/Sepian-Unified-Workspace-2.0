#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""responsibilities_plugin.py -- hourly responsibilities for Adam to check.

The user asked for ten responsibility fields that can be filled in, plus an
hourly reminder with a choice to mark them done or wait.  The tasks live in
the plugin's config so they survive restarts.  The editor and reminder are Tk
windows opened through Sepian's own menu.

The timer uses Tk's ``after`` rather than a background thread.  That keeps the
hourly callback on the UI thread and means closing the app cannot leave a
thread behind.  A reminder does not block Sepian: it is a normal Toplevel, and
the user can mark selected tasks done or defer the whole list for one hour.

Commands:
  open    Open the ten-field editor.
  status  Return the active tasks and seconds until the next reminder.
  add     Assign a responsibility from chat; args: text or tasks.
  remind  Show the reminder now (opens the editor if the list is empty).
  done    Clear selected task numbers (1-based) or all with all=true.
  wait    Defer the next reminder for one hour.
"""

from __future__ import annotations

import json
import os
import re
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import for tests
    SepianPlugin = object


PLUGIN_NAME = "ResponsibilitiesPlugin"
SLOT_COUNT = 10
DEFAULT_INTERVAL_S = 3600.0
MIN_INTERVAL_S = 60.0
MAX_INTERVAL_S = 24 * 3600.0
MAX_TASK_CHARS = 240


def normalize_tasks(raw: Any) -> List[str]:
    """Return exactly SLOT_COUNT clean, bounded task strings.

    Empty fields stay empty.  A stored config can be short, a string, or
    wider than ten entries; all of those are tolerated so an older or
    hand-edited plugin config cannot break the editor.
    """
    if isinstance(raw, str):
        values: Iterable[Any] = [raw]
    elif isinstance(raw, (list, tuple)):
        values = raw
    else:
        values = []
    values = list(values)
    out: List[str] = []
    for index in range(SLOT_COUNT):
        value = values[index] if index < len(values) else ""
        text = " ".join(str(value or "").split())
        out.append(text[:MAX_TASK_CHARS])
    return out


def active_tasks(tasks: Any) -> List[Tuple[int, str]]:
    """Return (zero-based slot, text) for every filled responsibility."""
    return [(index, text) for index, text in enumerate(normalize_tasks(tasks))
            if text]


class ResponsibilitiesPlugin(SepianPlugin):
    """Ten editable responsibilities with an hourly Done/Wait reminder."""

    def __init__(self) -> None:
        super().__init__()
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = self.get_default_config()
        self._app = None
        self._menu = None
        self._editor = None
        self._editor_vars: List[tk.StringVar] = []
        self._reminder = None
        self._reminder_vars: Dict[int, tk.BooleanVar] = {}
        self._reminder_status = None
        self._reminder_job = None
        self._next_due: Optional[float] = None
        # Parked while the model box renders; cleared by resume_reminders().
        self._paused = False
        self._pause_reason = ""
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin surface
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Ten editable responsibilities with an hourly reminder. "
                "Open the Responsibilities menu to edit them; each reminder "
                "lets you mark selected tasks done or wait an hour.")

    def get_commands(self) -> List[str]:
        return ["open", "status", "add", "remind", "done", "wait"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "tasks": [""] * SLOT_COUNT,
            "reminder_interval_s": DEFAULT_INTERVAL_S,
        }

    def on_config_update(self) -> None:
        cfg = self.config if isinstance(self.config, dict) else {}
        self.tasks = normalize_tasks(cfg.get("tasks", []))
        try:
            interval = float(cfg.get("reminder_interval_s",
                                    DEFAULT_INTERVAL_S))
        except (TypeError, ValueError):
            interval = DEFAULT_INTERVAL_S
        self.reminder_interval_s = min(MAX_INTERVAL_S,
                                       max(MIN_INTERVAL_S, interval))

    def set_app(self, app) -> None:
        self._app = app
        # Plugin binding happens before _build_ui() creates app.menubar.
        # Queue the menu install so it runs after the menu bar exists.
        if not self._is_web():
            self._schedule_ui(self._install_menu)
        self._start_timer()

    def _is_web(self) -> bool:
        """True for the headless web bridge, which has no Tk menu/timers."""
        return bool(getattr(self._app, "web_ui", False))

    def execute(self, command: str,
                args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        cmd = str(command or "").strip().lower()
        if cmd in ("open", "edit", "menu"):
            if self._app is None:
                return {"ok": False, "error": "plugin is not bound to the app"}
            if self._is_web():
                return {"ok": True,
                        "message": "Use the Responsibilities button in the web toolbar."}
            if not self._schedule_ui(self._show_editor):
                return {"ok": False, "error": "could not open the editor"}
            return {"ok": True, "message": "Opening responsibilities."}
        if cmd == "status":
            return self._status()
        if cmd in ("add", "assign", "remember"):
            return self._cmd_add(args)
        if cmd == "remind":
            if self._app is None:
                return {"ok": False, "error": "plugin is not bound to the app"}
            if self._is_web():
                return {"ok": True,
                        "message": "The hourly reminder appears in the web interface."}
            if not self._schedule_ui(self._show_reminder, True):
                return {"ok": False, "error": "could not open the reminder"}
            return {"ok": True, "message": "Opening the responsibility reminder."}
        if cmd == "done":
            return self._cmd_done(args)
        if cmd == "wait":
            if self._app is None:
                return {"ok": False, "error": "plugin is not bound to the app"}
            # execute() can be called from an LLM worker thread. Tk calls must
            # be marshalled to the main thread.
            if self._is_web():
                self._schedule_next()
            else:
                self._schedule_ui(self._schedule_next)
            return {"ok": True,
                    "message": "I'll remind you again in an hour.",
                    "next_reminder_s": self._seconds_to_next()}
        return {"ok": False, "error": f"unknown command: {command!r}"}

    def handle_voice_command(self, text: str) -> Optional[str]:
        t = (text or "").strip().lower().rstrip(" .!?")
        if not t:
            return None
        if t in ("open responsibilities", "edit responsibilities",
                 "show responsibilities", "my responsibilities"):
            self.execute("open", {})
            return "Opening your responsibilities."
        if t in ("what are my responsibilities", "list responsibilities",
                 "what responsibilities do i have"):
            result = self._status()
            tasks = result.get("tasks") or []
            if not tasks:
                return "You have no responsibilities filled in."
            return "Your responsibilities: " + "; ".join(
                f"{item['number']}. {item['task']}" for item in tasks)
        match = re.match(
            r"^(?:add|assign|create)(?: a| an)? (?:responsibility|task)"
            r"(?: to|:)?\s+(.+)$", t)
        if match:
            result = self.execute("add", {"text": match.group(1)})
            if result.get("ok"):
                return "Added that responsibility. I'll take care of it."
            return result.get("error") or "I could not add that responsibility."
        if t in ("remind me of my responsibilities",
                 "remind me about my responsibilities",
                 "responsibilities reminder"):
            self.execute("remind", {})
            return "Opening your responsibility reminder."
        return None

    # ------------------------------------------------------------------
    # Persistence and status
    # ------------------------------------------------------------------

    def _status(self) -> Dict[str, Any]:
        tasks = [
            {"number": index + 1, "task": text}
            for index, text in active_tasks(self.tasks)
        ]
        return {
            "ok": True,
            "count": len(tasks),
            "tasks": tasks,
            "next_reminder_s": self._seconds_to_next(),
            "interval_s": self.reminder_interval_s,
        }

    def context_note(self) -> str:
        """Standing responsibilities injected into Adam's system prompt."""
        if not self.enabled:
            return ""
        active = active_tasks(self.tasks)
        if not active:
            return ""
        lines = "\n".join(f"{index + 1}. {text}"
                          for index, text in active)
        secs = self._seconds_to_next()
        if secs is not None and secs <= 0:
            timing = "The hourly check-in is due now."
        elif secs is None:
            timing = "The hourly check is not scheduled."
        else:
            timing = f"The next hourly check is in {max(1, secs // 60)} minute(s)."
        return (
            "\n\nRESPONSIBILITIES ASSIGNED TO YOU (ADAM):\n"
            f"{lines}\n"
            "These are standing tasks for you, not just notes. Work on them "
            "when the conversation gives you a chance. When one is genuinely "
            "done, call ResponsibilitiesPlugin.done with its number. If the "
            "user says to wait, leave them for the next check-in. "
            f"{timing}"
        )

    # ------------------------------------------------------------------
    # Browser bridge
    # ------------------------------------------------------------------

    def web_state(self) -> Dict[str, Any]:
        """JSON-safe state for the browser toolbar and reminder polling."""
        tasks = normalize_tasks(self.tasks)
        active = active_tasks(tasks)
        seconds = self._seconds_to_next()
        return {
            "ok": True,
            "tasks": tasks,
            "active": [{"number": index + 1, "task": text}
                       for index, text in active],
            "count": len(active),
            "next_reminder_s": seconds,
            "paused": bool(self._paused),
            "due": bool(active and not self._paused
                        and seconds is not None and seconds <= 0),
            "interval_s": self.reminder_interval_s,
        }

    def web_save(self, tasks: Any) -> Dict[str, Any]:
        """Save the editor's ten fields and restart the hourly clock."""
        self.tasks = normalize_tasks(tasks)
        saved = self._save_config()
        self._schedule_next()
        state = self.web_state()
        state["saved"] = saved
        self._announce(
            f"Responsibilities received: {state['count']} active. "
            "Adam will see them in his context.")
        return state

    def web_done(self, indices: Any) -> Dict[str, Any]:
        """Clear one-based task numbers selected in the browser."""
        result = self._cmd_done({"indices": indices})
        if not result.get("ok"):
            return result
        state = self.web_state()
        state.update(result)
        return state

    def web_wait(self) -> Dict[str, Any]:
        """Defer the browser reminder for one interval."""
        self._schedule_next()
        state = self.web_state()
        state["message"] = "I'll remind you again in an hour."
        return state

    def _announce(self, text: str) -> None:
        """Make a delivery visible in chat as well as in the plugin config."""
        app = self._app
        if app is None:
            return
        try:
            app._display("System", f"[Responsibilities] {text}", system=True)
        except Exception:
            pass

    def _save_config(self) -> bool:
        """Persist tasks through the host's plugin config manager.

        The manager saves every plugin at once.  In the web bridge one
        plugin's config can raise while the dict is being built, which
        aborts the whole write before the manager's own try block.  Write
        our entry directly as well, merging with the file, so the ten
        responsibilities are never lost because of an unrelated plugin.
        """
        self.config["tasks"] = list(self.tasks)
        app = self._app
        manager = getattr(app, "plugin_manager", None) if app is not None else None
        path = getattr(manager, "config_file", None) if manager is not None else None
        if not path:
            path = os.path.join("plugins", "plugin_config.json")
        if manager is not None and hasattr(manager, "save_config"):
            try:
                manager.save_config()
            except Exception as exc:
                print(f"[Responsibilities] manager save failed: {exc}",
                      flush=True)
        try:
            data = {}
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    data = loaded
            entry = data.get(PLUGIN_NAME)
            if not isinstance(entry, dict):
                entry = {}
            entry["enabled"] = bool(self.enabled)
            entry["config"] = dict(self.config)
            data[PLUGIN_NAME] = entry
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
            os.replace(tmp, path)
            return True
        except Exception as exc:
            print(f"[Responsibilities] direct save failed: {exc}", flush=True)
            return False

    def _cmd_add(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = args.get("tasks")
        if raw is None:
            raw = args.get("task")
        if raw is None:
            raw = args.get("text")
        if isinstance(raw, str):
            values = [raw]
        elif isinstance(raw, (list, tuple)):
            values = list(raw)
        else:
            return {"ok": False, "error": "add needs text or tasks"}
        tasks = normalize_tasks(self.tasks)
        added: List[str] = []
        for value in values:
            text = " ".join(str(value or "").split())[:MAX_TASK_CHARS]
            if not text or text in tasks:
                continue
            try:
                index = tasks.index("")
            except ValueError:
                return {"ok": False, "error": "all ten responsibility slots are full"}
            tasks[index] = text
            added.append(text)
        if not added:
            return {"ok": False, "error": "nothing new to add"}
        self.tasks = tasks
        saved = self._save_config()
        if self._is_web():
            self._schedule_next()
        else:
            self._schedule_ui(self._schedule_next)
        count = len(active_tasks(tasks))
        message = f"Added {len(added)} responsibilit{'y' if len(added) == 1 else 'ies'}."
        notice = f"{message} Adam has {count} active."
        if self._is_web():
            self._announce(notice)
        else:
            self._schedule_ui(self._announce, notice)
        return {"ok": True, "added": added, "count": count,
                "saved": saved, "message": message}

    def _cmd_done(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if args.get("all"):
            selected = list(range(SLOT_COUNT))
        else:
            raw = args.get("indices")
            if raw is None:
                raw = args.get("indexes")
            if raw is None:
                raw = args.get("tasks")
            if isinstance(raw, (int, str)):
                raw = [raw]
            if not isinstance(raw, (list, tuple)):
                return {"ok": False,
                        "error": "done needs indices (1-based) or all=true"}
            selected = []
            for value in raw:
                try:
                    index = int(value) - 1
                except (TypeError, ValueError):
                    continue
                if 0 <= index < SLOT_COUNT and index not in selected:
                    selected.append(index)
        if not selected:
            return {"ok": False, "error": "no valid responsibility numbers"}
        for index in selected:
            self.tasks[index] = ""
        saved = self._save_config()
        # execute() may run off the Tk thread; scheduling is a Tk operation.
        if self._is_web():
            self._schedule_next()
        else:
            self._schedule_ui(self._schedule_next)
        remaining = len(active_tasks(self.tasks))
        return {
            "ok": True,
            "completed": len(selected),
            "remaining": remaining,
            "saved": saved,
            "message": f"Marked {len(selected)} responsibilities done.",
        }

    # ------------------------------------------------------------------
    # Hourly timer
    # ------------------------------------------------------------------

    def _seconds_to_next(self) -> Optional[int]:
        if self._next_due is None:
            return None
        return max(0, int(round(self._next_due - time.monotonic())))

    def _start_timer(self) -> None:
        if self._paused:
            return
        if self._app is not None and self._reminder_job is None:
            self._schedule_next()

    def _cancel_timer(self) -> None:
        job, self._reminder_job = self._reminder_job, None
        if job is not None and self._app is not None:
            try:
                self._app.master.after_cancel(job)
            except Exception:
                pass

    def pause_reminders(self, reason: str = "") -> bool:
        """Park the hourly timer while the model box is generating.

        Leaves ``enabled`` and the saved interval untouched, so
        resume_reminders() restarts the same clock afterwards instead of
        changing the user's settings. Tk scheduling happens on the app's
        own thread; the flag itself is safe from a worker thread.
        """
        self._paused = True
        self._pause_reason = str(reason or "")
        self._schedule_ui(self._park_timer)
        return True

    def resume_reminders(self) -> bool:
        """Undo pause_reminders() and schedule the next reminder."""
        self._paused = False
        self._pause_reason = ""
        if self._is_web():
            self._schedule_next()
        else:
            self._schedule_ui(self._schedule_next)
        return True

    def _park_timer(self) -> None:
        """Cancel a pending Tk callback and stop reporting a due time."""
        self._cancel_timer()
        self._next_due = None

    def _schedule_next(self) -> None:
        self._cancel_timer()
        if self._app is None or self._paused:
            return
        delay = max(1.0, float(self.reminder_interval_s))
        self._next_due = time.monotonic() + delay
        if self._is_web():
            # The browser polls web_state(); WebRoot has no Tk Toplevels.
            return
        try:
            self._reminder_job = self._app.master.after(
                int(delay * 1000), self._tick)
        except Exception as exc:
            self._reminder_job = None
            print(f"[Responsibilities] could not schedule reminder: {exc}",
                  flush=True)

    def _tick(self) -> None:
        self._reminder_job = None
        try:
            if (not self._paused and self.enabled
                    and active_tasks(self.tasks)):
                self._show_reminder(manual=False)
        except Exception as exc:
            print(f"[Responsibilities] reminder failed: {exc}", flush=True)
        finally:
            if not self._paused:
                self._schedule_next()

    # ------------------------------------------------------------------
    # UI helpers
    # ------------------------------------------------------------------

    def _schedule_ui(self, fn, *args) -> bool:
        app = self._app
        if app is None:
            return False
        try:
            if hasattr(app, "_after"):
                app._after(0, fn, *args)
            else:
                app.master.after(0, lambda: fn(*args))
            return True
        except Exception as exc:
            print(f"[Responsibilities] UI scheduling failed: {exc}",
                  flush=True)
            return False

    def _install_menu(self) -> None:
        if self._is_web():
            return
        if self._menu is not None:
            return
        app = self._app
        menubar = getattr(app, "menubar", None) if app is not None else None
        if menubar is None:
            # set_app() runs before _build_ui(); retry once the menu exists.
            try:
                app.master.after(100, self._install_menu)
            except Exception:
                pass
            return
        menu = tk.Menu(menubar, tearoff=0)
        menu.add_command(label="Edit responsibilities…",
                         command=self._show_editor)
        menu.add_command(label="Remind me now",
                         command=lambda: self._show_reminder(manual=True))
        menu.add_command(label="Wait 1 hour",
                         command=self._wait_from_menu)
        menu.add_separator()
        menu.add_command(label="Status…", command=self._show_status)
        menubar.add_cascade(label="Responsibilities", menu=menu)
        self._menu = menu
        print("[Responsibilities] menu installed", flush=True)

    def _show_editor(self) -> None:
        app = self._app
        if app is None or self._is_web():
            return
        if self._editor is not None:
            try:
                if self._editor.winfo_exists():
                    self._editor.deiconify()
                    self._editor.lift()
                    return
            except Exception:
                pass
            self._editor = None
        try:
            win = tk.Toplevel(app.master)
            win.title("Responsibilities")
            win.transient(app.master)
            win.protocol("WM_DELETE_WINDOW", self._close_editor)
            win.bind("<Escape>", lambda _event: self._close_editor())
            win.columnconfigure(1, weight=1)

            ttk.Label(
                win,
                text="Fill in up to ten responsibilities. Empty fields are ignored.",
                font=("Segoe UI", 10, "bold"),
            ).grid(row=0, column=0, columnspan=2, sticky="w",
                   padx=12, pady=(12, 2))
            ttk.Label(
                win,
                text="Adam checks them hourly and asks whether to do them or wait.",
            ).grid(row=1, column=0, columnspan=2, sticky="w",
                   padx=12, pady=(0, 10))

            self._editor_vars = []
            first_entry = None
            for index in range(SLOT_COUNT):
                ttk.Label(win, text=f"{index + 1}.").grid(
                    row=index + 2, column=0, sticky="e", padx=(12, 6), pady=2)
                var = tk.StringVar(master=win,
                                   value=self.tasks[index])
                self._editor_vars.append(var)
                entry = ttk.Entry(win, textvariable=var, width=64)
                entry.grid(row=index + 2, column=1, sticky="ew",
                           padx=(0, 12), pady=2)
                if first_entry is None:
                    first_entry = entry

            buttons = ttk.Frame(win)
            buttons.grid(row=SLOT_COUNT + 2, column=0, columnspan=2,
                         sticky="e", padx=12, pady=(10, 12))
            ttk.Button(buttons, text="Cancel",
                       command=self._close_editor).pack(side="right",
                                                        padx=(6, 0))
            ttk.Button(buttons, text="Save",
                       command=self._save_editor).pack(side="right")

            self._editor = win
            win.update_idletasks()
            if first_entry is not None:
                first_entry.focus_set()
        except Exception as exc:
            print(f"[Responsibilities] editor failed: {exc}", flush=True)
            self.notify_status(f"Could not open responsibilities: {exc}")

    def _close_editor(self) -> None:
        win, self._editor = self._editor, None
        self._editor_vars = []
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _save_editor(self) -> None:
        self.tasks = normalize_tasks([var.get() for var in self._editor_vars])
        saved = self._save_config()
        self._close_editor()
        self._schedule_next()
        self.notify_status(
            "Responsibilities saved." if saved
            else "Responsibilities updated; config save failed.")
        if saved:
            print(f"[Responsibilities] saved {len(active_tasks(self.tasks))} "
                  "active task(s)", flush=True)

    def _show_status(self) -> None:
        app = self._app
        if app is None:
            return
        tasks = active_tasks(self.tasks)
        secs = self._seconds_to_next()
        next_text = ("not scheduled" if secs is None
                     else f"next reminder in {max(1, round(secs / 60))} min")
        if tasks:
            body = "; ".join(f"{index + 1}. {text}"
                             for index, text in tasks)
            text = f"{len(tasks)} active ({next_text}): {body}"
        else:
            text = "No responsibilities filled in. Use Edit responsibilities…"
        try:
            app._display("System", f"[Responsibilities] {text}", system=True)
        except Exception:
            pass
        self.notify_status(text[:160])

    def _wait_from_menu(self) -> None:
        if self._app is None:
            return
        self._schedule_next()
        self.notify_status("I'll remind you again in an hour.")

    def _show_reminder(self, manual: bool = True) -> None:
        app = self._app
        if app is None or self._is_web():
            return
        if self._reminder is not None:
            try:
                if self._reminder.winfo_exists():
                    self._reminder.deiconify()
                    self._reminder.lift()
                    return
            except Exception:
                pass
            self._reminder = None

        active = active_tasks(self.tasks)
        if not active:
            self.notify_status("No responsibilities filled in.")
            if manual:
                self._show_editor()
            return

        try:
            win = tk.Toplevel(app.master)
            win.title("Hourly responsibilities")
            win.transient(app.master)
            win.protocol("WM_DELETE_WINDOW", self._wait_from_reminder)
            win.bind("<Escape>", lambda _event: self._wait_from_reminder())
            try:
                win.attributes("-topmost", True)
            except Exception:
                pass
            bg = getattr(app, "bg", "#1e1e1e")
            fg = getattr(app, "fg", "#e8e8e8")
            win.configure(bg=bg)

            ttk.Label(
                win,
                text="Hourly responsibilities",
                font=("Segoe UI", 12, "bold"),
            ).grid(row=0, column=0, sticky="w", padx=14, pady=(14, 2))
            ttk.Label(
                win,
                text="Tick what is done now. Anything left will be checked again in an hour.",
            ).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 10))

            self._reminder_vars = {}
            for row, (index, text) in enumerate(active, start=2):
                var = tk.BooleanVar(master=win, value=False)
                self._reminder_vars[index] = var
                tk.Checkbutton(
                    win,
                    text=f"{index + 1}. {text}",
                    variable=var,
                    anchor="w",
                    justify="left",
                    wraplength=640,
                    bg=bg,
                    fg=fg,
                    selectcolor=bg,
                    activebackground=bg,
                    activeforeground=fg,
                    font=("Segoe UI", 10),
                ).grid(row=row, column=0, sticky="w", padx=14, pady=3)

            self._reminder_status = ttk.Label(win, text="")
            self._reminder_status.grid(
                row=len(active) + 2, column=0, sticky="w",
                padx=14, pady=(6, 0))

            buttons = ttk.Frame(win)
            buttons.grid(row=len(active) + 3, column=0, sticky="e",
                         padx=14, pady=(8, 14))
            ttk.Button(buttons, text="Wait 1 hour",
                       command=self._wait_from_reminder).pack(
                           side="right", padx=(6, 0))
            ttk.Button(buttons, text="Done selected",
                       command=self._done_selected).pack(side="right")

            self._reminder = win
            try:
                app._display(
                    "System",
                    f"[Responsibilities] Hourly check-in: {len(active)} "
                    "waiting. Choose what is done or wait an hour.",
                    system=True)
            except Exception:
                pass
            self.notify_status(f"{len(active)} responsibility reminder(s)")
            win.update_idletasks()
            win.lift()
        except Exception as exc:
            print(f"[Responsibilities] reminder window failed: {exc}",
                  flush=True)
            self._reminder = None
            self._reminder_vars = {}

    def _close_reminder(self) -> None:
        win, self._reminder = self._reminder, None
        self._reminder_vars = {}
        self._reminder_status = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _done_selected(self) -> None:
        selected = [index for index, var in self._reminder_vars.items()
                    if bool(var.get())]
        if not selected:
            try:
                self._reminder_status.configure(
                    text="Tick at least one responsibility first.")
            except Exception:
                pass
            return
        for index in selected:
            self.tasks[index] = ""
        saved = self._save_config()
        self._close_reminder()
        self._schedule_next()
        remaining = len(active_tasks(self.tasks))
        if remaining:
            msg = (f"Marked {len(selected)} done; {remaining} remaining. "
                   "I'll check again in an hour.")
        else:
            msg = "All responsibilities are done. I'll keep the hourly check."
            if not saved:
                msg = "Tasks updated in memory; config save failed."
        self.notify_status(msg)
        try:
            self._app._display("System", f"[Responsibilities] {msg}",
                               system=True)
        except Exception:
            pass

    def _wait_from_reminder(self) -> None:
        self._close_reminder()
        self._schedule_next()
        self.notify_status("I'll remind you again in an hour.")

    def shutdown(self) -> None:
        self._cancel_timer()
        self._close_editor()
        self._close_reminder()


if __name__ == "__main__":  # smoke test
    plugin = ResponsibilitiesPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
    print(plugin._status())
