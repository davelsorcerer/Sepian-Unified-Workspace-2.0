#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP + WebSocket front end for Sepian.

Run it instead of `sepianai.py` when you want the same assistant in a
browser: the assistant, its plugins, tools, memory and approvals are the
ones the Tk app uses — only the interface is different.

    ./venv/bin/python sepian_web.py                 # http://127.0.0.1:8765
    ./venv/bin/python sepian_web.py --host 0.0.0.0  # reachable on the LAN
    ./venv/bin/python sepian_web.py --no-auth       # loopback only

The first load needs the token: it is printed at startup, kept in
`~/sepian_server_mount/web_token`, and accepted as `?t=<token>` once (the
page then keeps it in a cookie). Every API call and the WebSocket need it.
"""

import argparse
import asyncio
import json
import mimetypes
import os
import re
import secrets
import signal
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

from aiohttp import ClientSession, ClientTimeout, DummyCookieJar, WSMsgType, web

import sepian_env
import homo_memory
from homo_media import MEDIA_KINDS, media_kind_for, media_mime_for
import homo_tunes
from house import get_house
from sepian_instances import close_instance, list_instances
from sepian_web_app import SepianWebApp
from sepian_web_browser import BrowseError, fetch_page, open_download

WEB_DIR = Path(__file__).resolve().parent / "web"
PROJECT_ROOT = Path(__file__).resolve().parent
TOKEN_FILE = Path(os.path.expanduser("~/sepian_server_mount/web_token"))
BROWSER_SESSION = web.AppKey("browser_session", ClientSession)
BROWSER_CHUNK = 64 * 1024


# ---------------------------------------------------------------------------
# HoMo File Roller
# ---------------------------------------------------------------------------

class FileAccessError(Exception):
    """A path is outside the browsable root or cannot be read."""


def _configured_file_root():
    """The one folder File Roller may browse.

    It is the user's home by default. SEPIAN_FILE_ROOT exists for tests and
    for an explicit single-folder deployment; it never widens browsing to
    the whole filesystem.
    """
    configured = os.environ.get("SEPIAN_FILE_ROOT", "").strip()
    for raw in (configured, "~"):
        if not raw:
            continue
        try:
            candidate = Path(os.path.expanduser(raw)).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if candidate.is_dir():
            return candidate
    return Path.home().resolve()


FILE_ROOT = _configured_file_root()
MAX_LIST_ENTRIES = 4000
MAX_TEXT_BYTES = 512 * 1024
MAX_SEARCH_RESULTS = 200
SEARCH_SECONDS = 4.0
TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv",
    ".py", ".pyw", ".js", ".jsx", ".ts", ".tsx", ".css", ".scss",
    ".html", ".htm", ".xml", ".svg", ".json", ".jsonl", ".yaml",
    ".yml", ".toml", ".ini", ".cfg", ".conf", ".sh", ".bash",
    ".zsh", ".fish", ".sql", ".php", ".rb", ".go", ".rs", ".java",
    ".c", ".h", ".cpp", ".hpp", ".tex", ".env", ".gitignore",
    ".service", ".desktop", ".mjs", ".cjs", ".vue", ".svelte",
}
ARCHIVE_EXTENSIONS = {
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".tbz2", ".xz", ".txz",
    ".7z", ".rar", ".jar", ".war", ".deb", ".rpm", ".iso",
}
SEARCH_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "venv", ".venv",
    "__pycache__", ".cache", ".npm", ".nvm", ".bun", ".cargo",
    "snap", ".mozilla", ".config", ".local", ".ssh", ".gnupg",
}


def _file_root():
    try:
        return Path(FILE_ROOT).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return Path.home().resolve()


def _inside(root, path):
    return path == root or root in path.parents


def _safe_file_path(raw):
    """Resolve a requested path and keep it inside the File Roller root."""
    root = _file_root()
    value = str(raw or "").strip()
    if not value:
        value = str(root)
    elif value == "~" or value.startswith("~/"):
        value = os.path.expanduser(value)
    try:
        path = Path(value)
        if not path.is_absolute():
            path = root / path
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise FileAccessError("That file path is not valid.") from exc
    if not _inside(root, resolved):
        raise FileAccessError(
            "HoMo File Roller can only browse your home folder.")
    return resolved


def _mime_for(path):
    mime, _encoding = mimetypes.guess_type(path.name)
    return (mime or "application/octet-stream").lower()


def _kind_for(path, mime, is_dir=False):
    suffix = path.suffix.lower()
    if is_dir:
        return "folder"
    if suffix in ARCHIVE_EXTENSIONS:
        return "archive"
    if suffix == ".svg":
        return "text"
    media_kind = media_kind_for(path)
    if media_kind:
        return media_kind
    if path.name.lower().startswith(".env") or path.name in {
            ".bashrc", ".zshrc", ".profile", ".gitignore", ".gitattributes",
            ".dockerignore", ".editorconfig", ".npmrc"}:
        return "text"
    if mime.startswith("image/"):
        return "image"
    if mime == "application/pdf" or suffix == ".pdf":
        return "pdf"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    if (suffix in TEXT_EXTENSIONS or mime.startswith("text/")
            or mime in {
                "application/json", "application/xml",
                "application/javascript", "application/x-javascript",
                "application/x-yaml", "application/x-sh",
                "application/sql", "application/x-httpd-php",
            }):
        return "text"
    return "file"


def _entry_info(path, is_dir=False, symlink=False, st=None):
    if st is None:
        st = path.stat()
    mime = "inode/directory" if is_dir else _mime_for(path)
    return {
        "name": path.name or "Home",
        "path": str(path),
        "is_dir": bool(is_dir),
        "kind": _kind_for(path, mime, is_dir),
        "size": 0 if is_dir else int(st.st_size),
        "modified": float(st.st_mtime),
        "mime": mime,
        "ext": path.suffix.lower(),
        "hidden": path.name.startswith("."),
        "symlink": bool(symlink),
    }


def _crumbs(root, path):
    crumbs = [{"name": "Home", "path": str(root)}]
    if path == root:
        return crumbs
    try:
        relative = path.relative_to(root)
    except ValueError:
        return crumbs
    current = root
    for part in relative.parts:
        current = current / part
        crumbs.append({"name": part, "path": str(current)})
    return crumbs


def _places(root):
    places = [("Home", root), ("Desktop", root / "Desktop"),
              ("Documents", root / "Documents"),
              ("Downloads", root / "Downloads"),
              ("Pictures", root / "Pictures"),
              ("Music", root / "Music"),
              ("Videos", root / "Videos")]
    try:
        project = PROJECT_ROOT.resolve()
    except (OSError, RuntimeError):
        project = None
    if project and project != root and _inside(root, project):
        places.append(("Sepian workspace", project))
    result = []
    seen = set()
    for name, candidate in places:
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved in seen or not resolved.is_dir() or not _inside(root, resolved):
            continue
        seen.add(resolved)
        result.append({"name": name, "path": str(resolved)})
    return result


def _list_directory(path, show_hidden):
    root = _file_root()
    if not path.exists():
        raise FileAccessError("That folder no longer exists.")
    if not path.is_dir():
        raise FileAccessError("That path is a file, not a folder.")

    entries = []
    truncated = False
    try:
        with os.scandir(path) as scanner:
            for entry in scanner:
                if not show_hidden and entry.name.startswith("."):
                    continue
                try:
                    original = Path(entry.path)
                    resolved = original.resolve(strict=True)
                    if not _inside(root, resolved):
                        continue
                    is_dir = resolved.is_dir()
                    if not (is_dir or resolved.is_file()):
                        continue
                    entries.append(_entry_info(
                        original, is_dir=is_dir,
                        symlink=entry.is_symlink(), st=resolved.stat()))
                except (OSError, RuntimeError, ValueError):
                    continue
                if len(entries) >= MAX_LIST_ENTRIES:
                    truncated = True
                    break
    except PermissionError as exc:
        raise FileAccessError("That folder cannot be read.") from exc
    except OSError as exc:
        raise FileAccessError("That folder could not be opened.") from exc

    entries.sort(key=lambda item: (not item["is_dir"], item["name"].casefold()))
    return {
        "path": str(path),
        "name": "Home" if path == root else path.name,
        "parent": "" if path == root else str(path.parent),
        "home": str(root),
        "hidden": bool(show_hidden),
        "crumbs": _crumbs(root, path),
        "places": _places(root),
        "entries": entries,
        "truncated": truncated,
    }


def _search_directory(start, query, show_hidden):
    root = _file_root()
    if not start.exists() or not start.is_dir():
        raise FileAccessError("Search needs a folder that exists.")
    needle = query.casefold()
    results = []
    truncated = False
    started = time.monotonic()

    for dirpath, dirnames, filenames in os.walk(start, followlinks=False):
        dirnames[:] = [
            name for name in dirnames
            if (show_hidden or not name.startswith("."))
            and name not in SEARCH_SKIP_DIRS
        ]
        dirnames.sort()
        for name in list(dirnames) + list(filenames):
            if not show_hidden and name.startswith("."):
                continue
            if needle not in name.casefold():
                continue
            try:
                original = Path(dirpath) / name
                resolved = original.resolve(strict=True)
                if not _inside(root, resolved):
                    continue
                is_dir = resolved.is_dir()
                if not (is_dir or resolved.is_file()):
                    continue
                results.append(_entry_info(
                    original, is_dir=is_dir,
                    symlink=original.is_symlink(), st=resolved.stat()))
            except (OSError, RuntimeError, ValueError):
                continue
            if len(results) >= MAX_SEARCH_RESULTS:
                truncated = True
                break
        if truncated:
            break
        if time.monotonic() - started >= SEARCH_SECONDS:
            truncated = True
            break

    results.sort(key=lambda item: (item["name"].casefold(), item["path"]))
    return {"results": results, "truncated": truncated}


def _raw_url(path, download=False):
    url = "/api/files/raw?path=" + quote(str(path), safe="")
    return url + ("&download=1" if download else "")


def _stream_url(path):
    return "/api/files/stream?path=" + quote(str(path), safe="")


HOMO_DOWNLOAD_FOLDER = ("Downloads", "HoMo Browser")
MAX_SAVED_DOWNLOAD_BYTES = 256 * 1024 * 1024


def _homo_download_folder():
    """The File Roller-visible folder for files downloaded by HoMo Browser."""
    root = _file_root()
    folder = root.joinpath(*HOMO_DOWNLOAD_FOLDER).resolve(strict=False)
    if not _inside(root, folder):
        raise FileAccessError(
            "HoMo Browser downloads must stay inside the File Roller home.")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _safe_saved_download_name(name):
    value = str(name or "download").replace("\\", "/").rsplit("/", 1)[-1]
    value = re.sub(r"[\x00-\x1f\x7f]+", "_", value).strip(" .")
    return (value[:160] or "download")


def _create_saved_download(name):
    """Create a collision-free download file without following symlinks."""
    folder = _homo_download_folder()
    safe = _safe_saved_download_name(name)
    stem = Path(safe).stem
    suffix = Path(safe).suffix
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    for index in range(1, 1000):
        candidate = folder / (
            safe if index == 1 else f"{stem} ({index}){suffix}")
        try:
            fd = os.open(candidate, flags, 0o600)
        except FileExistsError:
            continue
        return folder, candidate, fd
    raise FileAccessError("Could not choose a name for the saved download.")


def _looks_like_text(path):
    """Recognise an extensionless or unusual text file without guessing."""
    try:
        with path.open("rb") as handle:
            sample = handle.read(8192)
    except OSError:
        return False
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


MAX_BINARY_PREVIEW_BYTES = 2048


def _binary_hex_preview(path):
    """Return a bounded hex/ASCII preview for a non-text file."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_BINARY_PREVIEW_BYTES + 1)
    except OSError as exc:
        raise FileAccessError("That file could not be read.") from exc
    truncated = len(raw) > MAX_BINARY_PREVIEW_BYTES
    raw = raw[:MAX_BINARY_PREVIEW_BYTES]
    lines = []
    for offset in range(0, len(raw), 16):
        chunk = raw[offset:offset + 16]
        hex_part = " ".join(f"{byte:02x}" for byte in chunk)
        ascii_part = "".join(
            chr(byte) if 32 <= byte < 127 else "." for byte in chunk)
        lines.append(f"{offset:08x}  {hex_part:<47}  |{ascii_part}|")
    if truncated:
        lines.append("… preview truncated …")
    return "\n".join(lines), truncated


