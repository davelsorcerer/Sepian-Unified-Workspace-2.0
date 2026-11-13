#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_coder_plugin.py - approval-gated file opening in HoMo Coder.

Adam can ask to open an existing text file in Sepian's HoMo Coder editor.
Every request goes through the same approval callback as shell and desktop
input actions. Only files inside the configured File Roller root (the user's
home by default) are accepted; paths are resolved before approval and again
before the browser event is published.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import fallback
    SepianPlugin = object

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class CoderPathError(ValueError):
    """The requested path is missing, is not a file, or is outside home."""


class HomoCoderPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Open HoMo Coder at a file after explicit user approval."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "HomoCoderPlugin"
        self._app = None
        self._approval_callback = None
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Opens HoMo Coder at an existing file inside the user's home "
            "folder. Text files are editable; images and other binaries get "
            "a read-only preview. Every request needs approval before the "
            "editor opens."
        )

    def get_commands(self) -> List[str]:
        return ["open_file"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"file_root": ""}

    def on_config_update(self) -> None:
        cfg = self.config if isinstance(self.config, dict) else {}
        raw = str(cfg.get("file_root")
                  or os.environ.get("SEPIAN_FILE_ROOT")
                  or "~").strip()
        try:
            root = Path(os.path.expanduser(raw or "~")).resolve()
        except (OSError, RuntimeError, ValueError):
            root = Path.home().resolve()
        self.file_root = root

    def set_app(self, app) -> None:
        self._app = app

    def set_approval_callback(self, callback) -> None:
        """Wire the main app's approval dialog into the plugin."""
        self._approval_callback = callback

    # ------------------------------------------------------------------
    # Path handling
    # ------------------------------------------------------------------

    @staticmethod
    def _inside(root: Path, path: Path) -> bool:
        return path == root or root in path.parents

    def _root(self) -> Path:
        try:
            root = Path(self.file_root).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise CoderPathError("The HoMo Coder file root is not valid.") from exc
        if not root.is_dir():
            raise CoderPathError("The HoMo Coder file root does not exist.")
        return root

    def resolve_file(self, raw: Any) -> Path:
        """Resolve a user-supplied file path and keep it inside the root."""
        value = str(raw or "").strip()
        if not value:
            raise CoderPathError("A file path is required.")
        if len(value) > 4096:
            raise CoderPathError("That file path is too long.")
        if any(ord(character) < 32 or ord(character) == 127
               for character in value):
            raise CoderPathError("That file path contains control characters.")

        root = self._root()
        candidate = Path(os.path.expanduser(value))
        if candidate.is_absolute():
            candidates = [candidate]
        else:
            # Relative paths mean "from home", with a project-relative
            # fallback so Adam can name a workspace file naturally.
            candidates = [root / candidate, PROJECT_ROOT / candidate]

        for item in candidates:
            try:
                resolved = item.resolve(strict=False)
            except (OSError, RuntimeError, ValueError):
                continue
            if not self._inside(root, resolved):
                continue
            if resolved.is_file():
                return resolved

        if candidate.is_absolute():
            raise CoderPathError(
                "HoMo Coder can only open files inside the home folder.")
        raise CoderPathError(f"Could not find that file inside {root}.")

    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------

    def _cmd_open(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = None
        for name in ("path", "file", "filename", "target", "filepath"):
            value = args.get(name)
            if value is not None and str(value).strip():
                raw = value
                break
        if raw is None:
            return {
                "ok": False,
                "error": "A file path is required (use args.path).",
            }
        try:
            path = self.resolve_file(raw)
        except CoderPathError as exc:
            return {"ok": False, "error": str(exc), "requested": raw}

        app = self._app
        if app is None or not callable(getattr(app, "publish", None)):
            return {
                "ok": False,
                "error": (
                    "HoMo Coder is available in the Sepian web interface. "
                    "Open Sepian in a browser first."
                ),
                "path": str(path),
            }
        hub = getattr(app, "hub", None)
        clients = getattr(hub, "clients", None)
        if clients is not None and not clients:
            return {
                "ok": False,
                "error": "Open Sepian in a browser before asking for HoMo Coder.",
                "path": str(path),
            }

        callback = self._approval_callback
        if not callable(callback):
            return {
                "ok": False,
                "error": "HoMo Coder needs the approval dialog, which is not available.",
                "path": str(path),
            }

        try:
            decision = callback({
                "kind": "homo_coder",
                "path": str(path),
                "cmd": f"Open {path.name} in HoMo Coder",
                "rationale": "Open this file for editing or a read-only preview.",
            })
        except Exception as exc:
            return {
                "ok": False,
                "error": f"HoMo Coder approval failed: {exc}",
                "path": str(path),
            }
        if (not isinstance(decision, dict)
                or not decision.get("ok")
                or str(decision.get("decision") or "").lower()
                not in ("approve", "approved", "sticky")):
            return {
                "ok": False,
                "error": "Opening HoMo Coder was denied.",
                "decision": (decision or {}).get("decision", "deny")
                if isinstance(decision, dict) else "deny",
                "path": str(path),
            }

        # Re-resolve after the human has looked at the request. The file may
        # have been removed or its symlink changed while the dialog was open.
        try:
            path = self.resolve_file(str(path))
        except CoderPathError as exc:
            return {"ok": False, "error": str(exc), "requested": str(path)}

        try:
            app.publish({"type": "open_coder", "path": str(path)})
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Could not open HoMo Coder: {exc}",
                "path": str(path),
            }

        self.notify_status(f"Opening HoMo Coder: {path.name}")
        return {
            "ok": True,
            "path": str(path),
            "message": f"Opened {path.name} in HoMo Coder.",
        }

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if cmd in ("open_file", "open", "edit"):
            return self._cmd_open(args)
        return {
            "ok": False,
            "error": (
                f"Unknown HomoCoderPlugin command {command!r}. "
                "Available: open_file"
            ),
        }


if __name__ == "__main__":  # smoke test
    plugin = HomoCoderPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.file_root)
