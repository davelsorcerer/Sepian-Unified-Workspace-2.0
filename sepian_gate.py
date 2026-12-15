#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A password-gated Sepian: settings and files behind one password.

Everything that matters happens on the server, so the password is never in
the page and a visitor cannot read it out of the source:

    python3 sepian_gate.py                  # http://127.0.0.1:8788
    python3 sepian_gate.py --port 9000      # another port
    python3 sepian_gate.py --files ~/Docs   # the one folder Files may show
    python3 sepian_gate.py --set-password   # choose a new password
    python3 sepian_gate.py --secure-cookie  # behind HTTPS only (tunnel/domain)

The password is kept as a salted PBKDF2 hash in
`~/.config/sepian-gate/password`; on the first run one is generated and
written in clear once to `~/.config/sepian-gate/initial-password.txt` so it
can be read off this computer — delete that file after copying it out.
Settings live in `~/.config/sepian-gate/settings.json`, files are read-only
from the one folder `--files` names, and no other path is reachable.

Only the standard library is used, so it runs with any `python3` on the box.
"""

import argparse
import hashlib
import hmac
import html
import json
import mimetypes
import os
import secrets
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_DIR = Path(os.environ.get("SEPIAN_GATE_HOME",
                                 "~/.config/sepian-gate")).expanduser()
PASSWORD_FILE = CONFIG_DIR / "password"
INITIAL_PASSWORD_FILE = CONFIG_DIR / "initial-password.txt"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
DEFAULT_FILE_ROOT = PROJECT_ROOT / "gate_files"

COOKIE_NAME = "sepian_gate"
SESSION_SECONDS = 8 * 3600
PBKDF2_ROUNDS = 240_000
MAX_FORM_BYTES = 64 * 1024
MAX_INLINE_BYTES = 8 * 1024 * 1024
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 60

SETTING_FIELDS = [
    ("assistant_name", "Assistant name"),
    ("model", "Chat model"),
    ("server_url", "Model server URL"),
    ("supervisor_model", "Supervisor model"),
    ("wake_word", "Wake word"),
    ("voice", "Voice"),
    ("notes", "Notes"),
]

DEFAULT_SETTINGS = {
    "assistant_name": "Sepian",
    "model": "",
    "server_url": "",
    "supervisor_model": "",
    "wake_word": "sepian",
    "voice": "edge",
    "notes": "",
}

TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json",
    ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".py", ".js", ".mjs", ".ts", ".css", ".html", ".htm", ".xml", ".svg",
    ".sh", ".bash", ".sql", ".php", ".rb", ".go", ".rs", ".c", ".h", ".cpp",
}

NO_AUTH = False
SECURE_COOKIE = False
FILE_ROOT = DEFAULT_FILE_ROOT
SESSIONS = {}
SESSIONS_LOCK = threading.Lock()
LOGIN_STATE = {}
LOGIN_LOCK = threading.Lock()

CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; background: #0b0e16; color: #e9ecf5;
       font: 16px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
a { color: #8fc8ff; }
h1 { font-size: 1.55rem; margin: 0; }
h2 { font-size: 1.1rem; margin: 0 0 .8rem; }
p.sub { color: #8b93aa; margin: .15rem 0 0; font-size: .9rem; }
.wrap { width: min(58rem, 92vw); margin: 0 auto; padding: 2.4rem 0 4rem; }
.gate { min-height: 100vh; display: grid; place-items: center; padding: 1.5rem; }
.top { display: flex; align-items: center; gap: 1rem; flex-wrap: wrap;
       margin-bottom: 1.8rem; }
nav { margin-left: auto; display: flex; gap: .5rem; align-items: center; }
.btn { display: inline-block; padding: .5rem .9rem; font: inherit; font-size: .92rem;
       color: inherit; text-decoration: none; cursor: pointer; background: #161c2c;
       border: 1px solid #2b3350; border-radius: .55rem; }
.btn:hover { border-color: #4a5a8f; }
.btn.ghost { background: transparent; }
.card { background: #121728; border: 1px solid #222a42; border-radius: .9rem;
        padding: 1.25rem 1.35rem; }
.cards { display: grid; gap: 1rem; grid-template-columns: repeat(auto-fit, minmax(16rem, 1fr)); }
.field { margin-bottom: 1rem; }
label { display: block; font-weight: 600; font-size: .85rem; letter-spacing: .02em;
        color: #b9c2da; margin: 0 0 .3rem; }
input[type=text], input[type=password], textarea {
  width: 100%; padding: .6rem .7rem; font: inherit; color: inherit; background: #0d1220;
  border: 1px solid #2a3350; border-radius: .5rem; }
input:focus, textarea:focus { outline: 2px solid #5f8dff; outline-offset: 1px; }
textarea { min-height: 6rem; resize: vertical; }
table { width: 100%; border-collapse: collapse; font-size: .94rem; }
th, td { text-align: left; padding: .5rem .4rem; border-bottom: 1px solid #1e2438; }
th { color: #8b93aa; font-weight: 600; font-size: .78rem; text-transform: uppercase;
     letter-spacing: .06em; }
td.size, td.when { color: #8b93aa; white-space: nowrap; font-size: .88rem; }
.crumbs { display: flex; gap: .35rem; flex-wrap: wrap; margin: 0 0 1rem;
          font-size: .9rem; color: #8b93aa; }
.err { color: #ff9aa8; font-weight: 600; }
.ok { color: #7ee0a8; font-weight: 600; }
.muted { color: #8b93aa; }
pre { white-space: pre-wrap; word-break: break-word; background: #0a0e18;
      border: 1px solid #1e2438; border-radius: .6rem; padding: 1rem; overflow: auto; }
code { color: #c9d3f5; }
"""