def _preview_file(path):
    if not path.exists():
        raise FileAccessError("That file no longer exists.")
    if not path.is_file():
        raise FileAccessError("That path is not a file.")
    st = path.stat()
    info = _entry_info(path, is_dir=False, st=st)
    info["raw_url"] = _raw_url(path)
    info["download_url"] = _raw_url(path, download=True)

    if info["kind"] == "file" and _looks_like_text(path):
        info["kind"] = "text"

    if info["kind"] == "text":
        try:
            with path.open("rb") as handle:
                raw = handle.read(MAX_TEXT_BYTES + 1)
        except OSError as exc:
            raise FileAccessError("That file could not be read.") from exc
        truncated = len(raw) > MAX_TEXT_BYTES
        raw = raw[:MAX_TEXT_BYTES]
        if b"\x00" in raw:
            info["kind"] = "binary"
            info["hex"], info["preview_truncated"] = _binary_hex_preview(path)
        else:
            info["text"] = raw.decode("utf-8", "replace")
            info["truncated"] = truncated
    elif info["kind"] in {"image", "pdf", "audio", "video"}:
        info["url"] = info["raw_url"]
        if info["kind"] in {"image", "audio", "video"}:
            info["stream_url"] = _stream_url(path)
    else:
        info["hex"], info["preview_truncated"] = _binary_hex_preview(path)
    return info


MAX_EDIT_BYTES = 4 * 1024 * 1024


def _save_text_file(path, text):
    """Atomically save text to an existing editable file."""
    if not path.exists():
        raise FileAccessError("That file does not exist.")
    if not path.is_file():
        raise FileAccessError("That path is not a file.")
    if "\x00" in text:
        raise FileAccessError("HoMo Coder cannot save binary contents.")
    kind = _kind_for(path, _mime_for(path))
    if kind != "text" and not (kind == "file" and _looks_like_text(path)):
        raise FileAccessError("HoMo Coder can only save text files.")
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise FileAccessError("That text could not be encoded as UTF-8.") from exc
    if len(raw) > MAX_EDIT_BYTES:
        raise FileAccessError(
            f"That file is larger than the {MAX_EDIT_BYTES // (1024 * 1024)} MB "
            "editor limit.")

    try:
        st = path.stat()
        mode = stat.S_IMODE(st.st_mode)
    except OSError as exc:
        raise FileAccessError("That file could not be inspected.") from exc

    tmp_name = ""
    fd = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=".homo-coder-", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
        tmp_name = ""
    except OSError as exc:
        raise FileAccessError("That file could not be saved.") from exc
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return {
        "path": str(path),
        "size": len(raw),
        "modified": path.stat().st_mtime,
    }


