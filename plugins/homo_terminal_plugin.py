#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_terminal_plugin.py - open HoMo Terminal, a full shell window.

HoMo Terminal is the Sepian page at /terminal: a real login shell in a PTY,
drawn by xterm.js. Adam can bring the window up; the person at the keyboard
is the one who types into it.
"""

from __future__ import annotations

from typing import Any, Dict, List

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import fallback
    SepianPlugin = object


class HomoTerminalPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Open the HoMo Terminal window in an open Sepian session."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "HomoTerminalPlugin"
        self._app = None
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Opens HoMo Terminal: a full shell window running on this "
            "computer, with all of its usual programs. The person at the "
            "keyboard types into it; Adam only brings the window up."
        )

    def get_commands(self) -> List[str]:
        return ["open"]

    def get_default_config(self) -> Dict[str, Any]:
        return {}

    def on_config_update(self) -> None:
        pass

    def set_app(self, app) -> None:
        self._app = app

    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------

    def _cmd_open(self) -> Dict[str, Any]:
        app = self._app
        if app is None or not callable(getattr(app, "publish", None)):
            return {
                "ok": False,
                "error": (
                    "HoMo Terminal is available in the Sepian web interface. "
                    "Open Sepian in a browser first."
                ),
            }
        hub = getattr(app, "hub", None)
        clients = getattr(hub, "clients", None)
        if clients is not None and not clients:
            return {
                "ok": False,
                "error": "Open Sepian in a browser before asking for HoMo Terminal.",
            }
        try:
            app.publish({"type": "open_homo_terminal"})
        except Exception as exc:
            return {"ok": False, "error": f"Could not open HoMo Terminal: {exc}"}
        self.notify_status("Opening HoMo Terminal")
        return {"ok": True, "message": "Opened HoMo Terminal."}

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        if cmd in ("open", "terminal", "open_terminal"):
            return self._cmd_open()
        return {
            "ok": False,
            "error": (
                f"Unknown HomoTerminalPlugin command {command!r}. "
                "Available: open"
            ),
        }


if __name__ == "__main__":  # smoke test
    plugin = HomoTerminalPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
