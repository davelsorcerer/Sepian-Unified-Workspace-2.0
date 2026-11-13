#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DesktopInputPlugin - approval-gated mouse and keyboard control.

The plugin gives Adam a small, inspectable desktop-input surface:

  screenshot    capture the current desktop and return its path
  find_target   capture the desktop and ask the vision model for a target
  click         click a coordinate or a natural-language target
  move          move the pointer
  type          type text into the focused window
  key / hotkey  press a named key or chord (for example ctrl+c)
  scroll        scroll up or down
  status        report the input backend and screen size

Input uses XTEST through python-xlib on X11, which is available in the app
venv and needs no daemon. On Wayland it falls back to ydotool. Screenshot
capture uses Pillow's ImageGrab first and common desktop tools after that.

Pointer actions can be authorized without a dialog by a fresh trusted
face. Typing and key presses always ask through the
app's approval callback. A denied request is never executed. `dry_run`
returns the resolved plan without touching the pointer or keyboard. The
vision grounding step is read-only.

Target grounding reuses the app's configured main model when it is
multimodal (Gemma 4), so a separate vision server is not required. Set
`vision_model` / `vision_url` explicitly to override that choice.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from PIL import Image, ImageGrab
except Exception:  # pragma: no cover - headless installs without Pillow
    Image = None
    ImageGrab = None

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

try:
    from Xlib import X, XK, display as xdisplay
    from Xlib.ext import xtest
except Exception:  # pragma: no cover - Wayland-only installs
    X = XK = xdisplay = xtest = None

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover
    SepianPlugin = object

from llm_auth import auth_headers

try:
    from face_identity import DEFAULT_FACE_SIGNAL, LocalFaceSignalProvider
except Exception:  # pragma: no cover - headless installs without the detector
    DEFAULT_FACE_SIGNAL = ""
    LocalFaceSignalProvider = None

try:
    from sepian_text import is_vision_model
except Exception:  # pragma: no cover
    def is_vision_model(model_name):
        name = str(model_name or "").lower()
        return any(p in name for p in (
            "vision", "llava", "minicpm", "moondream", "bakllava",
            "pixtral", "qwen-vl", "qwen2-vl", "gemma3", "gemma-3",
            "gemma4", "gemma-4", "gpt-4o", "claude-3", "llama4",
        ))


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_NAME = "DesktopInputPlugin"

DEFAULT_CONFIG = {
    "enabled": True,
    "backend": "auto",             # auto | xlib | ydotool
    "display": "",                 # blank = $DISPLAY
    "approval_required": True,
    "dry_run": False,
    # A fresh trusted face may authorize pointer actions without a dialog.
    # Typing and key presses are deliberately excluded:
    # they can enter secrets or run shortcuts and always ask the user.
    "face_authorization": True,
    "face_trusted_names": ["david"],
    "face_signal_file": "",
    "face_max_age_s": 3.0,
    "face_min_confidence": 0.25,
    "face_authorized_actions": ["click", "move", "scroll"],
    "screenshot_dir": "generated_images/screenshots",
    # Blank = use the app's main server/model when the main model is
    # multimodal. Set these explicitly to ground on a separate vision model.
    "vision_url": "",
    "vision_model": "",
    "vision_server_type": "",
    "vision_timeout": 90,
    "vision_max_dimension": 1280,
    "ydotool": "ydotool",
    "type_delay_ms": 12,
    "click_delay_s": 0.12,
    "scroll_delay_s": 0.03,
}

# X11 button numbers.
X_BUTTONS = {"left": 1, "middle": 2, "right": 3}
Y_BUTTONS = {"left": "0xC0", "middle": "0xC2", "right": "0xC1"}

# Linux input-event keycodes used by the Wayland fallback. Mapping characters
# through ydotool is less portable than XTEST, so only common keys are named.
Y_KEYCODES = {
    "esc": 1, "escape": 1,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6,
    "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "minus": 12, "equal": 13, "backspace": 14, "tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20,
    "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "leftbrace": 26, "rightbrace": 27, "enter": 28, "return": 28,
    "ctrl": 29, "control": 29, "a": 30, "s": 31, "d": 32,
    "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38,
    "semicolon": 39, "apostrophe": 40, "grave": 41,
    "shift": 42, "backslash": 43, "z": 44, "x": 45, "c": 46,
    "v": 47, "b": 48, "n": 49, "m": 50, "comma": 51,
    "dot": 52, "period": 52, "slash": 53, "alt": 56,
    "space": 57, "capslock": 58,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
    "home": 102, "up": 103, "pageup": 104, "left": 105,
    "right": 106, "end": 107, "down": 108, "pagedown": 109,
    "insert": 110, "delete": 111, "super": 125, "meta": 125,
}


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _one_line(value: Any, limit: int = 300) -> str:
    return " ".join(str(value or "").split())[:limit]


