#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP + WebSocket front end for Sepian.

Run it instead of `sepianai.py` when you want the same assistant in a
browser: the assistant, its plugins, tools, memory and approvals are the
ones the Tk app uses — only the interface is different.

    ./venv/bin/python sepian_web.py                 # http://127.0.0.1:8765
    ./venv/bin/python sepian_web.py --host 0.0.0.0  # reachable on the LAN
    ./venv/bin/python sepian_web.py --no-auth       # loopback only

Anyone off this machine needs a web account before Sepian answers them: the
first page is the sign-in/registration form, and the chat page, the socket
and every chat API are closed until then. Accounts are kept in
`~/sepian_server_mount/accounts/`, one saved conversation each.

The startup token (`~/sepian_server_mount/web_token`, accepted as
`?t=<token>`) still works and still opens the owner's pages, but nothing
asks anyone to type it any more: it is a convenience for the machine's own
links, not a gate.

The password in `~/sepian_server_mount/web_password` remains the narrower
owner gate: Settings, Files, the HoMo apps and every API behind them need
it (entered once per browser, remembered for 12 hours). Chat needs only the
account.
"""

import argparse
import asyncio
import atexit
import hashlib
import ipaddress
import json
import mimetypes
import os
import pty
import re
import secrets
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

from aiohttp import ClientSession, ClientTimeout, DummyCookieJar, WSMsgType, web

import remote_stt
import sepian_env
import sepian_phone
import homo_audio
import homo_memory
from homo_media import MEDIA_KINDS, media_kind_for, media_mime_for
import homo_tunes
from house import get_house
from sepian_instances import close_instance, list_instances
from sepian_web_app import SepianWebApp
import sepian_web_accounts as web_accounts
from sepian_web_browser import BrowseError, fetch_page, open_download
from sepian_turn_session import NO_ORIGIN, current_turn_origin

WEB_DIR = Path(__file__).resolve().parent / "web"
# Twilio's webhooks cannot sign in to the web account or type the owner
# password, so these exact paths are public and are guarded by Twilio's own
# request signature instead.  Audio clips carry an HMAC token.
PHONE_WEBHOOK_PATHS = frozenset({
    "/phone/voice", "/phone/turn", "/phone/wait", "/phone/out",
    "/phone/status", "/phone/voicemail",
    # The contact card can be fetched by Android's browser with a token;
    # without a token the handler asks for the owner's guard itself.
    "/api/phone/contact.vcf",
})
PROJECT_ROOT = Path(__file__).resolve().parent
TOKEN_FILE = Path(os.path.expanduser("~/sepian_server_mount/web_token"))
PASSWORD_FILE = Path(os.path.expanduser("~/sepian_server_mount/web_password"))
UNLOCK_COOKIE = "sepian_unlock"
# Signed-in chat accounts. This is not the owner's password: it only names
# the visitor and keeps their own conversation.
ACCOUNT_COOKIE = "sepian_user"
UNLOCK_SECONDS = 12 * 3600
UNLOCKS = {}
UNLOCKS_LOCK = threading.Lock()
UNLOCK_FAILURES = {}
UNLOCK_FAIL_MAX = 5
UNLOCK_FAIL_LOCK = 60
# Written by sepian_link.sh on every launch; the page reads it so the TV can
# show the current tunnel link without anyone opening a file on the computer.
LINK_FILE = Path(os.path.expanduser("~/sepian_server_mount/last_link.txt"))
BROWSER_SESSION = web.AppKey("browser_session", ClientSession)
BROWSER_CHUNK = 64 * 1024

# HoMo Memory: the model box (Adam) owns the GPU, so the memory page reads and
# cleans that card through this server. The browser cannot call Adam directly
# (other origin, no CORS), and this keeps the page same-origin.
GPU_MEMORY_URL = os.environ.get("HOMO_MEMORY_GPU_URL",
                                "http://10.0.0.63:8077").rstrip("/")
GPU_MEMORY_TOKEN = os.environ.get("ADAM_IMAGE_TOKEN", "")

# HoMo Pics is a small standalone studio kept beside this project (~/HomoPics)
# that forwards to the same image server on Adam. Sepian proxies it so the
# launcher opens it on Sepian's own origin, and starts it when nobody has.
PICS_URL = os.environ.get("HOMO_PICS_URL", "http://127.0.0.1:8099").rstrip("/")
PICS_DIR = Path(os.path.expanduser(
    os.environ.get("HOMO_PICS_DIR", "~/HomoPics")))
_pics_start_lock = threading.Lock()
_pics_started_at = [0.0]


# Models: one place that says which model Sepian uses for what, and where
# that model actually lives -- an API host, a LAN service, or a local file.
LOCAL_HF_HUB = Path(os.path.expanduser("~/.cache/huggingface/hub"))
LOCAL_WHISPER_CACHE = Path(os.path.expanduser("~/.cache/whisper"))
# A local chat model needs a context that fits on Adam's 8 GB card: the
# uncensored 9B runs 100% on the GPU at 16k tokens (6.0 GB). The configured
# 1,000,000 is meant for the hosted API, which ignores it.
LOCAL_MAIN_NUM_CTX = 16384
# A cold 7 GB model takes over a minute to load and read the prompt on Adam,
# so the 60 s first-chunk timeout would abandon a perfectly good turn.
LOCAL_MAIN_TIMEOUT = 240


def _human_size(num):
    """Bytes as a short human string; empty when the number is unusable."""
    try:
        num = float(num)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.0f} B" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024.0
    return ""


def _url_host(url):
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        return urlparse(text).netloc or text
    except ValueError:
        return text


def _model_item(name, location, detail="", state="", state_kind="",
                box="", device=""):
    return {"name": str(name or "").strip() or "not set",
            "location": str(location or ""),
            "detail": str(detail or ""),
            "state": str(state or ""),
            "state_kind": str(state_kind or ""),
            "box": str(box or ""),
            "device": str(device or "")}


def _box_label(host):
    """Name the machine behind a host: this box, Adam, or the address."""
    host = str(host or "").strip()
    if not host:
        return ""
    name = host.split(":")[0].strip("[]")
    if name in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        return "this box"
    if name and name == _url_host(GPU_MEMORY_URL).split(":")[0]:
        return "Adam"
    return host


def _gpu_label(adam):
    """'GPU · GTX 1070 Ti · 0.4/7.9 GB' from Adam's /memory payload."""
    gpu = (adam or {}).get("gpu") or {}
    if not gpu.get("available"):
        return ""
    card = str(gpu.get("name") or "GPU")
    for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD "):
        if card.startswith(prefix):
            card = card[len(prefix):]
            break
    try:
        used = float(gpu.get("used_gb") or 0.0)
        total = float(gpu.get("total_gb") or 0.0)
    except (TypeError, ValueError):
        used = total = 0.0
    bits = ["GPU", card]
    if total:
        bits.append(f"{used:.1f}/{total:.1f} GB")
    return " · ".join(bits)


def _ollama_device(entry):
    """Where a loaded Ollama model sits: GPU, CPU, or split between them."""
    if not isinstance(entry, dict):
        return ""
    try:
        size = float(entry.get("size") or 0)
        vram = float(entry.get("size_vram") or 0)
    except (TypeError, ValueError):
        return ""
    if not size:
        return ""
    if vram <= 0:
        return "CPU"
    if vram >= size * 0.9:
        return "GPU · " + _human_size(vram)
    return f"GPU+CPU · {_human_size(vram)} of {_human_size(size)}"


def _local_whisper_loaded():
    """Whether this process has the shared browser-voice Whisper loaded."""
    try:
        import sepian_web_app
        return getattr(sepian_web_app, "_STT_MODEL", None) is not None
    except Exception:
        return False


async def _fetch_json(session, url, headers=None):
    """Best-effort GET for the model menu: (payload, error text), never raises."""
    try:
        async with session.get(url, headers=headers or {}) as response:
            payload = await response.json(content_type=None)
    except Exception as exc:
        return None, str(exc) or exc.__class__.__name__
    if not isinstance(payload, dict):
        return None, "unexpected reply"
    return payload, ""


async def _no_reply():
    return None, ""


async def _ollama_group(session, url):
    """Every model installed in one Ollama service, with its LAN host."""
    base = str(url or "").strip().rstrip("/")
    if not base:
        return None
    host = _url_host(base)
    tags, error = await _fetch_json(session, base + "/api/tags")
    running = {}
    if tags is not None:
        ps, _ = await _fetch_json(session, base + "/api/ps")
        for entry in (ps or {}).get("models") or []:
            key = str(entry.get("name") or entry.get("model") or "")
            if key:
                running[key] = entry
    box = _box_label(host)
    items = []
    for entry in (tags or {}).get("models") or []:
        name = str(entry.get("name") or entry.get("model") or "")
        details = entry.get("details") or {}
        remote = str(entry.get("remote_host") or "")
        bits = [str(details.get("parameter_size") or ""),
                str(details.get("quantization_level") or "")]
        # A cloud tag only stores a few hundred bytes of manifest locally.
        if not remote:
            bits.append(_human_size(entry.get("size")))
        if remote:
            bits.append("remote at " + remote)
        loaded = running.get(name)
        items.append(_model_item(name, host, " · ".join(b for b in bits if b),
                                 "active" if loaded else "",
                                 "ok" if loaded else "",
                                 box=box,
                                 device=_ollama_device(loaded) if loaded else ""))
    if not items:
        items.append(_model_item("no models listed", host,
                                 error or "the service answered with an empty list",
                                 "unreachable" if error else "", "warn"))
    return ({"title": f"Ollama · {host}", "items": items}, running)


def _lookup_loaded(loaded, name):
    """Find a configured model id in Ollama's loaded list, tags ignored."""
    name = str(name or "").strip()
    if not name or not loaded:
        return None
    if name in loaded:
        return loaded[name]
    base = name.split(":")[0]
    for key, entry in loaded.items():
        if key.split(":")[0] == base:
            return entry
    return None


