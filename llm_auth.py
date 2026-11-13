"""Resolve API credentials for hosted, OpenAI-compatible model servers.

OpenRouter, Google Gemini and NVIDIA's API catalog all require an account
key. Keep keys out of ``config.json``: read the provider's environment
variable first, or its private key file. Only known hosted providers get
defaults, so an Ollama or local OpenAI-compatible endpoint is never sent a
key by accident.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse


OPENROUTER_HOST = "openrouter.ai"
GOOGLE_HOST = "generativelanguage.googleapis.com"
NVIDIA_HOST = "integrate.api.nvidia.com"
DEFAULT_API_KEY_ENV = "OPENROUTER_API_KEY"
DEFAULT_API_KEY_FILE = "~/sepian_server_mount/openrouter_api_key"
DEFAULT_GOOGLE_API_KEY_ENV = "GOOGLE_API_KEY"
DEFAULT_GOOGLE_API_KEY_FILE = "~/sepian_server_mount/google_api_key"
DEFAULT_NVIDIA_API_KEY_ENV = "NVIDIA_API_KEY"
DEFAULT_NVIDIA_API_KEY_FILE = "~/sepian_server_mount/nvidia_api_key"
MAX_KEY_BYTES = 8192


def _host(url: str) -> str:
    try:
        return (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def is_openrouter(url: str) -> bool:
    host = _host(url)
    return host == OPENROUTER_HOST or host.endswith("." + OPENROUTER_HOST)


def is_google(url: str) -> bool:
    return _host(url) == GOOGLE_HOST


def is_nvidia(url: str) -> bool:
    return _host(url) == NVIDIA_HOST


def _configured(cfg: dict, key: str, fallback: str = "") -> str:
    value = (cfg or {}).get(key)
    if value is None:
        return fallback
    value = str(value).strip()
    return value or fallback


def _read_key_file(path: str) -> str:
    try:
        path = os.path.expanduser(str(path or "").strip())
        if not path or not os.path.isfile(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            raw = handle.read(MAX_KEY_BYTES + 1)
    except OSError:
        return ""
    if len(raw) > MAX_KEY_BYTES:
        return ""
    return raw.strip()


def api_key_for(url: str, cfg: dict | None = None) -> str:
    """Return the key for *url* without ever logging its value."""
    cfg = cfg if isinstance(cfg, dict) else {}
    explicit = str(cfg.get("api_key") or "").strip()
    if explicit:
        return explicit

    openrouter = is_openrouter(url)
    google = is_google(url)
    nvidia = is_nvidia(url)
    if openrouter:
        default_env = DEFAULT_API_KEY_ENV
        default_file = DEFAULT_API_KEY_FILE
    elif google:
        default_env = DEFAULT_GOOGLE_API_KEY_ENV
        default_file = DEFAULT_GOOGLE_API_KEY_FILE
    elif nvidia:
        default_env = DEFAULT_NVIDIA_API_KEY_ENV
        default_file = DEFAULT_NVIDIA_API_KEY_FILE
    else:
        default_env = ""
        default_file = ""
    env_name = _configured(cfg, "api_key_env", default_env)
    if env_name:
        key = os.environ.get(env_name, "").strip()
        if key:
            return key

    file_name = _configured(cfg, "api_key_file", default_file)
    return _read_key_file(file_name) if file_name else ""


def auth_headers(url: str, cfg: dict | None = None) -> dict:
    key = api_key_for(url, cfg)
    if not key:
        return {}
    return {"Authorization": "Bearer " + key}


def missing_key_message(url: str, cfg: dict | None = None) -> str:
    """Return a safe setup hint when a known hosted key is absent."""
    openrouter = is_openrouter(url)
    google = is_google(url)
    nvidia = is_nvidia(url)
    if not (openrouter or google or nvidia) or api_key_for(url, cfg):
        return ""
    cfg = cfg if isinstance(cfg, dict) else {}
    if google:
        env_name = _configured(
            cfg, "api_key_env", DEFAULT_GOOGLE_API_KEY_ENV)
        file_name = _configured(
            cfg, "api_key_file", DEFAULT_GOOGLE_API_KEY_FILE)
        return (
            "Google Gemini API key is not configured. Set %s or put the "
            "key in %s." % (env_name, os.path.expanduser(file_name))
        )
    if nvidia:
        env_name = _configured(
            cfg, "api_key_env", DEFAULT_NVIDIA_API_KEY_ENV)
        file_name = _configured(
            cfg, "api_key_file", DEFAULT_NVIDIA_API_KEY_FILE)
        return (
            "NVIDIA API key is not configured. Set %s or put the "
            "key in %s." % (env_name, os.path.expanduser(file_name))
        )
    env_name = _configured(cfg, "api_key_env", DEFAULT_API_KEY_ENV)
    file_name = _configured(cfg, "api_key_file", DEFAULT_API_KEY_FILE)
    return (
        "OpenRouter API key is not configured. Set %s or put the key in %s."
        % (env_name, os.path.expanduser(file_name))
    )
