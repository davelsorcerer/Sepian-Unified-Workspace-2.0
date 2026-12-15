#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_heal_plugin.py - open HoMo Heal - Image Editor from Sepian.

Adam calls ``open_heal`` with the picture to edit and, if the user named one,
the transparent overlay to place on it. The plugin resolves both paths inside
the user's home folder and starts the existing ``launch_homo_heal.sh``
desktop launcher with them as separate argv values -- no path ever goes
through a shell.

HoMo Heal is a local Tk/Pillow editor, so unlike HoMo Coder/Vision/Tunes
there is no browser step and nothing to approve: the window simply opens,
the same way HomoBrowserPlugin opens the browser.

Examples:
  open_heal  {}
  open_heal  {"base": "~/Pictures/cat.png"}
  open_heal  {"base": "~/Pictures/cat.png", "overlay": "~/Pictures/hat.png"}
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from sepian_plugin import SepianPlugin

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LAUNCHER = PROJECT_ROOT / "launch_homo_heal.sh"
LAUNCHER_LOG = PROJECT_ROOT / "logs" / "homo_heal.log"
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")


class HealPathError(ValueError):
    """The picture is missing, is not an image, or sits outside home."""


class HomoHealPlugin(SepianPlugin):
    """Open HoMo Heal at an image, or just open the editor."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "HomoHealPlugin"
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Opens HoMo Heal - Image Editor, the desktop editor for base "
            "pictures and invisible-background overlays. Accepts an optional "
            "base image and overlay inside the user's home folder, and "
            "launches the app without a shell."
        )

    def get_commands(self) -> List[str]:
        return ["open_heal"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"launcher": "", "file_root": "", "settle_seconds": 1.5}

    def on_config_update(self) -> None:
        cfg = self.config if isinstance(self.config, dict) else {}
        raw = str(cfg.get("launcher")
                  or os.environ.get("SEPIAN_HOMO_HEAL_LAUNCHER")
                  or "").strip()
        if raw:
            launcher = Path(os.path.expanduser(raw))
            if not launcher.is_absolute():
                launcher = PROJECT_ROOT / launcher
        else:
            launcher = DEFAULT_LAUNCHER
        self.launcher_path = launcher

        root_raw = str(cfg.get("file_root")
                       or os.environ.get("SEPIAN_FILE_ROOT")
                       or "~").strip()
        try:
            self.file_root = Path(os.path.expanduser(root_raw or "~")).resolve()
        except (OSError, RuntimeError, ValueError):
            self.file_root = Path.home().resolve()

        try:
            self.settle_seconds = max(
                0.2, min(10.0, float(cfg.get("settle_seconds", 1.5))))
        except (TypeError, ValueError):
            self.settle_seconds = 1.5

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if cmd in ("open_heal", "open_editor", "edit_image", "open"):
            return self._cmd_open_heal(args)
        return {
            "ok": False,
            "error": (
                f"Unknown HomoHealPlugin command {command!r}. "
                "Available: open_heal"
            ),
        }

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------

    @staticmethod
    def _inside(root: Path, path: Path) -> bool:
        return path == root or root in path.parents

    @staticmethod
    def _arg(args: Dict[str, Any], *names: str) -> Optional[str]:
        for name in names:
            value = args.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        return None

    def resolve_image(self, raw: Any, label: str = "image") -> Optional[Path]:
        """Resolve a user-supplied picture, or None when none was given."""
        value = str(raw or "").strip()
        if not value:
            return None
        if len(value) > 4096:
            raise HealPathError(f"That {label} path is too long.")
        if any(ord(character) < 32 or ord(character) == 127
               for character in value):
            raise HealPathError(f"That {label} path contains control characters.")

        root = self.file_root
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
            if (resolved.is_file()
                    and resolved.suffix.lower() in IMAGE_EXTENSIONS):
                return resolved

        if candidate.is_absolute() and not self._inside(root, candidate):
            raise HealPathError(
                f"HoMo Heal can only open {label} files inside {root}.")
        raise HealPathError(
            f"HoMo Heal could not find a {label} image named {value!r} "
            f"inside {root} (PNG, JPEG, WebP, BMP or TIFF).")

    # ------------------------------------------------------------------
    # Launch
    # ------------------------------------------------------------------

    def _log_tail(self, limit: int = 400) -> str:
        try:
            text = LAUNCHER_LOG.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text.strip()[-limit:]

    def _launch(self, argv: List[str]) -> Dict[str, Any]:
        launcher = self.launcher_path
        if not launcher.is_file():
            return {"ok": False,
                    "error": f"HoMo Heal launcher was not found: {launcher}"}
        if not os.access(launcher, os.X_OK):
            return {"ok": False,
                    "error": f"HoMo Heal launcher is not executable: {launcher}"}

        try:
            process = subprocess.Popen(
                [str(launcher), *argv],
                cwd=str(PROJECT_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return {"ok": False, "error": f"Could not start HoMo Heal: {exc}"}

        # The launcher execs the editor, so a fast exit means it failed to
        # start (missing Pillow, missing tkinter, bad DISPLAY) -- report that
        # instead of claiming a window opened.
        try:
            code = process.wait(timeout=self.settle_seconds)
        except subprocess.TimeoutExpired:
            return {"ok": True, "pid": process.pid}
        if code != 0:
            detail = self._log_tail()
            return {
                "ok": False,
                "error": ("The HoMo Heal launcher failed"
                          + (f": {detail}" if detail else ".")
                          + f" (exit {code})"),
            }
        return {"ok": True, "pid": process.pid}

    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------

    def _cmd_open_heal(self, args: Dict[str, Any]) -> Dict[str, Any]:
        base_arg = self._arg(args, "base", "image", "picture", "path", "file",
                             "filepath")
        overlay_arg = self._arg(args, "overlay", "layer", "sticker")
        try:
            base = self.resolve_image(base_arg, "base")
            overlay = self.resolve_image(overlay_arg, "overlay")
        except HealPathError as exc:
            return {"ok": False, "error": str(exc)}

        argv = [str(path) for path in (base, overlay) if path is not None]
        launched = self._launch(argv)
        if not launched.get("ok"):
            return launched

        if base is None:
            message = "Opened HoMo Heal."
        elif overlay is None:
            message = f"Opened HoMo Heal at {base.name}."
        else:
            message = f"Opened HoMo Heal at {base.name} with {overlay.name}."
        self.notify_status(message)
        return {
            "ok": True,
            "base": str(base) if base is not None else "",
            "overlay": str(overlay) if overlay is not None else "",
            "pid": launched.get("pid"),
            "message": message,
        }


if __name__ == "__main__":  # smoke test
    plugin = HomoHealPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print("launcher:", plugin.launcher_path, plugin.launcher_path.is_file())
    print("file root:", plugin.file_root)
