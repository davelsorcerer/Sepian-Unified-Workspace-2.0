#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""phone_plugin.py -- Adam's real telephone line.

Lets Adam use the number the same way David does: place an outbound call,
send a text message, read the line's state, hang up, or list the people
he may call.

Commands:
  call          args: to, message (optional spoken message first)
  text          args: to, message (the words to send as an SMS)
  status        configured, number, webhook, recent calls
  hangup        args: sid (optional; the newest active call by default)
  contacts      the owner and the allowed numbers

The list of people Adam may call is edited only on the owner's /phone
page.  It is deliberately not a model command: a model that could add a
number could then dial it, and the cost guard would be worthless.

The webhooks and the conversation live in ``sepian_phone.py``; this file
is only the tool surface.  Outbound calls are limited to the allow-list,
so the model cannot dial a number nobody approved.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import
    SepianPlugin = object

import sepian_phone


PLUGIN_NAME = "PhonePlugin"


class PhonePlugin(SepianPlugin):
    """A real phone number that Adam can answer and use."""

    def __init__(self) -> None:
        super().__init__()
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = self.get_default_config()
        self._app = None
        self._bridge = None

    # -- SepianPlugin surface ------------------------------------------

    def get_description(self) -> str:
        return ("Adam's real telephone number. He can place a call to an "
                "approved contact and talk on the line, send a text "
                "message, or report the number and the recent calls.")

    def get_commands(self) -> List[str]:
        return ["call", "status", "hangup", "contacts", "text"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"enabled": True}

    def set_app(self, app) -> None:
        self._app = app
        bridge = getattr(app, "phone", None)
        if bridge is not None:
            self._bridge = bridge

    def _phone(self) -> sepian_phone.PhoneBridge:
        # set_app() runs before build_app() attaches the bridge, so look
        # again here instead of keeping the first (app-less) answer.
        bridge = getattr(self._app, "phone", None)
        if bridge is not None:
            self._bridge = bridge
        elif self._bridge is None:
            self._bridge = sepian_phone.default_bridge()
            self._bridge.app = self._app
        return self._bridge

    # -- commands -------------------------------------------------------

    def execute(self, command: str,
                args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        cmd = str(command or "").strip().lower()
        if not self.enabled:
            return {"ok": False, "error": "the phone plugin is disabled"}
        if cmd == "call":
            to = str(args.get("to") or args.get("number") or "").strip()
            if not to:
                return {"ok": False, "error": "call needs a number in args.to"}
            message = str(args.get("message") or "").strip()
            result = self._phone().place_call(to, message)
            if result.get("ok") and not message:
                result["message"] = (
                    f"Calling {result.get('pretty') or to}. The line will "
                    "greet them as Adam.")
            return result
        if cmd in ("text", "sms", "send_text"):
            to = str(args.get("to") or args.get("number") or "").strip()
            if not to:
                return {"ok": False, "error": "text needs a number in args.to"}
            body = str(args.get("message") or args.get("body")
                       or args.get("text") or "").strip()
            if not body:
                return {"ok": False,
                        "error": "text needs the words to send in args.message"}
            via = str(args.get("via") or "phone").strip()
            result = self._phone().send_text(to, body, via)
            if result.get("ok"):
                who = result.get("pretty") or to
                if result.get("via") == "phone":
                    result["message"] = (f"Text sent from David's Android "
                                         f"phone to {who}.")
                else:
                    result["message"] = f"Text sent to {who}."
            return result
        if cmd in ("status", "state"):
            return self._status()
        if cmd in ("hangup", "end", "end_call"):
            return self._phone().hangup(str(args.get("sid") or ""))
        if cmd in ("contacts", "list", "allowed"):
            bridge = self._phone()
            return {"ok": True, "number": bridge.state().get("number"),
                    "contacts": bridge.allowed_numbers()}
        return {"ok": False, "error": f"unknown command: {command!r}"}

    def _status(self) -> Dict[str, Any]:
        state = self._phone().state()
        return {
            "ok": True,
            "configured": state["configured"],
            "number": state["number"],
            "number_pretty": state["number_pretty"],
            "webhook": state["voice_url"],
            "owner": state["owner_name"],
            "recent": state["calls"][:5],
            "message": ("The phone line is ready at " + state["number_pretty"]
                        if state["configured"] else
                        "The phone line is not set up yet."),
        }

    def handle_voice_command(self, text: str) -> Optional[str]:
        """Cheap spoken handling for the obvious commands."""
        clean = " ".join(str(text or "").split())
        low = clean.lower().rstrip(" .!?")
        if low in ("phone status", "what is my phone number",
                   "what's my phone number", "phone number"):
            state = self._phone().state()
            if not state["configured"]:
                return "My phone line is not set up yet."
            return f"My number is {state['number_pretty']}."
        if low in ("hang up the phone", "end the call", "hang up"):
            result = self._phone().hangup("")
            if result.get("ok"):
                return "I hung up the call."
            return result.get("error") or "There is no call to hang up."
        match = re.match(r"^(?:text|message|sms)\s+(\+?[\d][\d\s().-]{5,20})(?:\s+(?:and\s+)?(?:say|saying|that)?\s*(.*))?$",
                         clean, re.IGNORECASE)
        if match:
            to, message = match.group(1), (match.group(2) or "").strip()
            result = self._phone().send_text(to, message)
            if result.get("ok"):
                return f"Texting {result.get('pretty') or to}."
            return result.get("error") or "I could not send that text."
        match = re.match(r"^call\s+(\+?[\d][\d\s().-]{5,20})(?:\s+(?:and\s+)?(?:say|tell them)?\s*(.*))?$",
                         clean, re.IGNORECASE)
        if match:
            to, message = match.group(1), (match.group(2) or "").strip()
            result = self._phone().place_call(to, message)
            if result.get("ok"):
                return f"Calling {result.get('pretty') or to}."
            return result.get("error") or "I could not place that call."
        return None