async def _models_snapshot(app):
    """Assemble the model menu from the live config and the model boxes."""
    cfg = dict(getattr(app, "cfg", None) or {})
    if not cfg:
        cfg = dict((app.settings_snapshot() or {}).get("config") or {})
    chat_host = _url_host(cfg.get("server_url"))
    sup_host = _url_host(cfg.get("supervisor_url"))
    emb_host = _url_host(cfg.get("embeddings_url"))
    chat_item = _model_item(
        cfg.get("model"), chat_host or "not configured",
        "main language model", "configured", "",
        box=_box_label(chat_host), device="cloud")
    groups = [
        {"title": "Chat", "items": [chat_item]},
        {"title": "Supervisor", "items": [_model_item(
            cfg.get("supervisor_model"), sup_host or "not configured",
            "background checks", "", "", box=_box_label(sup_host))]},
        {"title": "Memory recall", "items": [_model_item(
            cfg.get("embeddings_model"), emb_host or "not configured",
            "embeddings", "", "", box=_box_label(emb_host))]},
    ]

    # Local weights: the voice-ID checkpoint and the on-box Whisper file.
    voice_model = str(cfg.get("voice_id_model") or "")
    if voice_model:
        folder = LOCAL_HF_HUB / ("models--" + voice_model.replace("/", "--"))
        groups.append({"title": "Voice ID", "items": [_model_item(
            voice_model, str(folder),
            "local Hugging Face cache" if folder.exists() else "not downloaded yet",
            "local", "", box="this box", device="CPU")]})

    whisper_items = []
    whisper_model = str(cfg.get("whisper_model") or "")
    if whisper_model:
        path = LOCAL_WHISPER_CACHE / (whisper_model + ".pt")
        detail = "local Whisper cache, browser-voice fallback"
        if path.exists():
            detail += " · " + _human_size(path.stat().st_size)
        whisper_items.append(_model_item(
            whisper_model, str(path), detail,
            "active" if _local_whisper_loaded() else "fallback", "ok",
            box="this box", device="CPU"))

    headers = {}
    if GPU_MEMORY_TOKEN:
        headers["X-Image-Token"] = GPU_MEMORY_TOKEN
    stt_url = str(cfg.get("stt_url") or "").strip()
    # A hosted service has no /health route, so asking it would show a
    # working setup as "unreachable". Cloud rows are described instead.
    stt_cloud = bool(stt_url) and remote_stt.mode(cfg) in ("openai", "deepgram")
    ollama_urls = []
    for key in ("supervisor_url", "embeddings_url"):
        candidate = str(cfg.get(key) or "").strip()
        if candidate and candidate not in ollama_urls:
            ollama_urls.append(candidate)

    async with ClientSession(timeout=ClientTimeout(total=6)) as session:
        (adam, adam_error), (gpu, _gpu_error), (stt, stt_error) = \
            await asyncio.gather(
                _fetch_json(session, GPU_MEMORY_URL + "/health", headers),
                _fetch_json(session, GPU_MEMORY_URL + "/memory", headers),
                (_fetch_json(session, stt_url.rstrip("/") + "/health")
                 if stt_url and not stt_cloud else _no_reply()),
            )
        ollama_groups = []
        loaded_models = {}
        for url in ollama_urls:
            group, loaded = await _ollama_group(session, url)
            if group:
                for item in group["items"]:
                    is_main = (item["name"] == str(cfg.get("model") or "")
                               and url.rstrip("/") == str(
                                   cfg.get("server_url") or "").rstrip("/"))
                    if "uncensored" in item["name"].lower() and not is_main:
                        item["action"] = {
                            "kind": "use", "label": "Use as main",
                            "model": item["name"], "url": url,
                            "type": "ollama",
                            "num_ctx": LOCAL_MAIN_NUM_CTX,
                            "disable_thinking": True,
                            "request_timeout": LOCAL_MAIN_TIMEOUT,
                            "stream_chunk_timeout": LOCAL_MAIN_TIMEOUT,
                        }
                ollama_groups.append(group)
                loaded_models.update(loaded)

    # The Chat row follows the main model wherever it lives. On Adam it is
    # one of the models in the list below, and its CPU/GPU split is the same
    # live figure. A switch leaves the model it replaced one click away.
    if str(cfg.get("server_type") or "").lower() == "ollama":
        entry = _lookup_loaded(loaded_models, cfg.get("model"))
        chat_item["device"] = (_ollama_device(entry) if entry
                               else "GPU · not loaded")
    previous = cfg.get("main_model_previous")
    if isinstance(previous, dict) and previous.get("model"):
        chat_item["action"] = {
            "kind": "revert", "label": "Change back",
            "detail": str(previous.get("model") or ""),
        }

    # The Supervisor and the embedding model usually live inside Ollama, so
    # show their CPU/GPU state from the same loaded list.
    for group in groups[1:3]:
        for item in group["items"]:
            entry = _lookup_loaded(loaded_models, item["name"])
            if entry:
                item["state"] = "active"
                item["state_kind"] = "ok"
                item["device"] = _ollama_device(entry)

    image_host = _url_host(GPU_MEMORY_URL)
    image_device = _gpu_label(gpu) or "GPU"
    image_items = []
    if adam is not None:
        resident = [str(m) for m in adam.get("models") or []]
        image_items.append(_model_item(
            adam.get("active") or "default", f"Adam · {image_host}",
            "generation · Hugging Face cache on Adam",
            "active" if resident else "idle",
            "ok" if resident else "",
            box="Adam", device=image_device))
        if adam.get("inpaint_model"):
            image_items.append(_model_item(
                adam["inpaint_model"], f"Adam · {image_host}", "inpainting",
                "", "", box="Adam", device=image_device))
    else:
        image_items.append(_model_item(
            "image server unreachable", f"Adam · {image_host}", adam_error,
            "offline", "warn", box="Adam", device="GPU"))
    groups.append({"title": "Image generation", "items": image_items})

    if stt_url:
        stt_host = _url_host(stt_url)
        if stt is not None:
            raw_device = str(stt.get("device") or "").lower()
            device = "GPU · cuda" if raw_device == "cuda" else \
                (raw_device.upper() or "CPU")
            extra = [str(stt.get("compute") or "")]
            # The whisper server reports whole-card usage, not its own share.
            try:
                used_mib = float(stt.get("vram_used_mib") or 0)
                total_mib = float(stt.get("vram_total_mib") or 0)
            except (TypeError, ValueError):
                used_mib = total_mib = 0.0
            if total_mib:
                extra.append(f"card {used_mib / 1024:.1f}/"
                             f"{total_mib / 1024:.1f} GB used")
            extra = " · ".join(b for b in extra if b)
            if extra:
                device += " · " + extra
            whisper_items.append(_model_item(
                stt.get("model") or "unknown", f"Adam · {stt_host}",
                "speech to text",
                "active" if stt.get("loaded") else "not loaded",
                "ok" if stt.get("loaded") else "",
                box=_box_label(stt_host), device=device))
        elif stt_cloud:
            # A configured service with no key still runs on the local model,
            # so say that instead of showing a cloud row that looks ready.
            ready = remote_stt.cloud_ready(cfg)
            whisper_items.append(_model_item(
                remote_stt.default_model(cfg) or "cloud speech to text",
                stt_host,
                ("speech to text · cloud service, local Whisper is the fallback"
                 if ready else
                 "speech to text · API key missing, local Whisper is the "
                 "fallback"),
                "active" if ready else "waiting for key",
                "ok" if ready else "warn",
                box=_box_label(stt_host), device="cloud"))
        else:
            whisper_items.append(_model_item(
                "speech-to-text unreachable", f"Adam · {stt_host}",
                stt_error, "offline", "warn", box=_box_label(stt_host),
                device="GPU"))
    if whisper_items:
        groups.append({"title": "Speech to text", "items": whisper_items})

    groups.extend(ollama_groups)

    # Everything that is actually loaded, in one place: model, box, CPU/GPU.
    active, seen = [], set()
    for group in groups:
        for item in group["items"]:
            if item.get("state") != "active":
                continue
            key = (item["name"].lower(),
                   (item.get("box") or item["location"]).lower())
            if key in seen:          # the same model under a role and Ollama
                continue
            seen.add(key)
            active.append(_model_item(
                item["name"], item["location"], group["title"],
                "active", "ok", box=item.get("box") or "",
                device=item.get("device") or ""))
    groups.insert(0, {
        "title": "Active now",
        "items": active or [_model_item(
            "nothing loaded right now", "",
            "models load on demand; open this menu again after a turn",
            "idle")],
    })
    return {"ok": True, "at": time.time(), "groups": groups}


def _gpu_memory_view(snapshot):
    """Reshape Adam's /memory payload into what web/memory.js renders.

    The page's gauge and counters are driven by `memory`, so the card's VRAM
    is mapped onto it: free VRAM is the headroom, the torch cache is what the
    caching allocator still holds, and the model box's own RAM and server
    process take the remaining tiles.
    """
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    gpu = snapshot.get("gpu") or {}
    sysmem = snapshot.get("memory") or {}
    process = snapshot.get("process") or {}
    pipelines = list(snapshot.get("pipelines") or [])
    total = float(gpu.get("total_gb") or 0.0)
    used = float(gpu.get("used_gb") or 0.0)
    free = float(gpu.get("free_gb") or 0.0)
    reserved = float(gpu.get("torch_reserved_gb") or 0.0)
    allocated = float(gpu.get("torch_allocated_gb") or 0.0)
    available = bool(gpu.get("available"))
    reason = str(gpu.get("reason") or "")
    return {
        "ok": bool(snapshot.get("ok", True)),
        "source": "adam",
        "host": str(snapshot.get("host") or "adam"),
        "at": snapshot.get("at"),
        "memory": {
            "available": available,
            "total_gb": round(total, 2),
            "used_gb": round(used, 2),
            "available_gb": round(free, 2),
            "percent_used": round(used / total * 100.0, 1) if total else 0.0,
            "cached_gb": round(max(0.0, reserved - allocated), 2),
            "swap_total_gb": round(float(sysmem.get("total_gb") or 0.0), 2),
            "swap_used_gb": round(float(sysmem.get("used_gb") or 0.0), 2),
        },
        "gpus": ([{
            "name": gpu.get("name") or "GPU",
            "memory_total_gb": round(total, 2),
            "memory_used_gb": round(used, 2),
            "memory_free_gb": round(free, 2),
        }] if available else []),
        "image_model": {
            "available": available,
            "loaded": bool(pipelines),
            "busy": bool(snapshot.get("busy")),
            "model": str(snapshot.get("active") or ", ".join(pipelines) or ""),
            "mode": "generate",
            "device": "cuda",
            "reason": "" if available else reason,
            "error": "" if available else reason,
        },
        "process": {"pid": process.get("pid"),
                    "rss_mb": process.get("rss_mb")},
        "top_processes": snapshot.get("top_processes") or [],
    }


def _resize_pty(fd: int, cols, rows) -> None:
    """Tell a PTY how big the terminal is, so full-screen apps fit."""
    try:
        import fcntl
        import struct
        import termios
        cols = max(20, min(int(cols), 400))
        rows = max(5, min(int(rows), 200))
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except Exception:
        pass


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
        # queue -> the chat that connection is watching. Every browser has
        # its own conversation, so a chat item is only sent to the clients
        # that belong to that chat; shared events (head, mood, status) are
        # still fanned out to everybody.
        self.clients = {}
        self._lock = threading.Lock()
        self._stopped = False
        self._close_cb = None

    def set_close_callback(self, cb):
        self._close_cb = cb

    def attach_loop(self, loop):
        self.loop = loop

    def register(self, queue, chat_id=""):
        with self._lock:
            self.clients[queue] = chat_id or ""

    def unregister(self, queue):
        with self._lock:
            self.clients.pop(queue, None)

    def publish(self, event):
        loop = self.loop
        if loop is None or self._stopped:
            return
        # A chat-scoped event names its chat in "_chat"; it goes to those
        # connections only. Anything else is shared by every browser.
        chat_id = ""
        if isinstance(event, dict) and "_chat" in event:
            event = dict(event)
            chat_id = event.pop("_chat") or ""
        try:
            payload = json.dumps(event, default=str)
        except Exception:
            return
        with self._lock:
            clients = list(self.clients.items())
        for queue, watching in clients:
            if chat_id and watching != chat_id:
                continue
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

# A chat id is only a conversation key the browser makes up for itself. It
# is never a path or a credential, but it is still validated so a client
# cannot push arbitrary text into every publish payload.
_CHAT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DEFAULT_CHAT = "main"


def _chat_id(value):
    """The sender's chat id, or the shared default for clients without one.

    Old pages (and the polling fallback before it sent an id) land in the
    default chat, which is the single conversation Sepian had before this
    existed.
    """
    text = str(value or "").strip()
    return text if _CHAT_ID_RE.match(text) else DEFAULT_CHAT


