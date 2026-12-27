#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""launcher_plugin.py -- Adam controls the HoMo Phone home launcher.

The owner's launcher (android/Owner, SepianOwner.apk) is the phone's home
screen.  It reads the shared settings every few seconds, so a command from
Adam changes the phone by itself:

Commands:
  status   the current launcher settings (rotation, screen, colors, dock)
  set      args: any of orientation, fullscreen, keep_awake, clock, theme,
           bg, dock_color, accent, text, dock_items (home/owner/apps/browser/
           phone/messages/messenger/gmail/settings), bg_adam (Adam behind the home screen),
           wp_clock, wp_motion (still/calm/active), wp_mood (calm/happy/sleep),
           adam_lock (the Adam lock screen that wakes with Adam when the
           screen is off),
           adam_wake (listen for the wake word and turn the screen on to
           the Adam lock screen when Adam answers)
  reset    put every setting back to the default

The same settings can be changed by hand on the phone: open Apps, then the
Owner controls panel.  The storage lives in ``sepian_launcher.py``; this
file is only the tool surface.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import
    SepianPlugin = object

import sepian_launcher


PLUGIN_NAME = "LauncherPlugin"


class LauncherPlugin(SepianPlugin):
    """The owner phone's home launcher settings."""

    def __init__(self) -> None:
        super().__init__()
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = self.get_default_config()
        self._app = None

    # -- SepianPlugin surface --------------------------------------------

    def get_description(self) -> str:
        return ("The owner's HoMo Phone home launcher. Adam runs behind the "
                "home screen as an animated background and can also be the "
                "phone's real lock screen (with the clock and date). Adam "
                "can change the rotation, full "
                "screen, what is on screen (dock buttons, clock), the "
                "colors, whether Adam shows in the background, and his "
                "mood (calm/happy/sleep) and motion (still/calm/"
                "active). The phone applies the change by itself.")

    def get_commands(self) -> List[str]:
        return ["status", "set", "reset"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"enabled": True}

    def set_app(self, app) -> None:
        self._app = app

    # -- commands --------------------------------------------------------

    def execute(self, command: str,
                args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        cmd = str(command or "").strip().lower()
        if not self.enabled:
            return {"ok": False, "error": "the launcher plugin is disabled"}
        if cmd in ("status", "state", "get"):
            state = sepian_launcher.state()
            state["message"] = self._summary(state["config"])
            return state
        if cmd in ("set", "update", "apply"):
            updates = args.get("config") if isinstance(args.get("config"), dict) else args
            before = sepian_launcher.load_config()
            after = sepian_launcher.save_config(updates)
            changed = [key for key in after if before.get(key) != after.get(key)]
            return {
                "ok": True,
                "config": after,
                "changed": changed,
                "message": ("Updated the owner launcher: " + ", ".join(changed) + ".")
                if changed else "The owner launcher already had those settings.",
            }
        if cmd in ("reset", "defaults"):
            after = sepian_launcher.reset_config()
            return {"ok": True, "config": after,
                    "message": "The owner launcher is back to its default settings."}
        return {"ok": False, "error": f"unknown command: {command!r}"}

    @staticmethod
    def _summary(cfg: Dict[str, Any]) -> str:
        dock = ", ".join(cfg.get("dock_items") or [])
        screen = "full screen" if cfg.get("fullscreen") else "system bars shown"
        colors = cfg.get("theme") or "midnight"
        if cfg.get("accent"):
            colors += f" with accent {cfg['accent']}"
        wallpaper = (f"Adam background "
                     f"{'on' if cfg.get('bg_adam') else 'off'}, mood "
                     f"{cfg.get('wp_mood')}, motion "
                     f"{cfg.get('wp_motion')}")
        return (f"Owner launcher: rotation {cfg.get('orientation')}, {screen}, "
                f"dock: {dock}, colors: {colors}; {wallpaper}.")

    def handle_voice_command(self, text: str) -> Optional[str]:
        """Cheap spoken handling for the obvious commands."""
        clean = " ".join(str(text or "").split()).lower().rstrip(" .!?")
        if clean in ("launcher status", "what is on my phone screen",
                     "phone launcher status"):
            return self._summary(sepian_launcher.load_config())
        if clean in ("reset the launcher", "reset my launcher",
                     "default launcher"):
            sepian_launcher.reset_config()
            return "The owner launcher is back to its default settings."
        return None
