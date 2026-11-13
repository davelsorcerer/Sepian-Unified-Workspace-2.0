#!/usr/bin/env python3
"""homo_browser_plugin.py - open HoMo Browser at a requested site.

Adam calls ``open_url`` with a URL or site name. The plugin validates and
normalises the target, then invokes the existing ``launch_homo_browser.sh``
desktop launcher with the address as a separate argv value. No target is
ever passed through a shell.

Examples:
  open_url  {"url": "https://example.com"}
  open_url  {"url": "example.com"}
  open_url  {"url": "quiet forest photographs"}   # HoMo web search
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus, urlsplit, urlunsplit

from sepian_plugin import SepianPlugin

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LAUNCHER = PROJECT_ROOT / "launch_homo_browser.sh"
SEARCH_BASE = "https://lite.duckduckgo.com/lite/?q="
MAX_URL_LENGTH = 2048


class BrowserTargetError(ValueError):
    """The requested page is not a supported public web address."""


class HomoBrowserPlugin(SepianPlugin):
    """Open HoMo Browser to a validated website or web search."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "HomoBrowserPlugin"
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Opens HoMo Browser to a website. Accepts http(s) URLs, bare "
            "domains, or a search phrase; launches the desktop browser "
            "without a shell. Does not fetch or read the page itself."
        )

    def get_commands(self) -> List[str]:
        return ["open_url"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "launcher": "",
            "timeout_seconds": 60,
        }

    def on_config_update(self) -> None:
        cfg = self.config if isinstance(self.config, dict) else {}
        raw = str(cfg.get("launcher")
                  or os.environ.get("SEPIAN_HOMO_LAUNCHER")
                  or "").strip()
        if raw:
            launcher = Path(os.path.expanduser(raw))
            if not launcher.is_absolute():
                launcher = PROJECT_ROOT / launcher
        else:
            launcher = DEFAULT_LAUNCHER
        self.launcher_path = launcher
        try:
            self.launch_timeout = max(
                3.0, min(330.0, float(cfg.get("timeout_seconds", 60))))
        except (TypeError, ValueError):
            self.launch_timeout = 60.0

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if cmd in ("open_url", "open_site", "browse", "open"):
            return self._cmd_open(args)
        return {
            "ok": False,
            "error": (
                f"Unknown HomoBrowserPlugin command {command!r}. "
                "Available: open_url"
            ),
        }

    # ------------------------------------------------------------------
    # Target normalisation
    # ------------------------------------------------------------------

    @staticmethod
    def _looks_like_host(value: str) -> bool:
        if not value or any(character.isspace() for character in value):
            return False
        try:
            host = urlsplit("https://" + value).hostname or ""
        except ValueError:
            return False
        if "." not in host:
            return False
        return bool(re.fullmatch(r"[A-Za-z0-9.-]+", host))

    @classmethod
    def normalize_target(cls, raw: Any) -> Tuple[str, str]:
        """Return ``(url, kind)`` where kind is ``site`` or ``search``.

        A public http(s) address is kept. A bare domain such as
        ``example.com`` becomes https. Anything else is treated as a web
        search, matching HoMo's own address-bar behavior. Other schemes,
        credentials, control characters, and empty addresses are refused.
        """
        if not isinstance(raw, str):
            raise BrowserTargetError("A website address or search phrase is required.")
        value = raw.strip()
        if not value:
            raise BrowserTargetError("A website address or search phrase is required.")
        if len(value) > MAX_URL_LENGTH:
            raise BrowserTargetError("That address is too long.")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise BrowserTargetError("That address contains control characters.")

        if value.startswith("//"):
            value = "https:" + value

        parsed = urlsplit(value)
        # A bare host with a port (example.com:8080) is parsed by urlsplit as
        # a scheme named "example.com". Treat dot-bearing, whitespace-free
        # input with no explicit "://" as a host before trusting the scheme.
        if "://" not in value and cls._looks_like_host(value):
            value = "https://" + value
            parsed = urlsplit(value)
            kind = "site"
        elif not parsed.scheme:
            return SEARCH_BASE + quote_plus(value), "search"
        else:
            kind = "site"

        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            raise BrowserTargetError(
                "HoMo Browser only opens http and https addresses.")
        if not parsed.netloc or not parsed.hostname:
            raise BrowserTargetError("That address has no website name.")
        if parsed.username is not None or parsed.password is not None:
            raise BrowserTargetError(
                "Addresses with embedded usernames or passwords are not allowed.")
        if any(character.isspace() for character in parsed.netloc):
            raise BrowserTargetError("That address has an invalid website name.")
        try:
            _ = parsed.port
        except ValueError as exc:
            raise BrowserTargetError("That address has an invalid port.") from exc

        normalized = urlunsplit((
            scheme,
            parsed.netloc,
            parsed.path or "/",
            parsed.query,
            parsed.fragment,
        ))
        return normalized, kind

    # ------------------------------------------------------------------
    # Launch
    # ------------------------------------------------------------------

    @staticmethod
    def _arg(args: Dict[str, Any], *names: str) -> Optional[str]:
        for name in names:
            value = args.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        return None

    def _launch_target(self, target: str) -> Dict[str, Any]:
        launcher = self.launcher_path
        if not launcher.is_file():
            return {
                "ok": False,
                "error": f"HoMo Browser launcher was not found: {launcher}",
            }
        if not os.access(launcher, os.X_OK):
            return {
                "ok": False,
                "error": f"HoMo Browser launcher is not executable: {launcher}",
            }

        try:
            completed = subprocess.run(
                [str(launcher), target],
                cwd=str(PROJECT_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=self.launch_timeout,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": (
                    "HoMo Browser did not finish starting within "
                    f"{self.launch_timeout:g} seconds."
                ),
            }
        except OSError as exc:
            return {
                "ok": False,
                "error": f"Could not start HoMo Browser: {exc}",
            }

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            if len(detail) > 500:
                detail = detail[-500:]
            return {
                "ok": False,
                "error": (
                    "The HoMo Browser launcher failed"
                    + (f": {detail}" if detail else ".")
                ),
            }
        return {"ok": True, "method": "desktop launcher"}

    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------

    def _cmd_open(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = self._arg(args, "url", "site", "address", "target", "query")
        if not raw:
            return {
                "ok": False,
                "error": (
                    "A website address or search phrase is required "
                    "(use args.url)."
                ),
            }
        try:
            target, kind = self.normalize_target(raw)
        except BrowserTargetError as exc:
            return {"ok": False, "error": str(exc), "requested": raw}

        launched = self._launch_target(target)
        if not launched.get("ok"):
            return {**launched, "requested": raw, "url": target}

        if kind == "search":
            described = f"a web search for {raw!r}"
        else:
            described = target
        self.notify_status(f"Opening HoMo Browser: {described}")
        return {
            "ok": True,
            "url": target,
            "kind": kind,
            "message": f"Opened HoMo Browser to {described}.",
            "method": launched.get("method", "desktop launcher"),
        }


if __name__ == "__main__":  # smoke test
    plugin = HomoBrowserPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    for sample in ("https://example.com", "example.com", "quiet forest"):
        print(sample, "->", plugin.normalize_target(sample))