# ---------------------------------------------------------------------------
# Password and settings storage
# ---------------------------------------------------------------------------

def _hash_password(password, rounds=PBKDF2_ROUNDS):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return "pbkdf2_sha256$%d$%s$%s" % (rounds, salt.hex(), digest.hex())


def _write_password(password):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    PASSWORD_FILE.write_text(_hash_password(password) + "\n", encoding="utf-8")
    os.chmod(PASSWORD_FILE, 0o600)


def password_ok(candidate):
    """Check a login against the stored hash, in constant time."""
    try:
        raw = PASSWORD_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    parts = raw.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        rounds = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected = bytes.fromhex(parts[3])
    except ValueError:
        return False
    got = hashlib.pbkdf2_hmac("sha256", str(candidate).encode("utf-8"), salt, rounds)
    return hmac.compare_digest(got, expected)


def ensure_password():
    """Make a password on first run and leave it readable on this box only."""
    if PASSWORD_FILE.exists():
        return
    password = secrets.token_urlsafe(9)
    _write_password(password)
    try:
        INITIAL_PASSWORD_FILE.write_text(password + "\n", encoding="utf-8")
        os.chmod(INITIAL_PASSWORD_FILE, 0o600)
    except OSError:
        pass
    print(f"[gate] a password was generated; read it once from "
          f"{INITIAL_PASSWORD_FILE} and delete that file", flush=True)


def load_settings():
    data = dict(DEFAULT_SETTINGS)
    try:
        stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if isinstance(stored, dict):
        for key in DEFAULT_SETTINGS:
            if isinstance(stored.get(key), str):
                data[key] = stored[key]
    return data


def save_settings(values):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    cleaned = {}
    for key, _label in SETTING_FIELDS:
        text = str(values.get(key, ""))
        text = "".join(ch for ch in text if ch in "\n\t" or ch >= " ").strip()
        cleaned[key] = text[:4000]
    SETTINGS_FILE.write_text(json.dumps(cleaned, indent=2) + "\n", encoding="utf-8")
    os.chmod(SETTINGS_FILE, 0o600)
    return cleaned


# ---------------------------------------------------------------------------
# Sessions and login throttling
# ---------------------------------------------------------------------------

def new_session():
    token = secrets.token_urlsafe(32)
    with SESSIONS_LOCK:
        SESSIONS[token] = time.time() + SESSION_SECONDS
    return token


