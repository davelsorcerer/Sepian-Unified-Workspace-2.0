#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gmail_plugin.py - email the Sepian Web link through Gmail SMTP.

This is deliberately a one-recipient mailer: the address comes from
plugins/plugin_config.json, not from a model-supplied argument. A tool call
therefore cannot redirect Sepian's access token to somebody else.

Credentials are a Gmail App Password in
~/sepian_server_mount/gmail_app_password (mode 600). The GNOME launcher
prompts for it on first use. No password or token is ever printed or put in
the launcher log.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import smtplib
import ssl
import sys
import threading
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from sepian_plugin import SepianPlugin


ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "plugins" / "plugin_config.json"
TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)
VOICE_RE = re.compile(
    r"^(?:please\s+)?(?:email|send)\s+(?:me\s+)?(?:the\s+)?"
    r"(?:sepian\s+|web\s+)?(?:link|url|address)$"
)
DEFAULT_ALLOWED_SUFFIXES = ["trycloudflare.com", "localhost", "127.0.0.1"]


class GmailPlugin(SepianPlugin):
    """Email the current Sepian Web link to one configured Gmail address."""

    def __init__(self):
        super().__init__()
        self.name = "GmailPlugin"
        self._last_error = ""
        self._last_sent_to = ""
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin surface
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Emails the current Sepian Web link, including its access "
                "token, through Gmail to the configured address. Requires a "
                "Gmail App Password.")

    def get_commands(self) -> List[str]:
        return ["send_web_url", "status"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "sender": "davelsorcerer@gmail.com",
            "recipient": "davelsorcerer@gmail.com",
            "smtp_host": "smtp.gmail.com",
            "smtp_port": 465,
            "app_password_file": "~/sepian_server_mount/gmail_app_password",
            "web_token_file": "~/sepian_server_mount/web_token",
            "tunnel_log": "logs/cloudflared.log",
            "allowed_host_suffixes": list(DEFAULT_ALLOWED_SUFFIXES),
            "subject": "Sepian web link",
            "timeout_s": 20,
        }

    def on_config_update(self):
        cfg = self.config or {}
        self.sender = str(cfg.get("sender") or "").strip()
        self.recipient = str(cfg.get("recipient") or "").strip()
        self.smtp_host = str(cfg.get("smtp_host") or "smtp.gmail.com").strip()
        try:
            self.smtp_port = int(cfg.get("smtp_port") or 465)
        except (TypeError, ValueError):
            self.smtp_port = 465
        self.password_file = Path(os.path.expanduser(
            str(cfg.get("app_password_file")
                or "~/sepian_server_mount/gmail_app_password")))
        self.token_file = Path(os.path.expanduser(
            str(cfg.get("web_token_file")
                or "~/sepian_server_mount/web_token")))
        log_path = Path(os.path.expanduser(
            str(cfg.get("tunnel_log") or "logs/cloudflared.log")))
        self.tunnel_log = log_path if log_path.is_absolute() else ROOT / log_path
        suffixes = cfg.get("allowed_host_suffixes")
        if not isinstance(suffixes, list) or not suffixes:
            suffixes = list(DEFAULT_ALLOWED_SUFFIXES)
        self.allowed_host_suffixes = [
            str(s).lower().lstrip(".")
            for s in suffixes if isinstance(s, str) and str(s).strip()
        ] or list(DEFAULT_ALLOWED_SUFFIXES)
        self.subject = str(cfg.get("subject") or "Sepian web link").strip()
        try:
            self.timeout_s = max(5, min(120, int(cfg.get("timeout_s") or 20)))
        except (TypeError, ValueError):
            self.timeout_s = 20

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args or {}
        if cmd in ("send_web_url", "send_current_web_url", "send",
                   "email_link"):
            url = str(args.get("url") or "").strip()
            return self.send_url(url) if url else self.send_current_web_url()
        if cmd in ("status", "state"):
            return self._status()
        return {"ok": False, "error": f"Unknown command: {command}"}

    def handle_voice_command(self, text: str) -> Optional[str]:
        """Handle "email me the Sepian link" without blocking the voice loop."""
        if not text:
            return None
        normalized = " ".join(str(text).strip().lower().split())
        if not VOICE_RE.match(normalized):
            return None
        url = self.current_web_url()
        if not url:
            return ("Sepian Web isn't running, so there's no link to email.")
        if not self._password_available():
            return ("Gmail isn't set up yet. Open the Sepian Web launcher once "
                    "to enter an App Password.")
        threading.Thread(target=self._voice_send, args=(url,),
                         daemon=True).start()
        return "Emailing you the Sepian link."

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def send_current_web_url(self) -> Dict[str, Any]:
        url = self.current_web_url()
        if not url:
            return self._fail(
                "No running Sepian Web link was found. Start it with the "
                "Sepian Web launcher first.")
        return self.send_url(url)

    def send_url(self, url: str) -> Dict[str, Any]:
        problem = self._validate_url(url)
        if problem:
            return self._fail(problem)

        if any(ch in (self.sender + self.recipient) for ch in "\r\n"):
            return self._fail("The Gmail sender or recipient contains a newline.")
        if "," in self.recipient or ";" in self.recipient:
            return self._fail("The Gmail recipient must be a single address.")

        sender_email = parseaddr(self.sender)[1].strip()
        recipient = parseaddr(self.recipient)[1].strip()
        if not sender_email or "@" not in sender_email:
            return self._fail("The configured Gmail sender is not a valid address.")
        if not recipient or "@" not in recipient:
            return self._fail("The configured Gmail recipient is not a valid address.")

        try:
            password = self._read_password()
        except OSError as e:
            return self._fail(f"Could not read the Gmail App Password: {e}")
        if not password:
            return self._fail(
                "Gmail App Password is not configured. Open the Sepian Web "
                "launcher once to enter it, or save it in "
                f"{self.password_file}.")
        if len(password) != 16:
            return self._fail(
                "Gmail requires a 16-character App Password, but the saved "
                f"value has {len(password)} characters. The normal Gmail "
                "account password will not work. Create an App Password at "
                "https://myaccount.google.com/apppasswords and replace the "
                f"value in {self.password_file}.")

        msg = EmailMessage()
        msg["Subject"] = self.subject
        msg["From"] = formataddr(("Sepian", sender_email))
        msg["To"] = recipient
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain="sepian.local")
        msg["X-Mailer"] = "Sepian GmailPlugin"
        msg.set_content(
            "Sepian's web interface is ready:\n\n"
            f"{url}\n\n"
            "This link contains Sepian's access token. Anyone who has it can "
            "open the interface, so please do not forward this email.\n\n"
            "Sent automatically by Sepian.\n",
            subtype="plain",
            charset="utf-8",
        )

        context = ssl.create_default_context()
        try:
            if self.smtp_port == 465:
                with smtplib.SMTP_SSL(
                        self.smtp_host, self.smtp_port,
                        timeout=self.timeout_s, context=context) as smtp:
                    smtp.login(sender_email, password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(
                        self.smtp_host, self.smtp_port,
                        timeout=self.timeout_s) as smtp:
                    smtp.ehlo()
                    smtp.starttls(context=context)
                    smtp.ehlo()
                    smtp.login(sender_email, password)
                    smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            return self._fail(
                "Gmail rejected the App Password. Create a new App Password "
                "and replace the one in "
                f"{self.password_file}.")
        except (smtplib.SMTPException, OSError, ssl.SSLError) as e:
            return self._fail(f"Could not send through Gmail: {e}")

        self._last_error = ""
        self._last_sent_to = recipient
        print(f"[Gmail] sent Sepian web link to {recipient}", flush=True)
        return {"ok": True, "sent": True, "recipient": recipient}

    def current_web_url(self) -> str:
        """Return the current launcher URL with its token, or an empty string."""
        if not self._launcher_running():
            self._last_error = "Sepian Web is not running"
            return ""
        try:
            text = self.tunnel_log.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            self._last_error = f"Could not read the tunnel log: {e}"
            return ""
        matches = TUNNEL_RE.findall(text)
        if not matches:
            self._last_error = "No Cloudflare URL is in the tunnel log"
            return ""
        base = matches[-1].rstrip("/")
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except OSError as e:
            self._last_error = f"Could not read the web token: {e}"
            return ""
        if not token:
            self._last_error = "The web token is empty"
            return ""
        return f"{base}/?t={quote(token, safe='')}"

    def _launcher_running(self) -> bool:
        for name in ("sepian_web.pid", "cloudflared.pid"):
            path = self.tunnel_log.parent / name
            try:
                pid = int(path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                return False
            if pid <= 0:
                return False
            try:
                os.kill(pid, 0)
            except OSError:
                return False
        return True

    def _voice_send(self, url: str):
        result = self.send_url(url)
        if not result.get("ok"):
            self.notify_status(f"Gmail: {result.get('error')}")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _validate_url(self, url: str) -> str:
        if not url:
            return "No Sepian Web URL was supplied."
        if len(url) > 4096:
            return "The Sepian Web URL is too long."
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return "The Sepian Web URL must be http or https."
        if parsed.username or parsed.password:
            return "The Sepian Web URL must not contain credentials."
        host = (parsed.hostname or "").lower()
        if not host:
            return "The Sepian Web URL has no host."
        allowed = any(
            host == suffix or host.endswith("." + suffix)
            for suffix in self.allowed_host_suffixes
        )
        if not allowed:
            return (f"Refusing to email a non-Sepian URL (host {host!r}). "
                    "Allowed hosts: "
                    + ", ".join(self.allowed_host_suffixes))
        return ""

    def _read_password(self) -> str:
        if not self.password_file.is_file():
            return ""
        raw = self.password_file.read_text(encoding="utf-8")
        return "".join(raw.split())

    def _password_available(self) -> bool:
        try:
            return bool(self._read_password())
        except OSError:
            return False

    def _status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "configured": self._password_available(),
            "sender": self.sender,
            "recipient": self.recipient,
            "smtp": f"{self.smtp_host}:{self.smtp_port}",
            "password_file": str(self.password_file),
            "last_sent_to": self._last_sent_to,
            "last_error": self._last_error,
        }

    def _fail(self, message: str) -> Dict[str, Any]:
        self._last_error = str(message)
        print(f"[Gmail] {self._last_error}", flush=True)
        return {"ok": False, "error": self._last_error}


def _load_plugin_config() -> Dict[str, Any]:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entry = data.get("GmailPlugin") if isinstance(data, dict) else None
    if isinstance(entry, dict) and isinstance(entry.get("config"), dict):
        return entry["config"]
    return {}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="gmail_plugin.py",
        description="Email a Sepian Web link through Gmail.")
    parser.add_argument("--url", default="",
                        help="URL to email (the token is part of the URL)")
    parser.add_argument("--url-stdin", action="store_true",
                        help="read the URL from stdin instead of argv")
    parser.add_argument("--status", action="store_true",
                        help="show whether Gmail is configured")
    args = parser.parse_args(argv)

    plugin = GmailPlugin()
    plugin.set_config(_load_plugin_config())

    if args.status:
        print(json.dumps(plugin.execute("status", {}), indent=2))
        return 0

    url = args.url.strip()
    if args.url_stdin:
        url = sys.stdin.read().strip()
    if not url:
        print("No URL supplied.", file=sys.stderr)
        return 2

    result = plugin.execute("send_web_url", {"url": url})
    if result.get("ok"):
        print(f"Email sent to {result.get('recipient')}.")
        return 0
    print(f"Email failed: {result.get('error')}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
