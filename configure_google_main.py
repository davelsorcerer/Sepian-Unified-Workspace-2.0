#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Move the main model to Google's Gemini free tier.

The Supervisor stays on its existing provider.  The new key is written to
``~/sepian_server_mount/google_api_key`` with mode 0600 and is never printed
or stored in config.json.

Run from the project root:
  ./venv/bin/python configure_google_main.py
"""

from __future__ import annotations

import getpass
import json
import os
import tempfile


CONFIG_DIR = os.path.expanduser("~/sepian_server_mount")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
KEY_FILE = os.path.join(CONFIG_DIR, "google_api_key")
GOOGLE_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
GOOGLE_MODEL = "gemini-3.5-flash-lite"


def _write_private(path: str, text: str) -> None:
    """Write *text* atomically with owner-only permissions."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        prefix="." + os.path.basename(path) + ".",
        dir=os.path.dirname(path), text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def _load_config() -> dict:
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as handle:
            cfg = json.load(handle)
    except FileNotFoundError:
        cfg = {}
    if not isinstance(cfg, dict):
        raise ValueError("config.json does not contain a JSON object")
    return cfg


def main() -> int:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    try:
        key = getpass.getpass("Google Gemini API key (input hidden): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nNo key entered; nothing changed.")
        return 1
    if not key:
        print("No key entered; nothing changed.")
        return 1

    try:
        cfg = _load_config()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("Could not read %s: %s" % (CONFIG_FILE, exc))
        print("Nothing changed.")
        return 1

    _write_private(KEY_FILE, key + "\n")
    cfg["server_url"] = GOOGLE_BASE_URL
    cfg["server_type"] = "openai"
    cfg["model"] = GOOGLE_MODEL
    # An inherited OpenRouter env name would otherwise beat the new file.
    cfg.pop("api_key", None)
    cfg.pop("api_key_env", None)
    cfg["api_key_file"] = KEY_FILE
    _write_private(CONFIG_FILE, json.dumps(cfg, indent=2) + "\n")

    print("Main model set to %s at %s." % (GOOGLE_MODEL, GOOGLE_BASE_URL))
    print("Key saved to %s (mode 0600)." % KEY_FILE)
    print("The Supervisor configuration was not changed.")
    print("Restart Sepian so the main model loads the new configuration.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