def _content_disposition(name, inline):
    fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", name) or "download"
    kind = "inline" if inline else "attachment"
    return (f'{kind}; filename="{fallback}"; '
            f"filename*=UTF-8''{quote(name, safe='')}")


def _raw_inline_ok(mime, suffix):
    if mime == "application/pdf":
        return True
    if mime.startswith("image/") and mime != "image/svg+xml":
        return True
    if suffix == ".svg":
        return False
    return mime.startswith("audio/") or mime.startswith("video/")


def _range_for(header, size):
    """Parse one HTTP byte range for HoMo Vision's media stream.

    Returns ``None`` when the request should receive the whole file,
    ``"invalid"`` for an unsatisfiable range, or ``(start, end)``. Multiple
    ranges are deliberately ignored (a full 200 response is valid) rather
    than trying to build a multipart body.
    """
    if not header:
        return None
    value = str(header).strip()
    if not value.lower().startswith("bytes="):
        return "invalid"
    spec = value[6:].strip()
    if not spec:
        return "invalid"
    if "," in spec:
        return None
    if "-" not in spec:
        return "invalid"
    left, right = spec.split("-", 1)
    left, right = left.strip(), right.strip()
    if not left and not right:
        return "invalid"
    try:
        if not left:
            suffix = int(right)
            if suffix <= 0 or size <= 0:
                return "invalid"
            start = max(0, size - suffix)
            end = size - 1
        else:
            start = int(left)
            if start < 0 or size <= 0 or start >= size:
                return "invalid"
            end = int(right) if right else size - 1
            if end < start:
                return "invalid"
            end = min(end, size - 1)
    except (TypeError, ValueError):
        return "invalid"
    return start, end



async def _stream_file(request, path, mime, filename=None):
    """Send a file with byte-range support, for media and cached tracks."""
    try:
        size = path.stat().st_size
    except OSError:
        return web.json_response(
            {"ok": False, "error": "That media file could not be read."},
            status=500)

    name = filename or path.name
    headers = {
        "Content-Type": mime or _mime_for(path),
        "Content-Disposition": _content_disposition(name, True),
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }

    if not size:
        headers["Content-Length"] = "0"
        return web.Response(status=200, headers=headers, body=b"")

    parsed = _range_for(request.headers.get("Range"), size)
    if parsed == "invalid":
        return web.Response(
            status=416,
            headers={
                "Content-Range": f"bytes */{size}",
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store",
            })

    if parsed:
        start, end = parsed
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    else:
        start, end = 0, size - 1
        status = 200
    headers["Content-Length"] = str(end - start + 1)

    try:
        handle = path.open("rb")
    except OSError:
        return web.json_response(
            {"ok": False, "error": "That media file could not be read."},
            status=500)

    response = web.StreamResponse(status=status, headers=headers)
    await response.prepare(request)
    remaining = end - start + 1
    try:
        handle.seek(start)
        while remaining > 0:
            chunk = await asyncio.to_thread(
                handle.read, min(BROWSER_CHUNK, remaining))
            if not chunk:
                break
            await response.write(chunk)
            remaining -= len(chunk)
        await response.write_eof()
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        handle.close()
    return response


# ---------------------------------------------------------------------------
# Event fan-out
# ---------------------------------------------------------------------------

class EventHub:
    """Publishes app events to every connected browser.

    The app runs on its own scheduler thread, so publishing hops onto the
    asyncio loop with `call_soon_threadsafe`. A slow client is dropped
    rather than allowed to grow an unbounded queue.
    """

    def __init__(self):
        self.loop = None
        self.clients = set()
        self._lock = threading.Lock()
        self._stopped = False
        self._close_cb = None

    def set_close_callback(self, cb):
        self._close_cb = cb

    def attach_loop(self, loop):
        self.loop = loop

    def register(self, queue):
        with self._lock:
            self.clients.add(queue)

    def unregister(self, queue):
        with self._lock:
            self.clients.discard(queue)

    def publish(self, event):
        loop = self.loop
        if loop is None or self._stopped:
            return
        try:
            payload = json.dumps(event, default=str)
        except Exception:
            return
        with self._lock:
            clients = list(self.clients)
        for queue in clients:
            def _put(q=queue, p=payload):
                if q.qsize() > 500:
                    return
                q.put_nowait(p)
            try:
                loop.call_soon_threadsafe(_put)
            except RuntimeError:
                pass

    def close(self):
        if self._stopped:
            return
        self._stopped = True
        callback = self._close_cb
        if callback is not None:
            try:
                callback()
            except Exception as e:
                print(f"[web] close callback failed: {e}", flush=True)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

def _token():
    env = os.environ.get("SEPIAN_WEB_TOKEN", "").strip()
    if env:
        return env
    try:
        if TOKEN_FILE.exists():
            saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if len(saved) >= 16:
                return saved
    except Exception:
        pass
    token = secrets.token_urlsafe(24)
    try:
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(token, encoding="utf-8")
        os.chmod(TOKEN_FILE, 0o600)
    except Exception as e:
        print(f"[web] could not save token: {e}", flush=True)
    return token


