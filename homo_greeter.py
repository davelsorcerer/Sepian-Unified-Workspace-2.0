#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_greeter.py - HoMo Session Greeter.

The screen between the desktop and the session: asks for the system password,
checks it with PAM, then hands over to HoMo Window Manager and HoMo Sepian
Manager. Two modes:

    ./venv/bin/python homo_greeter.py            # login: start the session
    ./venv/bin/python homo_greeter.py --lock     # unlock: quit when right

    ./venv/bin/python homo_greeter.py --self-test

This is a session gate, not GDM: X has already started by the time it runs
(see start_homo_x11.sh --greeter). A password is verified by PAM against the
real account, never stored, and never written to the log.
"""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import tkinter as tk

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "logs" / "homo_greeter.log"

BG = "#0b0e14"
CARD = "#161b26"
EDGE = "#26303f"
TEXT = "#e6e8ee"
MUTED = "#8b93a7"
ACCENT = "#4f9dff"
BAD = "#e05f5f"


def log(message: str) -> None:
    """Attempts are logged without the password itself."""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%F %T')} {message}\n")
    except OSError:
        pass


def authenticate(user: str, password: str) -> tuple[bool, str]:
    """Check the password with PAM. Returns (ok, message)."""
    if not user:
        return False, "No user name."
    if not password:
        return False, "Enter your password."
    try:
        import pam
    except ImportError:
        return False, ("Password checking is unavailable: install "
                       "python-pam in the project venv.")
    try:
        service = pam.pam()
        if service.authenticate(user, password):
            return True, ""
        return False, service.reason or "Wrong password."
    except Exception as exc:                     # PAM missing a service, etc.
        return False, f"Password check failed: {exc}"


class Greeter(tk.Tk):
    def __init__(self, user: str = "", lock_only: bool = False):
        super().__init__()
        self.user = user or getpass.getuser()
        self.lock_only = lock_only
        self.attempts = 0
        self.busy = False
        self.configure(bg=BG)
        self.title("HoMo Login")
        # There may be no window manager yet, and -fullscreen alone then leaves
        # a small window in the corner: size it to the screen explicitly. It
        # stays a normal window so it still gets the keyboard.
        self.geometry(f"{self.winfo_screenwidth()}x{self.winfo_screenheight()}+0+0")
        try:
            self.attributes("-fullscreen", True)
        except tk.TclError:
            pass
        self.bind("<Escape>", lambda _event: None if lock_only else self.quit())
        self.bind("<F2>", lambda _event: None if lock_only else self.quit())
        self._build()
        self.after(300, self._grab_focus)
        self._tick()

    def _grab_focus(self):
        """No WM means nobody else will give this window the keyboard."""
        try:
            self.focus_force()
        except tk.TclError:
            pass

    def _on_key(self, event):
        """Type into the password field without needing widget focus."""
        if event.keysym == "Return":
            self.try_login()
            return
        if event.keysym == "BackSpace":
            self.password_text = self.password_text[:-1]
        elif event.keysym == "Delete":
            self.password_text = ""
        elif event.char and event.char.isprintable():
            self.password_text += event.char
        else:
            return
        self.password_display.configure(text="*" * len(self.password_text))

    # ------------------------------------------------------------- layout
    def _build(self):
        outer = tk.Frame(self, bg=BG)
        outer.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(outer, text="HoMo", bg=BG, fg=ACCENT,
                 font=("TkDefaultFont", 34, "bold")).pack()
        tk.Label(outer, text="SEPIAN SESSION", bg=BG, fg=MUTED,
                 font=("TkDefaultFont", 9, "bold")).pack(pady=(0, 18))

        card = tk.Frame(outer, bg=CARD, highlightthickness=1,
                        highlightbackground=EDGE, padx=34, pady=26)
        card.pack()

        self.clock = tk.Label(card, text="", bg=CARD, fg=TEXT,
                              font=("TkDefaultFont", 26, "bold"))
        self.clock.pack()
        self.host = tk.Label(card, text=f"{os.uname().nodename}",
                             bg=CARD, fg=MUTED)
        self.host.pack(pady=(0, 18))

        tk.Label(card, text="User", bg=CARD, fg=MUTED,
                 font=("TkDefaultFont", 9, "bold")).pack(anchor="w")
        self.user_entry = tk.Entry(card, bg="#0d1016", fg=TEXT, bd=0,
                                   relief="flat", insertbackground=TEXT,
                                   width=28, font=("TkDefaultFont", 11))
        self.user_entry.insert(0, self.user)
        self.user_entry.pack(fill="x", pady=(2, 10), ipady=6)

        tk.Label(card, text="Password", bg=CARD, fg=MUTED,
                 font=("TkDefaultFont", 9, "bold")).pack(anchor="w")
        # A label, not an Entry: before login there may be no window manager
        # to hand out keyboard focus, so the window itself collects the keys.
        self.password_display = tk.Label(
            card, text="", bg="#0d1016", fg=TEXT, anchor="w", width=28,
            padx=8, pady=6, font=("TkDefaultFont", 11), highlightthickness=1,
            highlightbackground=EDGE)
        self.password_display.pack(fill="x", pady=(2, 4))
        self.password_text = ""
        self.bind("<Key>", self._on_key)
        self.user_entry.bind("<Return>", lambda _event: self.try_login())

        self.status = tk.Label(card, text="", bg=CARD, fg=MUTED,
                               wraplength=320, justify="left")
        self.status.pack(anchor="w", pady=(6, 12))

        buttons = tk.Frame(card, bg=CARD)
        buttons.pack(fill="x")
        self.login_button = tk.Button(
            buttons, text="Log in", command=self.try_login, bg=ACCENT,
            fg="#08111c", bd=0, relief="flat", padx=18, pady=8,
            activebackground=ACCENT, activeforeground="#08111c",
            cursor="hand2", font=("TkDefaultFont", 10, "bold"))
        self.login_button.pack(side="left")
        if not self.lock_only:
            tk.Button(buttons, text="Cancel", command=self.quit, bg=CARD,
                      fg=MUTED, bd=0, relief="flat", padx=14, pady=8,
                      activebackground=EDGE, activeforeground=TEXT
                      ).pack(side="right")

        tk.Label(outer, text=("Unlock the session" if self.lock_only
                              else "Log in to start Sepian"),
                 bg=BG, fg=MUTED, font=("TkDefaultFont", 9)).pack(pady=(16, 0))

    def _tick(self):
        self.clock.configure(text=time.strftime("%H:%M"))
        self.after(1000, self._tick)

    # -------------------------------------------------------------- login
    def set_status(self, text: str, bad: bool = False):
        self.status.configure(text=text, fg=BAD if bad else MUTED)

    def try_login(self):
        if self.busy:
            return
        user = (self.user_entry.get() or "").strip()
        password = self.password_text
        if not password:
            self.set_status("Enter your password.", bad=True)
            self._grab_focus()
            return
        self.busy = True
        self.login_button.configure(state="disabled")
        self.set_status("Checking…")

        def work():
            ok, message = authenticate(user, password)
            self.after(0, lambda: self._finished(ok, message, user))

        threading.Thread(target=work, daemon=True).start()

    def _finished(self, ok: bool, message: str, user: str):
        self.busy = False
        self.login_button.configure(state="normal")
        self.password_text = ""
        self.password_display.configure(text="")
        if not ok:
            self.attempts += 1
            log(f"login failed for {user} (attempt {self.attempts}): {message}")
            self.set_status(message, bad=True)
            # a short pause makes guessing by hand pointless and keeps the
            # message readable
            self.after(900, self._grab_focus)
            return
        log(f"login ok for {user}" + (" (unlock)" if self.lock_only else ""))
        self.set_status("Welcome.")
        if self.lock_only:
            self.after(150, self.destroy)
            return
        self.after(200, lambda: self.start_session(user))

    def start_session(self, user: str):
        script = ROOT / "start_homo_x11.sh"
        if not script.exists():
            self.set_status(f"{script.name} is missing.", bad=True)
            return
        log(f"starting {script.name} for {user}")
        subprocess.Popen([str(script)], cwd=str(ROOT), start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.after(400, self.destroy)


def self_test() -> int:
    failures = []

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    check("an empty password is refused before PAM",
          authenticate("davel", "") == (False, "Enter your password."))
    check("an empty user is refused before PAM",
          authenticate("", "x")[0] is False)
    ok, message = authenticate(getpass.getuser(), "definitely-not-the-password")
    check("a wrong password is rejected", ok is False, message)
    check("the rejection carries a reason", bool(message), message)
    check("the greeter names itself in its docstring",
          "HoMo Session Greeter" in __doc__)
    check("the log path lives under the project",
          str(LOG).startswith(str(ROOT)))

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all greeter checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HoMo session greeter")
    parser.add_argument("--lock", action="store_true",
                        help="unlock an existing session instead of starting one")
    parser.add_argument("--user", default="", help="prefilled user name")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    app = Greeter(args.user, args.lock)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