def session_valid(token):
    if not token:
        return False
    with SESSIONS_LOCK:
        expiry = SESSIONS.get(token)
        if expiry is None:
            return False
        if expiry < time.time():
            SESSIONS.pop(token, None)
            return False
    return True


def drop_session(token):
    with SESSIONS_LOCK:
        SESSIONS.pop(token or "", None)


def login_blocked(client):
    """Seconds left on a lockout after repeated wrong passwords."""
    now = time.time()
    with LOGIN_LOCK:
        fails, until = LOGIN_STATE.get(client, (0, 0.0))
    if until > now:
        return int(until - now) + 1
    return 0


def note_failure(client):
    now = time.time()
    with LOGIN_LOCK:
        fails, until = LOGIN_STATE.get(client, (0, 0.0))
        if until and until <= now:
            fails, until = 0, 0.0
        fails += 1
        if fails >= LOGIN_MAX_FAILS:
            LOGIN_STATE[client] = (0, now + LOGIN_LOCK_SECONDS)
        else:
            LOGIN_STATE[client] = (fails, 0.0)


def clear_failures(client):
    with LOGIN_LOCK:
        LOGIN_STATE.pop(client, None)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

class OutsideRoot(Exception):
    """A requested path is not inside the folder Files may show."""


def file_root():
    FILE_ROOT.mkdir(parents=True, exist_ok=True)
    return FILE_ROOT.resolve()


def safe_path(relative):
    root = file_root()
    text = unquote(str(relative or "")).strip().lstrip("/")
    try:
        target = (root / text).resolve(strict=False) if text else root
    except (OSError, RuntimeError, ValueError) as exc:
        raise OutsideRoot from exc
    if target != root and root not in target.parents:
        raise OutsideRoot
    return target


def human_size(size):
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return ""


def human_when(stamp):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(stamp)))
    except (TypeError, ValueError, OSError):
        return ""


def listing(folder):
    root = file_root()
    entries = []
    truncated = False
    try:
        with os.scandir(folder) as scanner:
            for entry in scanner:
                try:
                    real = Path(entry.path).resolve(strict=True)
                    if real != root and root not in real.parents:
                        continue
                    is_dir = real.is_dir()
                    if not (is_dir or real.is_file()):
                        continue
                    stat = real.stat()
                except (OSError, RuntimeError, ValueError):
                    continue
                entries.append({
                    "name": entry.name,
                    "rel": str(Path(entry.path).relative_to(root))
                           .replace(os.sep, "/"),
                    "dir": is_dir,
                    "size": 0 if is_dir else stat.st_size,
                    "modified": stat.st_mtime,
                })
                if len(entries) >= 2000:
                    truncated = True
                    break
    except OSError:
        entries = []
    entries.sort(key=lambda item: (not item["dir"], item["name"].casefold()))
    return entries, truncated


def crumbs_for(folder):
    root = file_root()
    trail = [("Files", "")]
    try:
        relative = folder.relative_to(root)
    except ValueError:
        return trail
    current = []
    for part in relative.parts:
        current.append(part)
        trail.append((part, quote("/".join(current), safe="/")))
    return trail


def is_text_file(path):
    return path.suffix.lower() in TEXT_SUFFIXES


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def esc(value):
    return html.escape(str(value), quote=True)


def page(title, body, nav=""):
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<meta name=\"robots\" content=\"noindex, nofollow\">\n"
        f"<title>{esc(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n"
        f"{body}\n</body>\n</html>\n"
    )


def login_page(error="", locked=0):
    note = ""
    if locked:
        note = (f'<p class="err">Too many wrong passwords. Try again in '
                f'{locked} seconds.</p>')
    elif error:
        note = '<p class="err">That password did not match.</p>'
    body = f"""
<div class="gate">
  <div class="card">
    <h1>Sepian</h1>
    <p class="sub">This console is gated. Settings and files need the password.</p>
    {note}
    <form method="post" action="/login" autocomplete="off">
      <div class="field" style="margin-top:1rem">
        <label for="pw">Password</label>
        <input id="pw" name="password" type="password" autocomplete="current-password"
               autocapitalize="none" autocorrect="off" spellcheck="false" autofocus
               {"disabled" if locked else ""}>
      </div>
      <button class="btn" type="submit" {"disabled" if locked else ""}>Unlock</button>
    </form>
  </div>
</div>"""
    return page("Sepian — password required", body)


