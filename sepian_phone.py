#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adam's telephone line.

A real telephone number (Twilio Programmable Voice) that any ordinary
phone can dial, including the stock Android Phone app.  Adam answers,
listens with Twilio's speech recognition, thinks with the model Sepian is
already configured to use, and speaks back in his own espeak-ng voice.

Two directions:

* inbound  -- ``/phone/voice`` greets the caller, ``/phone/turn`` takes
  one spoken turn, ``/phone/wait`` holds the line while the model thinks.
* outbound -- ``place_call()`` rings a number from the allow-list and the
  callee gets the same conversation (``/phone/out``).

Everything the public webhooks need is signed by Twilio; the signature is
checked against the account's auth token before a single cent is spent.
The account id, token and number live in
``~/sepian_server_mount/phone.env`` (mode 0600), never in ``config.json``.

Run ``sepian_phone_setup.py`` to create the number and point Twilio at
this server.  The module itself is imported by ``sepian_web.py``; it has
no dependency on the Twilio SDK.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from pathlib import Path
from xml.sax.saxutils import escape

# ---- configuration ---------------------------------------------------------

SID = "SEPIAN_PHONE_ACCOUNT_SID"
TOKEN = "SEPIAN_PHONE_AUTH_TOKEN"
NUMBER = "SEPIAN_PHONE_NUMBER"
PUBLIC = "SEPIAN_PHONE_PUBLIC_URL"
OWNER = "SEPIAN_PHONE_OWNER"
OWNER_NAME = "SEPIAN_PHONE_OWNER_NAME"
ALLOW_FROM = "SEPIAN_PHONE_ALLOW_FROM"
VOICE = "SEPIAN_PHONE_VOICE"
SPEED = "SEPIAN_PHONE_SPEED"
MAX_TURNS = "SEPIAN_PHONE_MAX_TURNS"
MAX_CALLS_HOUR = "SEPIAN_PHONE_MAX_CALLS_PER_HOUR"
MAX_TEXTS_HOUR = "SEPIAN_PHONE_MAX_TEXTS_PER_HOUR"

CONFIG_KEYS = (SID, TOKEN, NUMBER, PUBLIC, OWNER, OWNER_NAME, ALLOW_FROM,
               VOICE, SPEED, MAX_TURNS, MAX_CALLS_HOUR, MAX_TEXTS_HOUR)

DEFAULT_PUBLIC = "https://sepian6.com"
DEFAULT_GREETING = "Hello, this is Adam."
DEFAULT_VOICE = "en-gb"
DEFAULT_SPEED = 165
DEFAULT_MAX_TURNS = 20
DEFAULT_MAX_CALLS_HOUR = 10
DEFAULT_MAX_TEXTS_HOUR = 20
MAX_TEXT_CHARS = 1600
MAX_CALL_SECONDS = 20 * 60

CALL_API = "https://api.twilio.com/2010-04-01/Accounts"
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
CLIP_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# A model reply is played, not printed.  Long answers are unkind on a
# telephone, so the caller gets one or two sentences and a chance to talk.
MAX_REPLY_CHARS = 600
FIRST_WAIT_S = 1.2
NEXT_WAIT_S = 7.0
WAIT_ROUNDS = 2
# Texts that go through the HoMo Phone app on the owner's Android phone.
PHONE_TEXT_WAIT_S = 14.0
PHONE_SEEN_MAX_AGE_S = 45.0
PHONE_TEXT_MAX_AGE_S = 120.0


def phone_home() -> Path:
    """Where the private phone files live (tests can redirect this)."""
    override = os.environ.get("SEPIAN_PHONE_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(os.path.expanduser("~/sepian_server_mount"))


def config_path() -> Path:
    return phone_home() / "phone.env"


def contacts_path() -> Path:
    return phone_home() / "phone_contacts.json"


def log_path() -> Path:
    return phone_home() / "phone_calls.jsonl"


def text_log_path() -> Path:
    return phone_home() / "phone_texts.jsonl"


def sms_path() -> Path:
    return phone_home() / "phone_sms.json"


def clip_dir() -> Path:
    return phone_home() / "phone_clips"


# ---- small helpers ---------------------------------------------------------


def read_env_file(path: Path | None = None) -> dict:
    """Read KEY=value lines.  Never raises for a missing or odd file."""
    values: dict[str, str] = {}
    path = path or config_path()
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return values
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def save_config(updates: dict, path: Path | None = None) -> Path:
    """Merge values into the private env file with mode 0600."""
    path = path or config_path()
    values = read_env_file(path)
    for key, value in (updates or {}).items():
        key = str(key or "").strip()
        if key:
            values[key] = str(value or "").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Adam's telephone line.  Keep this file private (chmod 600).",
             "# Created by sepian_phone_setup.py.", ""]
    for key in sorted(values):
        lines.append(f"{key}={values[key]}")
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return path


def load_config() -> dict:
    """The env file, with real environment variables taking precedence.

    Reading per request means ``sepian_phone_setup.py`` can add the number
    without restarting the web server.
    """
    values = read_env_file()
    for key in CONFIG_KEYS:
        env_value = os.environ.get(key, "").strip()
        if env_value:
            values[key] = env_value
    return values


def public_base(cfg: dict | None = None) -> str:
    if cfg is None:
        cfg = load_config()
    base = str(cfg.get(PUBLIC) or DEFAULT_PUBLIC).strip().rstrip("/")
    if not re.match(r"^https?://", base, re.I):
        base = DEFAULT_PUBLIC
    return base


def configured(cfg: dict | None = None) -> bool:
    cfg = cfg or {}
    return bool(cfg.get(SID) and cfg.get(TOKEN) and cfg.get(NUMBER))


def has_credentials(cfg: dict | None = None) -> bool:
    cfg = cfg or {}
    return bool(cfg.get(SID) and cfg.get(TOKEN))


