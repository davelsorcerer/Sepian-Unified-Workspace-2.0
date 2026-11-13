#!/usr/bin/env python3
"""Deterministic tests for GmailPlugin — no network, no real credentials."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

import plugins.gmail_plugin as gp
from plugins.gmail_plugin import GmailPlugin


results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class FakeSMTP:
    last = None

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.login_args = None
        self.message = None
        FakeSMTP.last = self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, message):
        self.message = message


def make_plugin(tmp, **overrides):
    tmp = Path(tmp)
    password = tmp / "gmail_app_password"
    password.write_text("abcd efgh ijkl mnop\n", encoding="utf-8")
    cfg = {
        "sender": "davelsorcerer@gmail.com",
        "recipient": "davelsorcerer@gmail.com",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 465,
        "app_password_file": str(password),
        "web_token_file": str(tmp / "web_token"),
        "tunnel_log": str(tmp / "logs" / "cloudflared.log"),
        "allowed_host_suffixes": ["trycloudflare.com", "localhost", "127.0.0.1"],
        "subject": "Sepian web link",
        "timeout_s": 20,
    }
    cfg.update(overrides)
    plugin = GmailPlugin()
    plugin.set_config(cfg)
    return plugin, password, tmp


print("--- send path ---")
with tempfile.TemporaryDirectory() as tmp:
    plugin, password, tmp = make_plugin(tmp)
    FakeSMTP.last = None
    token = "secret-token-123"
    url = "https://demo.trycloudflare.com/?t=" + token
    with mock.patch.object(gp.smtplib, "SMTP_SSL", FakeSMTP):
        result = plugin.execute("send_web_url", {"url": url})

    check("send succeeds", result.get("ok") is True, str(result))
    check("send reports the recipient",
          result.get("recipient") == "davelsorcerer@gmail.com")
    check("result does not leak the token",
          token not in json.dumps(result))
    check("SMTP used port 465", FakeSMTP.last is not None and
          FakeSMTP.last.host == "smtp.gmail.com" and
          FakeSMTP.last.port == 465)
    check("login strips App Password spaces",
          FakeSMTP.last is not None and
          FakeSMTP.last.login_args == ("davelsorcerer@gmail.com",
                                       "abcdefghijklmnop"))
    msg = FakeSMTP.last.message if FakeSMTP.last else None
    check("message has the configured recipient",
          msg is not None and msg["To"] == "davelsorcerer@gmail.com")
    check("message has a From address",
          msg is not None and "davelsorcerer@gmail.com" in str(msg["From"]))
    check("message has the subject",
          msg is not None and msg["Subject"] == "Sepian web link")
    check("message body contains the tokenised URL",
          msg is not None and url in msg.get_content())
    check("status says configured without exposing the password",
          plugin.execute("status", {}).get("configured") is True and
          "abcdefghijklmnop" not in json.dumps(plugin.execute("status", {})))

print("\n--- validation and missing credentials ---")
with tempfile.TemporaryDirectory() as tmp:
    plugin, password, tmp = make_plugin(tmp)
    FakeSMTP.last = None
    result = plugin.execute("send_web_url",
                            {"url": "https://example.com/?t=secret-token"})
    check("non-Sepian host is refused", result.get("ok") is False)
    check("refused host never reaches SMTP", FakeSMTP.last is None)
    check("refusal does not echo the URL",
          "secret-token" not in json.dumps(result))

    password.unlink()
    FakeSMTP.last = None
    with mock.patch.object(gp.smtplib, "SMTP_SSL", FakeSMTP):
        result = plugin.execute(
            "send_web_url",
            {"url": "https://demo.trycloudflare.com/?t=secret-token"})
    check("missing App Password fails cleanly",
          result.get("ok") is False and "App Password" in result.get("error", ""))
    check("missing password never reaches SMTP", FakeSMTP.last is None)
    check("missing-password error does not leak the token",
          "secret-token" not in json.dumps(result))

    password.write_text("short9pw\n", encoding="utf-8")
    FakeSMTP.last = None
    with mock.patch.object(gp.smtplib, "SMTP_SSL", FakeSMTP):
        result = plugin.execute(
            "send_web_url",
            {"url": "https://demo.trycloudflare.com/?t=secret-token"})
    check("short password is rejected before SMTP",
          result.get("ok") is False
          and "16-character App Password" in result.get("error", ""),
          result)
    check("short password never reaches SMTP", FakeSMTP.last is None)
    check("short-password error does not leak the value",
          "short9pw" not in json.dumps(result))

print("\n--- current launcher URL ---")
with tempfile.TemporaryDirectory() as tmp:
    plugin, password, tmp = make_plugin(tmp)
    logs = tmp / "logs"
    logs.mkdir()
    (logs / "cloudflared.log").write_text(
        "INF https://old.trycloudflare.com\n"
        "INF https://current.trycloudflare.com\n",
        encoding="utf-8")
    (logs / "sepian_web.pid").write_text(str(os.getpid()), encoding="utf-8")
    (logs / "cloudflared.pid").write_text(str(os.getpid()), encoding="utf-8")
    (tmp / "web_token").write_text("tok/en+value\n", encoding="utf-8")
    check("current URL uses the newest tunnel and encoded token",
          plugin.current_web_url() ==
          "https://current.trycloudflare.com/?t=tok%2Fen%2Bvalue",
          plugin.current_web_url())

print("\n--- voice routing ---")
with tempfile.TemporaryDirectory() as tmp:
    plugin, password, tmp = make_plugin(tmp)
    calls = []
    plugin.current_web_url = lambda: "https://demo.trycloudflare.com/?t=x"
    plugin.send_url = lambda url: calls.append(url) or {"ok": True}
    spoken = plugin.handle_voice_command("email me the Sepian link")
    check("voice email is recognized", spoken == "Emailing you the Sepian link.",
          str(spoken))
    deadline = time.time() + 2
    while time.time() < deadline and not calls:
        time.sleep(0.01)
    check("voice email sends the current URL",
          calls == ["https://demo.trycloudflare.com/?t=x"], str(calls))
    check("unrelated voice command is not hijacked",
          plugin.handle_voice_command("email John") is None)

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
    sys.exit(1)