def _json_candidates(text: str) -> List[Dict[str, Any]]:
    """Extract JSON objects from a model reply, tolerating prose/fences."""
    found: List[Dict[str, Any]] = []
    for match in re.finditer(r"\{[^{}]*\}", str(text or ""), re.S):
        try:
            obj = json.loads(match.group(0))
        except ValueError:
            continue
        if isinstance(obj, dict):
            found.append(obj)
    try:
        obj = json.loads(str(text or "").strip())
        if isinstance(obj, dict):
            found.insert(0, obj)
    except ValueError:
        pass
    return found


def _point_from_reply(text: str) -> Optional[Tuple[float, float, str]]:
    """Pull an x/y pair out of a JSON or prose vision reply."""
    for obj in _json_candidates(text):
        if obj.get("found") is False:
            continue
        x = obj.get("x", obj.get("left", obj.get("center_x")))
        y = obj.get("y", obj.get("top", obj.get("center_y")))
        if x is None or y is None:
            continue
        try:
            fx = float(x)
            fy = float(y)
        except (TypeError, ValueError):
            continue
        label = _one_line(obj.get("label") or obj.get("name") or "", 120)
        # Preserve normalized coordinates so _find_target can scale them.
        if 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0:
            return fx, fy, label
        return float(round(fx)), float(round(fy)), label
    # Some vision models answer "the button is at (412, 233)" or
    # "x=412, y=233". Keep the fallback narrow so prose dates do not become
    # pointer coordinates.
    match = re.search(
        r"(?:center|point|at|coordinates?)\s*[:=]?\s*\(?\s*"
        r"(-?\d{1,5})\s*[, ]\s*(-?\d{1,5})\s*\)?", str(text or ""), re.I)
    if match:
        return int(match.group(1)), int(match.group(2)), ""
    match = re.search(
        r"\bx\s*[:=]\s*(-?\d{1,5})\b.*?\by\s*[:=]\s*(-?\d{1,5})\b",
        str(text or ""), re.I | re.S)
    if match:
        return int(match.group(1)), int(match.group(2)), ""
    return None


class DesktopInputPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Approval-gated mouse, keyboard, screenshot and UI target grounding."""

    def __init__(self):
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config: Dict[str, Any] = DEFAULT_CONFIG.copy()
        self.status_callback = None
        self._app = None
        self._approval_callback = None
        self._x_display = None
        self._x_lock = threading.Lock()
        self._input_lock = threading.Lock()

    def get_description(self) -> str:
        return (
            "Desktop input: capture the screen, locate a target through the "
            "vision model, and perform mouse and keyboard actions. Pointer "
            "actions can be authorized by a trusted face; typing and keys "
            "stay approval-gated. X11 uses XTEST; Wayland falls back to ydotool.")

    def get_commands(self) -> List[str]:
        return [
            "status", "screenshot", "find_target", "click", "move",
            "type", "key", "hotkey", "scroll",
        ]

    def get_default_config(self) -> Dict[str, Any]:
        return DEFAULT_CONFIG.copy()

    def set_config(self, config: Dict[str, Any]):
        self.config.update(config or {})
        self.on_config_update()

    def on_config_update(self):
        # The display connection is lazily replaced on the next action.
        self._close_display()

    def set_app(self, app):
        self._app = app

    def set_approval_callback(self, callback):
        self._approval_callback = callback

    # ---- configuration / platform helpers ------------------------------

    def _cfg_int(self, key: str, default: int, low: int, high: int) -> int:
        return _clamp(_as_int(self.config.get(key), default), low, high)

    def _cfg_float(self, key: str, default: float, low: float,
                   high: float) -> float:
        try:
            value = float(self.config.get(key))
        except (TypeError, ValueError):
            value = float(default)
        return max(low, min(high, value))

    def _display_name(self) -> str:
        return str(self.config.get("display") or os.environ.get("DISPLAY")
                   or "").strip()

    def _backend_requested(self) -> str:
        return str(self.config.get("backend") or "auto").strip().lower()

    def _face_settings(self) -> Dict[str, Any]:
        """Resolve the local face signal and the face-authorization policy."""
        app_cfg = getattr(self._app, "cfg", {}) or {}
        trusted_raw = self.config.get("face_trusted_names", ["david"])
        if isinstance(trusted_raw, str):
            trusted_raw = trusted_raw.replace(";", ",").split(",")
        trusted = []
        for value in trusted_raw or []:
            name = str(value).strip().lower()
            if name and name not in trusted:
                trusted.append(name)

        actions_raw = self.config.get("face_authorized_actions",
                                      ["click", "move", "scroll"])
        if isinstance(actions_raw, str):
            actions_raw = actions_raw.replace(";", ",").split(",")
        actions = []
        for value in actions_raw or []:
            action = str(value).strip().lower()
            if action and action not in actions:
                actions.append(action)

        path = str(self.config.get("face_signal_file") or "").strip()
        if not path and self._app is not None:
            try:
                manager = getattr(self._app, "plugin_manager", None)
                manager_plugin = (manager.get_plugin("ManagerPlugin")
                                  if manager is not None else None)
                path = str(getattr(manager_plugin, "_signal_file", "") or "")
            except Exception:
                path = ""
        if not path:
            path = str(app_cfg.get("boundary_face_signal_file") or "").strip()
        if not path:
            path = DEFAULT_FACE_SIGNAL
        return {
            "enabled": bool(self.config.get("face_authorization", True)),
            "trusted_names": trusted,
            "actions": actions,
            "signal_file": os.path.expanduser(path) if path else "",
            "max_age_s": self._cfg_float("face_max_age_s", 3.0, 0.5, 30.0),
            "min_confidence": self._cfg_float(
                "face_min_confidence", 0.25, 0.0, 1.0),
        }

    def _face_authorization(self, command: str) -> Dict[str, Any]:
        """Return face-auth metadata for an allowed pointer action, or {}."""
        settings = self._face_settings()
        if (not settings["enabled"]
                or command not in settings["actions"]
                or LocalFaceSignalProvider is None):
            return {}
        try:
            provider = LocalFaceSignalProvider(
                path=settings["signal_file"] or None,
                max_age=settings["max_age_s"], cache_seconds=0.0)
            observation = provider.recent(max_age_s=settings["max_age_s"])
        except Exception as exc:
            print(f"[DesktopInput] face check failed: {exc}", flush=True)
            return {}
        if not isinstance(observation, dict):
            return {}
        name = str(observation.get("name") or "").strip().lower()
        if not name or name not in settings["trusted_names"]:
            return {}
        try:
            confidence = float(observation.get("confidence"))
        except (TypeError, ValueError):
            return {}
        if confidence < settings["min_confidence"]:
            return {}
        print(f"[DesktopInput] face authorization: {name} "
              f"({confidence:.0%}) for {command}", flush=True)
        return {
            "mode": "face",
            "name": name,
            "confidence": round(confidence, 3),
            "age_s": observation.get("age_s"),
        }

    def _ydotool_binary(self) -> str:
        configured = str(self.config.get("ydotool") or "ydotool").strip()
        found = shutil.which(configured)
        if found:
            return found
        return configured

    def _ydotoold_socket(self) -> str:
        return (os.environ.get("YDOTOOL_SOCKET")
                or f"/run/user/{os.getuid()}/.ydotool_socket")

    def _xlib_ready(self) -> bool:
        if xtest is None or X is None or xdisplay is None:
            return False
        if not self._display_name():
            return False
        try:
            display = self._get_display()
            return display is not None
        except Exception:
            return False

    def _ydotool_ready(self) -> bool:
        if not shutil.which(self._ydotool_binary()):
            return False
        return os.path.exists(self._ydotoold_socket())

    def _backend(self) -> str:
        requested = self._backend_requested()
        if requested in ("xlib", "wayland", "ydotool", "auto"):
            if requested == "xlib":
                return "xlib"
            if requested in ("wayland", "ydotool"):
                return "ydotool"
            # Prefer the daemon-free route on X11. On Wayland, XWayland may
            # exist but does not have the real seat, so ydotool is correct.
            if os.environ.get("WAYLAND_DISPLAY"):
                if self._ydotool_ready():
                    return "ydotool"
            if self._xlib_ready():
                return "xlib"
            if self._ydotool_ready():
                return "ydotool"
            return "none"
        return requested if requested in ("xlib", "ydotool") else "none"

    def _get_display(self):
        if self._x_display is not None:
            return self._x_display
        if xdisplay is None:
            return None
        try:
            self._x_display = xdisplay.Display(self._display_name() or None)
        except Exception:
            self._x_display = None
        return self._x_display

    def _close_display(self):
        with self._x_lock:
            if self._x_display is not None:
                try:
                    self._x_display.close()
                except Exception:
                    pass
                self._x_display = None

    # ---- screenshots ---------------------------------------------------

    def _screenshot_path(self, prefix: str = "desktop") -> str:
        raw = str(self.config.get("screenshot_dir")
                  or "generated_images/screenshots").strip()
        base = os.path.abspath(BASE_DIR)
        out_dir = (raw if os.path.isabs(raw)
                   else os.path.abspath(os.path.join(base, raw)))
        if out_dir != base and not out_dir.startswith(base + os.sep):
            raise ValueError("screenshot_dir must stay inside the workspace")
        os.makedirs(out_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
        name = f"{prefix}_{stamp}_{time.time_ns() % 1_000_000_000:09d}.png"
        return os.path.join(out_dir, name)

    def _capture_screenshot(self):
        """Return (PIL image, backend label)."""
        if Image is None:
            raise RuntimeError("Pillow is not installed")
        # Pillow's X11 grab is dependency-free and works on this desktop.
        if ImageGrab is not None:
            try:
                image = ImageGrab.grab()
                if image is not None:
                    return image.convert("RGB"), "imagegrab"
            except Exception:
                pass

        # Wayland / non-Pillow fallbacks. Each writes a PNG we can open.
        candidates = []
        if shutil.which("grim"):
            candidates.append(["grim"])
        if shutil.which("gnome-screenshot"):
            candidates.append(["gnome-screenshot", "-f"])
        if shutil.which("spectacle"):
            candidates.append(["spectacle", "-b", "-n", "-o"])
        if shutil.which("scrot"):
            candidates.append(["scrot", "-o"])
        if shutil.which("import"):
            candidates.append(["import", "-window", "root"])
        for argv in candidates:
            fd, path = tempfile.mkstemp(prefix="sepian_desktop_", suffix=".png")
            os.close(fd)
            try:
                cmd = list(argv)
                if argv[0] in ("grim",):
                    cmd.append(path)
                else:
                    cmd.append(path)
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=15)
                if proc.returncode != 0 or not os.path.getsize(path):
                    raise RuntimeError(
                        (proc.stderr or proc.stdout or "screenshot failed").strip())
                with Image.open(path) as image:
                    image.load()
                    return image.convert("RGB"), argv[0]
            except Exception:
                continue
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        raise RuntimeError("no screenshot backend available")

    def _save_screenshot(self, image, prefix: str = "desktop") -> str:
        path = self._screenshot_path(prefix)
        image.save(path, format="PNG")
        return path

    def _screen_size(self) -> Tuple[int, int]:
        display = self._get_display() if self._xlib_ready() else None
        if display is not None:
            try:
                screen = display.screen()
                return int(screen.width_in_pixels), int(screen.height_in_pixels)
            except Exception:
                pass
        try:
            image = ImageGrab.grab() if ImageGrab is not None else None
            if image is not None:
                return int(image.width), int(image.height)
        except Exception:
            pass
        return 0, 0

    # ---- vision grounding ---------------------------------------------

    def _main_vision_settings(self) -> Tuple[str, str, str]:
        """Return the app's configured (url, model, server_type)."""
        app = self._app
        if app is None:
            return "", "", ""
        cfg = getattr(app, "cfg", {}) or {}
        url = str(getattr(app, "server_url", "")
                  or cfg.get("server_url") or "").strip().rstrip("/")
        model = str(getattr(app, "model_name", "")
                    or cfg.get("model") or "").strip()
        server_type = str(getattr(app, "server_type", "")
                          or cfg.get("server_type") or "ollama").strip().lower()
        return url, model, server_type or "ollama"

    def _camera_vision_settings(self) -> Tuple[str, str, int]:
        """Return the camera plugin's optional (url, model, timeout)."""
        app = self._app
        if app is None:
            return "", "", 0
        try:
            manager = getattr(app, "plugin_manager", None)
            camera = (manager.get_plugin("CameraVisionPlugin")
                      if manager is not None else None)
            cfg = (getattr(camera, "config", {}) or {}) if camera else {}
            return (str(cfg.get("moonbeam_url") or "").strip().rstrip("/"),
                    str(cfg.get("vision_model") or "").strip(),
                    _clamp(_as_int(cfg.get("request_timeout"), 0), 0, 180))
        except Exception:
            return "", "", 0

    def _vision_settings(self) -> Tuple[str, str, str, int]:
        url = str(self.config.get("vision_url") or "").strip().rstrip("/")
        model = str(self.config.get("vision_model") or "").strip()
        server_type = str(self.config.get("vision_server_type")
                          or "").strip().lower()
        timeout = self._cfg_int("vision_timeout", 90, 5, 180)
        app_url, app_model, app_type = self._main_vision_settings()

        # Gemma 4 and other multimodal mains can ground targets themselves.
        # This is the default so desktop control does not depend on a second
        # model server being installed.
        if not model and app_model and is_vision_model(app_model):
            model = app_model
            url = url or app_url
            server_type = server_type or app_type

        camera_url, camera_model, camera_timeout = self._camera_vision_settings()
        if not model:
            model = camera_model
            url = url or camera_url
            if camera_timeout:
                timeout = camera_timeout
            server_type = server_type or "ollama"
        if not model:
            model = "moondream:latest"
        if not url:
            url = app_url or "http://10.0.0.63:11434"
        if not server_type:
            server_type = app_type if model == app_model else "ollama"
        return url, model, server_type, timeout

    def _vision_image_bytes(self, image) -> Tuple[bytes, int, int]:
        max_dim = self._cfg_int("vision_max_dimension", 1280, 320, 2048)
        work = image.convert("RGB")
        if max(work.size) > max_dim:
            work = work.copy()
            work.thumbnail((max_dim, max_dim), Image.LANCZOS)
        buf = io.BytesIO()
        work.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), int(work.width), int(work.height)

    def _vision_endpoint(self, url: str, server_type: str) -> str:
        base = str(url or "").rstrip("/")
        if str(server_type or "ollama").lower() == "openai":
            if base.endswith("/chat/completions"):
                return base
            if base.endswith("/v1"):
                return base + "/chat/completions"
            return base + "/v1/chat/completions"
        return base if base.endswith("/api/chat") else base + "/api/chat"

    def _content_text(self, content: Any) -> str:
        if isinstance(content, list):
            return "".join(
                str(part.get("text") or "")
                for part in content if isinstance(part, dict))
        return str(content or "")

    def _call_vision(self, image_bytes: bytes, prompt: str) -> Dict[str, Any]:
        if requests is None:
            return {"ok": False, "error": "requests is not installed"}
        url, model, server_type, timeout = self._vision_settings()
        kind = str(server_type or "ollama").lower()
        endpoint = self._vision_endpoint(url, kind)
        image_b64 = base64.b64encode(image_bytes).decode("ascii")
        headers = {"Content-Type": "application/json"}
        app_cfg = getattr(self._app, "cfg", {}) or {}
        headers.update(auth_headers(url, app_cfg))
        if kind == "openai":
            payload = {
                "model": model,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {
                            "url": "data:image/jpeg;base64," + image_b64}},
                    ],
                }],
                "stream": False,
                "temperature": 0.0,
                "max_tokens": 200,
            }
        else:
            payload = {
                "model": model,
                "messages": [{
                    "role": "user",
                    "content": prompt,
                    "images": [image_b64],
                }],
                "stream": False,
                "options": {"temperature": 0.0, "num_predict": 200},
            }
        try:
            response = requests.post(endpoint, json=payload, headers=headers,
                                     timeout=timeout)
            response.raise_for_status()
            data = response.json()
            if kind == "openai":
                choices = data.get("choices") or [{}]
                content = ((choices[0].get("message") or {})
                           .get("content", ""))
            else:
                content = (data.get("message") or {}).get("content", "")
                if not content:
                    content = data.get("response", "")
            return {"ok": True, "text": self._content_text(content).strip(),
                    "model": model, "server_type": kind}
        except Exception as e:
            return {"ok": False, "error": f"vision model unavailable: {e}"}

    def _find_target(self, target: str, save: bool = True) -> Dict[str, Any]:
        target = _one_line(target, 300)
        if not target:
            return {"ok": False, "error": "target description is required"}
        try:
            image, backend = self._capture_screenshot()
        except Exception as e:
            return {"ok": False, "error": f"screenshot failed: {e}"}
        screen_w, screen_h = image.size
        path = ""
        if save:
            try:
                path = self._save_screenshot(image, "target")
            except Exception:
                path = ""
        try:
            image_bytes, vision_w, vision_h = self._vision_image_bytes(image)
        except Exception as e:
            return {"ok": False, "error": f"could not prepare screenshot: {e}"}
        prompt = (
            "You are a desktop UI grounding model. The screenshot is "
            f"{vision_w}x{vision_h} pixels. Find the UI element matching this "
            f"description: {target!r}. Return ONLY a JSON object with: "
            '{"found": true, "x": <center x in image pixels>, '
            '"y": <center y in image pixels>, "label": "<short label>", '
            '"confidence": <0..1>}. If it is not visible, return '
            '{"found": false, "reason": "<short reason>"}. '
            "Use coordinates in the provided image, not normalized values."
        )
        result = self._call_vision(image_bytes, prompt)
        if not result.get("ok"):
            return {"ok": False, "error": result.get("error", "vision failed")}
        point = _point_from_reply(result.get("text", ""))
        if point is None:
            return {
                "ok": False,
                "error": "vision model did not return coordinates",
                "model_reply": _one_line(result.get("text", ""), 300),
                "image_path": path,
                "width": screen_w, "height": screen_h,
            }
        vx, vy, label = point
        # Some models answer normalized coordinates despite the prompt.
        if isinstance(vx, float) and 0.0 <= vx <= 1.0:
            vx = round(vx * vision_w)
        if isinstance(vy, float) and 0.0 <= vy <= 1.0:
            vy = round(vy * vision_h)
        if not (0 <= vx < vision_w and 0 <= vy < vision_h):
            return {
                "ok": False,
                "error": f"vision coordinates out of range: {vx},{vy}",
                "image_path": path,
            }
        scale_x = screen_w / max(1, vision_w)
        scale_y = screen_h / max(1, vision_h)
        x = _clamp(round(vx * scale_x), 0, max(0, screen_w - 1))
        y = _clamp(round(vy * scale_y), 0, max(0, screen_h - 1))
        return {
            "ok": True,
            "x": x, "y": y,
            "label": label or target,
            "confidence": None,
            "target": target,
            "width": screen_w, "height": screen_h,
            "vision_width": vision_w, "vision_height": vision_h,
            "image_path": path,
            "screenshot_backend": backend,
            "vision_model": result.get("model", ""),
            "vision_server_type": result.get("server_type", ""),
        }

    # ---- approval ------------------------------------------------------

    def _approval(self, command: str, args: Dict[str, Any],
                  summary: str) -> Tuple[bool, str, Dict[str, Any]]:
        if bool(self.config.get("dry_run", False)):
            return True, "", {}
        if not bool(self.config.get("approval_required", True)):
            return True, "", {}
        face = self._face_authorization(command)
        if face:
            return True, "", face
        if self._approval_callback is None:
            return False, "desktop input approval UI is not configured", {}
        payload = {
            "kind": "desktop_input",
            "plugin": self.name,
            "command": command,
            "cmd": summary,
            "action": command,
            "target": _one_line(args.get("target") or "", 200),
            "backend": self._backend(),
            "timeout": 0,
            "reason": "The model wants to control the local desktop.",
        }
        try:
            result = self._approval_callback(payload) or {}
        except Exception as e:
            return False, f"approval UI failed: {e}", {}
        decision = str(result.get("decision") or "").lower()
        if decision not in ("approve", "sticky"):
            return False, str(result.get("error") or "denied by user"), {}
        return True, "", {"mode": "dialog"}

    # ---- X11 / XTEST backend ------------------------------------------

    def _x_button(self, display, button: int):
        xtest.fake_input(display, X.ButtonPress, button)
        xtest.fake_input(display, X.ButtonRelease, button)
        display.sync()

    def _x_move(self, x: int, y: int):
        display = self._get_display()
        if display is None:
            raise RuntimeError("cannot open X display")
        xtest.fake_input(display, X.MotionNotify, x=int(x), y=int(y))
        display.sync()

    def _x_click(self, x: Optional[int], y: Optional[int], button: str,
                 clicks: int = 1):
        display = self._get_display()
        if display is None:
            raise RuntimeError("cannot open X display")
        if x is not None and y is not None:
            self._x_move(x, y)
            time.sleep(float(self.config.get("click_delay_s", 0.12)))
        code = X_BUTTONS.get(str(button).lower(), 1)
        for _ in range(max(1, int(clicks))):
            self._x_button(display, code)
            time.sleep(float(self.config.get("click_delay_s", 0.12)))

    def _x_scroll(self, amount: int):
        display = self._get_display()
        if display is None:
            raise RuntimeError("cannot open X display")
        button = 5 if amount > 0 else 4
        for _ in range(abs(int(amount))):
            self._x_button(display, button)
            time.sleep(float(self.config.get("scroll_delay_s", 0.03)))

    def _x_keysym(self, name: str) -> int:
        aliases = {
            "enter": "Return", "return": "Return", "tab": "Tab",
            "esc": "Escape", "escape": "Escape", "space": "space",
            "backspace": "BackSpace", "delete": "Delete",
            "up": "Up", "down": "Down", "left": "Left", "right": "Right",
            "home": "Home", "end": "End", "pageup": "Prior",
            "pagedown": "Next", "shift": "Shift_L", "ctrl": "Control_L",
            "control": "Control_L", "alt": "Alt_L", "super": "Super_L",
            "meta": "Super_L", "win": "Super_L", "cmd": "Super_L",
        }
        key = aliases.get(name.lower(), name)
        sym = XK.string_to_keysym(key)
        if not sym:
            sym = XK.string_to_keysym(key.capitalize())
        return int(sym or 0)

    def _x_press_keysym(self, display, sym: int, shift: bool = False):
        keycode = display.keysym_to_keycode(sym)
        if not keycode:
            raise RuntimeError(f"keysym {sym} has no keycode")
        mapping = display.get_keyboard_mapping(keycode, 1)[0]
        level = mapping.index(sym) if sym in mapping else 0
        needs_shift = shift or (level % 2 == 1)
        shift_code = display.keysym_to_keycode(XK.XK_Shift_L)
        if needs_shift and shift_code:
            xtest.fake_input(display, X.KeyPress, shift_code)
        xtest.fake_input(display, X.KeyPress, keycode)
        xtest.fake_input(display, X.KeyRelease, keycode)
        if needs_shift and shift_code:
            xtest.fake_input(display, X.KeyRelease, shift_code)

    def _x_type(self, text: str):
        display = self._get_display()
        if display is None:
            raise RuntimeError("cannot open X display")
        delay = self._cfg_int("type_delay_ms", 12, 0, 500) / 1000.0
        for char in text:
            if char == "\n" or char == "\r":
                sym = XK.XK_Return
                shift = False
            elif char == "\t":
                sym = XK.XK_Tab
                shift = False
            elif char == "\b":
                sym = XK.XK_BackSpace
                shift = False
            else:
                code = ord(char)
                if code > 0x7e:
                    raise RuntimeError(
                        "the X11 backend supports ASCII text only; "
                        "use the ydotool backend for Unicode")
                sym = XK.string_to_keysym(char) or code
                shift = False
            self._x_press_keysym(display, sym, shift=shift)
            display.sync()
            if delay:
                time.sleep(delay)

    def _x_key(self, spec: str):
        display = self._get_display()
        if display is None:
            raise RuntimeError("cannot open X display")
        parts = [p.strip() for p in str(spec).split("+") if p.strip()]
        if not parts:
            raise RuntimeError("key specification is empty")
        mods = parts[:-1]
        key = parts[-1]
        mod_codes = []
        for mod in mods:
            sym = self._x_keysym(mod)
            code = display.keysym_to_keycode(sym) if sym else 0
            if not code:
                raise RuntimeError(f"unknown modifier: {mod}")
            mod_codes.append(code)
        sym = self._x_keysym(key)
        if not sym:
            if len(key) == 1:
                sym = ord(key)
            else:
                raise RuntimeError(f"unknown key: {key}")
        for code in mod_codes:
            xtest.fake_input(display, X.KeyPress, code)
        try:
            self._x_press_keysym(display, sym)
        finally:
            for code in reversed(mod_codes):
                xtest.fake_input(display, X.KeyRelease, code)
        display.sync()

    # ---- ydotool fallback ---------------------------------------------

    def _ydotool(self, args: List[str]):
        binary = self._ydotool_binary()
        try:
            proc = subprocess.run([binary, *args], capture_output=True,
                                  text=True, timeout=20)
        except FileNotFoundError:
            raise RuntimeError("ydotool is not installed")
        if proc.returncode != 0:
            raise RuntimeError(
                (proc.stderr or proc.stdout or "ydotool failed").strip())

    def _y_move(self, x: int, y: int):
        self._ydotool(["mousemove", "--absolute", str(int(x)), str(int(y))])

    def _y_click(self, x: Optional[int], y: Optional[int], button: str,
                 clicks: int = 1):
        if x is not None and y is not None:
            self._y_move(x, y)
            time.sleep(float(self.config.get("click_delay_s", 0.12)))
        code = Y_BUTTONS.get(str(button).lower(), Y_BUTTONS["left"])
        for _ in range(max(1, int(clicks))):
            self._ydotool(["click", code])
            time.sleep(float(self.config.get("click_delay_s", 0.12)))

    def _y_scroll(self, amount: int):
        # ydotool click accepts the X button numbers for wheel events.
        button = "5" if amount > 0 else "4"
        for _ in range(abs(int(amount))):
            self._ydotool(["click", button])
            time.sleep(float(self.config.get("scroll_delay_s", 0.03)))

    def _y_type(self, text: str):
        delay = self._cfg_int("type_delay_ms", 12, 0, 500)
        self._ydotool(["type", "--delay", str(delay), text])

    def _y_key(self, spec: str):
        parts = [p.strip().lower() for p in str(spec).split("+") if p.strip()]
        if not parts:
            raise RuntimeError("key specification is empty")
        codes = []
        for part in parts:
            code = Y_KEYCODES.get(part)
            if code is None and len(part) == 1:
                code = Y_KEYCODES.get(part)
            if code is None:
                raise RuntimeError(
                    f"key {part!r} is not mapped for the ydotool backend")
            codes.append(code)
        args = []
        for code in codes:
            args.extend([f"{code}:1", f"{code}:0"])
        self._ydotool(["key", *args])

    # ---- execution -----------------------------------------------------

    def _do_move(self, x: int, y: int):
        if self._backend() == "xlib":
            self._x_move(x, y)
        elif self._backend() == "ydotool":
            self._y_move(x, y)
        else:
            raise RuntimeError("no desktop input backend is available")

    def _do_click(self, x: Optional[int], y: Optional[int], button: str,
                  clicks: int = 1):
        if self._backend() == "xlib":
            self._x_click(x, y, button, clicks)
        elif self._backend() == "ydotool":
            self._y_click(x, y, button, clicks)
        else:
            raise RuntimeError("no desktop input backend is available")

    def _do_scroll(self, amount: int):
        if self._backend() == "xlib":
            self._x_scroll(amount)
        elif self._backend() == "ydotool":
            self._y_scroll(amount)
        else:
            raise RuntimeError("no desktop input backend is available")

    def _do_type(self, text: str):
        if self._backend() == "xlib":
            self._x_type(text)
        elif self._backend() == "ydotool":
            self._y_type(text)
        else:
            raise RuntimeError("no desktop input backend is available")

    def _do_key(self, spec: str):
        if self._backend() == "xlib":
            self._x_key(spec)
        elif self._backend() == "ydotool":
            self._y_key(spec)
        else:
            raise RuntimeError("no desktop input backend is available")

    def _status(self) -> Dict[str, Any]:
        width, height = self._screen_size()
        face = self._face_settings()
        return {
            "ok": True,
            "backend": self._backend(),
            "display": self._display_name(),
            "xlib_available": self._xlib_ready(),
            "ydotool": shutil.which(self._ydotool_binary()) or "",
            "ydotoold_socket": self._ydotoold_socket(),
            "ydotoold_running": os.path.exists(self._ydotoold_socket()),
            "screen": {"width": width, "height": height},
            "approval_required": bool(self.config.get("approval_required", True)),
            "dry_run": bool(self.config.get("dry_run", False)),
            "face_authorization": {
                "enabled": face["enabled"],
                "trusted_names": face["trusted_names"],
                "actions": face["actions"],
                "signal_file": face["signal_file"],
                "max_age_s": face["max_age_s"],
                "min_confidence": face["min_confidence"],
            },
            "commands": self.get_commands(),
        }

    def _main_model_is_vision(self) -> bool:
        _, model, _ = self._main_vision_settings()
        return bool(model and is_vision_model(model))

    def _screenshot(self, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            image, backend = self._capture_screenshot()
            path = self._save_screenshot(
                image, _one_line(args.get("prefix") or "desktop", 40) or "desktop")
            return {
                "ok": True,
                "image_path": path,
                "width": int(image.width),
                "height": int(image.height),
                "screenshot_backend": backend,
                "show_to_model": self._main_model_is_vision(),
                "image_kind": "desktop_screenshot",
            }
        except Exception as e:
            return {"ok": False, "error": f"screenshot failed: {e}"}

    def _command(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        cmd = (command or "").strip().lower()
        aliases = {
            "mouse_move": "move", "move_mouse": "move", "pointer": "move",
            "click_target": "click", "click_text": "click",
            "press": "key", "press_key": "key", "hotkey": "key",
            "find": "find_target", "locate": "find_target",
            "capture": "screenshot", "screen": "screenshot",
            "info": "status",
        }
        cmd = aliases.get(cmd, cmd)
        if cmd == "status":
            return self._status()
        if cmd == "screenshot":
            return self._screenshot(args)
        if cmd == "find_target":
            target = (args.get("target") or args.get("description")
                      or args.get("text") or args.get("query") or "")
            return self._find_target(str(target))
        if cmd == "move":
            x = _as_int(args.get("x"), -1)
            y = _as_int(args.get("y"), -1)
            if x < 0 or y < 0:
                return {"ok": False, "error": "x and y are required"}
            summary = f"move the pointer to {x},{y}"
            allowed, why, auth = self._approval("move", args, summary)
            if not allowed:
                return {"ok": False, "error": why, "denied": True}
            if bool(self.config.get("dry_run", False)):
                return {"ok": True, "dry_run": True, "would": summary}
            try:
                with self._input_lock:
                    self._do_move(x, y)
                return {"ok": True, "action": "move", "x": x, "y": y,
                        "backend": self._backend(), "authorization": auth}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if cmd == "click":
            target = str(args.get("target") or args.get("description")
                         or args.get("text") or "").strip()
            x = args.get("x")
            y = args.get("y")
            if target:
                found = self._find_target(target, save=True)
                if not found.get("ok"):
                    return found
                x, y = found["x"], found["y"]
                args = dict(args)
                args["target"] = target
            if x is None or y is None:
                return {"ok": False, "error": "click needs a target or x and y"}
            x, y = _as_int(x), _as_int(y)
            button = str(args.get("button") or "left").lower()
            clicks = _clamp(_as_int(args.get("clicks"), 1), 1, 2)
            summary = f"click {button} at {x},{y}"
            if target:
                summary += f" (target: {_one_line(target, 80)})"
            allowed, why, auth = self._approval("click", args, summary)
            if not allowed:
                return {"ok": False, "error": why, "denied": True}
            if bool(self.config.get("dry_run", False)):
                return {"ok": True, "dry_run": True, "would": summary,
                        "x": x, "y": y, "target": target}
            try:
                with self._input_lock:
                    self._do_click(x, y, button, clicks)
                return {"ok": True, "action": "click", "x": x, "y": y,
                        "button": button, "clicks": clicks,
                        "target": target, "backend": self._backend(),
                        "authorization": auth}
            except Exception as e:
                return {"ok": False, "error": str(e), "x": x, "y": y}
        if cmd == "type":
            text = args.get("text")
            if text is None:
                return {"ok": False, "error": "text is required"}
            text = str(text)
            if len(text) > 5000:
                return {"ok": False, "error": "text is capped at 5000 characters"}
            summary = (f"type {len(text)} characters: "
                       f"{_one_line(text, 120)}")
            allowed, why, auth = self._approval("type", args, summary)
            if not allowed:
                return {"ok": False, "error": why, "denied": True}
            if bool(self.config.get("dry_run", False)):
                return {"ok": True, "dry_run": True, "would": summary,
                        "characters": len(text)}
            try:
                with self._input_lock:
                    self._do_type(text)
                return {"ok": True, "action": "type",
                        "characters": len(text), "backend": self._backend(),
                        "authorization": auth}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if cmd == "key":
            spec = args.get("key") or args.get("keys") or args.get("hotkey")
            if not spec:
                return {"ok": False, "error": "key is required (e.g. ctrl+c)"}
            spec = str(spec).strip()
            summary = f"press key {spec}"
            allowed, why, auth = self._approval("key", args, summary)
            if not allowed:
                return {"ok": False, "error": why, "denied": True}
            if bool(self.config.get("dry_run", False)):
                return {"ok": True, "dry_run": True, "would": summary}
            try:
                with self._input_lock:
                    self._do_key(spec)
                return {"ok": True, "action": "key", "key": spec,
                        "backend": self._backend(), "authorization": auth}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if cmd == "scroll":
            amount = _as_int(args.get("amount", args.get("dy")), 0)
            if amount == 0:
                return {"ok": False, "error": "amount must be nonzero"}
            amount = _clamp(amount, -20, 20)
            summary = f"scroll {'down' if amount > 0 else 'up'} {abs(amount)}"
            allowed, why, auth = self._approval("scroll", args, summary)
            if not allowed:
                return {"ok": False, "error": why, "denied": True}
            if bool(self.config.get("dry_run", False)):
                return {"ok": True, "dry_run": True, "would": summary}
            try:
                with self._input_lock:
                    self._do_scroll(amount)
                return {"ok": True, "action": "scroll", "amount": amount,
                        "backend": self._backend(), "authorization": auth}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown command: {command}",
                "commands": self.get_commands()}

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return self._command(command, args or {})
        except Exception as e:
            return {"ok": False, "error": f"desktop input error: {e}"}

    def cleanup(self):
        self._close_display()


def get_plugin():
    return DesktopInputPlugin()


if __name__ == "__main__":
    plugin = DesktopInputPlugin()
    print(json.dumps(plugin.execute("status", {}), indent=2))