def _this_machine_addresses():
    """Every address this host answers on, so "from Eva2" is recognised.

    A browser on the machine itself may use 127.0.0.1, the hostname, or the
    LAN address; all of those are the same machine talking to Sepian.
    """
    found = {"127.0.0.1", "::1", "localhost"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            found.add(str(info[4][0]))
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            found.add(probe.getsockname()[0])
    except OSError:
        pass
    return frozenset(found)


_LOCAL_ADDRESSES = _this_machine_addresses()


def _is_local_address(value):
    """True for loopback, or any address this host owns."""
    text = str(value or "").strip()
    if not text:
        return False
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return text in _LOCAL_ADDRESSES
    # A dual-stack listener reports IPv4 peers as ::ffff:127.0.0.1; unwrap
    # them so loopback (and the host's own LAN address) still matches.
    if getattr(addr, "ipv4_mapped", None) is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback or str(addr) in _LOCAL_ADDRESSES


def _forwarded_client(request):
    """The real client when a proxy on this machine is in front of us.

    cloudflared dials 127.0.0.1, so every tunnelled phone request arrives
    from loopback and would otherwise look like Eva2 itself. Cloudflare
    stamps the true address on the request. These headers are trusted only
    from a loopback peer (our own proxy), so a LAN client cannot use them
    to change who it appears to be.
    """
    remote = str(getattr(request, "remote", "") or "").strip()
    if remote and not _is_local_address(remote):
        return ""
    headers = getattr(request, "headers", None) or {}
    for name in ("CF-Connecting-IP", "True-Client-IP", "X-Real-IP",
                 "X-Forwarded-For"):
        try:
            value = str(headers.get(name) or "").strip()
        except Exception:
            value = ""
        if value:
            return value.split(",")[0].strip()
    return ""


def _from_this_machine(request):
    """True when the request comes from Eva2 itself.

    Loopback counts, and so does any address the host owns (the desktop
    browser may open the LAN URL) -- but only when no local proxy reports
    a different client behind it. cloudflared is exactly that proxy, so a
    phone on the tunnel is not mistaken for the machine.
    """
    forwarded = _forwarded_client(request)
    if forwarded:
        return _is_local_address(forwarded)
    remote = str(getattr(request, "remote", "") or "").strip()
    if not remote:
        return True
    return _is_local_address(remote)


def _account_for(request):
    """The signed-in chat account behind a request, or None."""
    try:
        cookie = request.cookies.get(ACCOUNT_COOKIE)
    except Exception:
        cookie = ""
    return web_accounts.session_account(cookie)


def _connection_chat(request, value=None):
    """The chat a request belongs to.

    A signed-in account owns one conversation everywhere it signs in, so a
    phone and a laptop are the same chat and it is saved between visits.

    Eva2's own connections all share one conversation -- the machine's own,
    kept in the default chat -- so a second local tab continues the chat
    instead of splitting it, and the voice loop and console land there too.
    Any other device gets the id its page made up: one chat per
    connection. A page that sends no id (an older cached copy, or storage
    blocked) still gets a chat of its own, keyed to its address, instead of
    falling into Eva2's conversation.
    """

    account = _account_for(request)
    if account:
        key = web_accounts.chat_key(account.get("key"))
        if key:
            return key
    if _from_this_machine(request):
        return DEFAULT_CHAT
    text = str(value or "").strip()
    if _CHAT_ID_RE.match(text):
        return text
    client = (_forwarded_client(request)
              or str(getattr(request, "remote", "") or "").strip())
    if client:
        digest = hashlib.sha1(client.encode("utf-8", "replace")).hexdigest()[:16]
        return f"ip-{digest}"
    return DEFAULT_CHAT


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


def _password():
    """The password that opens everything except chat.

    SEPIAN_WEB_PASSWORD wins; otherwise it lives in
    `~/sepian_server_mount/web_password`, written on first use with mode 0600.
    """
    env = os.environ.get("SEPIAN_WEB_PASSWORD", "").strip()
    if env:
        return env
    try:
        if PASSWORD_FILE.exists():
            saved = PASSWORD_FILE.read_text(encoding="utf-8").strip()
            if len(saved) >= 8:
                return saved
    except Exception:
        pass
    password = secrets.token_urlsafe(9)
    try:
        PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
        PASSWORD_FILE.write_text(password + "\n", encoding="utf-8")
        os.chmod(PASSWORD_FILE, 0o600)
    except Exception as e:
        print(f"[web] could not save password: {e}", flush=True)
    return password


def _unlocked(session):
    """Whether a cookie came from a correct password, and is still fresh."""
    if not session:
        return False
    with UNLOCKS_LOCK:
        expires = UNLOCKS.get(session)
        if expires is None:
            return False
        if expires < time.time():
            UNLOCKS.pop(session, None)
            return False
    return True


def _unlock_session():
    session = secrets.token_urlsafe(24)
    with UNLOCKS_LOCK:
        UNLOCKS[session] = time.time() + UNLOCK_SECONDS
    return session


def _unlock_blocked(client):
    """Seconds left after repeated wrong passwords, or 0."""
    now = time.time()
    with UNLOCKS_LOCK:
        _fails, until = UNLOCK_FAILURES.get(client, (0, 0.0))
    return int(until - now) + 1 if until > now else 0


def _unlock_failed(client):
    now = time.time()
    with UNLOCKS_LOCK:
        fails, until = UNLOCK_FAILURES.get(client, (0, 0.0))
        if until and until <= now:
            fails, until = 0, 0.0
        if fails + 1 >= UNLOCK_FAIL_MAX:
            UNLOCK_FAILURES[client] = (0, now + UNLOCK_FAIL_LOCK)
        else:
            UNLOCK_FAILURES[client] = (fails + 1, 0.0)


def _unlock_cleared(client):
    with UNLOCKS_LOCK:
        UNLOCK_FAILURES.pop(client, None)


def build_app(app: SepianWebApp, hub: EventHub, token: str, allow_no_auth: bool):
    token_required = bool(token) and not allow_no_auth
    password = _password()
    password_required = bool(password) and not allow_no_auth
    # Chat used to be open to anyone the address reached, which meant a
    # forwarded link was a conversation somebody else could talk over. A
    # visitor now has to sign in or make an account first; this machine's
    # own connections keep working without one.
    account_required = not allow_no_auth

    # Adam's telephone line.  One bridge for the whole process: call
    # sessions, the outbound rate limit and the clip cache live in it.
    phone = sepian_phone.PhoneBridge(app)
    app.phone = phone

    def phone_public(request):
        """True for Twilio's webhooks and signed audio clips only."""
        path = request.path
        return (path in PHONE_WEBHOOK_PATHS
                or path.startswith("/phone/audio/"))

    def turn_allows_power():
        """Whether the visitor who asked for this turn may use code tools.

        Chat is open to the whole world, so the answer cannot be "is anyone
        unlocked": the identity travels with the turn, in the thread that
        runs the tool call. A turn with nothing recorded came from this
        machine (microphone, console) and keeps its old access; a web turn
        gets in only while that visitor's own session is still fresh.
        """
        if not password_required:
            return True
        origin = current_turn_origin()
        if origin is None:
            return True
        return _unlocked(origin)

    def lock_power_plugins():
        """Keep code-writing and shell tools behind the password.

        Chat is open to visitors, so without this a stranger could ask
        Sepian to edit files or run commands. SelfDevPlugin and
        ApprovedShellPlugin ask this hook before every command; the hook
        answers for the visitor whose browser started the turn, so entering
        the password opens them for that visitor alone.
        """
        manager = getattr(app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return
        for name in ("SelfDevPlugin", "ApprovedShellPlugin"):
            plugin = manager.get_plugin(name)
            if plugin is not None:
                plugin.web_gate = turn_allows_power
                print(f"[web] {name} waits for the visitor's password",
                      flush=True)

    lock_power_plugins()
    index_path = WEB_DIR / "index.html"
    homo_path = WEB_DIR / "homo.html"
    files_path = WEB_DIR / "files.html"
    vision_path = WEB_DIR / "vision.html"
    tunes_path = WEB_DIR / "tunes.html"
    memory_path = WEB_DIR / "memory.html"
    blink_path = WEB_DIR / "blink.html"
    wyze_path = WEB_DIR / "wyze.html"
    tape_measure_path = WEB_DIR / "tape-measure.html"

    def unlocked(request):
        if not password_required:
            return True
        return _unlocked(request.cookies.get(UNLOCK_COOKIE)
                         or request.headers.get("X-Sepian-Unlock"))

    def authorized(request):
        if not token_required:
            return True
        supplied = (request.cookies.get("sepian_token")
                    or request.headers.get("X-Sepian-Token")
                    or request.query.get("t"))
        if bool(supplied) and secrets.compare_digest(supplied, token):
            return True
        # A correct password opens the same pages and APIs the token does.
        return unlocked(request)

    def same_origin(request):
        """Refuse cross-site state changes (cookie auth needs this)."""
        origin = request.headers.get("Origin")
        if not origin:
            return True
        from urllib.parse import urlparse
        host = request.headers.get("Host", "")
        return urlparse(origin).netloc == host

    @web.middleware
    async def password_gate(request, handler):
        """Chat stays open; everything else asks for the password."""
        if (not password_required or authorized(request)
                or chat_open(request) or phone_public(request)):
            return await handler(request)
        if (request.method in ("GET", "HEAD")
                and "text/html" in request.headers.get("Accept", "")):
            raise web.HTTPFound(
                "/unlock?next=" + quote(request.rel_url.path_qs, safe=""))
        return web.json_response({"ok": False, "error": "locked",
                                  "needs_password": True}, status=401)

    @web.middleware
    async def no_cross_site_writes(request, handler):
        """Reject cross-site state changes even on routes without a check."""
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("Origin")
            if origin is not None and not same_origin(request):
                return web.json_response(
                    {"ok": False, "error": "bad origin"}, status=403)
        return await handler(request)

    # Reachable without an account, so a signed-out visitor can get one: the
    # sign-in page itself, the owner's token and password forms, and the
    # assets those pages need.
    ACCOUNT_FREE = {"/login", "/unlock", "/account",
                    # The public download page for the Tape Measure app, and
                    # the APK under /static/ that it links to.
                    "/tape-measure",
                    "/manifest.webmanifest", "/sw.js",
                    # The page's own sign-in dialog talks to these, so they
                    # must stay open to a visitor who has no account yet.
                    "/api/account", "/api/account/register",
                    "/api/account/login", "/api/account/logout"}

    def needs_account(request):
        if not account_required or _from_this_machine(request):
            return False
        if phone_public(request):
            return False
        return _account_for(request) is None

    @web.middleware
    async def account_gate(request, handler):
        """No account, no chat: a remote visitor signs in first.

        The chat page, the socket and every chat API answer only a signed-in
        account, so a shared link is not an open microphone into somebody
        else's conversation. Pages are sent to /account; API calls get a 401
        the page reads as "sign in required" and follows.
        """
        if not needs_account(request):
            return await handler(request)
        path = request.path
        if path.startswith("/static/") or path in ACCOUNT_FREE:
            return await handler(request)
        if (request.method in ("GET", "HEAD")
                and (path in ("/", "/index.html")
                     or "text/html" in request.headers.get("Accept", ""))):
            raise web.HTTPFound(
                "/account?next=" + quote(request.rel_url.path_qs, safe=""))
        return web.json_response({"ok": False, "error": "sign in required",
                                  "needs_account": True}, status=401)

    # Chat is open to a signed-in account without the owner's password: the
    # transcript, the text box, the microphone, Sepian's spoken replies and
    # the face and house art drawn behind them. The account gate above is
    # what decides whether a visitor gets this far at all.
    CHAT_OPEN = {
        "/ws", "/api/state", "/api/send", "/api/voice", "/api/tts",
        "/api/say", "/api/wide",
        "/api/attach", "/api/attach/clear", "/api/paste-image",
        "/api/clientlog", "/api/face/asset", "/api/house",
        "/api/house/file",
        # Accounts are a chat identity, not the owner's password: a visitor
        # must be able to sign up and in without it.
        "/api/account", "/api/account/register", "/api/account/login",
        "/api/account/logout",
    }

    def chat_open(request):
        """True for the chat page itself and the paths chat needs."""
        path = request.path
        if path == "/" and request.method in ("GET", "HEAD"):
            return True
        if path.startswith("/static/"):
            return True
        if path in ("/login", "/unlock", "/account", "/tape-measure",
                    "/manifest.webmanifest", "/sw.js"):
            return True
        return path in CHAT_OPEN

    def guard(request):
        if authorized(request) or chat_open(request):
            return None
        return web.json_response({"ok": False, "error": "locked",
                                  "needs_password": True}, status=401)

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

    def blink_plugin():
        """The loaded Blink camera plugin, or None if it failed to load."""
        manager = getattr(app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return None
        return manager.get_plugin("BlinkCamPlugin")

    def wyze_plugin():
        """The loaded Wyze camera plugin, or None if it failed to load."""
        manager = getattr(app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return None
        return manager.get_plugin("WyzeCamPlugin")

    def token_page(status=401, error="", value=""):
        """Fallback gate for a server with no web password set.

        The normal browser paths never show this: visitors sign in with an
        account, and the owner's pages ask for the password.
        """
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

    def owner_gate(request):
        """The owner's password prompt -- never a token form.

        A token still opens these pages when it is already known (an old
        printed address, or a device holding the cookie), but nothing asks
        a visitor to type one any more: the browser-facing way in is the
        account, and the owner's own pages take the password.
        """
        if password_required:
            raise web.HTTPSeeOther(
                "/unlock?next=" + quote(request.rel_url.path_qs, safe=""))
        return token_page(401)

    def page_response(path):
        """Always revalidate a page shell so versioned CSS/JS take effect."""
        resp = web.FileResponse(path)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    def index_response():
        return page_response(index_path)

    async def index(request):
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            supplied = ""             # a stale link is simply ignored
        if token_required and supplied:
            resp = index_response()
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            # A token is the stronger secret, so it also opens the plugins
            # the password protects.
            resp.set_cookie(UNLOCK_COOKIE, _unlock_session(), httponly=True,
                            samesite="Strict", path="/",
                            max_age=UNLOCK_SECONDS)
            return resp
        # Whoever the account gate let through may see the chat page:
        # a signed-in account, or this machine itself.
        return index_response()

    async def homo(request):
        """The HoMo Browser shell, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(homo_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(homo_path)

    async def coder(request):
        """The HoMo Coder shell, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(WEB_DIR / "coder.html")
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(WEB_DIR / "coder.html")

    async def terminal_page(request):
        """HoMo Terminal, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(WEB_DIR / "terminal.html")
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(WEB_DIR / "terminal.html")

    async def vision(request):
        """The HoMo Vision media player, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(vision_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(vision_path)

    def pics_spawn():
        """Start HoMo Pics' own server once, when it is not already up."""
        script = PICS_DIR / "homo_pics.py"
        if not script.is_file():
            return False
        with _pics_start_lock:
            if time.monotonic() - _pics_started_at[0] < 20:
                return False                # a launch is already in flight
            _pics_started_at[0] = time.monotonic()
        try:
            subprocess.Popen(
                [sys.executable, str(script)], cwd=str(PICS_DIR),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
        except Exception as exc:
            print(f"[web] HoMo Pics would not start: {exc}", flush=True)
            return False
        return True

    async def pics_up(seconds=10.0):
        """Wait for the Pics port to accept connections."""
        parsed = urlparse(PICS_URL)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                _reader, writer = await asyncio.open_connection(host, port)
                writer.close()
                return True
            except OSError:
                await asyncio.sleep(0.25)
        return False

    async def pics(request):
        """HoMo Pics on Sepian's origin: its page, assets and Adam calls."""
        supplied = request.query.get("t")
        cookie = False
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            cookie = True
        elif token_required and not authorized(request):
            return owner_gate(request)
        if request.path == "/pics":
            raise web.HTTPFound("/pics/")   # so relative links resolve
        tail = request.match_info.get("tail", "")
        url = f"{PICS_URL}/{tail}"
        query = [(k, v) for k, v in request.query.items() if k != "t"]
        if query:
            url += "?" + "&".join(f"{quote(k)}={quote(v)}" for k, v in query)
        body = await request.read()
        headers = {}
        ctype = request.headers.get("Content-Type")
        if ctype:
            headers["Content-Type"] = ctype
        # Diffusion on Adam's card can take minutes; do not cut it short.
        timeout = ClientTimeout(total=1260)
        response = None
        for attempt in (0, 1):
            try:
                async with ClientSession(timeout=timeout) as session:
                    async with session.request(request.method, url,
                                               data=body or None,
                                               headers=headers) as upstream:
                        payload = await upstream.read()
                        response = web.Response(body=payload,
                                                status=upstream.status)
                        for name in ("Content-Type", "Cache-Control"):
                            if name in upstream.headers:
                                response.headers[name] = upstream.headers[name]
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Nothing listening yet: launching it is the whole point.
                if attempt == 0 and pics_spawn() and await pics_up():
                    continue
                print(f"[web] HoMo Pics is unreachable: {exc}", flush=True)
                return web.json_response({
                    "ok": False,
                    "error": "HoMo Pics is not running. Start it with "
                             f"python3 {PICS_DIR / 'homo_pics.py'}",
                }, status=502)
        if cookie:
            response.set_cookie("sepian_token", token, httponly=True,
                                samesite="Lax", path="/")
        return response

    async def tunes(request):
        """The HoMo Tunes music player, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(tunes_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(tunes_path)

    async def memory_page(request):
        """HoMo Memory Optimizer, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(memory_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(memory_path)

    async def wyze_page(request):
        """The Wyze Cameras page, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(wyze_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(wyze_path)

    async def blink_page(request):
        """The Blink Cameras page, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(blink_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(blink_path)

    async def file_roller(request):
        """The HoMo File Roller shell, behind the same token as Sepian."""
        supplied = request.query.get("t")
        if token_required and supplied and not secrets.compare_digest(
                supplied, token):
            return owner_gate(request)
        if token_required and supplied:
            resp = page_response(files_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return owner_gate(request)
        return page_response(files_path)

    async def login(request):
        """Accept a startup token when one is presented, then get out of the way.

        The token form is gone: a `?t=` link still sets the cookie so old
        printed addresses keep working, and everyone else is sent to the
        account page (or home, on this machine).
        """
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
            resp.set_cookie(UNLOCK_COOKIE, _unlock_session(), httponly=True,
                            samesite="Strict", path="/",
                            max_age=UNLOCK_SECONDS)
            raise resp
        # No token is asked for: send the visitor where they can get in.
        raise web.HTTPSeeOther("/account" if needs_account(request) else "/")

    def unlock_page(error="", next_url="/", status=200):
        """The password form, in the same shape as the token form."""
        from html import escape
        note = ("" if not error else
                '<p class="err" role="alert">That password did not match.</p>'
                if error == "bad" else
                '<p class="err" role="alert">Too many tries — wait a minute.'
                '</p>')
        return web.Response(
            status=status, content_type="text/html",
            text=f"""<!doctype html>
<html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Sepian — password required</title>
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
<main>
<h1>This part of Sepian is gated</h1>
<p>Chatting, the microphone and the replies stay open. Settings, Files and the
other HoMo apps need the password saved on this computer in
<code>~/sepian_server_mount/web_password</code>.</p>
{note}
<form method=post action="/unlock">
  <input type=hidden name=next value="{escape(next_url)}">
  <label for=pw>Password</label>
  <input id=pw name=password type=password autocomplete=current-password
         autocapitalize=none autocorrect=off spellcheck=false autofocus>
  <button type=submit>Unlock</button>
</form>
</main>
</html>""")

    def unlock_next(raw):
        """Only ever send the browser back to a path on this server."""
        value = str(raw or "/")
        if not value.startswith("/") or value.startswith("//"):
            return "/"
        return value

    def account_page(status=200, error="", value="", next_url="/",
                     account=None):
        """Sign in or create the account that Sepian now requires."""
        from html import escape
        note = (f'<p class="err" role="alert">{escape(error)}</p>'
                if error else "")
        if account:
            body = f"""
<p>Signed in as <strong>{escape(account.get('name') or '')}</strong>.
Your conversation is saved under this account, and Sepian knows your name.</p>
<form method=post action="/account">
  <input type=hidden name=next value="{escape(next_url)}">
  <button type=submit name=action value=logout class=secondary>Sign out</button>
</form>"""
        else:
            body = f"""
<p>Sepian needs an account before it will talk. Sign in, or create one
below: an account names you in the conversation and saves your chat. It does
not open the settings or files pages.</p>
{note}
<form method=post action="/account">
  <input type=hidden name=next value="{escape(next_url)}">
  <label for=user>Username</label>
  <input id=user name=user value="{escape(value)}" autocomplete=username
         autocapitalize=none autocorrect=off spellcheck=false autofocus
         required>
  <label for=pw>Password</label>
  <input id=pw name=password type=password autocomplete=current-password
         autocapitalize=none autocorrect=off spellcheck=false required
         minlength=8>
  <button type=submit name=action value=login>Sign in</button>
  <button type=submit name=action value=create class=secondary>Create account</button>
</form>"""
        return web.Response(
            status=status, content_type="text/html",
            text=f"""<!doctype html>
<html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Sepian — sign in</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin:0; min-height:100vh; display:grid; place-items:center;
         background:#11131a; color:#e7e9f0;
         font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }}
  main {{ width:min(32rem,92vw); padding:1.5rem; }}
  h1 {{ font-size:1.35rem; margin:0 0 .5rem; }}
  p {{ margin:0 0 1rem; color:#a7abbd; }}
  strong {{ color:#e7e9f0; }}
  label {{ display:block; font-weight:600; margin-bottom:.35rem; }}
  input {{ width:100%; box-sizing:border-box; padding:.7rem .8rem;
           margin-bottom:.9rem; font:inherit; color:inherit;
           background:#1b1e29; border:1px solid #333849;
           border-radius:.5rem; }}
  input:focus {{ outline:2px solid #7aa2ff; outline-offset:1px; }}
  button {{ margin-top:.4rem; width:100%; padding:.75rem 1rem; font:inherit;
            font-weight:600; color:#0b0d12; background:#7aa2ff; border:0;
            border-radius:.5rem; cursor:pointer; }}
  button.secondary {{ color:#e7e9f0; background:#252a38;
                      border:1px solid #3a4154; }}
  .err {{ color:#ff9a9a; font-weight:600; }}
</style>
<main>
<h1>Sign in to Sepian</h1>
{body}
</main>
</html>""")

    async def unlock(request):
        """Take the password once and remember it in a session cookie."""
        next_url = unlock_next(request.query.get("next") or "/")
        if not password_required:
            raise web.HTTPSeeOther(next_url)
        if request.method == "POST":
            client = request.remote or "?"
            blocked = _unlock_blocked(client)
            if blocked:
                return unlock_page("busy", next_url, status=429)
            data = await request.post()
            next_url = unlock_next(data.get("next") or next_url)
            supplied = str(data.get("password") or "")
            if supplied and secrets.compare_digest(supplied, password):
                _unlock_cleared(client)
                resp = web.HTTPSeeOther(next_url)
                resp.set_cookie(UNLOCK_COOKIE, _unlock_session(),
                                httponly=True, samesite="Strict",
                                path="/", max_age=UNLOCK_SECONDS)
                raise resp
            _unlock_failed(client)
            await asyncio.sleep(0.4)
            return unlock_page("bad", next_url, status=403)
        if unlocked(request):
            raise web.HTTPSeeOther(next_url)
        return unlock_page("", next_url)

    # ---- chat accounts ---------------------------------------------------
    # A visitor may make an account for themselves: it names them in the
    # conversation and gives their chat a file of its own. It never opens
    # the gated pages, so none of these routes ask for the password.

    def set_account_cookie(resp, account):
        """Remember the account on this browser for the next 30 days."""
        token = web_accounts.session_open(account["name"], account["key"])
        resp.set_cookie(ACCOUNT_COOKIE, token, httponly=True,
                        samesite="Lax", path="/",
                        max_age=web_accounts.SESSION_SECONDS)
        return resp

    def account_sign_in(account):
        resp = web.json_response({
            "ok": True, "name": account["name"],
            "chat": web_accounts.chat_key(account["key"]),
        })
        return set_account_cookie(resp, account)

    def account_client(request):
        """Throttle sign-ins per real client, not per local proxy.

        Through cloudflared every request arrives from 127.0.0.1, so using
        the peer address would let one bad phone lock out every other one.
        """
        return "account:" + (_forwarded_client(request)
                             or request.remote or "?")

    async def account(request):
        """The required sign-in page, for every device but this machine."""
        next_url = unlock_next(request.query.get("next") or "/")
        if request.method == "POST":
            data = await request.post()
            next_url = unlock_next(data.get("next") or next_url)
            action = str(data.get("action") or "login").strip().lower()
            client = account_client(request)
            if action == "logout":
                web_accounts.session_close(
                    request.cookies.get(ACCOUNT_COOKIE))
                resp = web.HTTPSeeOther("/account")
                resp.del_cookie(ACCOUNT_COOKIE, path="/")
                raise resp
            blocked = _unlock_blocked(client)
            if blocked:
                return account_page(
                    429, f"Too many tries — wait {blocked}s.",
                    str(data.get("user") or ""), next_url)
            user = str(data.get("user") or "")
            password = str(data.get("password") or "")
            try:
                if action == "create":
                    found = web_accounts.register(user, password)
                    print(f"[web] account created: {found['name']}",
                          flush=True)
                else:
                    found = web_accounts.authenticate(user, password)
            except web_accounts.AccountError as exc:
                _unlock_failed(client)
                await asyncio.sleep(0.3)
                return account_page(403, str(exc), user, next_url)
            _unlock_cleared(client)
            resp = web.HTTPSeeOther(next_url)
            set_account_cookie(resp, found)
            raise resp
        return account_page(200, "", "", next_url,
                            account=_account_for(request))

    async def api_account(request):
        account = _account_for(request)
        return web.json_response({
            "ok": True,
            "name": (account or {}).get("name") or "",
            "chat": (web_accounts.chat_key(account.get("key"))
                     if account else ""),
        })

    async def api_account_register(request):
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        client = account_client(request)
        blocked = _unlock_blocked(client)
        if blocked:
            return web.json_response(
                {"ok": False, "error": f"Too many tries — wait {blocked}s."},
                status=429)
        try:
            data = await request.json()
        except Exception:
            data = {}
        try:
            account = web_accounts.register(data.get("user"),
                                            data.get("password"))
        except web_accounts.AccountError as exc:
            _unlock_failed(client)
            await asyncio.sleep(0.2)
            return web.json_response({"ok": False, "error": str(exc)},
                                     status=400)
        _unlock_cleared(client)
        print(f"[web] account created: {account['name']}", flush=True)
        return account_sign_in(account)

    async def api_account_login(request):
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        client = account_client(request)
        blocked = _unlock_blocked(client)
        if blocked:
            return web.json_response(
                {"ok": False, "error": f"Too many tries — wait {blocked}s."},
                status=429)
        try:
            data = await request.json()
        except Exception:
            data = {}
        try:
            account = web_accounts.authenticate(data.get("user"),
                                                data.get("password"))
        except web_accounts.AccountError as exc:
            _unlock_failed(client)
            await asyncio.sleep(0.4)
            return web.json_response({"ok": False, "error": str(exc)},
                                     status=403)
        _unlock_cleared(client)
        return account_sign_in(account)

    async def api_account_logout(request):
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        web_accounts.session_close(request.cookies.get(ACCOUNT_COOKIE))
        resp = web.json_response({"ok": True})
        resp.del_cookie(ACCOUNT_COOKIE, path="/")
        return resp

    async def ws_handler(request):
        if not (authorized(request) or chat_open(request)):
            return web.Response(status=401)
        if not same_origin(request):
            return web.Response(status=403)
        chat_id = _connection_chat(request, request.query.get("chat"))
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        queue = asyncio.Queue()
        hub.register(queue, chat_id)

        async def sender():
            while True:
                payload = await queue.get()
                if ws.closed:
                    return
                await ws.send_str(payload)

        sender_task = asyncio.ensure_future(sender())
        try:
            # Settings are part of what the password protects, so an
            # unauthenticated chat page gets the state but not the config.
            await ws.send_str(json.dumps(
                {"type": "state", "state": app.snapshot(chat_id),
                 "settings": (app.settings_snapshot()
                              if authorized(request) else None)},
                default=str))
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
                    # The socket carries the chat, but the buttons behind it
                    # (quit, restart, lights) are part of what the password
                    # protects, so an unauthenticated page cannot fire them.
                    if authorized(request):
                        data["chat"] = chat_id
                        _dispatch(app, data.get("name"), data)
        except Exception as e:
            print(f"[web] ws closed: {e}", flush=True)
        finally:
            sender_task.cancel()
            hub.unregister(queue)
        return ws

    async def api_head(request):
        """Only the head state: the desktop body polls this one."""
        bad = guard(request)
        if bad:
            return bad
        head = app.head.snapshot() if hasattr(app, "head") else {}
        return web.json_response({"ok": True, "head": head})

    async def api_state(request):
        bad = guard(request)
        if bad:
            return bad
        chat_id = _connection_chat(request, request.query.get("chat"))
        account = _account_for(request)
        return web.json_response(
            {"ok": True, "state": app.snapshot(chat_id),
             "account": ({"name": account["name"]} if account else None),
             "settings": (app.settings_snapshot()
                          if authorized(request) else None)},
            dumps=lambda o: json.dumps(o, default=str))

    async def api_link(request):
        """The newest public link, for the TV/phone block on the page."""
        bad = guard(request)
        if bad:
            return bad
        page_url = ""
        minted = ""
        try:
            if LINK_FILE.exists():
                page_url = LINK_FILE.read_text(encoding="utf-8").strip()
                from datetime import datetime as _datetime
                minted = _datetime.fromtimestamp(
                    LINK_FILE.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except Exception as e:
            print(f"[web] could not read the last link: {e}", flush=True)
        tunnel = ""
        if page_url:
            from urllib.parse import urlparse
            parsed = urlparse(page_url)
            if parsed.netloc:
                tunnel = f"{parsed.scheme}://{parsed.netloc}"
        return web.json_response({"ok": True, "page": page_url,
                                  "tunnel": tunnel, "minted": minted})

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

    async def api_gpu_memory(request):
        """Read or clean the model box's GPU memory, on the page's behalf.

        GET  returns Adam's snapshot mapped onto the page's shape.
        POST forwards {"action": "optimize", "unload_models": true}; Adam only
        releases a pipeline when the card is idle, so a render in flight is
        never disturbed and the next request reloads the model as before.
        """
        bad = guard(request)
        if bad:
            return bad
        url = GPU_MEMORY_URL + "/memory"
        headers = {}
        if GPU_MEMORY_TOKEN:
            headers["X-Image-Token"] = GPU_MEMORY_TOKEN
        timeout = ClientTimeout(total=90)
        started = 0.0
        try:
            async with ClientSession(timeout=timeout) as session:
                if request.method != "POST":
                    async with session.get(url, headers=headers) as response:
                        snapshot = await response.json(content_type=None)
                    return web.json_response(_gpu_memory_view(snapshot))
                if not same_origin(request):
                    return web.json_response({"ok": False, "error": "bad origin"},
                                             status=403)
                try:
                    body = await request.json()
                except Exception:
                    body = {}
                started = time.time()
                async with session.post(url, json=body,
                                        headers=headers) as response:
                    result = await response.json(content_type=None)
        except Exception as exc:
            print(f"[web] gpu memory forward failed: {exc}", flush=True)
            return web.json_response(
                {"ok": False,
                 "error": f"cannot reach the model box at {GPU_MEMORY_URL}: "
                          f"{exc}"}, status=502)
        if not isinstance(result, dict):
            return web.json_response(
                {"ok": False, "error": "the model box returned an odd reply"},
                status=502)
        return web.json_response({
            "ok": True,
            "source": "adam",
            "summary": result.get("summary") or "Cleanup finished.",
            "actions": result.get("actions") or [],
            "seconds": round(time.time() - started, 2),
            "before": _gpu_memory_view(result.get("before") or {}),
            "after": _gpu_memory_view(result.get("after") or {}),
        })

    async def api_models(request):
        """Which model Sepian uses for what, and where each one lives."""
        bad = guard(request)
        if bad:
            return bad
        try:
            snapshot = await _models_snapshot(app)
        except Exception as exc:
            print(f"[web] models snapshot failed: {exc}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)},
                                     status=500)
        return web.json_response(snapshot)

    async def api_models_main(request):
        """Make a model Sepian's main one, or change back to the last one."""
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        if data.get("revert"):
            previous = app.cfg.get("main_model_previous")
            if not isinstance(previous, dict) or not previous.get("model"):
                return web.json_response(
                    {"ok": False, "error": "no previous main model saved"},
                    status=400)
            target = dict(previous)
            app.cfg.pop("main_model_previous", None)
        else:
            model = str(data.get("model") or "").strip()
            url = str(data.get("url") or "").strip()
            stype = str(data.get("type") or "ollama").strip().lower()
            if not model or not url:
                return web.json_response(
                    {"ok": False, "error": "model and url are required"},
                    status=400)
            try:
                num_ctx = int(data.get("num_ctx") or 0)
            except (TypeError, ValueError):
                num_ctx = 0
            target = {"model": model, "server_url": url,
                      "server_type": stype}
            if num_ctx > 0:
                target["num_ctx"] = num_ctx
            if data.get("disable_thinking"):
                # Local reasoning models otherwise think for minutes before
                # their first visible word; this model thinks past 300 tokens
                # on a greeting. The previous value comes back on "Change
                # back".
                target["disable_model_thinking"] = True
            for key in ("request_timeout", "stream_chunk_timeout"):
                try:
                    seconds = int(data.get(key) or 0)
                except (TypeError, ValueError):
                    seconds = 0
                if seconds > 0:
                    target[key] = seconds
            current = (app.cfg.get("model"), app.cfg.get("server_url"),
                       app.cfg.get("server_type"))
            if (model, url, stype) != current:
                # One level of undo: whatever Sepian used before this switch
                # is exactly what "Change back" restores.
                app.cfg["main_model_previous"] = {
                    "model": app.cfg.get("model"),
                    "server_url": app.cfg.get("server_url"),
                    "server_type": app.cfg.get("server_type"),
                    "num_ctx": app.cfg.get("num_ctx"),
                    "disable_model_thinking":
                        app.cfg.get("disable_model_thinking"),
                    "request_timeout": app.cfg.get("request_timeout"),
                    "stream_chunk_timeout":
                        app.cfg.get("stream_chunk_timeout"),
                }
        app.cfg["model"] = target["model"]
        app.cfg["server_url"] = (target.get("server_url")
                                 or app.cfg.get("server_url"))
        app.cfg["server_type"] = target.get("server_type") or "ollama"
        if target.get("num_ctx"):
            app.cfg["num_ctx"] = target["num_ctx"]
        if "disable_model_thinking" in target:
            app.cfg["disable_model_thinking"] = bool(
                target["disable_model_thinking"])
        for key in ("request_timeout", "stream_chunk_timeout"):
            if target.get(key):
                app.cfg[key] = int(target[key])
        app._save_config()
        # The same live members apply_settings() updates, so the next turn
        # already uses the new model.
        app.model_name = app.cfg["model"]
        app.server_url = app.cfg["server_url"]
        app.server_type = app.cfg["server_type"]
        print(f"[web] main model -> {app.model_name} "
              f"({app.server_type} @ {app.server_url})", flush=True)
        return web.json_response({
            "ok": True,
            "model": app.model_name,
            "server_url": app.server_url,
            "server_type": app.server_type,
            "num_ctx": app.cfg.get("num_ctx"),
            "previous": app.cfg.get("main_model_previous"),
        })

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
        # The tool call runs in the model's thread later, so carry this
        # visitor's own unlock session with the turn: SelfDev and
        # ApprovedShell then answer to them and to nobody else.
        origin = request.cookies.get(UNLOCK_COOKIE) or ""
        chat_id = _connection_chat(request, data.get("chat"))
        account = _account_for(request)
        user = str((account or {}).get("name") or "")
        app.root.after(0, app.submit_text, text, origin, chat_id, user)
        return web.json_response({"ok": True, "chat": chat_id,
                                  "user": user})

    async def api_action(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        # Chat actions follow the same rule as the socket: this machine's
        # own connections share one conversation, other devices keep theirs.
        data["chat"] = _connection_chat(request, data.get("chat"))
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

    async def api_say(request):
        """One cartoon line, spoken in that character's real voice."""
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"},
                                     status=400)
        who = str(data.get("who") or "").strip().lower()
        text = str(data.get("text") or "")
        # TTS can take a second. Run it off the event loop so one phone
        # waiting for a line does not hold up the chat socket.
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None, app.cast_voice, who, text)
        return web.json_response(result)

    async def api_wide(request):
        """Cartoon mode from the page button: stage full width, chat aside."""
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        try:
            data = await request.json()
        except Exception:
            data = {}
        head = getattr(app, "head", None)
        set_wide = getattr(head, "set_wide", None)
        if not callable(set_wide):
            return web.json_response({"ok": False,
                                      "error": "no web head"}, status=501)
        on = data.get("on")
        if on is None:
            on = data.get("wide")
        if on is None:
            on = True
        if isinstance(on, str):
            on = on.strip().lower() not in ("", "0", "false", "no", "off")
        state = set_wide(bool(on))
        return web.json_response({"ok": True, "wide": bool(state)})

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
        origin = request.cookies.get(UNLOCK_COOKIE) or ""
        result = await loop.run_in_executor(
            None, app.transcribe_voice, data, direct, origin)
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

    async def api_audio(request):
        """Read or set the speaker and microphone volume of this computer."""
        bad = guard(request)
        if bad:
            return bad
        loop = asyncio.get_running_loop()
        if request.method == "GET":
            return web.json_response(
                await loop.run_in_executor(None, homo_audio.state))
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"},
                                     status=400)
        result = await loop.run_in_executor(
            None, homo_audio.set_level, str(data.get("target") or ""),
            data.get("percent"), data.get("muted"))
        return web.json_response(result)

    async def terminal_ws(request):
        """A real shell in a PTY for the HoMo Terminal page.

        The PTY is the shell the person at the keyboard drives; nothing is
        typed here by Sepian. Output, input and resizes travel over this one
        socket, and the child is killed when the socket closes.
        """
        if not authorized(request):
            return web.Response(status=401)
        if not same_origin(request):
            return web.Response(status=403)
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=1024 * 1024)
        await ws.prepare(request)
        loop = asyncio.get_running_loop()

        try:
            master_fd, slave_fd = pty.openpty()
        except OSError as exc:
            await ws.send_str(json.dumps(
                {"type": "error", "error": f"Could not open a terminal: {exc}"}))
            await ws.close()
            return ws

        shell = os.environ.get("SHELL") or "/bin/bash"
        env = os.environ.copy()
        env.setdefault("TERM", "xterm-256color")
        env.setdefault("COLORTERM", "truecolor")
        try:
            proc = subprocess.Popen(
                [shell, "-l"], stdin=slave_fd, stdout=slave_fd,
                stderr=slave_fd, cwd=os.path.expanduser("~"), env=env,
                start_new_session=True, close_fds=True)
        except OSError as exc:
            os.close(master_fd)
            os.close(slave_fd)
            await ws.send_str(json.dumps(
                {"type": "error", "error": f"Could not start {shell}: {exc}"}))
            await ws.close()
            return ws
        os.close(slave_fd)
        _resize_pty(master_fd, 120, 32)

        queue: asyncio.Queue = asyncio.Queue()

        def on_readable():
            try:
                chunk = os.read(master_fd, 65536)
            except OSError:
                chunk = b""
            if chunk:
                queue.put_nowait(chunk)
                return
            try:
                loop.remove_reader(master_fd)
            except Exception:
                pass
            queue.put_nowait(None)

        loop.add_reader(master_fd, on_readable)

        async def pump():
            while True:
                chunk = await queue.get()
                if chunk is None or ws.closed:
                    break
                await ws.send_str(json.dumps(
                    {"type": "output",
                     "data": chunk.decode("utf-8", "replace")}))

        pump_task = asyncio.ensure_future(pump())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                kind = data.get("type")
                if kind == "input":
                    text = str(data.get("data") or "")
                    if not text:
                        continue
                    try:
                        os.write(master_fd, text.encode("utf-8", "replace"))
                    except OSError:
                        break
                elif kind == "resize":
                    _resize_pty(master_fd, data.get("cols", 120),
                                data.get("rows", 32))
        except Exception as exc:
            print(f"[web] terminal socket closed: {exc}", flush=True)
        finally:
            pump_task.cancel()
            try:
                loop.remove_reader(master_fd)
            except Exception:
                pass
            try:
                os.close(master_fd)
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        return ws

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

    # ---- Wyze cameras --------------------------------------------------
    def wyze_or_503():
        """(plugin, error response) for every Wyze route."""
        plugin = wyze_plugin()
        if plugin is None:
            return None, web.json_response(
                {"ok": False, "error": "The Wyze camera plugin is not loaded."},
                status=503)
        return plugin, None

    async def api_wyze_state(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        return web.json_response(await run_blink(plugin.web_state))

    async def api_wyze_connect(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_connect,
            str(data.get("email") or ""),
            str(data.get("password") or ""),
            str(data.get("key_id") or ""),
            str(data.get("api_key") or ""),
            str(data.get("totp_key") or ""),
        ))

    async def api_wyze_disconnect(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        return web.json_response(await run_blink(plugin.web_disconnect))

    async def api_wyze_refresh(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        return web.json_response(await run_blink(plugin.web_refresh))

    async def api_wyze_power(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_power,
            bool(data.get("on", True)),
            str(data.get("camera") or ""),
        ))

    async def api_wyze_restart(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_restart, str(data.get("camera") or "")))

    async def api_wyze_motion(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_motion,
            bool(data.get("on", True)),
            str(data.get("camera") or ""),
        ))

    async def api_wyze_sound(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_sound,
            bool(data.get("on", True)),
            str(data.get("camera") or ""),
        ))

    async def api_wyze_volume(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_volume, data.get("level")))

    # ---- Blink cameras -------------------------------------------------
    def blink_or_503():
        """(plugin, error response) for every Blink route."""
        plugin = blink_plugin()
        if plugin is None:
            return None, web.json_response(
                {"ok": False, "error": "The Blink camera plugin is not loaded."},
                status=503)
        return plugin, None

    async def blink_body(request):
        """JSON body of a Blink POST, or {} when it is empty."""
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    async def run_blink(call, *args, **kwargs):
        """Run a blocking plugin call off the event loop, errors included."""
        try:
            return await asyncio.to_thread(call, *args, **kwargs)
        except Exception as exc:
            print(f"[web] blink call failed: {exc}", flush=True)
            return {"ok": False, "error": str(exc)}

    async def api_blink_state(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        return web.json_response(await run_blink(plugin.web_state))

    async def api_blink_connect(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_connect,
            str(data.get("email") or ""),
            str(data.get("password") or ""),
            str(data.get("code") or ""),
        ))

    async def api_blink_disconnect(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        return web.json_response(await run_blink(plugin.web_disconnect))

    async def api_blink_refresh(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        return web.json_response(await run_blink(plugin.web_refresh))

    async def api_blink_arm(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_arm,
            bool(data.get("armed", True)),
            str(data.get("camera") or ""),
        ))

    async def api_blink_snapshot(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_snapshot, str(data.get("camera") or "")))

    async def api_blink_clip(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_clip, str(data.get("camera") or "")))

    async def api_blink_image(request):
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        force = request.query.get("force") in ("1", "true", "yes")
        path = await run_blink(
            plugin.web_image, request.query.get("camera") or "", force)
        if not isinstance(path, Path) or not path.is_file():
            return web.Response(status=404)
        return web.Response(body=path.read_bytes(),
                            content_type="image/jpeg",
                            headers={"Cache-Control": "no-cache"})

    # ---- Live view relay ------------------------------------------------
    async def mjpeg_relay(request, command):
        """Relay JPEG frames from ffmpeg as multipart/x-mixed-replace."""
        response = web.StreamResponse(headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        })
        response.content_type = "multipart/x-mixed-replace; boundary=frame"
        await response.prepare(request)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            stdin=asyncio.subprocess.DEVNULL)
        buffer = b""
        try:
            while True:
                chunk = await process.stdout.read(65536)
                if not chunk:
                    break
                buffer += chunk
                while True:
                    start = buffer.find(b"\xff\xd8")
                    if start < 0:
                        buffer = buffer[-2:]
                        break
                    end = buffer.find(b"\xff\xd9", start + 2)
                    if end < 0:
                        buffer = buffer[start:]
                        break
                    frame = buffer[start:end + 2]
                    buffer = buffer[end + 2:]
                    await response.write(
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(frame)).encode() + b"\r\n\r\n"
                        + frame + b"\r\n")
        except (ConnectionResetError, asyncio.CancelledError, BrokenPipeError):
            pass
        finally:
            if process.returncode is None:
                process.kill()
                try:
                    await process.wait()
                except Exception:
                    pass
        return response

    async def api_wyze_live(request):
        """A camera's RTSP stream from the local Wyze bridge, as MJPEG."""
        bad = guard(request)
        if bad:
            return bad
        plugin, error = wyze_or_503()
        if error:
            return error
        info = await asyncio.to_thread(
            plugin.live_source, request.query.get("camera") or "")
        if not info.get("ok"):
            return web.json_response(
                {"ok": False, "error": info.get("error") or "no stream"},
                status=409)
        return await mjpeg_relay(request, [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-rtsp_transport", "tcp", "-i", info["source"],
            "-an", "-f", "mjpeg", "-q:v", "6", "-r", "12", "pipe:1"])

    async def api_blink_live_start(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        plugin, error = blink_or_503()
        if error:
            return error
        data = await blink_body(request)
        return web.json_response(await run_blink(
            plugin.web_live_start, str(data.get("camera") or "")))

    async def api_blink_live_stop(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        plugin, error = blink_or_503()
        if error:
            return error
        return web.json_response(await run_blink(plugin.web_live_stop))

    async def api_blink_live(request):
        """The running Blink live view, converted to MJPEG for the page."""
        bad = guard(request)
        if bad:
            return bad
        plugin, error = blink_or_503()
        if error:
            return error
        url = plugin.live_url()
        if not url:
            return web.json_response(
                {"ok": False, "error": "No Blink live view is running."},
                status=409)
        return await mjpeg_relay(request, [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-probesize", "32", "-analyzeduration", "0",
            "-i", url, "-an", "-f", "mjpeg", "-q:v", "6", "-r", "12",
            "pipe:1"])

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

    # ---- Adam's telephone line ----------------------------------------
    # Twilio posts here from the public internet.  Each webhook is checked
    # against the account's auth token before it is allowed to do anything;
    # the audio route uses a short HMAC tag instead.

    async def phone_form(request):
        try:
            posted = await request.post()
        except Exception:
            posted = {}
        return {str(key): str(value) for key, value in posted.items()}

    def phone_signature_bad(request, form):
        supplied = request.headers.get("X-Twilio-Signature", "")
        if phone.verify(request.path_qs, form, supplied):
            return None
        print(f"[phone] rejected {request.path}: bad signature", flush=True)
        return web.Response(status=403, text="invalid signature")

    async def phone_voice(request):
        form = await phone_form(request)
        bad = phone_signature_bad(request, form)
        if bad:
            return bad
        xml = await asyncio.to_thread(
            phone.greeting_twiml, form.get("CallSid", ""), form.get("From", ""))
        return web.Response(text=xml, content_type="application/xml")

    async def phone_turn(request):
        form = await phone_form(request)
        bad = phone_signature_bad(request, form)
        if bad:
            return bad
        sid = request.query.get("c") or form.get("CallSid", "")
        xml = await asyncio.to_thread(
            phone.handle_turn, sid, form.get("From", ""),
            form.get("SpeechResult", ""), form.get("Confidence", ""))
        return web.Response(text=xml, content_type="application/xml")

    async def phone_wait(request):
        form = await phone_form(request)
        bad = phone_signature_bad(request, form)
        if bad:
            return bad
        sid = request.query.get("c") or form.get("CallSid", "")
        xml = await asyncio.to_thread(phone.handle_wait, sid)
        return web.Response(text=xml, content_type="application/xml")

    async def phone_out(request):
        form = await phone_form(request)
        bad = phone_signature_bad(request, form)
        if bad:
            return bad
        # Key the outbound session by Twilio's real CallSid so the status
        # callback, the hangup button and the saved transcript all land in
        # the same session.  The query id only names the message clip.
        sid = form.get("CallSid") or request.query.get("c", "")
        key = request.query.get("k", "")
        xml = await asyncio.to_thread(
            phone.outbound_twiml, sid, form.get("To", ""), key)
        return web.Response(text=xml, content_type="application/xml")

    async def phone_voicemail(request):
        form = await phone_form(request)
        bad = phone_signature_bad(request, form)
        if bad:
            return bad
        sid = request.query.get("c") or form.get("CallSid", "")
        xml = await asyncio.to_thread(phone.voicemail_twiml, sid, form)
        return web.Response(text=xml, content_type="application/xml")

    async def phone_status(request):
        form = await phone_form(request)
        bad = phone_signature_bad(request, form)
        if bad:
            return bad
        await asyncio.to_thread(phone.call_status, form)
        return web.Response(text="ok")

    async def phone_audio(request):
        name = str(request.match_info.get("name") or "")
        key = name[:-4] if name.endswith(".wav") else ""
        path = phone.clip_path(key)
        cfg = sepian_phone.load_config()
        supplied = request.query.get("h", "")
        if (path is None or not supplied
                or not secrets.compare_digest(
                    supplied, sepian_phone.audio_token(key, cfg))):
            return web.Response(status=404)
        return web.FileResponse(
            path, headers={"Cache-Control": "public, max-age=600"})

    async def phone_page(request):
        path = WEB_DIR / "phone.html"
        if not path.is_file():
            return web.Response(status=404, text="phone page is missing")
        return web.Response(
            body=path.read_bytes(), content_type="text/html",
            headers={"Cache-Control": "no-cache"})

    async def api_phone_state(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(await asyncio.to_thread(phone.state))

    async def api_phone_call(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        to = str(data.get("to") or "").strip()
        message = str(data.get("message") or "").strip()[:400]
        if not to:
            return web.json_response({"ok": False, "error": "a number is required"},
                                     status=400)
        result = await asyncio.to_thread(phone.place_call, to, message)
        return web.json_response(result)

    async def api_phone_hangup(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        result = await asyncio.to_thread(
            phone.hangup, str(data.get("sid") or ""))
        return web.json_response(result)

    async def api_phone_contacts(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        action = str(data.get("action") or "add").lower()
        if action == "remove":
            result = await asyncio.to_thread(
                phone.remove_contact, str(data.get("number") or ""))
        else:
            result = await asyncio.to_thread(
                phone.add_contact, str(data.get("name") or ""),
                str(data.get("number") or ""))
        return web.json_response(result)

    async def api_phone_vcf(request):
        # A tokenised URL lets Android's browser or DownloadManager fetch
        # the card without the Sepian login cookie.  Without the token the
        # owner guard still applies.
        supplied = request.query.get("t", "")
        token_ok = bool(supplied) and secrets.compare_digest(
            supplied, sepian_phone.vcf_token(sepian_phone.load_config()))
        if not token_ok:
            bad = guard(request)
            if bad:
                return bad
        body = phone.vcard()
        if not body:
            return web.Response(status=404, text="no phone number is set up")
        return web.Response(
            text=body, content_type="text/x-vcard", charset="utf-8",
            headers={"Content-Disposition": 'attachment; filename="Adam-Sepian.vcf"',
                     "Cache-Control": "no-store"})

    async def api_phone_recording(request):
        bad = guard(request)
        if bad:
            return bad
        recording = str(request.query.get("sid") or "")
        try:
            data, mime = await asyncio.to_thread(
                phone.recording_audio, recording)
        except (ValueError, RuntimeError) as exc:
            return web.json_response({"ok": False, "error": str(exc)},
                                     status=400)
        return web.Response(body=data, content_type=mime or "audio/mpeg",
                            headers={"Cache-Control": "private, max-age=3600"})

    server = web.Application(
        client_max_size=32 * 1024 * 1024,
        middlewares=[account_gate, password_gate, no_cross_site_writes],
    )
    async def manifest(request):
        """Web app manifest, so a phone can install this as an app."""
        return web.Response(
            body=(WEB_DIR / "manifest.webmanifest").read_bytes(),
            content_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"})

    async def tape_measure(request):
        """The public download page for the Tape Measure Android app.

        No token, no password and no account: the page and the APK beside it
        are meant for anyone the address reaches.
        """
        return web.Response(
            body=tape_measure_path.read_bytes(),
            content_type="text/html",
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
    server.router.add_route("*", "/pics", pics)
    server.router.add_route("*", "/pics/{tail:.*}", pics)
    server.router.add_get("/blink", blink_page)
    server.router.add_get("/wyze", wyze_page)
    server.router.add_get("/tape-measure", tape_measure)
    server.router.add_get("/phone", phone_page)
    server.router.add_post("/phone/voice", phone_voice)
    server.router.add_post("/phone/turn", phone_turn)
    server.router.add_post("/phone/wait", phone_wait)
    server.router.add_post("/phone/out", phone_out)
    server.router.add_post("/phone/status", phone_status)
    server.router.add_post("/phone/voicemail", phone_voicemail)
    server.router.add_get("/phone/audio/{name}", phone_audio)
    server.router.add_get("/api/phone", api_phone_state)
    server.router.add_post("/api/phone/call", api_phone_call)
    server.router.add_post("/api/phone/hangup", api_phone_hangup)
    server.router.add_post("/api/phone/contacts", api_phone_contacts)
    server.router.add_get("/api/phone/contact.vcf", api_phone_vcf)
    server.router.add_get("/api/phone/recording", api_phone_recording)
    server.router.add_get("/login", login)
    server.router.add_get("/manifest.webmanifest", manifest)
    server.router.add_get("/sw.js", service_worker)
    server.router.add_post("/login", login)
    server.router.add_route("*", "/unlock", unlock)
    server.router.add_route("*", "/account", account)
    server.router.add_get("/api/account", api_account)
    server.router.add_post("/api/account/register", api_account_register)
    server.router.add_post("/api/account/login", api_account_login)
    server.router.add_post("/api/account/logout", api_account_logout)
    server.router.add_static("/static", WEB_DIR, show_index=False)
    server.router.add_get("/ws", ws_handler)
    server.router.add_get("/api/state", api_state)
    server.router.add_get("/api/head", api_head)
    server.router.add_get("/api/link", api_link)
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
    server.router.add_get("/api/gpu-memory", api_gpu_memory)
    server.router.add_post("/api/gpu-memory", api_gpu_memory)
    server.router.add_get("/api/models", api_models)
    server.router.add_post("/api/models/main", api_models_main)
    server.router.add_get("/api/face/asset", api_face_asset)
    server.router.add_post("/api/send", api_send)
    server.router.add_post("/api/action", api_action)
    server.router.add_get("/api/settings", api_settings_get)
    server.router.add_post("/api/settings", api_settings_post)
    server.router.add_post("/api/attach", api_attach)
    server.router.add_post("/api/voice", api_voice)
    server.router.add_post("/api/clientlog", api_clientlog)
    server.router.add_get("/api/tts", api_tts)
    server.router.add_post("/api/say", api_say)
    server.router.add_post("/api/wide", api_wide)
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
    server.router.add_get("/terminal", terminal_page)
    server.router.add_get("/terminal/ws", terminal_ws)
    server.router.add_get("/api/audio", api_audio)
    server.router.add_post("/api/audio", api_audio)
    server.router.add_get("/api/setup", api_setup)
    server.router.add_post("/api/setup/test", api_setup_test)
    server.router.add_post("/api/setup/scan", api_setup_scan)
    server.router.add_post("/api/setup/save", api_setup_save)
    server.router.add_post("/api/setup/skip", api_setup_skip)
    server.router.add_get("/api/boundary", api_boundary)
    server.router.add_get("/api/house", api_house)
    server.router.add_get("/api/house/file", api_house_file)
    server.router.add_get("/api/blink/state", api_blink_state)
    server.router.add_post("/api/blink/connect", api_blink_connect)
    server.router.add_post("/api/blink/disconnect", api_blink_disconnect)
    server.router.add_post("/api/blink/refresh", api_blink_refresh)
    server.router.add_post("/api/blink/arm", api_blink_arm)
    server.router.add_post("/api/blink/snapshot", api_blink_snapshot)
    server.router.add_post("/api/blink/clip", api_blink_clip)
    server.router.add_get("/api/blink/image", api_blink_image)
    server.router.add_get("/api/wyze/live", api_wyze_live)
    server.router.add_get("/api/blink/live", api_blink_live)
    server.router.add_post("/api/blink/live/start", api_blink_live_start)
    server.router.add_post("/api/blink/live/stop", api_blink_live_stop)
    server.router.add_get("/api/wyze/state", api_wyze_state)
    server.router.add_post("/api/wyze/connect", api_wyze_connect)
    server.router.add_post("/api/wyze/disconnect", api_wyze_disconnect)
    server.router.add_post("/api/wyze/refresh", api_wyze_refresh)
    server.router.add_post("/api/wyze/power", api_wyze_power)
    server.router.add_post("/api/wyze/restart", api_wyze_restart)
    server.router.add_post("/api/wyze/motion", api_wyze_motion)
    server.router.add_post("/api/wyze/sound", api_wyze_sound)
    server.router.add_post("/api/wyze/volume", api_wyze_volume)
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


# The port this server listens on. The desktop body must poll this exact
# port: a request that arrives through the tunnel carries 80/443 instead.
SERVER_PORT = 8765
_DESKTOP_AVATAR = {"proc": None}


def _desktop_avatar(action, app=None):
    """Start or stop the body-only window on the desktop.

    The window is a separate process: it needs Tk on the real display, and
    this server has no Tk of its own. It reads the head from /api/head, so
    the mouth and the mood always match the page.
    """
    proc = _DESKTOP_AVATAR["proc"]
    if action == "desktop_mode_off":
        _DESKTOP_AVATAR["proc"] = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
        # A body started by the Tk app is not in this handle; its PID file
        # is the one place both paths agree on.
        try:
            with open("/tmp/sepian_desktop_avatar.pid", encoding="utf-8") as fh:
                pid = int(fh.read().strip() or 0)
        except (OSError, ValueError):
            pid = 0
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        try:
            os.unlink("/tmp/sepian_desktop_avatar.pid")
        except OSError:
            pass
        return {"ok": True, "running": False,
                "message": "Adam left the desktop"}
    if proc is not None and proc.poll() is None:
        return {"ok": True, "running": True,
                "message": "Adam is already on the desktop"}
    # A body can outlive a server restart (it keeps polling the same port),
    # so the PID file is the real answer to "is he already there".
    try:
        with open("/tmp/sepian_desktop_avatar.pid", encoding="utf-8") as fh:
            live_pid = int(fh.read().strip() or 0)
    except (OSError, ValueError):
        live_pid = 0
    if live_pid:
        try:
            os.kill(live_pid, 0)
            with open(f"/proc/{live_pid}/cmdline", "rb") as fh:
                is_body = b"desktop_avatar" in fh.read()
            if is_body:
                return {"ok": True, "running": True,
                        "message": "Adam is already on the desktop"}
        except OSError:
            pass
    script = PROJECT_ROOT / "desktop_avatar.py"
    if not script.is_file():
        return {"ok": False, "running": False,
                "error": "desktop_avatar.py is missing"}
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    cfg = getattr(app, "cfg", None) or {}
    scale = cfg.get("desktop_scale") or 0.25
    corner = cfg.get("desktop_corner") or "bottomright"
    try:
        with open("/tmp/sepian_desktop_avatar.log", "ab") as log:
            proc = subprocess.Popen(
                [sys.executable, str(script),
                 "--url", f"http://127.0.0.1:{int(SERVER_PORT)}",
                 "--scale", str(scale), "--corner", str(corner)],
                cwd=str(PROJECT_ROOT), env=env,
                stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as exc:
        return {"ok": False, "running": False,
                "error": f"Could not start the desktop body: {exc}"}
    _DESKTOP_AVATAR["proc"] = proc
    return {"ok": True, "running": True,
            "message": "Adam is on the desktop"}


# A body left behind by a stopped server would keep polling a dead port.
atexit.register(lambda: _desktop_avatar("desktop_mode_off"))


def _dispatch(app, name, data):
    """Run one named UI action through the app.

    Everything that touches app state goes through `root.after`, i.e. the
    single scheduler thread the app's own callbacks use, so it can never
    interleave with a running turn.
    """
    if name in ("desktop_mode_on", "desktop_mode_off"):
        return _desktop_avatar(name, app)
    if name == "instances":
        return list_instances()
    if name == "close_instance":
        return close_instance(data.get("pid"), data.get("start_time"))
    if name == "open_heal":
        # HoMo Plugins menu: HoMo Heal is a desktop Tk app, so the menu
        # entry opens its window through the plugin's launcher.
        manager = getattr(app, "plugin_manager", None)
        plugin = manager.get_plugin("HomoHealPlugin") if manager else None
        if plugin is None:
            return {"ok": False, "message": "HoMo Heal plugin is not loaded"}
        return plugin.execute("open_heal", data.get("args") or {})
    if name == "open_gary":
        # HoMo Plugins menu: Gary the Crystal Grabber is one self-contained
        # HTML game, so the menu entry hands it to the HoMo launcher, which
        # opens it in its own browser window instead of inside this page.
        launcher = PROJECT_ROOT / "launch_homo_gary.sh"
        if not launcher.is_file():
            return {"ok": False, "error": "HoMo Gary launcher is missing"}
        try:
            subprocess.Popen(
                [str(launcher)],
                cwd=str(PROJECT_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return {"ok": False, "error": f"Could not start HoMo Gary: {exc}"}
        return {"ok": True, "message": "HoMo Gary is opening"}
    if (name in ("lights_all_off",)
            or name.startswith(("rainbow_lights_", "fire_lights_",
                                "fade_lights_"))):
        # Lights menu: the three colour effects, each with an optional
        # music-beat mode, plus one entry that stops everything.
        effects = {
            "rainbow_lights": ("WizRainbowPlugin", "Rainbow lights"),
            "fire_lights": ("WizFirePlugin", "Fire lights"),
            "fade_lights": ("WizFadePlugin", "Fade lights"),
        }
        manager = getattr(app, "plugin_manager", None)

        if name == "lights_all_off":
            stopped = []
            for plugin_name, label in effects.values():
                plugin = manager.get_plugin(plugin_name) if manager else None
                if plugin is None:
                    continue
                if (plugin.execute("status", {}) or {}).get("running"):
                    plugin.execute("stop", {})
                    stopped.append(label)
            beat = manager.get_plugin("HomoBeatLightsPlugin") if manager else None
            if beat is not None and (beat.execute("status", {}) or {}).get("running"):
                beat.execute("stop", {})
                stopped.append("Beat lights")
            message = ("Stopped: " + ", ".join(stopped)) if stopped else (
                "No light effect was running")
            return {"ok": True, "stopped": stopped, "message": message}

        for key, (plugin_name, label) in effects.items():
            if not name.startswith(key + "_"):
                continue
            plugin = manager.get_plugin(plugin_name) if manager else None
            if plugin is None:
                return {"ok": False, "running": False,
                        "message": f"{label} plugin is not loaded"}
            if name.endswith("_off"):
                result = plugin.execute("stop", {}) or {}
                if not result.get("ok"):
                    return {"ok": False, "running": True,
                            "message": result.get("error", f"{label} failed")}
                return {"ok": True, "running": False,
                        "message": f"{label} off"}
            beat_on = name.endswith("_beat_on")
            # Starting the same effect twice would stack two loops on the
            # same bulbs, so stop it first and let start report fresh state.
            if (plugin.execute("status", {}) or {}).get("running"):
                plugin.execute("stop", {})
            result = plugin.execute("start", {"beat": True} if beat_on else {}) or {}
            if not result.get("ok"):
                return {"ok": False, "running": False,
                        "message": result.get("error", f"{label} failed")}
            suffix = " to the beat of the music" if beat_on else ""
            return {"ok": True, "running": True,
                    "message": f"{label} on{suffix}"}
        return {"ok": False, "running": False, "message": "Unknown Lights action"}

    if name in ("beat_lights_toggle", "beat_lights_on", "beat_lights_off",
                "beat_lights_mode"):
        # HoMo Plugins > Lights: the beat detector has no window of its
        # own, so these menu entries start/stop it, or switch between
        # colour steps and an off/on pulse, and report the audio source.
        manager = getattr(app, "plugin_manager", None)
        plugin = manager.get_plugin("HomoBeatLightsPlugin") if manager else None
        if plugin is None:
            return {"ok": False, "running": False,
                    "message": "Beat Lights plugin is not loaded"}
        status = plugin.execute("status", {}) or {}
        running = bool(status.get("running"))

        if name == "beat_lights_mode":
            mode = str(data.get("mode") or "colour").strip().lower()
            changed = plugin.execute("set_mode", {"mode": mode})
            if not changed.get("ok"):
                return {"ok": False, "running": running,
                        "message": changed.get("error", "Unknown Beat Lights mode")}
            mode = changed.get("mode", "colour")
            if not running:
                started = plugin.execute("start", {"mode": mode})
                if not started.get("ok"):
                    return {"ok": False, "running": False,
                            "message": started.get("error", "Beat Lights failed")}
            label = ("lights pulse off and on" if mode == "pulse"
                     else "lights follow the screen colour" if mode == "screen"
                     else "colour steps on beat")
            return {"ok": True, "running": True, "mode": mode,
                    "message": f"Beat Lights: {label}"}

        if name == "beat_lights_off" or (name == "beat_lights_toggle" and running):
            if not running:
                return {"ok": True, "running": False,
                        "message": "Beat Lights already off"}
            result = plugin.execute("stop", {}) or {}
            if not result.get("ok"):
                return {"ok": False, "running": True,
                        "message": result.get("error", "Beat Lights failed")}
            return {"ok": True, "running": False, "message": "Beat Lights off"}

        if name == "beat_lights_on" and running:
            return {"ok": True, "running": True, "mode": status.get("mode"),
                    "message": "Beat Lights already on"}
        result = plugin.execute("start", {}) or {}
        if not result.get("ok"):
            return {"ok": False, "running": False,
                    "message": result.get("error", "Beat Lights failed")}
        source = (result.get("status") or {}).get("audio_source") or "audio"
        return {"ok": True, "running": True,
                "mode": (result.get("status") or {}).get("mode", "colour"),
                "message": f"Beat Lights on, listening to {source}"}
    if name == "reload_face":
        # Face art is scanned once at boot, so a new picture or animation
        # folder copied into sepianfacemood/ stays invisible until this
        # re-scan. It touches no turn state, so it runs inline and the
        # response can carry the counts for the toast.
        return app.reload_face_assets()
    if name == "generation_over":
        # The composer button: put the Supervisor's background ticks and the
        # responsibilities reminder back on after a model-box render.
        return app._generation_over()
    simple = {
        "test_connection": "_test_connection",
        "test_model": "_test_model",
        "test_tts": "_test_tts_blocking",
        "test_mic": "_test_mic",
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
    if name == "clear_chat":
        # Only the chat of the connection that asked is cleared: another
        # browser's conversation is not that visitor's to wipe.
        app.root.after(0, app.clear_chat, _chat_id(data.get("chat")))
        return {"dispatched": "clear_chat"}
    if name == "send":
        app.root.after(0, app.submit_text, str(data.get("text") or ""),
                       NO_ORIGIN, _chat_id(data.get("chat")))
        return {"dispatched": "send"}
    if name == "dev_mode":
        app._var_qs_dev.set(bool(data.get("on")))
        app.root.after(0, app._toggle_dev_mode_quick)
        return {"ok": True}
    if name == "game_mode":
        # Pass the wanted state directly: the web layer's Quick Settings
        # toggle sends its new value, and the /game command uses it too.
        app.root.after(0, app._toggle_game_mode_quick, bool(data.get("on")))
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
    global SERVER_PORT
    SERVER_PORT = args.port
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
    if not args.no_auth:
        print(f"  password file: {PASSWORD_FILE}", flush=True)
        print("  chat is open; everything else asks for that password",
              flush=True)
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
