#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_vision_plugin.py - approval-gated media opening in HoMo Vision.

Adam can ask to play an audio, video or image file in HoMo Vision. Requests
go through the same approval callback as shell, desktop input and HoMo Coder.
Only files inside the configured File Roller root (the user's home by
default) are accepted; the path is resolved before approval and again before
the browser event is published.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import fallback
    SepianPlugin = object

from homo_media import MEDIA_KINDS, media_kind_for

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class VisionPathError(ValueError):
    """The requested path is missing, is not media, or is outside home."""


class HomoVisionPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Open HoMo Vision at a media file after explicit user approval."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "HomoVisionPlugin"
        self._app = None
        self._approval_callback = None
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Opens HoMo Vision at an audio, video or image file inside the "
            "user's home folder. Every request needs approval before the "
            "player opens."
        )

    def get_commands(self) -> List[str]:
        return ["open_media"]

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
            raise VisionPathError("The HoMo Vision file root is not valid.") from exc
        if not root.is_dir():
            raise VisionPathError("The HoMo Vision file root does not exist.")
        return root

    def resolve_media(self, raw: Any) -> Path:
        """Resolve a user-supplied media path and keep it inside the root."""
        value = str(raw or "").strip()
        if not value:
            raise VisionPathError("A media file path is required.")
        if len(value) > 4096:
            raise VisionPathError("That media path is too long.")
        if any(ord(character) < 32 or ord(character) == 127
               for character in value):
            raise VisionPathError("That media path contains control characters.")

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
            if resolved.is_file() and media_kind_for(resolved) in MEDIA_KINDS:
                return resolved

        if candidate.is_absolute():
            raise VisionPathError(
                "HoMo Vision can only open media files inside the home folder.")
        raise VisionPathError(
            f"Could not find a playable media file inside {root}.")

    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------

    def _cmd_open_media(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = None
        for name in ("path", "file", "filename", "target", "filepath",
                     "media"):
            value = args.get(name)
            if value is not None and str(value).strip():
                raw = value
                break
        if raw is None:
            return {
                "ok": False,
                "error": "A media file path is required (use args.path).",
            }
        try:
            path = self.resolve_media(raw)
        except VisionPathError as exc:
            return {"ok": False, "error": str(exc), "requested": raw}

        kind = media_kind_for(path)
        app = self._app
        if app is None or not callable(getattr(app, "publish", None)):
            return {
                "ok": False,
                "error": (
                    "HoMo Vision is available in the Sepian web interface. "
                    "Open Sepian in a browser first."
                ),
                "path": str(path),
            }
        hub = getattr(app, "hub", None)
        clients = getattr(hub, "clients", None)
        if clients is not None and not clients:
            return {
                "ok": False,
                "error": "Open Sepian in a browser before asking for HoMo Vision.",
                "path": str(path),
            }

        callback = self._approval_callback
        if not callable(callback):
            return {
                "ok": False,
                "error": "HoMo Vision needs the approval dialog, which is not available.",
                "path": str(path),
            }

        try:
            decision = callback({
                "kind": "homo_vision",
                "path": str(path),
                "media_kind": kind,
                "cmd": f"Play {path.name} in HoMo Vision",
                "rationale": "Open this media in HoMo Vision.",
            })
        except Exception as exc:
            return {
                "ok": False,
                "error": f"HoMo Vision approval failed: {exc}",
                "path": str(path),
            }
        if (not isinstance(decision, dict)
                or not decision.get("ok")
                or str(decision.get("decision") or "").lower()
                not in ("approve", "approved", "sticky")):
            return {
                "ok": False,
                "error": "Opening HoMo Vision was denied.",
                "decision": (decision or {}).get("decision", "deny")
                if isinstance(decision, dict) else "deny",
                "path": str(path),
            }

        # Re-resolve after the human has looked at the request. The file may
        # have been removed or its symlink changed while the dialog was open.
        try:
            path = self.resolve_media(str(path))
        except VisionPathError as exc:
            return {"ok": False, "error": str(exc), "requested": str(path)}

        try:
            app.publish({
                "type": "open_vision",
                "path": str(path),
                "kind": media_kind_for(path),
            })
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Could not open HoMo Vision: {exc}",
                "path": str(path),
            }

        self.notify_status(f"Opening HoMo Vision: {path.name}")
        return {
            "ok": True,
            "path": str(path),
            "kind": media_kind_for(path),
            "message": f"Opened {path.name} in HoMo Vision.",
        }

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if cmd in ("open_media", "play", "open"):
            return self._cmd_open_media(args)
        return {
            "ok": False,
            "error": (
                f"Unknown HomoVisionPlugin command {command!r}. "
                "Available: open_media"
            ),
        }


if __name__ == "__main__":  # smoke test
    plugin = HomoVisionPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.file_root)