def console_page(settings):
    files_root = file_root()
    try:
        count = sum(1 for _ in os.scandir(files_root))
    except OSError:
        count = 0
    summary = settings.get("model") or "not set"
    src = settings.get("server_url") or "not set"
    body = f"""
<div class="wrap">
  <header class="top">
    <div>
      <h1>{esc(settings.get("assistant_name") or "Sepian")}</h1>
      <p class="sub">Gated console · signed in</p>
    </div>
    <nav>
      <a class="btn" href="/settings">Settings</a>
      <a class="btn" href="/files">Files</a>
      <form method="post" action="/logout" style="margin:0">
        <button class="btn ghost" type="submit">Sign out</button>
      </form>
    </nav>
  </header>
  <div class="cards">
    <section class="card">
      <h2>Settings</h2>
      <p class="muted">Model: <code>{esc(summary)}</code><br>
         Server: <code>{esc(src)}</code></p>
      <a class="btn" href="/settings">Open settings</a>
    </section>
    <section class="card">
      <h2>Files</h2>
      <p class="muted">{count} item(s) in <code>{esc(str(files_root))}</code></p>
      <a class="btn" href="/files">Open files</a>
    </section>
  </div>
</div>"""
    return page("Sepian — gated console", body)


def settings_page(settings, saved=False, error=""):
    fields = []
    for key, label in SETTING_FIELDS:
        value = settings.get(key, "")
        rows = 4 if key == "notes" else 2
        if key == "notes":
            control = (f'<textarea id="{key}" name="{key}" rows="4">'
                       f'{esc(value)}</textarea>')
        else:
            control = (f'<input id="{key}" name="{key}" type="text" '
                       f'value="{esc(value)}">')
        fields.append(f'<div class="field"><label for="{key}">{esc(label)}</label>'
                      f'{control}</div>')
    note = '<p class="ok">Saved.</p>' if saved else ""
    if error:
        note = f'<p class="err">{esc(error)}</p>'
    body = f"""
<div class="wrap">
  <header class="top">
    <div>
      <h1>Settings</h1>
      <p class="sub">Saved on this computer, behind the password</p>
    </div>
    <nav><a class="btn" href="/">Console</a><a class="btn ghost" href="/files">Files</a></nav>
  </header>
  {note}
  <div class="card">
    <form method="post" action="/settings">
      {''.join(fields)}
      <button class="btn" type="submit">Save settings</button>
    </form>
  </div>
</div>"""
    return page("Sepian — settings", body)