def normalize_number(value: str, default_country: str = "1") -> str:
    """Return E.164 (+1519...), or raise ValueError for nonsense.

    A bare ten-digit number is Canadian/US; eleven digits starting with 1
    are too.  Anything else keeps its digits and gets a plus, so an
    international number the user typed as ``+44...`` still works.
    """
    raw = str(value or "").strip()
    if raw.lower().startswith("tel:"):
        raw = raw[4:]
    raw = re.sub(r"[\s\-().]", "", raw)
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    digits = re.sub(r"\D", "", raw)
    if not digits:
        raise ValueError("a phone number is required")
    if raw.startswith("+"):
        if not 7 <= len(digits) <= 15:
            raise ValueError("that phone number is too short or too long")
        return "+" + digits
    if len(digits) == 10:
        return f"+{default_country}{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    if 8 <= len(digits) <= 15:
        return "+" + digits
    raise ValueError("that does not look like a phone number")


def pretty_number(value: str) -> str:
    raw = str(value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        return f"+1 ({digits[1:4]}) {digits[4:7]}-{digits[7:]}"
    if len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return raw


def _same_number(a: str, b: str) -> bool:
    da = re.sub(r"\D", "", str(a or ""))
    db = re.sub(r"\D", "", str(b or ""))
    if not da or not db:
        return False
    if len(da) == 11 and da.startswith("1"):
        da = da[1:]
    if len(db) == 11 and db.startswith("1"):
        db = db[1:]
    return da == db


def _first_name(name: str) -> str:
    text = " ".join(str(name or "").split())
    return text.split(" ")[0] if text else ""


def valid_session_id(value: str) -> bool:
    return bool(SESSION_ID_RE.match(str(value or "")))


def twilio_signature(token: str, url: str, params: dict) -> str:
    """The X-Twilio-Signature value for a request.

    Twilio signs the public URL followed by every POST parameter, sorted
    by name and with no separators, using HMAC-SHA1 and base64.
    """
    payload = url + "".join(
        f"{key}{params[key]}" for key in sorted(params or {}))
    digest = hmac.new(str(token or "").encode("utf-8"),
                      payload.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def signature_matches(token: str, url: str, params: dict,
                      supplied: str) -> bool:
    if not token or not supplied:
        return False
    expected = twilio_signature(token, url, params)
    return hmac.compare_digest(expected, str(supplied).strip())


def audio_key(text: str, voice: str, speed: int) -> str:
    digest = hashlib.sha256(
        f"{voice}|{speed}|{text}".encode("utf-8", "replace")).hexdigest()
    return digest[:20]


def audio_token(key: str, cfg: dict | None = None) -> str:
    """A short, unguessable tag so a clip URL is not public by itself."""
    if cfg is None:
        cfg = load_config()
    token = str((cfg or {}).get(TOKEN) or "")
    return hmac.new(token.encode("utf-8"), f"audio|{key}".encode("utf-8"),
                    hashlib.sha1).hexdigest()[:32]


def audio_url(key: str, cfg: dict | None = None) -> str:
    return (f"{public_base(cfg)}/phone/audio/{key}.wav"
            f"?h={audio_token(key, cfg)}")


def vcf_token(cfg: dict | None = None) -> str:
    """A token so the contact card can be fetched by an external app.

    Android's browser or DownloadManager may fetch the .vcf without the
    Sepian login cookie.  The card holds only the public number, but the
    token still keeps the URL from being guessed by a crawler.
    """
    if cfg is None:
        cfg = load_config()
    token = str((cfg or {}).get(TOKEN) or "")
    return hmac.new(token.encode("utf-8"), b"vcard", hashlib.sha1).hexdigest()[:32]


def safe_audio_path(key: str) -> Path | None:
    if not CLIP_KEY_RE.match(str(key or "")):
        return None
    return clip_dir() / f"{key}.wav"


def xml_response(body: str) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<Response>{body}</Response>'


def _escape(value: str) -> str:
    # TwiML text and double-quoted attributes need no apostrophe escaping,
    # and keeping it literal makes the spoken sentence readable in logs.
    return escape(str(value or ""), {'"': "&quot;"})


def _read_json(path: Path, fallback):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback
    return data if isinstance(data, (dict, list)) else fallback


# ---- texts through the owner's Android phone ------------------------------

_SMS_LOCK = threading.RLock()
_SMS_WAITERS: dict[str, threading.Event] = {}
_SMS_RESULTS: dict[str, dict] = {}


def _sms_read() -> dict:
    data = _read_json(sms_path(), {})
    return data if isinstance(data, dict) else {}


def _sms_write(data: dict) -> None:
    path = sms_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def note_phone_seen() -> None:
    """The HoMo Phone app asked for work; remember that it is connected."""
    with _SMS_LOCK:
        stored = _sms_read()
        stored["seen"] = round(time.time(), 3)
        _sms_write(stored)


def phone_seen(max_age_s: float = PHONE_SEEN_MAX_AGE_S) -> bool:
    """True when the HoMo Phone app checked in recently."""
    with _SMS_LOCK:
        try:
            seen = float(_sms_read().get("seen") or 0)
        except (TypeError, ValueError):
            seen = 0.0
    return bool(seen and time.time() - seen <= max_age_s)


def pending_phone_text() -> dict | None:
    """The text the HoMo Phone app should send now, or None."""
    with _SMS_LOCK:
        stored = _sms_read()
        pending = stored.get("pending")
        if not isinstance(pending, dict) or not pending.get("id"):
            return None
        try:
            age = time.time() - float(pending.get("at"))
        except (TypeError, ValueError):
            age = PHONE_TEXT_MAX_AGE_S + 1
        if age > PHONE_TEXT_MAX_AGE_S:
            stored["pending"] = None
            _sms_write(stored)
            return None
        return dict(pending)


def acknowledge_phone_text(request_id: str, ok: bool = True,
                           error: str = "") -> dict:
    """The phone reports that it sent (or could not send) the text."""
    rid = str(request_id or "").strip()
    message = str(error or "")[:200]
    matched = False
    with _SMS_LOCK:
        stored = _sms_read()
        pending = stored.get("pending")
        matched = (isinstance(pending, dict) and bool(rid)
                   and pending.get("id") == rid)
        if matched:
            stored["pending"] = None
            stored["last"] = {
                "id": rid, "ok": bool(ok), "to": pending.get("to"),
                "body": pending.get("body"), "error": message,
                "at": round(time.time(), 3),
            }
            _sms_write(stored)
            waiter = _SMS_WAITERS.get(rid)
            if waiter is not None:
                _SMS_RESULTS[rid] = {"ok": bool(ok), "error": message}
                waiter.set()
    if matched:
        print("[SMS] phone acked " + rid + " ok=" + str(bool(ok))
              + ((" error=" + message[:120]) if not ok else ""), flush=True)
    return {"ok": True}


def request_phone_text(to: str, body: str,
                       timeout: float | None = None) -> dict:
    """Queue a text for the HoMo Phone app and wait for its answer."""
    wait_s = PHONE_TEXT_WAIT_S if timeout is None else float(timeout)
    rid = secrets.token_hex(6)
    request = {"id": rid, "to": to, "body": body,
               "at": round(time.time(), 3)}
    waiter = threading.Event()
    with _SMS_LOCK:
        stored = _sms_read()
        stored["pending"] = request
        _sms_write(stored)
        _SMS_WAITERS[rid] = waiter
    waiter.wait(max(0.05, wait_s))
    with _SMS_LOCK:
        _SMS_WAITERS.pop(rid, None)
        result = _SMS_RESULTS.pop(rid, None)
        stored = _sms_read()
        pending = stored.get("pending")
        if isinstance(pending, dict) and pending.get("id") == rid:
            stored["pending"] = None
            _sms_write(stored)
    if result is None:
        return {"ok": False,
                "error": ("the HoMo Phone app did not answer; open HoMo "
                          "Phone on the phone and try again")}
    if not result.get("ok"):
        return {"ok": False,
                "error": result.get("error")
                or "the phone could not send the text"}
    return {"ok": True}


# ---- the bridge ------------------------------------------------------------


class PhoneBridge:
    """TwiML, the voice loop, the call log and the Twilio REST calls."""

    def __init__(self, app=None):
        self.app = app
        self._lock = threading.RLock()
        self._sessions: dict[str, dict] = {}
        self._outbound_times: deque[float] = deque()
        self._text_times: deque[float] = deque()
        try:
            clip_dir().mkdir(parents=True, exist_ok=True)
            os.chmod(clip_dir(), 0o700)
        except OSError:
            pass
        self._prune_clips()

    # -- files ---------------------------------------------------------

    def _prune_clips(self) -> None:
        """Delete clips older than two days; Twilio fetches them at once."""
        cutoff = time.time() - 2 * 24 * 3600
        try:
            for entry in clip_dir().iterdir():
                try:
                    if entry.stat().st_mtime < cutoff:
                        entry.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def contacts(self) -> dict:
        data = _read_json(contacts_path(), {})
        if not isinstance(data, dict):
            data = {}
        owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
        people = data.get("contacts") if isinstance(data.get("contacts"), list) else []
        cleaned = []
        for person in people:
            if not isinstance(person, dict):
                continue
            number = str(person.get("number") or "").strip()
            if not number:
                continue
            cleaned.append({"name": str(person.get("name") or "Contact")[:80],
                            "number": number})
        return {"owner": {"name": str(owner.get("name") or "")[:80],
                          "number": str(owner.get("number") or "").strip()},
                "contacts": cleaned[:100]}

    def save_contacts(self, data: dict) -> dict:
        number = str((data.get("owner") or {}).get("number") or "")
        if number:
            try:
                number = normalize_number(number)
            except ValueError:
                number = ""
        owner = {"name": str((data.get("owner") or {}).get("name") or "")[:80],
                 "number": number}
        people = []
        for person in data.get("contacts") or []:
            if not isinstance(person, dict):
                continue
            try:
                num = normalize_number(person.get("number") or "")
            except ValueError:
                continue
            name = str(person.get("name") or "").strip()[:80]
            if name and num:
                people.append({"name": name, "number": num})
        payload = {"owner": owner, "contacts": people[:100]}
        path = contacts_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return payload

    def add_contact(self, name: str, number: str) -> dict:
        name = " ".join(str(name or "").split())[:80]
        if not name:
            return {"ok": False, "error": "a contact name is required"}
        try:
            number = normalize_number(number)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        data = self.contacts()
        for person in data["contacts"]:
            if _same_number(person["number"], number):
                person["name"] = name
                self.save_contacts(data)
                return {"ok": True, "contacts": self.contacts()}
        data["contacts"].append({"name": name, "number": number})
        self.save_contacts(data)
        return {"ok": True, "contacts": self.contacts()}

    def remove_contact(self, number: str) -> dict:
        data = self.contacts()
        data["contacts"] = [p for p in data["contacts"]
                            if not _same_number(p["number"], number)]
        self.save_contacts(data)
        return {"ok": True, "contacts": self.contacts()}

    def allowed_numbers(self, cfg: dict | None = None) -> list[dict]:
        cfg = cfg or load_config()
        found = []
        owner_number = str(cfg.get(OWNER) or self.contacts()["owner"].get("number") or "")
        owner_name = str(cfg.get(OWNER_NAME) or self.contacts()["owner"].get("name") or "Owner")
        if owner_number:
            found.append({"name": owner_name, "number": owner_number})
        for person in self.contacts()["contacts"]:
            if not any(_same_number(person["number"], p["number"]) for p in found):
                found.append(person)
        for extra in str(cfg.get(ALLOW_FROM) or "").split(","):
            extra = extra.strip()
            if not extra:
                continue
            try:
                num = normalize_number(extra)
            except ValueError:
                continue
            if not any(_same_number(num, p["number"]) for p in found):
                found.append({"name": "Allowed caller", "number": num})
        return found

    def contact_name(self, number: str) -> str:
        for person in self.allowed_numbers():
            if _same_number(person["number"], number):
                return person["name"]
        return ""

    # -- state for the page --------------------------------------------

    def active_calls(self) -> list[dict]:
        now = time.time()
        with self._lock:
            return [{"sid": s["sid"], "from": s["from"], "direction": s["direction"],
                     "seconds": int(now - s["started"]), "turns": s["turns"]}
                    for s in self._sessions.values()
                    if s.get("status") == "in-progress"]

    def recent_calls(self, limit: int = 12) -> list[dict]:
        entries: dict[str, dict] = {}
        try:
            lines = log_path().read_text(encoding="utf-8", errors="replace").splitlines()[-600:]
        except OSError:
            lines = []
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            sid = str(item.get("sid") or "")
            if sid:
                merged = dict(entries.get(sid) or {})
                merged.update(item)
                entries[sid] = merged
        ordered = sorted(entries.values(), key=lambda e: e.get("ts") or 0,
                         reverse=True)
        return ordered[:max(1, min(50, int(limit)))]

    def state(self) -> dict:
        cfg = load_config()
        number = str(cfg.get(NUMBER) or "")
        contacts = self.contacts()
        return {
            "ok": True,
            "configured": configured(cfg),
            "has_credentials": has_credentials(cfg),
            "number": number,
            "number_pretty": pretty_number(number) if number else "",
            "public_url": public_base(cfg),
            "voice_url": public_base(cfg) + "/phone/voice",
            "status_url": public_base(cfg) + "/phone/status",
            "owner": str(cfg.get(OWNER) or contacts["owner"].get("number") or ""),
            "owner_name": str(cfg.get(OWNER_NAME)
                              or contacts["owner"].get("name") or ""),
            "contacts": contacts["contacts"],
            "calls": self.recent_calls(12),
            "active": self.active_calls(),
            "max_calls_per_hour": self._max_calls_per_hour(cfg),
            "page_url": public_base(cfg) + "/phone",
            "vcf_url": ("/api/phone/contact.vcf?t=" + vcf_token(cfg)
                        if number else ""),
        }

    # -- signature ------------------------------------------------------

    def verify(self, path_qs: str, params: dict, signature: str) -> bool:
        cfg = load_config()
        token = str(cfg.get(TOKEN) or "")
        if not token:
            return False
        url = public_base(cfg) + str(path_qs or "")
        return signature_matches(token, url, params or {}, signature)

    # -- audio ----------------------------------------------------------

    def _voice(self, cfg: dict) -> tuple[str, int]:
        voice = str(cfg.get(VOICE) or DEFAULT_VOICE).strip() or DEFAULT_VOICE
        try:
            speed = int(float(str(cfg.get(SPEED) or DEFAULT_SPEED)))
        except (TypeError, ValueError):
            speed = DEFAULT_SPEED
        return voice, max(80, min(300, speed))

    def ensure_clip(self, text: str) -> str:
        """Synth espeak-ng speech to an 8 kHz WAV; return its cache key."""
        text = " ".join(str(text or "").split())
        if not text:
            return ""
        cfg = load_config()
        voice, speed = self._voice(cfg)
        key = audio_key(text, voice, speed)
        out = safe_audio_path(key)
        if out is None:
            return ""
        if out.is_file() and out.stat().st_size > 64:
            return key
        if not shutil.which("espeak-ng"):
            return ""
        try:
            clip_dir().mkdir(parents=True, exist_ok=True)
        except OSError:
            return ""
        raw = ""
        txt = ""
        try:
            with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", delete=False, encoding="utf-8") as fh:
                fh.write(text[:1200])
                txt = fh.name
            raw = out.with_suffix(".raw.wav").name
            raw_path = clip_dir() / raw
            result = subprocess.run(
                ["espeak-ng", "-v", voice, "-s", str(speed), "-f", txt,
                 "-w", str(raw_path)],
                capture_output=True, timeout=max(20, len(text) // 40))
            if result.returncode != 0 or not raw_path.is_file():
                return ""
            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                converted = subprocess.run(
                    [ffmpeg, "-y", "-loglevel", "error", "-i", str(raw_path),
                     "-ar", "8000", "-ac", "1", "-c:a", "pcm_s16le", str(out)],
                    capture_output=True, timeout=30)
                if converted.returncode != 0 or not out.is_file():
                    shutil.copyfile(raw_path, out)
            else:
                shutil.copyfile(raw_path, out)
            try:
                txt_out = clip_dir() / f"{key}.txt"
                txt_out.write_text(text[:2000], encoding="utf-8")
                os.chmod(txt_out, 0o600)
                os.chmod(out, 0o600)
            except OSError:
                pass
            return key
        except (OSError, subprocess.SubprocessError):
            return ""
        finally:
            for path in (txt, str(clip_dir() / raw) if raw else ""):
                if path:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass

    def clip_path(self, key: str) -> Path | None:
        path = safe_audio_path(key)
        if path is None or not path.is_file():
            return None
        return path

    def clip_text(self, key: str) -> str:
        path = safe_audio_path(key)
        if path is None:
            return ""
        try:
            return (clip_dir() / f"{key}.txt").read_text(
                encoding="utf-8", errors="replace")[:2000]
        except OSError:
            return ""

    def _speak(self, text: str) -> str:
        """`<Play>` in Adam's own voice, or `<Say>` if espeak is missing."""
        key = self.ensure_clip(text)
        if key:
            return f"<Play>{_escape(audio_url(key))}</Play>"
        return f'<Say voice="man">{_escape(text)}</Say>'

    # -- sessions -------------------------------------------------------

    def _session(self, sid: str, caller: str = "", direction: str = "in") -> dict:
        if not valid_session_id(sid):
            sid = "call-" + uuid.uuid4().hex[:24]
        with self._lock:
            session = self._sessions.get(sid)
            if session is not None:
                return session
            now = time.time()
            # Do not grow forever on a busy line.
            if len(self._sessions) > 40:
                old = sorted(self._sessions.values(),
                             key=lambda s: s.get("started", 0))[:10]
                for item in old:
                    if item.get("status") != "in-progress":
                        self._sessions.pop(item.get("sid"), None)
            session = {
                "sid": sid, "from": caller, "direction": direction,
                "history": [], "turns": 0, "retries": 0, "waits": 0,
                "started": now, "status": "in-progress", "pending": None,
                "reply": None, "last_text": "", "recording": "",
                "greeted": False,
            }
            self._sessions[sid] = session
            return session

    def _greeting(self, session: dict) -> str:
        name = _first_name(self.contact_name(session.get("from", "")))
        if session.get("direction") == "out":
            return "Hi, this is Adam calling."
        if name:
            return f"Hey {name}, it's Adam."
        return DEFAULT_GREETING

    def _gather(self, session: dict, inner: str = "",
                timeout: int = 8) -> str:
        action = f"{public_base()}/phone/turn?c={urllib.parse.quote(session['sid'])}"
        return (
            f'<Gather input="speech" action="{_escape(action)}" method="POST" '
            f'language="en-US" speechTimeout="auto" timeout="{int(timeout)}" '
            f'actionOnEmptyResult="true">{inner}</Gather>'
            f'<Redirect method="POST">{_escape(action)}</Redirect>'
        )

    def greeting_twiml(self, sid: str, caller: str) -> str:
        cfg = load_config()
        if not configured(cfg):
            return xml_response(
                '<Say voice="man">This phone line is not set up yet. Goodbye.'
                "</Say><Hangup/>")
        session = self._session(sid, caller, "in")
        greeting = self._greeting(session)
        if not session["history"]:
            session["history"].append({"role": "assistant",
                                       "content": greeting})
        session["greeted"] = True
        return xml_response(self._gather(session, self._speak(greeting)))

    def _retry_twiml(self, session: dict, text: str) -> str:
        return xml_response(self._gather(session, self._speak(text)))

    def _voicemail_twiml(self, session: dict) -> str:
        base = public_base()
        action = f"{base}/phone/voicemail?c={urllib.parse.quote(session['sid'])}"
        session["status"] = "voicemail"
        return xml_response(
            self._speak("I can't hear you. Please leave a message after the tone.")
            + f'<Record action="{_escape(action)}" method="POST" '
              'maxLength="120" timeout="5" playBeep="true" trim="trim-silence"/>'
            + '<Say voice="man">Thanks. Goodbye.</Say><Hangup/>')

    def _hangup_twiml(self, text: str) -> str:
        return xml_response(self._speak(text) + "<Hangup/>")

    def _reply_twiml(self, session: dict, text: str) -> str:
        return xml_response(self._speak(text) + self._gather(session, "", 6))

    def _wait_twiml(self, session: dict, first: bool) -> str:
        pending = session.get("pending")
        if pending is None:
            return self._gather(session, "", 6)
        if pending.wait(FIRST_WAIT_S if first else NEXT_WAIT_S):
            reply = session.get("reply") or {}
            text = str(reply.get("text") or "").strip()
            session["pending"] = None
            session["waits"] = 0
            if not text:
                text = "Sorry, I lost my train of thought."
            return self._reply_twiml(session, text)
        session["waits"] = int(session.get("waits") or 0) + 1
        if session["waits"] > WAIT_ROUNDS:
            session["status"] = "timed-out"
            session["pending"] = None
            self._log({"event": "timeout", "sid": session["sid"],
                       "from": session["from"], "turns": session["turns"]})
            return self._hangup_twiml(
                "I'm sorry, I need to let you go. Try me again in a little while.")
        base = public_base()
        target = f"{base}/phone/wait?c={urllib.parse.quote(session['sid'])}"
        lead = self._speak("One moment.") if first else "<Pause length=\"3\"/>"
        return xml_response(lead + f'<Redirect method="POST">{_escape(target)}</Redirect>')

    def handle_turn(self, sid: str, caller: str, speech: str,
                    confidence: str = "") -> str:
        """One `<Gather>` result: start the model and keep the line alive."""
        cfg = load_config()
        if not configured(cfg):
            return self._hangup_twiml("This phone line is not set up yet. Goodbye.")
        session = self._session(sid, caller, "in")
        text = " ".join(str(speech or "").split())
        if not text:
            session["retries"] = int(session.get("retries") or 0) + 1
            if session["retries"] >= 2:
                return self._voicemail_twiml(session)
            return self._retry_twiml(session, "Sorry, I didn't catch that.")
        if session.get("pending") is not None:
            # A duplicate or retried webhook for the turn already in flight.
            # Do not start a second model call; listen for the answer that
            # is already being made.
            return self._wait_twiml(session, False)
        session["retries"] = 0
        if self._is_goodbye(text):
            session["status"] = "completed"
            return self._hangup_twiml("Talk to you soon. Goodbye.")
        if time.time() - session["started"] > MAX_CALL_SECONDS:
            session["status"] = "completed"
            return self._hangup_twiml(
                "We've been on the line a long time. I'll let you go. Goodbye.")
        limit = self._max_turns(cfg)
        if session["turns"] >= limit:
            session["status"] = "completed"
            return self._hangup_twiml(
                "I've enjoyed talking with you, but I should let you go now. Goodbye.")
        session["turns"] += 1
        session["last_text"] = text[:300]
        session["history"].append({"role": "user", "content": text[:1200]})
        pending = threading.Event()
        session["pending"] = pending
        session["reply"] = None
        session["waits"] = 0
        turn_id = uuid.uuid4().hex
        session["turn_id"] = turn_id
        threading.Thread(target=self._reply_worker,
                         args=(session, text, cfg, turn_id), daemon=True).start()
        return self._wait_twiml(session, True)

    def handle_wait(self, sid: str) -> str:
        session = self._session(sid, "", "in")
        return self._wait_twiml(session, False)

    def _is_goodbye(self, text: str) -> bool:
        clean = re.sub(r"[^a-z' ]", " ", str(text or "").lower())
        clean = " ".join(clean.split())
        if not clean or "don't hang up" in clean or "do not hang up" in clean:
            return False
        clean = re.sub(
            r"^(okay|ok|alright|all right|well|so|and)[ ,]+", "", clean)
        return bool(re.match(
            r"^(good ?bye|bye|hang up|hangup|end (the )?call|that'?s all|"
            r"talk (to you )?later|see you|i (have to|gotta) go)\b", clean))

    # -- the brain ------------------------------------------------------

    def _max_turns(self, cfg: dict) -> int:
        try:
            return max(2, min(60, int(float(cfg.get(MAX_TURNS)
                                             or DEFAULT_MAX_TURNS))))
        except (TypeError, ValueError):
            return DEFAULT_MAX_TURNS

    def _app_cfg(self) -> dict:
        cfg = getattr(self.app, "cfg", None)
        return cfg if isinstance(cfg, dict) else {}

    def _system_prompt(self, session: dict) -> str:
        cfg = self._app_cfg()
        who = self.contact_name(session.get("from", ""))
        where = session.get("from") or "an unknown number"
        caller = f"{who} ({where})" if who else f"an unknown caller ({where})"
        time_note = time.strftime("%A %d %B %Y, %H:%M")
        return (
            "You are Adam, the Sepian intelligence: warm, direct, curious, "
            "and a little playful. This is a live telephone call, not a text "
            "chat. Speak the way a person speaks on the phone. Reply with one "
            "or two short sentences, about 30 words at most, then stop and let "
            "the other person talk. Ask at most one question. Never use lists, "
            "markdown, emoji, stage directions, or tool-call blocks. You cannot "
            "run tools or look at a screen on this call. Do not claim to see "
            "anything or to have done something you cannot do here. If you do "
            "not know, say so plainly. Do not read out URLs or punctuation "
            "marks. "
            f"The person on the line is {caller}. "
            f"Your creator David calls you Adam. The local time is {time_note}. "
            "If the caller asks who you are, say you are Adam."
        )

    def _ask_model(self, session: dict, text: str) -> str:
        cfg = self._app_cfg()
        url = str(cfg.get("server_url") or "").strip()
        model = str(cfg.get("model") or "").strip()
        if not url or not model:
            raise RuntimeError("Sepian has no model configured")
        from sepian_llm import non_streaming_request
        history = [{"role": m.get("role", "user"),
                    "content": str(m.get("content") or "")[:1200]}
                   for m in session.get("history", [])[-12:]]
        content, _thinking = non_streaming_request(
            url, model, cfg.get("server_type") or "ollama",
            history, self._system_prompt(session),
            timeout=min(60.0, float(cfg.get("request_timeout") or 90)),
            options=cfg)
        return self.sanitize_reply(content)

    @staticmethod
    def sanitize_reply(text: str) -> str:
        value = str(text or "")
        value = re.sub(r"<tool_call>.*?</tool_call>", " ", value,
                       flags=re.DOTALL | re.IGNORECASE)
        value = re.sub(r"<internal>.*?</internal>", " ", value,
                       flags=re.DOTALL | re.IGNORECASE)
        value = re.sub(r"```.*?```", " ", value, flags=re.DOTALL)
        value = re.sub(r"https?://\S+", "a link", value)
        value = re.sub(r"^\s*(adam|assistant)\s*:\s*", "", value,
                       flags=re.IGNORECASE)
        value = re.sub(r"[*_#`]+", "", value)
        value = re.sub(r"\s+", " ", value).strip()
        if len(value) > MAX_REPLY_CHARS:
            cut = value[:MAX_REPLY_CHARS]
            stop = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
            value = cut[:stop + 1] if stop > 80 else cut.rstrip() + "."
        return value

    def _reply_worker(self, session: dict, text: str, cfg: dict,
                      turn_id: str = "") -> None:
        reply = ""
        try:
            reply = self._ask_model(session, text)
        except Exception as exc:
            print(f"[phone] model reply failed: {exc}", flush=True)
            reply = "Sorry, I lost my train of thought. Could you say that again?"
        if not reply:
            reply = "I'm not sure what to say to that."
        # A timeout or a newer turn must not have an old answer spoken over it.
        if turn_id and session.get("turn_id") != turn_id:
            return
        session["reply"] = {"text": reply}
        session["history"].append({"role": "assistant", "content": reply})
        pending = session.get("pending")
        if pending is not None:
            pending.set()
        try:
            self.ensure_clip(reply)
        except Exception:
            pass

    # -- Twilio REST ----------------------------------------------------

    def _twilio(self, method: str, path: str, params: dict | None = None,
                cfg: dict | None = None, timeout: float = 20.0) -> dict:
        cfg = cfg or load_config()
        sid = str(cfg.get(SID) or "").strip()
        token = str(cfg.get(TOKEN) or "").strip()
        if not sid or not token:
            raise RuntimeError("Twilio account details are not set")
        url = f"{CALL_API}/{sid}{path}"
        data = urllib.parse.urlencode(params or {}).encode("utf-8") if params else None
        request = urllib.request.Request(
            url, data=data, method=str(method or "GET").upper(),
            headers={
                "Authorization": "Basic " + base64.b64encode(
                    f"{sid}:{token}".encode("utf-8")).decode("ascii"),
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            })
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                detail = json.loads(body).get("message") or body
            except ValueError:
                detail = body
            raise RuntimeError(f"Twilio {exc.code}: {detail[:300]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Twilio unreachable: {exc.reason}") from exc

    def recording_audio(self, recording_sid: str) -> tuple[bytes, str]:
        """Fetch a voicemail from Twilio for the owner's page.

        The recording endpoint needs the account's basic auth, so the
        browser never sees the token; this server streams the MP3.
        """
        value = str(recording_sid or "").strip()
        if not re.fullmatch(r"RE[0-9a-fA-F]{20,40}", value):
            raise ValueError("bad recording id")
        cfg = load_config()
        sid = str(cfg.get(SID) or "")
        token = str(cfg.get(TOKEN) or "")
        if not sid or not token:
            raise RuntimeError("Twilio account details are not set")
        url = f"{CALL_API}/{sid}/Recordings/{value}.mp3"
        request = urllib.request.Request(
            url, headers={"Authorization": "Basic " + base64.b64encode(
                f"{sid}:{token}".encode("utf-8")).decode("ascii")})
        try:
            with urllib.request.urlopen(request, timeout=25) as resp:
                data = resp.read(20 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Twilio recording failed ({exc.code})") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Twilio unreachable: {exc.reason}") from exc
        if len(data) > 20 * 1024 * 1024:
            raise RuntimeError("that recording is too large")
        return data, "audio/mpeg"

    def _max_calls_per_hour(self, cfg: dict) -> int:
        try:
            return max(1, min(60, int(float(cfg.get(MAX_CALLS_HOUR)
                                            or DEFAULT_MAX_CALLS_HOUR))))
        except (TypeError, ValueError):
            return DEFAULT_MAX_CALLS_HOUR

    def _check_rate(self, cfg: dict) -> None:
        now = time.time()
        with self._lock:
            while self._outbound_times and self._outbound_times[0] < now - 3600:
                self._outbound_times.popleft()
            if len(self._outbound_times) >= self._max_calls_per_hour(cfg):
                raise RuntimeError("the hourly outbound call limit is reached")

    def place_call(self, to: str, message: str = "") -> dict:
        cfg = load_config()
        if not configured(cfg):
            return {"ok": False,
                    "error": "the phone line is not set up yet; run sepian_phone_setup.py"}
        try:
            number = normalize_number(to)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        allowed = self.allowed_numbers(cfg)
        if not any(_same_number(number, person["number"]) for person in allowed):
            return {"ok": False,
                    "error": ("that number is not on the allow-list; add it "
                              "on the /phone page first")}
        try:
            self._check_rate(cfg)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        text = " ".join(str(message or "").split())[:400]
        key = self.ensure_clip(text) if text else ""
        call_id = "out-" + uuid.uuid4().hex[:20]
        base = public_base(cfg)
        url = f"{base}/phone/out?c={urllib.parse.quote(call_id)}"
        if key:
            url += f"&k={urllib.parse.quote(key)}"
        try:
            result = self._twilio("POST", "/Calls.json", {
                "To": number,
                "From": str(cfg.get(NUMBER) or ""),
                "Url": url,
                "Method": "POST",
                "StatusCallback": f"{base}/phone/status",
                "StatusCallbackMethod": "POST",
                "TimeLimit": "1200",
            }, cfg)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        with self._lock:
            self._outbound_times.append(time.time())
        self._log({"event": "outbound", "sid": str(result.get("sid") or call_id),
                   "from": str(cfg.get(NUMBER) or ""), "to": number,
                   "name": self.contact_name(number), "turns": 0,
                   "status": "queued", "ts": time.time(),
                   "message": text[:200]})
        return {"ok": True, "sid": str(result.get("sid") or call_id),
                "to": number, "pretty": pretty_number(number),
                "message": text, "number": str(cfg.get(NUMBER) or "")}

    def _max_texts_per_hour(self, cfg: dict) -> int:
        try:
            return max(1, min(60, int(float(cfg.get(MAX_TEXTS_HOUR)
                                            or DEFAULT_MAX_TEXTS_HOUR))))
        except (TypeError, ValueError):
            return DEFAULT_MAX_TEXTS_HOUR

    def _check_text_rate(self, cfg: dict) -> None:
        now = time.time()
        with self._lock:
            while self._text_times and self._text_times[0] < now - 3600:
                self._text_times.popleft()
            if len(self._text_times) >= self._max_texts_per_hour(cfg):
                raise RuntimeError("the hourly text message limit is reached")

    def send_text(self, to: str, body: str = "", via: str = "phone") -> dict:
        """Send an SMS through the owner's Android phone, or Adam's Twilio line."""
        cfg = load_config()
        channel = " ".join(str(via or "phone").split()).lower()
        if channel in ("", "phone", "android", "owner", "mobile"):
            channel = "phone"
        elif channel in ("twilio", "line", "number"):
            channel = "twilio"
        else:
            return {"ok": False,
                    "error": f"unknown text route: {via!r} (use phone or twilio)"}
        if channel == "twilio" and not configured(cfg):
            return {"ok": False,
                    "error": "the phone line is not set up yet; run sepian_phone_setup.py"}
        try:
            number = normalize_number(to)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        allowed = self.allowed_numbers(cfg)
        if not any(_same_number(number, person["number"]) for person in allowed):
            return {"ok": False,
                    "error": ("that number is not on the allow-list; add it "
                              "on the /phone page first")}
        text = " ".join(str(body or "").split())
        if not text:
            return {"ok": False, "error": "a text needs a message to send"}
        if len(text) > MAX_TEXT_CHARS:
            return {"ok": False,
                    "error": f"the text is too long (max {MAX_TEXT_CHARS} characters)"}
        try:
            self._check_text_rate(cfg)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        if channel == "phone":
            sent = request_phone_text(number, text)
            if not sent.get("ok"):
                error = str(sent.get("error") or "the phone could not send the text")
                self._log({"event": "outbound_text", "sid": "", "via": "phone",
                           "from": "owner_phone", "to": number,
                           "name": self.contact_name(number), "status": "failed",
                           "error": error[:200], "ts": time.time(),
                           "message": text[:200]}, path=text_log_path())
                return {"ok": False, "error": error}
            with self._lock:
                self._text_times.append(time.time())
            self._log({"event": "outbound_text", "sid": "", "via": "phone",
                       "from": "owner_phone", "to": number,
                       "name": self.contact_name(number), "status": "sent",
                       "ts": time.time(), "message": text[:200]},
                      path=text_log_path())
            return {"ok": True, "sid": "", "to": number, "via": "phone",
                    "pretty": pretty_number(number), "text": text,
                    "status": "sent", "number": ""}
        try:
            result = self._twilio("POST", "/Messages.json", {
                "To": number,
                "From": str(cfg.get(NUMBER) or ""),
                "Body": text,
            }, cfg)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        with self._lock:
            self._text_times.append(time.time())
        sid = str(result.get("sid") or "")
        self._log({"event": "outbound_text", "sid": sid, "via": "twilio",
                   "from": str(cfg.get(NUMBER) or ""), "to": number,
                   "name": self.contact_name(number),
                   "status": str(result.get("status") or "queued"),
                   "ts": time.time(), "message": text[:200]}, path=text_log_path())
        return {"ok": True, "sid": sid, "to": number, "via": "twilio",
                "pretty": pretty_number(number), "text": text,
                "status": str(result.get("status") or "queued"),
                "number": str(cfg.get(NUMBER) or "")}

    def hangup(self, sid: str = "") -> dict:
        target = str(sid or "").strip()
        if not target:
            active = self.active_calls()
            if not active:
                return {"ok": False, "error": "no call is active"}
            target = active[-1]["sid"]
        try:
            self._twilio("POST", f"/Calls/{urllib.parse.quote(target)}.json",
                         {"Status": "completed"})
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        with self._lock:
            session = self._sessions.get(target)
            if session is not None:
                session["status"] = "completed"
        return {"ok": True, "sid": target}

    # -- outbound greeting / voicemail ----------------------------------

    def outbound_twiml(self, sid: str, caller: str, clip_key: str = "") -> str:
        cfg = load_config()
        if not configured(cfg):
            return self._hangup_twiml("This phone line is not set up yet. Goodbye.")
        session = self._session(sid, caller, "out")
        greeting = self._greeting(session)
        message = self.clip_text(clip_key) if clip_key else ""
        intro = greeting
        if message:
            intro = f"{greeting} {message}"
        if not session["history"]:
            session["history"].append({"role": "assistant", "content": intro[:1200]})
        lead = self._speak(greeting)
        if message:
            key = self.ensure_clip(message)
            if key:
                lead += f"<Play>{_escape(audio_url(key))}</Play>"
            else:
                lead += f'<Say voice="man">{_escape(message)}</Say>'
        return xml_response(self._gather(session, lead))

    def voicemail_twiml(self, sid: str, params: dict) -> str:
        recording_sid = str(params.get("RecordingSid") or "")
        duration = str(params.get("RecordingDuration") or "")
        session = self._session(sid, str(params.get("From") or ""), "in")
        session["status"] = "voicemail"
        session["recording"] = recording_sid
        caller = session.get("from") or str(params.get("From") or "")
        name = self.contact_name(caller)
        self._log({"event": "voicemail", "sid": session["sid"],
                   "from": caller, "to": str(params.get("To") or ""),
                   "name": name, "turns": session["turns"],
                   "duration": duration, "recording": recording_sid,
                   "status": "voicemail", "ts": time.time(),
                   "last_text": session.get("last_text", "")})
        label = name or pretty_number(caller) or "a caller"
        self._announce(f"Voicemail from {label} ({duration or '?'} s). "
                       "Listen on the Phone page.")
        return xml_response('<Say voice="man">Thanks. Goodbye.</Say><Hangup/>')

    def call_status(self, params: dict) -> None:
        sid = str(params.get("CallSid") or "")
        if not valid_session_id(sid):
            return
        status = str(params.get("CallStatus") or "")
        caller = str(params.get("From") or "")
        called = str(params.get("To") or "")
        direction = "out" if str(params.get("Direction") or "").startswith("out") else "in"
        session = self._sessions.get(sid)
        if session is None:
            session = self._session(sid, caller if direction == "in" else called,
                                    direction)
        was_voicemail = (bool(session.get("recording"))
                         or session.get("status") == "voicemail")
        if status:
            session["status"] = status
        if status in ("completed", "busy", "failed", "no-answer", "canceled"):
            entry = {
                "event": "call", "sid": sid,
                "from": caller, "to": called, "direction": direction,
                "name": self.contact_name(caller if direction == "in" else called),
                "turns": session.get("turns", 0),
                "duration": str(params.get("CallDuration") or ""),
                "status": status, "ts": time.time(),
                "last_text": session.get("last_text", ""),
                "recording": session.get("recording", ""),
            }
            self._log(entry)
            if (status in ("completed", "no-answer", "busy", "failed", "canceled")
                    and not was_voicemail):
                label = entry["name"] or pretty_number(caller if direction == "in" else called) or "a caller"
                direction_word = "called" if direction == "in" else "was called"
                detail = f" ({entry['duration']} s)" if entry["duration"] else ""
                self._announce(f"Phone: {label} {direction_word}{detail}.")
            with self._lock:
                self._sessions.pop(sid, None)

    # -- log and chat ---------------------------------------------------

    def _log(self, entry: dict, path: Path | None = None) -> None:
        entry = dict(entry)
        entry.setdefault("ts", time.time())
        try:
            path = path or log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            os.chmod(path, 0o600)
        except OSError as exc:
            print(f"[phone] call log failed: {exc}", flush=True)

    def _announce(self, text: str) -> None:
        app = self.app
        if app is None:
            print(f"[phone] {text}", flush=True)
            return
        try:
            def show():
                try:
                    app._display("Phone", text, system=True)
                except Exception as exc:
                    print(f"[phone] chat note failed: {exc}", flush=True)
            after = getattr(app, "_after", None)
            if callable(after):
                after(0, show)
            else:
                show()
        except Exception as exc:
            print(f"[phone] announce failed: {exc}", flush=True)

    # -- the phone book -------------------------------------------------

    def vcard(self) -> str:
        cfg = load_config()
        number = str(cfg.get(NUMBER) or "")
        if not number:
            return ""
        name = "Adam — Sepian"
        return "\r\n".join([
            "BEGIN:VCARD", "VERSION:3.0", f"FN:{name}", f"ORG:Sepian",
            f"TEL;TYPE=CELL,VOICE:{number}",
            "NOTE:Adam's telephone line. Call to talk with Adam.",
            "END:VCARD", "",
        ])


# Module-level convenience for the plugin and setup script.
_DEFAULT: PhoneBridge | None = None


def default_bridge() -> PhoneBridge:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = PhoneBridge()
    return _DEFAULT