def build_app(app: SepianWebApp, hub: EventHub, token: str, allow_no_auth: bool):
    token_required = bool(token) and not allow_no_auth
    index_path = WEB_DIR / "index.html"
    homo_path = WEB_DIR / "homo.html"
    files_path = WEB_DIR / "files.html"
    vision_path = WEB_DIR / "vision.html"
    tunes_path = WEB_DIR / "tunes.html"
    memory_path = WEB_DIR / "memory.html"

    def authorized(request):
        if not token_required:
            return True
        supplied = (request.cookies.get("sepian_token")
                    or request.headers.get("X-Sepian-Token")
                    or request.query.get("t"))
        return bool(supplied) and secrets.compare_digest(supplied, token)

    def same_origin(request):
        """Refuse cross-site state changes (cookie auth needs this)."""
        origin = request.headers.get("Origin")
        if not origin:
            return True
        from urllib.parse import urlparse
        host = request.headers.get("Host", "")
        return urlparse(origin).netloc == host

    @web.middleware
    async def no_cross_site_writes(request, handler):
        """Reject cross-site state changes even on routes without a check."""
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("Origin")
            if origin is not None and not same_origin(request):
                return web.json_response(
                    {"ok": False, "error": "bad origin"}, status=403)
        return await handler(request)

    def guard(request):
        if not authorized(request):
            return web.json_response({"ok": False, "error": "unauthorized"},
                                     status=401)
        return None

    def camera_plugin():
        """The loaded camera plugin, or None when it is not configured."""
        manager = getattr(app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return None
        return manager.get_plugin("CameraVisionPlugin")

    def responsibilities_plugin():
        """The loaded responsibilities plugin, or None if it failed to load."""
        manager = getattr(app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return None
        return manager.get_plugin("ResponsibilitiesPlugin")

    def dream_journal_plugin():
        """The loaded dream-journal plugin, or None if it failed to load."""
        manager = getattr(app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return None
        return manager.get_plugin("DreamJournalPlugin")

    def token_page(status=401, error="", value=""):
        """Sign-in form, so a device that lost `?t=` can still get in."""
        from html import escape
        note = ("That token did not match — check for a missing or extra "
                "character." if error else "")
        return web.Response(
            status=status, content_type="text/html",
            text=f"""<!doctype html>
<html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Sepian — token required</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin:0; min-height:100vh; display:grid; place-items:center;
         background:#11131a; color:#e7e9f0;
         font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }}
  main {{ width:min(32rem,92vw); padding:1.5rem; }}
  h1 {{ font-size:1.35rem; margin:0 0 .5rem; }}
  p {{ margin:0 0 1rem; color:#a7abbd; }}
  label {{ display:block; font-weight:600; margin-bottom:.35rem; }}
  input {{ width:100%; box-sizing:border-box; padding:.7rem .8rem;
           font:inherit; color:inherit; background:#1b1e29;
           border:1px solid #333849; border-radius:.5rem; }}
  input:focus {{ outline:2px solid #7aa2ff; outline-offset:1px; }}
  button {{ margin-top:.9rem; width:100%; padding:.75rem 1rem; font:inherit;
            font-weight:600; color:#0b0d12; background:#7aa2ff; border:0;
            border-radius:.5rem; cursor:pointer; }}
  .err {{ color:#ff9a9a; font-weight:600; }}
  code {{ font-size:.9em; color:#c9d3f5; }}
</style>
<h1>Sepian needs the access token</h1>
<p>Paste it below — it is printed when the server starts and saved in
<code>~/sepian_server_mount/web_token</code>. You can paste the whole
<code>https://…?t=…</code> address too; the token is picked out of it.</p>
{f'<p class="err" role="alert">{escape(note)}</p>' if note else ''}
<form method=post action=/login>
  <label for=tok>Access token</label>
  <input id=tok name=token value="{escape(value)}" autocomplete=off
         autocapitalize=none autocorrect=off spellcheck=false autofocus>
  <button type=submit>Sign in</button>
</form>
</html>""")

    def page_response(path):
        """Always revalidate a page shell so versioned CSS/JS take effect."""
        resp = web.FileResponse(path)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    def index_response():
        return page_response(index_path)

    async def index(request):
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = index_response()
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return index_response()

    async def homo(request):
        """The HoMo Browser shell, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = page_response(homo_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return page_response(homo_path)

    async def coder(request):
        """The HoMo Coder shell, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = page_response(WEB_DIR / "coder.html")
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return page_response(WEB_DIR / "coder.html")

    async def vision(request):
        """The HoMo Vision media player, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = page_response(vision_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return page_response(vision_path)

    async def tunes(request):
        """The HoMo Tunes music player, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = page_response(tunes_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return page_response(tunes_path)

    async def memory_page(request):
        """HoMo Memory Optimizer, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = page_response(memory_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return page_response(memory_path)

    async def file_roller(request):
        """The HoMo File Roller shell, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = page_response(files_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return page_response(files_path)

    async def login(request):
        """Exchange a pasted token for the cookie (any device, any time)."""
        if not token_required:
            raise web.HTTPSeeOther("/")
        supplied = ""
        if request.method == "POST":
            data = await request.post()
            supplied = str(data.get("token") or "")
        else:
            supplied = str(request.query.get("t") or "")
        supplied = supplied.strip()
        if "?t=" in supplied:                      # they pasted the whole URL
            supplied = supplied.split("?t=", 1)[1]
        supplied = supplied.split("&", 1)[0].split("#", 1)[0].strip()
        if supplied and secrets.compare_digest(supplied, token):
            resp = web.HTTPSeeOther("/")
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            raise resp
        return token_page(403, "bad token", supplied)

    async def ws_handler(request):
        if not authorized(request):
            return web.Response(status=401)
        if not same_origin(request):
            return web.Response(status=403)
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        queue = asyncio.Queue()
        hub.register(queue)

        async def sender():
            while True:
                payload = await queue.get()
                if ws.closed:
                    return
                await ws.send_str(payload)

        sender_task = asyncio.ensure_future(sender())
        try:
            await ws.send_str(json.dumps(
                {"type": "state", "state": app.snapshot(),
                 "settings": app.settings_snapshot()}, default=str))
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                if data.get("type") == "action":
                    _dispatch(app, data.get("name"), data)
        except Exception as e:
            print(f"[web] ws closed: {e}", flush=True)
        finally:
            sender_task.cancel()
            hub.unregister(queue)
        return ws

    async def api_state(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(
            {"ok": True, "state": app.snapshot(),
             "settings": app.settings_snapshot()}, dumps=lambda o: json.dumps(o, default=str))

    async def api_responsibilities(request):
        """Read and update the ten responsibilities from the web toolbar."""
        bad = guard(request)
        if bad:
            return bad
        plugin = responsibilities_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "error": "ResponsibilitiesPlugin is not loaded"},
                status=503)
        if request.method == "GET":
            return web.json_response(plugin.web_state())
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"},
                                     status=400)
        action = str(data.get("action") or "")
        try:
            if action == "save":
                result = plugin.web_save(data.get("tasks"))
            elif action == "done":
                result = plugin.web_done(data.get("indices") or [])
            elif action == "wait":
                result = plugin.web_wait()
            else:
                return web.json_response(
                    {"ok": False, "error": f"unknown action: {action}"},
                    status=400)
        except Exception as exc:
            print(f"[web] responsibilities {action} failed: {exc}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)},
                                     status=500)
        return web.json_response(result)

    async def api_dream_journal(request):
        """Read the ignored-ambient status and save/prune its retention."""
        bad = guard(request)
        if bad:
            return bad
        plugin = dream_journal_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "error": "DreamJournalPlugin is not loaded"},
                status=503)
        if request.method == "GET":
            return web.json_response(plugin.web_state())
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"},
                                     status=400)
        action = str(data.get("action") or "")
        try:
            if action == "save":
                days = data.get("retention_days")
                if days is None:
                    days = data.get("days")
                result = plugin.web_save(days)
            elif action == "prune":
                result = plugin.web_prune()
            elif action == "dream":
                result = plugin.web_dream()
            elif action in ("dream_all", "dream-all"):
                result = plugin.web_dream_all()
            else:
                return web.json_response(
                    {"ok": False, "error": f"unknown action: {action}"},
                    status=400)
        except Exception as exc:
            print(f"[web] dream_journal {action} failed: {exc}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)},
                                     status=500)
        return web.json_response(result)

    async def api_dream_journal_image(request):
        """Serve only the newest dream image, never an arbitrary path."""
        bad = guard(request)
        if bad:
            return bad
        plugin = dream_journal_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "error": "DreamJournalPlugin is not loaded"},
                status=503)
        path = plugin.web_image_path()
        if not path:
            return web.json_response(
                {"ok": False, "error": "no dream image is available"},
                status=404)
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})

    async def api_camera_status(request):
        bad = guard(request)
        if bad:
            return bad
        plugin = camera_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "active": False,
                 "error": "CameraVisionPlugin is not loaded"}, status=503)
        return web.json_response({"ok": True, "active": plugin.preview_active()})

    async def api_camera_start(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        plugin = camera_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "error": "CameraVisionPlugin is not loaded"},
                status=503)
        result = await asyncio.to_thread(plugin.start_preview, False)
        return web.json_response(result)

    async def api_camera_stop(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        plugin = camera_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "error": "CameraVisionPlugin is not loaded"},
                status=503)
        result = await asyncio.to_thread(plugin.stop_preview)
        return web.json_response(result)

    async def api_camera_stream(request):
        """Same-origin MJPEG stream for the browser preview dialog."""
        bad = guard(request)
        if bad:
            return bad
        plugin = camera_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "error": "CameraVisionPlugin is not loaded"},
                status=503)
        if not plugin.preview_active():
            return web.json_response(
                {"ok": False, "error": "Camera preview is not active"},
                status=409)

        response = web.StreamResponse(headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        })
        response.content_type = "multipart/x-mixed-replace; boundary=frame"
        await response.prepare(request)
        try:
            while plugin.preview_active():
                frame = await asyncio.to_thread(plugin.preview_jpeg)
                if not frame:
                    await asyncio.sleep(0.08)
                    continue
                await response.write(
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(frame)).encode("ascii") + b"\r\n\r\n"
                    + frame + b"\r\n")
                await asyncio.sleep(0.04)
        except (asyncio.CancelledError, ConnectionResetError):
            pass
        finally:
            try:
                await response.write_eof()
            except Exception:
                pass
        return response

    async def api_memory(request):
        """Read memory pressure, or release Sepian-owned idle memory."""
        bad = guard(request)
        if bad:
            return bad
        if request.method == "GET":
            try:
                result = await asyncio.to_thread(homo_memory.snapshot, app)
            except Exception as exc:
                print(f"[web] memory snapshot failed: {exc}", flush=True)
                return web.json_response(
                    {"ok": False, "error": str(exc)}, status=500)
            return web.json_response(
                result, dumps=lambda value: json.dumps(value, default=str))
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"},
                                     status=400)
        action = str(data.get("action") or "").strip().lower()
        if action not in ("optimize", ""):
            return web.json_response(
                {"ok": False, "error": f"unknown action: {action}"},
                status=400)
        unload_models = bool(data.get("unload_models", True))
        try:
            result = await asyncio.to_thread(
                homo_memory.optimize, app, unload_models)
        except Exception as exc:
            print(f"[web] memory optimize failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=500)
        return web.json_response(
            result, dumps=lambda value: json.dumps(value, default=str))

    async def api_diagnostics(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "diagnostics": app.diagnostics()})

    async def api_face_asset(request):
        bad = guard(request)
        if bad:
            return bad
        assets = getattr(app, "face_assets", None)
        if not assets:
            return web.Response(status=404)
        try:
            width = int(request.query.get("w") or 0)
        except ValueError:
            width = 0
        data, mime = assets.asset_bytes(request.query.get("k"), width)
        if data is None:
            return web.Response(status=404)
        return web.Response(body=data, content_type=mime or "application/octet-stream")

    async def api_send(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        text = str(data.get("text") or "")
        app.root.after(0, app.submit_text, text)
        return web.json_response({"ok": True})

    async def api_action(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        result = _dispatch(app, data.get("name"), data)
        return web.json_response({"ok": True, "result": result})

    async def api_settings_get(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(
            {"ok": True, "settings": app.settings_snapshot()},
            dumps=lambda o: json.dumps(o, default=str))

    async def api_settings_post(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        return web.json_response(app.apply_settings(data.get("config") or {}))

    async def api_attach(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        name = request.query.get("name") or "upload.bin"
        data = await request.read()
        if len(data) > 25 * 1024 * 1024:
            return web.json_response({"ok": False, "error": "file too large"},
                                     status=413)
        result = app.attach_upload(name, data)
        return web.json_response(result)

    async def api_paste_image(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.attach_image_b64(data.get("data") or ""))

    async def api_attach_clear(request):
        bad = guard(request)
        if bad:
            return bad
        app.root.after(0, app._clear_pending_image)
        return web.json_response({"ok": True})

    async def api_tts(request):
        """One reply's audio, so the page can play it on its own device."""
        bad = guard(request)
        if bad:
            return bad
        getter = getattr(app, "web_tts_clip", None)
        data, mime = getter(request.query.get("k")) if getter else (None, None)
        if not data:
            return web.Response(status=404)
        return web.Response(body=data, content_type=mime or "audio/wav",
                            headers={"Cache-Control": "no-store"})

    async def api_clientlog(request):
        """One-line diagnostics from the page.

        A phone that cannot reach its microphone only shows a toast on that
        phone; this puts the reason in the server log as well.
        """
        bad = guard(request)
        if bad:
            return bad
        try:
            data = await request.json()
        except Exception:
            data = {}
        msg = str(data.get("msg") or "").strip()[:300]
        if msg:
            print(f"[WEB] client: {msg}", flush=True)
        return web.json_response({"ok": True})

    async def api_voice(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.read()
        if not data:
            return web.json_response({"ok": False, "error": "empty recording"},
                                     status=400)
        if len(data) > 12 * 1024 * 1024:
            return web.json_response({"ok": False, "error": "recording too large"},
                                     status=413)
        # A phone in continuous conversation mode sends utterance-sized
        # clips. Keep them ambient so the Conversation Supervisor decides
        # whether Adam was addressed, exactly like the host microphone in
        # conversation mode. The one-shot Talk button remains direct.
        mode = str(request.query.get("mode") or "").strip().lower()
        direct = mode != "conversation"
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None, app.transcribe_voice, data, direct)
        return web.json_response(result)

    async def api_approve(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        ok = app.resolve_approval(str(data.get("id") or ""),
                                  str(data.get("decision") or "deny"))
        return web.json_response({"ok": ok})

    async def api_pending(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "pending": app.pending_snapshot()},
                                 dumps=lambda o: json.dumps(o, default=str))

    async def api_pending_dev(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        res = app.decide_dev_pending(str(data.get("edit_id") or ""),
                                     str(data.get("decision") or "deny"))
        return web.json_response(res)

    async def api_pending_shell(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.clear_shell_pending())

    async def api_contacts(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(
            app.pick_contact(str(data.get("req") or ""),
                             data.get("index", 0)))

    async def api_confirm_call(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(
            app.confirm_call(str(data.get("req") or ""), bool(data.get("ok"))))

    async def api_terminal(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        return web.json_response(app.terminal_run(str(data.get("line") or "")))

    async def api_terminal_input(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.terminal_input(str(data.get("data") or "")))

    async def api_terminal_resize(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(
            app.terminal_resize(data.get("cols", 120), data.get("rows", 40)))

    async def api_terminal_stop(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.kill_terminal())

    async def api_setup(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "setup": {
            "url": app.cfg.get("server_url", ""),
            "server_type": app.cfg.get("server_type", "ollama"),
            "mic": app.cfg.get("mic_device", "default"),
            "mic_devices": app._mic_devices(),
            "types": ["ollama", "openai"],
        }})

    async def api_setup_test(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.setup_test(
            str(data.get("url") or ""), str(data.get("type") or "ollama")))

    async def api_setup_scan(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.setup_scan())

    async def api_setup_save(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.setup_apply(
            str(data.get("url") or ""), str(data.get("type") or "ollama"),
            str(data.get("mic") or "default")))

    async def api_setup_skip(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.setup_skip())

    async def api_boundary(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "boundary": app.boundary_snapshot()},
                                 dumps=lambda o: json.dumps(o, default=str))

    house = get_house()

    async def api_house(request):
        """Where Adam is and what his house looks like right now."""
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "house": house.snapshot()})

    async def api_house_move(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        result = house.move_to(str(data.get("room") or ""))
        return web.json_response(result)

    async def api_house_layout(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        return web.json_response(house.save_layout(data.get("rooms"), data.get("links")))

    async def api_house_file(request):
        """The floor plan and the room pictures, from house/ only."""
        bad = guard(request)
        if bad:
            return bad
        data, mime = house.image_bytes(request.query.get("name") or "")
        if data is None:
            return web.Response(status=404)
        return web.Response(body=data, content_type=mime,
                            headers={"Cache-Control": "no-cache"})

    async def api_files_list(request):
        bad = guard(request)
        if bad:
            return bad
        try:
            path = _safe_file_path(request.query.get("path"))
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        if not path.exists():
            return web.json_response(
                {"ok": False, "error": "That folder does not exist."}, status=404)
        if not path.is_dir():
            return web.json_response(
                {"ok": False, "error": "That path is a file, not a folder."},
                status=400)
        show_hidden = request.query.get("hidden") == "1"
        try:
            data = await asyncio.to_thread(_list_directory, path, show_hidden)
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            print(f"[web] file listing failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "That folder could not be listed."},
                status=500)
        return web.json_response(
            {"ok": True, **data}, headers={"Cache-Control": "no-store"})

    async def api_files_search(request):
        bad = guard(request)
        if bad:
            return bad
        query = str(request.query.get("q") or "").strip()
        if len(query) < 2:
            return web.json_response(
                {"ok": False, "error": "Type at least two characters to search."},
                status=400)
        if len(query) > 200:
            return web.json_response(
                {"ok": False, "error": "That search is too long."}, status=400)
        try:
            path = _safe_file_path(request.query.get("path"))
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        if not path.exists() or not path.is_dir():
            return web.json_response(
                {"ok": False, "error": "Search needs an existing folder."}, status=404)
        show_hidden = request.query.get("hidden") == "1"
        try:
            data = await asyncio.to_thread(
                _search_directory, path, query, show_hidden)
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            print(f"[web] file search failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "That folder could not be searched."},
                status=500)
        root = _file_root()
        return web.json_response(
            {"ok": True, "query": query, "path": str(path),
             "home": str(root), "crumbs": _crumbs(root, path),
             "places": _places(root), **data},
            headers={"Cache-Control": "no-store"})

    async def api_files_preview(request):
        bad = guard(request)
        if bad:
            return bad
        try:
            path = _safe_file_path(request.query.get("path"))
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        if not path.exists():
            return web.json_response(
                {"ok": False, "error": "That file does not exist."}, status=404)
        if path.is_dir():
            return web.json_response(
                {"ok": True, **_entry_info(path, is_dir=True, st=path.stat())},
                headers={"Cache-Control": "no-store"})
        try:
            data = await asyncio.to_thread(_preview_file, path)
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            print(f"[web] file preview failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "That file could not be previewed."},
                status=500)
        return web.json_response(
            {"ok": True, **data}, headers={"Cache-Control": "no-store"})

    async def api_files_write(request):
        """Save an edited text file without leaving the File Roller root."""
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response(
                {"ok": False, "error": "bad origin"}, status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "Invalid editor request."}, status=400)
        try:
            path = _safe_file_path(data.get("path"))
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        text = data.get("text")
        if not isinstance(text, str):
            return web.json_response(
                {"ok": False, "error": "The editor text is missing."}, status=400)
        try:
            result = await asyncio.to_thread(_save_text_file, path, text)
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            print(f"[web] file save failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "That file could not be saved."}, status=500)
        return web.json_response({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    async def api_files_raw(request):
        bad = guard(request)
        if bad:
            return bad
        try:
            path = _safe_file_path(request.query.get("path"))
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        if not path.exists():
            return web.json_response(
                {"ok": False, "error": "That file does not exist."}, status=404)
        if not path.is_file():
            return web.json_response(
                {"ok": False, "error": "That path is not a file."}, status=400)
        mime = _mime_for(path)
        download = request.query.get("download") == "1"
        inline = not download and _raw_inline_ok(mime, path.suffix.lower())
        headers = {
            "Content-Disposition": _content_disposition(path.name, inline),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        return web.FileResponse(path, headers=headers)

    async def api_files_stream(request):
        """Stream playable media with byte-range support for seeking."""
        bad = guard(request)
        if bad:
            return bad
        try:
            path = _safe_file_path(request.query.get("path"))
        except FileAccessError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        if not path.exists():
            return web.json_response(
                {"ok": False, "error": "That media file does not exist."},
                status=404)
        if not path.is_file():
            return web.json_response(
                {"ok": False, "error": "That path is not a media file."},
                status=400)
        kind = media_kind_for(path)
        if kind not in MEDIA_KINDS:
            return web.json_response(
                {"ok": False,
                 "error": "HoMo Vision only streams audio, video or images."},
                status=400)

        mime = media_mime_for(path) or _mime_for(path)
        return await _stream_file(request, path, mime)

    async def api_tunes_search(request):
        """Search YouTube (with an iTunes preview fallback) for HoMo Tunes."""
        bad = guard(request)
        if bad:
            return bad
        query = str(request.query.get("q") or "").strip()
        try:
            limit = max(1, min(12, int(request.query.get("limit", 8) or 8)))
        except (TypeError, ValueError):
            limit = 8
        try:
            data = await asyncio.to_thread(
                homo_tunes.search_tracks, query, limit)
        except homo_tunes.TunesError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=502)
        except Exception as exc:
            print(f"[web] tunes search failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "Could not search for that song."},
                status=502)
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def api_tunes_play(request):
        """Resolve a selected song and prepare a playable stream URL."""
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response(
                {"ok": False, "error": "bad origin"}, status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "Invalid music request."}, status=400)
        track = data.get("track") if isinstance(data, dict) else None
        if not isinstance(track, dict):
            track = data if isinstance(data, dict) else None
        if not isinstance(track, dict):
            return web.json_response(
                {"ok": False, "error": "A track is required."}, status=400)
        try:
            result = await asyncio.to_thread(
                homo_tunes.resolve_playback, track)
        except homo_tunes.TunesError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            print(f"[web] tunes play failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "That song could not be played."},
                status=502)

        if result.get("external"):
            stream = str(result.get("stream_url") or "")
        else:
            video_id = str(result.get("id") or track.get("id") or "")
            path = homo_tunes.cached_track_path(video_id)
            if path is None:
                return web.json_response(
                    {"ok": False, "error": "The downloaded track is missing."},
                    status=404)
            stream = "/api/tunes/stream?id=" + quote(video_id, safe="")
        payload = {key: value for key, value in result.items()
                   if key != "file" and value not in ("", None)}
        payload["stream_url"] = stream
        return web.json_response(
            {"ok": True, **payload}, headers={"Cache-Control": "no-store"})

    async def api_tunes_stream(request):
        """Serve a downloaded YouTube track with seeking support."""
        bad = guard(request)
        if bad:
            return bad
        path = homo_tunes.cached_track_path(request.query.get("id"))
        if path is None:
            return web.json_response(
                {"ok": False, "error": "That track is not downloaded."},
                status=404)
        return await _stream_file(request, path, "audio/mpeg")

    async def api_webbrowse(request):
        """Fetch a page for the browser panel's sandboxed compatibility view."""
        bad = guard(request)
        if bad:
            return bad
        if request.headers.get("X-Sepian-Browse") != "1":
            return web.json_response(
                {"ok": False, "error": "browser request required"}, status=403)
        if request.headers.get("Origin") and not same_origin(request):
            return web.json_response(
                {"ok": False, "error": "bad origin"}, status=403)
        session = request.app.get(BROWSER_SESSION)
        if session is None:
            return web.json_response(
                {"ok": False, "error": "browser is not ready"}, status=503)
        try:
            page = await fetch_page(
                session, str(request.query.get("url") or ""))
        except BrowseError as exc:
            message = str(exc)
            # A file is not a page. Use a non-502 status so reverse proxies do
            # not replace the useful client error with their own gateway page.
            status = 415 if "not a web page" in message.lower() else 502
            return web.json_response(
                {"ok": False, "error": message}, status=status)
        except Exception as exc:
            print(f"[web] browse failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "Could not load that page."}, status=502)
        return web.json_response(
            {"ok": True, **page}, headers={"Cache-Control": "no-store"})

    async def api_webbrowse_download(request):
        """Stream a public file through the browser's SSRF-safe fetch path."""
        bad = guard(request)
        if bad:
            return bad
        if request.headers.get("X-Sepian-Browse") != "1":
            return web.json_response(
                {"ok": False, "error": "browser request required"}, status=403)
        if request.headers.get("Origin") and not same_origin(request):
            return web.json_response(
                {"ok": False, "error": "bad origin"}, status=403)
        session = request.app.get(BROWSER_SESSION)
        if session is None:
            return web.json_response(
                {"ok": False, "error": "browser is not ready"}, status=503)
        prepared = False
        stream = None
        save = request.query.get("save") == "1"
        saved_folder = None
        saved_path = None
        saved_file = None
        saved_bytes = 0
        try:
            async with open_download(
                    session, str(request.query.get("url") or "")) as download:
                upstream, _final_url, filename, content_type = download
                headers = {
                    "Content-Type": content_type,
                    "Content-Disposition": _content_disposition(filename, False),
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                }
                if save:
                    fd = None
                    try:
                        saved_folder, saved_path, fd = _create_saved_download(
                            filename)
                        saved_file = os.fdopen(fd, "wb")
                    except (FileAccessError, OSError) as exc:
                        if fd is not None:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                        if saved_path is not None:
                            try:
                                saved_path.unlink()
                            except OSError:
                                pass
                        print(f"[web] could not save download: {exc}", flush=True)
                        return web.json_response(
                            {"ok": False,
                             "error": "Could not prepare a HoMo download file."},
                            status=500)
                    headers["X-HoMo-Saved-Path"] = quote(
                        str(saved_path), safe="")
                    headers["X-HoMo-Saved-Folder"] = quote(
                        str(saved_folder), safe="")
                    headers["X-HoMo-Saved-Name"] = quote(
                        saved_path.name, safe="")
                length = upstream.headers.get("Content-Length")
                if (length and length.isdigit()
                        and not upstream.headers.get("Content-Encoding")):
                    headers["Content-Length"] = length
                stream = web.StreamResponse(headers=headers)
                if "Content-Length" in headers:
                    stream.content_length = int(headers["Content-Length"])
                await stream.prepare(request)
                prepared = True
                try:
                    async for chunk in upstream.content.iter_chunked(BROWSER_CHUNK):
                        if not chunk:
                            continue
                        if (saved_file is not None
                                and saved_bytes + len(chunk)
                                > MAX_SAVED_DOWNLOAD_BYTES):
                            raise BrowseError(
                                "That download is too large to save in HoMo "
                                "File Roller.")
                        await stream.write(chunk)
                        if saved_file is not None:
                            await asyncio.to_thread(saved_file.write, chunk)
                            saved_bytes += len(chunk)
                except ConnectionResetError:
                    return stream
                if saved_file is not None:
                    await asyncio.to_thread(saved_file.close)
                    saved_file = None
                await stream.write_eof()
                return stream
        except BrowseError as exc:
            if prepared:
                raise
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=502)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if prepared:
                raise
            print(f"[web] download failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False, "error": "Could not start that download."},
                status=502)
        finally:
            if saved_file is not None:
                try:
                    saved_file.close()
                except OSError:
                    pass
                saved_file = None
                if saved_path is not None:
                    try:
                        saved_path.unlink()
                    except OSError:
                        pass

    server = web.Application(
        client_max_size=32 * 1024 * 1024,
        middlewares=[no_cross_site_writes],
    )
    async def manifest(request):
        """Web app manifest, so a phone can install this as an app."""
        return web.Response(
            body=(WEB_DIR / "manifest.webmanifest").read_bytes(),
            content_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"})

    async def service_worker(request):
        """Served from the root so its scope covers the whole app."""
        return web.Response(
            body=(WEB_DIR / "sw.js").read_bytes(),
            content_type="text/javascript",
            headers={"Cache-Control": "no-cache",
                     "Service-Worker-Allowed": "/"})

    server.router.add_get("/", index)
    server.router.add_get("/homo", homo)
    server.router.add_get("/files", file_roller)
    server.router.add_get("/coder", coder)
    server.router.add_get("/vision", vision)
    server.router.add_get("/tunes", tunes)
    server.router.add_get("/memory", memory_page)
    server.router.add_get("/login", login)
    server.router.add_get("/manifest.webmanifest", manifest)
    server.router.add_get("/sw.js", service_worker)
    server.router.add_post("/login", login)
    server.router.add_static("/static", WEB_DIR, show_index=False)
    server.router.add_get("/ws", ws_handler)
    server.router.add_get("/api/state", api_state)
    server.router.add_get("/api/responsibilities", api_responsibilities)
    server.router.add_post("/api/responsibilities", api_responsibilities)
    server.router.add_get("/api/dream_journal", api_dream_journal)
    server.router.add_post("/api/dream_journal", api_dream_journal)
    server.router.add_get("/api/dream_journal/image", api_dream_journal_image)
    server.router.add_get("/api/camera/status", api_camera_status)
    server.router.add_get("/api/camera/stream", api_camera_stream)
    server.router.add_post("/api/camera/start", api_camera_start)
    server.router.add_post("/api/camera/stop", api_camera_stop)
    server.router.add_get("/api/diagnostics", api_diagnostics)
    server.router.add_get("/api/memory", api_memory)
    server.router.add_post("/api/memory", api_memory)
    server.router.add_get("/api/face/asset", api_face_asset)
    server.router.add_post("/api/send", api_send)
    server.router.add_post("/api/action", api_action)
    server.router.add_get("/api/settings", api_settings_get)
    server.router.add_post("/api/settings", api_settings_post)
    server.router.add_post("/api/attach", api_attach)
    server.router.add_post("/api/voice", api_voice)
    server.router.add_post("/api/clientlog", api_clientlog)
    server.router.add_get("/api/tts", api_tts)
    server.router.add_post("/api/paste-image", api_paste_image)
    server.router.add_post("/api/attach/clear", api_attach_clear)
    server.router.add_post("/api/approvals", api_approve)
    server.router.add_get("/api/pending", api_pending)
    server.router.add_post("/api/pending/dev", api_pending_dev)
    server.router.add_post("/api/pending/shell", api_pending_shell)
    server.router.add_post("/api/contacts", api_contacts)
    server.router.add_post("/api/confirm-call", api_confirm_call)
    server.router.add_post("/api/terminal", api_terminal)
    server.router.add_post("/api/terminal/input", api_terminal_input)
    server.router.add_post("/api/terminal/resize", api_terminal_resize)
    server.router.add_post("/api/terminal/stop", api_terminal_stop)
    server.router.add_get("/api/setup", api_setup)
    server.router.add_post("/api/setup/test", api_setup_test)
    server.router.add_post("/api/setup/scan", api_setup_scan)
    server.router.add_post("/api/setup/save", api_setup_save)
    server.router.add_post("/api/setup/skip", api_setup_skip)
    server.router.add_get("/api/boundary", api_boundary)
    server.router.add_get("/api/house", api_house)
    server.router.add_get("/api/house/file", api_house_file)
    server.router.add_post("/api/house/move", api_house_move)
    server.router.add_post("/api/house/layout", api_house_layout)
    server.router.add_get("/api/webbrowse", api_webbrowse)
    server.router.add_get("/api/webbrowse/download", api_webbrowse_download)
    server.router.add_get("/api/files", api_files_list)
    server.router.add_get("/api/files/search", api_files_search)
    server.router.add_get("/api/files/preview", api_files_preview)
    server.router.add_post("/api/files/write", api_files_write)
    server.router.add_get("/api/files/raw", api_files_raw)
    server.router.add_get("/api/files/stream", api_files_stream)
    server.router.add_get("/api/tunes/search", api_tunes_search)
    server.router.add_post("/api/tunes/play", api_tunes_play)
    server.router.add_get("/api/tunes/stream", api_tunes_stream)

    async def browser_startup(app):
        app[BROWSER_SESSION] = ClientSession(
            cookie_jar=DummyCookieJar(),
            trust_env=False,
            timeout=ClientTimeout(total=30),
        )

    async def browser_cleanup(app):
        session = app.get(BROWSER_SESSION)
        if session is not None:
            await session.close()

    server.on_startup.append(browser_startup)
    server.on_cleanup.append(browser_cleanup)
    return server


def _dispatch(app, name, data):
    """Run one named UI action through the app.

    Everything that touches app state goes through `root.after`, i.e. the
    single scheduler thread the app's own callbacks use, so it can never
    interleave with a running turn.
    """
    if name == "instances":
        return list_instances()
    if name == "close_instance":
        return close_instance(data.get("pid"), data.get("start_time"))
    if name == "reload_face":
        # Face art is scanned once at boot, so a new picture or animation
        # folder copied into sepianfacemood/ stays invisible until this
        # re-scan. It touches no turn state, so it runs inline and the
        # response can carry the counts for the toast.
        return app.reload_face_assets()
    simple = {
        "test_connection": "_test_connection",
        "test_model": "_test_model",
        "test_tts": "_test_tts_blocking",
        "test_mic": "_test_mic",
        "clear_chat": "clear_chat",
        "save_settings": "_save_settings_quick",
        "boundary": "_show_boundary",
        "pending": "_show_pending_approvals",
        "shell_quick_list": "_shell_quick_list",
        "video_listen": "_video_listen",
        "video_stop": "_video_stop_listening",
        "video_answer": "_video_answer_now",
        "video_decline": "_video_decline_now",
        "video_sync": "_video_sync_contacts",
        "video_call_contact": "_video_call_contact",
        "listen": "_start_voice",
        "interrupt": "_interrupt",
        "barge": "_toggle_barge_mode",
        "launch_eva": "_launch_eva",
        "restart": "_dev_restart",
        "quit": "_on_close",
        "pardon": "_pardon",
        "refresh_pending": "_refresh_pending_badge",
        "settings": "_show_settings",
        "ptt_down": "_ptt_down",
        "ptt_up": "_ptt_up",
        "reset_turn": "reset_turn",
        "diagnostics": "diagnostics",
    }
    if name in simple:
        app.root.after(0, getattr(app, simple[name]))
        return {"dispatched": simple[name]}
    if name == "send":
        app.root.after(0, app.submit_text, str(data.get("text") or ""))
        return {"dispatched": "send"}
    if name == "dev_mode":
        app._var_qs_dev.set(bool(data.get("on")))
        app.root.after(0, app._toggle_dev_mode_quick)
        return {"ok": True}
    if name == "terminal_chat":
        app._terminal_chat_var.set(bool(data.get("on")))
        app.root.after(0, app._toggle_terminal_chat)
        return {"ok": True}
    if name == "person_detector":
        app._person_det_var.set(bool(data.get("on")))
        app.root.after(0, app._toggle_person_detector)
        return {"ok": True}
    if name == "person_mode":
        app.root.after(0, app._set_person_mode, str(data.get("mode") or "wake"))
        return {"ok": True}
    if name == "video_auto":
        app._video_auto_var.set(bool(data.get("on")))
        app.root.after(0, app._toggle_video_auto_answer)
        return {"ok": True}
    if name == "whoami":
        return app._whoami(str(data.get("name") or ""))
    return {"ok": False, "error": f"unknown action: {name}"}


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="sepian_web.py",
        description="Sepian in a browser: HTTP + WebSocket front end for the "
                    "same assistant the Tk app runs.")
    parser.add_argument("--host", default=os.environ.get("SEPIAN_WEB_HOST", "127.0.0.1"),
                        help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("SEPIAN_WEB_PORT", "8765")),
                        help="TCP port (default 8765)")
    parser.add_argument("--no-auth", action="store_true",
                        help="skip the token check — only allowed on loopback")
    parser.add_argument("--no-voice", action="store_true",
                        help="do not start the microphone listener")
    parser.add_argument("--tls-cert", default="",
                        help="PEM certificate; enables https (needed for the "
                             "browser microphone on any host but loopback)")
    parser.add_argument("--tls-key", default="",
                        help="PEM private key for --tls-cert")
    args = parser.parse_args(argv)

    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    if args.no_auth and not loopback:
        print("[web] refusing --no-auth on a non-loopback address", flush=True)
        return 2
    if args.no_voice:
        os.environ["SEPIAN_DISABLE_VOICE"] = "1"

    ssl_context = None
    if args.tls_cert:
        import ssl
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        try:
            ssl_context.load_cert_chain(args.tls_cert, args.tls_key or None)
        except Exception as e:
            print(f"[web] could not load TLS certificate: {e}", flush=True)
            return 2

    token = "" if args.no_auth else _token()
    hub = EventHub()
    print("[web] starting Sepian…", flush=True)
    app = SepianWebApp(hub)
    print("[web] assistant ready", flush=True)

    server = build_app(app, hub, token, args.no_auth)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    hub.attach_loop(loop)
    runner = web.AppRunner(server, access_log=None)
    loop.run_until_complete(runner.setup())
    site = web.TCPSite(runner, args.host, args.port, ssl_context=ssl_context)

    # A restart relaunches this script while the old process is still
    # shutting down, so the port can be busy for a moment.
    last_error = None
    for attempt in range(60):
        try:
            loop.run_until_complete(site.start())
            last_error = None
            break
        except OSError as e:
            last_error = e
            time.sleep(0.5)
    if last_error is not None:
        print(f"[web] could not bind {args.host}:{args.port}: {last_error}",
              flush=True)
        try:
            app._on_close()
        except Exception:
            pass
        return 1

    scheme = "https" if ssl_context else "http"
    url = f"{scheme}://{args.host}:{args.port}/"
    if token:
        url += f"?t={token}"
    print("", flush=True)
    print("  Sepian web interface", flush=True)
    print(f"  {url}", flush=True)
    if token:
        print(f"  token file: {TOKEN_FILE}", flush=True)
    print("  Ctrl+C to stop", flush=True)
    print("", flush=True)

    # "Quit" in the browser, Ctrl+C and SIGTERM all end here. SIGTERM
    # matters: without it `kill` skipped `_on_close`, so the video-call
    # Chrome window, the Xvfb avatar feeder and its ffmpeg outlived the
    # server and kept writing to /dev/video10.
    stop_event = asyncio.Event()
    hub.set_close_callback(
        lambda: loop.call_soon_threadsafe(stop_event.set))

    def _stop(*_args):
        loop.call_soon_threadsafe(stop_event.set)

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except (ValueError, OSError):
        pass                                    # not the main thread
    try:
        loop.run_until_complete(stop_event.wait())
    except KeyboardInterrupt:
        pass
    finally:
        try:
            app._on_close()
        except Exception:
            pass
        try:
            loop.run_until_complete(runner.cleanup())
        except Exception:
            pass
        loop.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