def files_page(folder_relative, saved_note=""):
    try:
        folder = safe_path(folder_relative)
    except OutsideRoot:
        return None
    if not folder.exists() or not folder.is_dir():
        return None
    entries, truncated = listing(folder)
    trail = crumbs_for(folder)
    crumb_html = " / ".join(
        f'<a href="/files?p={esc(link)}">{esc(name)}</a>' if name != trail[-1][0]
        else f"<strong>{esc(name)}</strong>"
        for name, link in trail)
    rows = []
    if folder != file_root():
        parent = folder.parent.relative_to(file_root()).as_posix()
        rows.append(f'<tr><td><a href="/files?p={esc(quote(parent, safe="/"))}">'
                    f'&uarr; Parent folder</a></td><td class="size"></td>'
                    f'<td class="when"></td><td></td></tr>')
    for entry in entries:
        if entry["dir"]:
            link = f'<a href="/files?p={esc(quote(entry["rel"], safe="/"))}">' \
                   f'{esc(entry["name"])}/</a>'
            size = "folder"
            actions = ""
        else:
            href = "/files/raw?p=" + esc(quote(entry["rel"], safe="/"))
            link = f'<a href="{href}" target="_blank" rel="noopener">' \
                   f'{esc(entry["name"])}</a>'
            size = human_size(entry["size"])
            actions = (f'<a href="{href}&amp;dl=1">download</a>')
        rows.append(f'<tr><td>{link}</td><td class="size">{size}</td>'
                    f'<td class="when">{human_when(entry["modified"])}</td>'
                    f'<td>{actions}</td></tr>')
    if not rows:
        rows.append('<tr><td class="muted" colspan="4">This folder is empty.</td></tr>')
    body = f"""
<div class="wrap">
  <header class="top">
    <div>
      <h1>Files</h1>
      <p class="sub">Read-only · {esc(str(file_root()))}</p>
    </div>
    <nav><a class="btn" href="/">Console</a><a class="btn ghost" href="/settings">Settings</a></nav>
  </header>
  <div class="crumbs">{crumb_html}</div>
  <div class="card">
    <table>
      <thead><tr><th>Name</th><th>Size</th><th>Modified</th><th></th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </div>
  {f'<p class="muted">Showing the first 2000 entries.</p>' if truncated else ''}
</div>"""
    return page("Sepian — files", body)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class GateHandler(BaseHTTPRequestHandler):
    server_version = "SepianGate/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # -- plumbing ----------------------------------------------------------

    def log_message(self, fmt, *args):
        sys.stderr.write("%s [gate] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                             fmt % args))

    def send_body(self, status, body, ctype="text/html; charset=utf-8",
                  headers=None, cookie=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def redirect(self, location, cookie=None):
        self.send_body(303, "", "text/plain; charset=utf-8",
                       headers={"Location": location}, cookie=cookie)

    def token(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return ""
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else ""

    def authed(self):
        return NO_AUTH or session_valid(self.token())

    def session_cookie(self, token):
        parts = [f"{COOKIE_NAME}={token}", "Path=/", "HttpOnly",
                 "SameSite=Strict", f"Max-Age={SESSION_SECONDS}"]
        if SECURE_COOKIE:
            parts.append("Secure")
        return "; ".join(parts)

    def clear_cookie(self):
        return f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"

    def client_id(self):
        return self.client_address[0] if self.client_address else "?"

    def same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlparse(origin).netloc == self.headers.get("Host", "")

    def form(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0 or length > MAX_FORM_BYTES:
            return {}
        raw = self.rfile.read(length).decode("utf-8", "replace")
        parsed = parse_qs(raw, keep_blank_values=True)
        return {key: values[0] for key, values in parsed.items() if values}

    def gate(self):
        """Send the sign-in page unless this request carries a session."""
        if self.authed():
            return True
        self.send_body(401, login_page(locked=login_blocked(self.client_id())))
        return False

    # -- routes ------------------------------------------------------------

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/healthz":
            return self.send_body(200, "ok\n", "text/plain; charset=utf-8")
        if path == "/favicon.ico":
            return self.send_body(204, b"", "image/x-icon")

        if path == "/login":
            if self.authed():
                return self.redirect("/")
            return self.send_body(200, login_page())

        if not self.gate():
            return

        if path == "/":
            return self.send_body(200, console_page(load_settings()))

        if path == "/settings":
            saved = query.get("saved", [""])[0] == "1"
            return self.send_body(200, settings_page(load_settings(), saved=saved))

        if path == "/files":
            page_html = files_page(query.get("p", [""])[0])
            if page_html is None:
                return self.send_body(404, page("Sepian — not found",
                                                '<div class="wrap"><p class="err">'
                                                'That folder is not available.</p>'
                                                '<p><a class="btn" href="/files">'
                                                'Back to files</a></p></div>'))
            return self.send_body(200, page_html)

        if path == "/files/raw":
            return self.send_file(query.get("p", [""])[0],
                                  download=query.get("dl", [""])[0] == "1")

        return self.send_body(404, page("Sepian — not found",
                                        '<div class="wrap"><p class="err">'
                                        'Not found.</p></div>'))

    def send_file(self, relative, download=False):
        try:
            target = safe_path(relative)
        except OutsideRoot:
            return self.send_body(404, "Not found\n", "text/plain; charset=utf-8")
        if not target.is_file():
            return self.send_body(404, "Not found\n", "text/plain; charset=utf-8")
        try:
            size = target.stat().st_size
        except OSError:
            return self.send_body(500, "Could not read that file\n",
                                  "text/plain; charset=utf-8")
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if is_text_file(target):
            mime = "text/plain; charset=utf-8"
        if size > MAX_INLINE_BYTES:
            return self.send_body(413, "That file is too large to open here; "
                                       "use the download link.\n",
                                  "text/plain; charset=utf-8")
        try:
            data = target.read_bytes()
        except OSError:
            return self.send_body(500, "Could not read that file\n",
                                  "text/plain; charset=utf-8")
        disposition = "attachment" if download else "inline"
        name = target.name.replace('"', "")
        self.send_body(200, data, mime, headers={
            "Content-Disposition": f'{disposition}; filename="{name}"'})

    def do_POST(self):
        path = urlparse(self.path).path
        if not self.same_origin():
            return self.send_body(403, "Bad origin\n", "text/plain; charset=utf-8")

        if path == "/login":
            client = self.client_id()
            locked = login_blocked(client)
            if locked:
                return self.send_body(429, login_page(locked=locked))
            password = self.form().get("password", "")
            if password and password_ok(password):
                clear_failures(client)
                return self.redirect("/", cookie=self.session_cookie(new_session()))
            note_failure(client)
            time.sleep(0.35)
            return self.send_body(401, login_page(
                error="bad", locked=login_blocked(client)))

        if path == "/logout":
            drop_session(self.token())
            return self.redirect("/login", cookie=self.clear_cookie())

        if path == "/settings":
            if not self.gate():
                return
            values = self.form()
            missing = [key for key, _ in SETTING_FIELDS if key not in values]
            if missing:
                return self.send_body(400, settings_page(
                    load_settings(), error="Some fields were missing; nothing saved."))
            save_settings(values)
            return self.redirect("/settings?saved=1")

        return self.send_body(404, "Not found\n", "text/plain; charset=utf-8")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv=None):
    global NO_AUTH, SECURE_COOKIE, FILE_ROOT
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8788,
                        help="port to listen on (default 8788)")
    parser.add_argument("--files", default=str(DEFAULT_FILE_ROOT),
                        help="the one folder the Files page may show")
    parser.add_argument("--set-password", action="store_true",
                        help="choose a new password and exit")
    parser.add_argument("--secure-cookie", action="store_true",
                        help="mark the session cookie HTTPS-only (behind a domain)")
    parser.add_argument("--no-auth", action="store_true",
                        help="listen without a password (loopback only)")
    parser.add_argument("--pid-file", default="",
                        help="write the server pid here")
    args = parser.parse_args(argv)

    if args.set_password:
        import getpass
        first = getpass.getpass("New password: ")
        if len(first) < 8:
            print("Use at least 8 characters.", file=sys.stderr)
            return 2
        if first != getpass.getpass("Repeat it: "):
            print("The two passwords did not match.", file=sys.stderr)
            return 2
        _write_password(first)
        if INITIAL_PASSWORD_FILE.exists():
            INITIAL_PASSWORD_FILE.unlink()
        print(f"Password saved to {PASSWORD_FILE}")
        return 0

    if args.no_auth and args.host not in ("127.0.0.1", "localhost", "::1"):
        print("--no-auth is only allowed on loopback.", file=sys.stderr)
        return 2

    FILE_ROOT = Path(args.files).expanduser()
    NO_AUTH = bool(args.no_auth)
    SECURE_COOKIE = bool(args.secure_cookie)
    ensure_password()
    file_root()          # create the folder early so the first page is honest
    load_settings()

    server = ThreadingHTTPServer((args.host, args.port), GateHandler)
    server.daemon_threads = True
    url = f"http://{args.host}:{args.port}/"
    if args.pid_file:
        Path(args.pid_file).write_text(str(os.getpid()) + "\n", encoding="utf-8")
    print(f"[gate] Sepian console on {url} "
          f"(files: {file_root()}, password: "
          f"{'off' if NO_AUTH else PASSWORD_FILE})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
