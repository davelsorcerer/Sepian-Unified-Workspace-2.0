#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Move Sepian's model to NVIDIA's OpenAI-compatible API catalog.

The key is written to ``~/sepian_server_mount/nvidia_api_key`` with mode 0600
and is never printed or stored in config.json. By default only the main model
changes; pass ``--all`` to put the Supervisor on NVIDIA as well, or ``--model``
to choose another model from the catalog.

Run from the project root:
  ./venv/bin/python configure_nvidia_main.py
  ./venv/bin/python configure_nvidia_main.py --all
  ./venv/bin/python configure_nvidia_main.py --model nvidia/nemotron-3.5-lightning-30b-a3b
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import tempfile
import urllib.error
import urllib.request


CONFIG_DIR = os.path.expanduser("~/sepian_server_mount")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
KEY_FILE = os.path.join(CONFIG_DIR, "nvidia_api_key")
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL = "z-ai/glm-5.3-flash"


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


def _preflight(key: str, model: str) -> tuple[bool, str]:
    """Check the key and model before changing a working configuration."""
    endpoint = NVIDIA_BASE_URL.rstrip("/") + "/chat/completions"
    payload = json.dumps({
        "model": model,
        "messages": [{
            "role": "user",
            "content": "Reply with exactly: MODEL_OK",
        }],
        "temperature": 0.1,
        "top_p": 1,
        "max_tokens": 16,
        "stream": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        endpoint, data=payload, method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        })
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            # Streaming lets the provider return headers and the first token
            # while a reasoning model is still working; waiting for a whole
            # non-streaming completion can exceed a normal connect timeout.
            for raw_line in response:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if not body or body == "[DONE]":
                    continue
                try:
                    chunk = json.loads(body)
                except json.JSONDecodeError:
                    continue
                choices = chunk.get("choices") if isinstance(chunk, dict) else None
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                if any(delta.get(name) for name in
                       ("content", "reasoning_content", "reasoning")):
                    return True, "NVIDIA preflight passed for %s." % model
    except urllib.error.HTTPError as exc:
        return False, "NVIDIA returned HTTP %s for model %s." % (
            exc.code, model)
    except Exception as exc:
        return False, "NVIDIA preflight failed: %s" % type(exc).__name__
    return False, "NVIDIA stream ended without a token."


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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--all", action="store_true",
        help="also move the Supervisor to NVIDIA (default: main model only)")
    parser.add_argument(
        "--model", default=NVIDIA_MODEL,
        help="NVIDIA model id (default: %(default)s)")
    args = parser.parse_args()
    model = str(args.model or "").strip() or NVIDIA_MODEL

    os.makedirs(CONFIG_DIR, exist_ok=True)
    try:
        key = getpass.getpass("NVIDIA API key (input hidden): ").strip()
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

    ok, message = _preflight(key, model)
    print(message)
    if not ok:
        print("Nothing changed.")
        return 1

    _write_private(KEY_FILE, key + "\n")
    cfg["server_url"] = NVIDIA_BASE_URL
    cfg["server_type"] = "openai"
    cfg["model"] = model
    # An inherited provider env name or inline key must not beat the new file.
    cfg.pop("api_key", None)
    cfg.pop("api_key_env", None)
    cfg["api_key_file"] = KEY_FILE

    if args.all:
        cfg["supervisor_url"] = NVIDIA_BASE_URL
        cfg["supervisor_server_type"] = "openai"
        cfg["supervisor_model"] = model
        cfg.pop("supervisor_api_key_env", None)
        cfg["supervisor_api_key_file"] = KEY_FILE

    _write_private(CONFIG_FILE, json.dumps(cfg, indent=2) + "\n")

    print("Main model set to %s at %s." % (model, NVIDIA_BASE_URL))
    if args.all:
        print("Supervisor also set to %s." % model)
    else:
        print("The Supervisor configuration was not changed.")
    print("Key saved to %s (mode 0600)." % KEY_FILE)
    print("Restart Sepian so the model loads the new configuration.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
