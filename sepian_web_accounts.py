# -*- coding: utf-8 -*-
"""Accounts for people who talk to Sepian over the web.

Chat is open to anyone the address reaches, but without a name a visitor is
only an address, and their conversation lives in memory until the server
restarts. An account fixes both:

  * signing in as the same user on a phone and a laptop continues one
    conversation, saved under `~/sepian_server_mount/accounts/<key>/chat.json`
  * the turn carries the account name, so Sepian knows who is speaking

An account is NOT the owner's password. Signing in never opens Settings,
Files, the shell tools or any other gated page: those still ask for
`~/sepian_server_mount/web_password`. It is a chat identity, nothing more.

Passwords are stored as PBKDF2-HMAC-SHA256 with a random per-account salt.
The files are 0600 and the session tokens live in memory only, so a restart
signs everyone out without touching their saved conversation.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path

CONFIG_DIR = Path(os.path.expanduser("~/sepian_server_mount"))
ACCOUNTS_DIR = CONFIG_DIR / "accounts"
INDEX_FILE = ACCOUNTS_DIR / "accounts.json"

SESSION_SECONDS = 30 * 24 * 3600
MIN_PASSWORD = 8
MAX_NAME = 32
MAX_ACCOUNTS = 25
ITERATIONS = 200_000

# A username is a display label: no slashes, no control characters.
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 ._-]{1,31}$")
# The stored key names a directory under accounts/, so it is whitelisted.
_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")

_lock = threading.RLock()
# token -> {"name": str, "key": str, "expires": float}
_sessions = {}


class AccountError(Exception):
    """A sign-up or sign-in Sepian refused, with a message for the page."""


def normalize_name(value):
    """Collapse whitespace so "Ann  Marie" and "Ann Marie" are one name."""
    return " ".join(str(value or "").split())[:MAX_NAME]


def slug(name):
    text = normalize_name(name).lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:48] or "user"


def chat_key(key):
    """The conversation id for an account key (matches the web chat regex)."""
    text = str(key or "").strip()
    if not _KEY_RE.match(text):
        return ""
    return "u-" + text


def _read_index():
    try:
        with open(INDEX_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("accounts"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"accounts": {}}


def _write_index(data):
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(ACCOUNTS_DIR), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, INDEX_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _digest(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               salt, int(iterations))


def _burn(password):
    """Spend the same work on an unknown name as on a real one."""
    try:
        _digest(password, b"\0" * 16, ITERATIONS)
    except Exception:
        pass


def register(name, password):
    """Create an account and return its public record.

    Raises AccountError with a sentence the page can show.
    """
    name = normalize_name(name)
    password = str(password or "")
    if not _NAME_RE.match(name):
        raise AccountError(
            "A username is 2-32 characters: letters, digits, spaces, dots, "
            "dashes or underscores, starting with a letter.")
    if len(password) < MIN_PASSWORD:
        raise AccountError(
            f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise AccountError("That password is too long.")

    lower = name.lower()
    salt = secrets.token_bytes(16)
    record = {
        "name": name,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(_digest(password, salt, ITERATIONS)).decode("ascii"),
        "iterations": ITERATIONS,
        "created": int(time.time()),
    }
    with _lock:
        data = _read_index()
        accounts = data["accounts"]
        for existing in accounts.values():
            if str(existing.get("name") or "").lower() == lower:
                raise AccountError("That username is already taken.")
        if len(accounts) >= MAX_ACCOUNTS:
            raise AccountError("Sepian already keeps as many accounts as it can.")
        base = slug(name)
        key = base
        attempt = 2
        while key in accounts:
            key = f"{base}-{attempt}"
            attempt += 1
        record["key"] = key
        accounts[key] = record
        _write_index(data)
        return {"name": name, "key": key}


def authenticate(name, password):
    """Check a name and password; return the stored (canonical) name."""
    lower = normalize_name(name).lower()
    password = str(password or "")
    with _lock:
        data = _read_index()
        record = next(
            (a for a in data["accounts"].values()
             if str(a.get("name") or "").lower() == lower), None)
    if record is None:
        _burn(password)
        raise AccountError("No account with that name.")
    try:
        salt = base64.b64decode(record.get("salt") or "")
        wanted = base64.b64decode(record.get("hash") or "")
    except Exception:
        raise AccountError("That account needs to be created again.")
    got = _digest(password, salt, record.get("iterations") or ITERATIONS)
    if not (wanted and secrets.compare_digest(got, wanted)):
        raise AccountError("That password did not match.")
    return {"name": str(record.get("name")), "key": str(record.get("key") or "")}


def account_count():
    with _lock:
        return len(_read_index()["accounts"])


def session_open(name, key):
    """Start a signed-in session; the token goes in an HttpOnly cookie."""
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _lock:
        for old, entry in list(_sessions.items()):
            if entry.get("expires", 0) <= now:
                _sessions.pop(old, None)
        _sessions[token] = {"name": normalize_name(name), "key": str(key or ""),
                            "expires": now + SESSION_SECONDS}
    return token


def session_account(token):
    """The account behind a session token, or None when it is not valid."""
    token = str(token or "").strip()
    if not token:
        return None
    with _lock:
        entry = _sessions.get(token)
        if entry is None:
            return None
        if entry.get("expires", 0) <= time.time():
            _sessions.pop(token, None)
            return None
        return {"name": entry.get("name") or "",
                "key": entry.get("key") or ""}


def session_close(token):
    with _lock:
        _sessions.pop(str(token or "").strip(), None)


def chat_path(key):
    """Where one account's conversation is kept, or None for a bad key."""
    text = str(key or "").strip()
    if not _KEY_RE.match(text):
        return None
    return ACCOUNTS_DIR / text / "chat.json"


def load_chat(key):
    """The saved conversation for a chat key, or None if there is none."""
    path = chat_path(key[2:] if str(key).startswith("u-") else key)
    if path is None:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    messages = data.get("messages")
    transcript = data.get("transcript")
    return {
        "messages": messages if isinstance(messages, list) else [],
        "transcript": transcript if isinstance(transcript, list) else [],
    }


def save_chat(key, messages, transcript):
    """Write one account's conversation; failures are logged, not raised."""
    path = chat_path(key[2:] if str(key).startswith("u-") else key)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"messages": messages, "transcript": transcript},
                          f, indent=1, default=str)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception as e:
        print(f"[web] could not save account chat {path}: {e}", flush=True)
