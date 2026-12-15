#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_wiz_plugin.py - approval-gated WiZ smart lights and plugs in HoMo Wiz.

Adam discovers and controls WiZ devices on the local network by delegating to
the existing WizPlugin backend. Read-only commands (discover, list_devices,
status) run immediately. Commands that change device state (turn_on, turn_off,
toggle, set_brightness, set_color, set_temp, set_scene) are shown in the
approval dialog and only run after the user approves.
"""

from __future__ import annotations

from typing import Any, Dict, List

try:
    from sepian_plugin import SepianPlugin
    from wiz_plugin import WizPlugin
except Exception:  # pragma: no cover - standalone import fallback
    SepianPlugin = object
    WizPlugin = object


class HomoWizPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Control WiZ smart lights and plugs through HoMo Wiz with approval."""

    STATE_CHANGING = {
        "turn_on", "turn_off", "toggle",
        "set_brightness", "set_color", "set_temp", "set_scene",
    }
    READ_ONLY = {"discover", "list_devices", "status"}

    def __init__(self) -> None:
        super().__init__()
        self.name = "HomoWizPlugin"
        self._app = None
        self._approval_callback = None
        self.config = self.get_default_config()
        self.on_config_update()
        self._wiz = WizPlugin() if WizPlugin is not object else None

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Discovers and controls WiZ smart lights and plugs on the local "
            "network. Read-only commands run immediately; commands that change "
            "device state need approval before they run."
        )

    def get_commands(self) -> List[str]:
        return [
            "discover", "list_devices", "status",
            "turn_on", "turn_off", "toggle",
            "set_brightness", "set_color", "set_temp", "set_scene",
        ]

    def get_default_config(self) -> Dict[str, Any]:
        return {}

    def on_config_update(self) -> None:
        pass

    def set_app(self, app) -> None:
        self._app = app
        # Use the shared WizPlugin so a direct colour here also stops a
        # running rainbow, fire, fade or beat effect.
        manager = getattr(app, "plugin_manager", None)
        shared = manager.get_plugin("WizPlugin") if manager is not None else None
        if shared is not None and shared is not self:
            self._wiz = shared

    def set_approval_callback(self, callback) -> None:
        self._approval_callback = callback

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _device_name(self, args: Dict[str, Any]) -> str:
        for name in ("device", "name", "ip", "light", "plug"):
            value = args.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    def _display(self, command: str, args: Dict[str, Any]) -> str:
        device = self._device_name(args)
        target = device or "the device"
        if command == "set_brightness":
            return f"Set {target} brightness to {args.get('percent', args.get('brightness', '?'))}%"
        if command == "set_color":
            return f"Set {target} colour to {args.get('color', args.get('colour', '?'))}"
        if command == "set_temp":
            return f"Set {target} white temperature to {args.get('kelvin', args.get('temp', '?'))}K"
        if command == "set_scene":
            return f"Set {target} scene to {args.get('scene', '?')}"
        if command in ("turn_on", "turn_off", "toggle"):
            return f"{command.replace('_', ' ').title()} {target}"
        if command == "discover":
            return "Discover WiZ devices on the network"
        if command == "list_devices":
            return "List known WiZ devices"
        if command == "status":
            return f"Show status of {target}"
        return command

    def _run_wiz(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if self._wiz is None:
            return {"ok": False, "error": "WiZ plugin backend is not available."}
        try:
            return self._wiz.execute(command, args)
        except Exception as exc:
            return {"ok": False, "error": f"WiZ command failed: {exc}"}

    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------

    def _cmd(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if command in self.READ_ONLY:
            return self._run_wiz(command, args)

        if command not in self.STATE_CHANGING:
            return {
                "ok": False,
                "error": (
                    f"Unknown HomoWizPlugin command {command!r}. "
                    f"Available: {', '.join(sorted(self.READ_ONLY | self.STATE_CHANGING))}"
                ),
            }

        callback = self._approval_callback
        if not callable(callback):
            return {
                "ok": False,
                "error": "HoMo Wiz needs the approval dialog, which is not available.",
            }

        display = self._display(command, args)
        rationale = f"Control WiZ device: {display}."
        try:
            decision = callback({
                "kind": "homo_wiz",
                "command": command,
                "args": args,
                "cmd": f"{display} in HoMo Wiz",
                "rationale": rationale,
            })
        except Exception as exc:
            return {"ok": False, "error": f"HoMo Wiz approval failed: {exc}"}

        if (not isinstance(decision, dict)
                or not decision.get("ok")
                or str(decision.get("decision") or "").lower()
                not in ("approve", "approved", "sticky")):
            return {
                "ok": False,
                "error": f"HoMo Wiz command was denied: {display}.",
                "decision": (decision or {}).get("decision", "deny")
                if isinstance(decision, dict) else "deny",
            }

        result = self._run_wiz(command, args)
        if result.get("ok"):
            self.notify_status(f"HoMo Wiz: {display}")
        return result

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        return self._cmd(cmd, args)


if __name__ == "__main__":  # smoke test
    plugin = HomoWizPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
