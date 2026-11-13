#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Save an OpenRouter API key without echoing it or using shell history.

The application reads the key from:
  1. OPENROUTER_API_KEY, if set in its environment, or
  2. ~/sepian_server_mount/openrouter_api_key

Run this from the project root:
  ./venv/bin/python set_openrouter_key.py
"""

from __future__ import annotations

import getpass
import os
import tempfile


CONFIG_DIR = os.path.expanduser("~/sepian_server_mount")
KEY_FILE = os.path.join(CONFIG_DIR, "openrouter_api_key")


def main() -> int:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    try:
        key = getpass.getpass("OpenRouter API key (input hidden): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nNo key entered; nothing changed.")
        return 1
    if not key:
        print("No key entered; nothing changed.")
        return 1

    fd, temp_path = tempfile.mkstemp(
        prefix=".openrouter_key.", dir=CONFIG_DIR, text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(key + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, KEY_FILE)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)

    print("Saved the OpenRouter key to %s (mode 0600)." % KEY_FILE)
    print("The key was not printed or written to config.json.")
    print("Restart Sepian so both model paths load the saved configuration.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
