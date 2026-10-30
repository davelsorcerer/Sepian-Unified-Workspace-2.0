#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
satellite_plugin.py - Plugin to open the Sepian Satellite HTML UI.

Provides a command to launch the satellite.html interface in the default
web browser, which connects to the local Satellite bridge and Xenon WebSocket relay.
for voice queries and text responses.
"""

import os
import socket
import subprocess
import sys
import webbrowser
from typing import List, Dict, Any, Optional
from sepian_plugin import SepianPlugin


class SatellitePlugin(SepianPlugin):
    """Plugin that opens the Sepian Satellite UI."""

    name = "SatellitePlugin"

    def __init__(self):
        super().__init__()
        # Path to satellite.html relative to this plugin file
        self.html_path = os.path.join(
            os.path.dirname(__file__), "..", "satellite.html"
        )
        self.html_path = os.path.abspath(self.html_path)
        self.workspace = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self._processes = []

    def _start_services(self):
        """Start the local UI, satellite bridge, and Xenon relay."""
        commands = [
            (8080, [sys.executable, "xenon_server/server.py"], "xenon_server_user.log"),
            (8081, [sys.executable, "satellite_bridge.py"], "satellite_bridge.log"),
            (8000, [sys.executable, "https_server.py"], "satellite_http.log"),
        ]
        for port, command, log_name in commands:
            with socket.socket() as probe:
                probe.settimeout(0.2)
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    continue
            log = open(os.path.join(self.workspace, log_name), "a", encoding="utf-8")
            try:
                process = subprocess.Popen(
                    command, cwd=self.workspace, stdout=log, stderr=log,
                    start_new_session=True,
                )
            except Exception:
                log.close()
                raise
            self._processes.append((process, log))

    def get_description(self) -> str:
        return ("Opens the Sepian Satellite HTML UI in the default web browser. "
                "The UI sends voice queries to the Xenon server and displays "
                "AI responses.")

    def get_commands(self) -> List[str]:
        return ["open", "launch", "show"]

    def get_default_config(self) -> Dict[str, Any]:
        return {}

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "error": "SatellitePlugin is disabled"}
        cmd = (command or "").strip().lower()
        if cmd in ("open", "launch", "show"):
            try:
                if not os.path.isfile(self.html_path):
                    return {"ok": False,
                            "error": f"satellite.html not found at {self.html_path}"}
                self._start_services()
                webbrowser.open("https://127.0.0.1:8000/satellite.html", new=2)
                return {"ok": True,
                        "message": "Opened satellite UI at https://127.0.0.1:8000/satellite.html"}
            except Exception as e:
                return {"ok": False,
                        "error": f"Failed to open satellite.html: {e}"}
        else:
            return {"ok": False, "error": f"Unknown command '{command}' for SatellitePlugin"}

    def handle_voice_command(self, text: str) -> Optional[str]:
        """Handle voice commands like 'open satellite' or 'launch satellite'."""
        if not text:
            return None
        t = text.strip().lower()
        if t in ("open satellite", "launch satellite", "show satellite",
                 "open satellite ui", "launch satellite ui"):
            # Trigger the open command via execute
            result = self.execute("open", {})
            if result.get("ok"):
                return result.get("message", "Satellite UI opened.")
            else:
                return f"Failed to open satellite UI: {result.get('error')}"
        return None
