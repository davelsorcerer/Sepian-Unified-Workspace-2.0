#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
camera_vision_plugin.py - Camera vision plugin for Sepian.

Captures frames from a USB camera and sends them to a vision model
on moonbeam for description.

Commands:
  describe_camera -> capture a frame and get a description from the vision model
  ask_camera     -> capture a frame and ask a specific question about the image
  capture_frame   -> capture and return a base64-encoded frame (for debugging)
  send_snapshot   -> capture a still and show it directly in the chat
  get_camera_status -> check if camera is available
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import threading
from typing import Any, Dict, List, Optional

import requests

# OpenCV loads native Qt/video libraries at import time. Keep it out of the
# main process unless camera vision was explicitly requested.
import cv2

try:
    from sepian_plugin import SepianPlugin
except Exception:
    SepianPlugin = object


PLUGIN_NAME = "CameraVisionPlugin"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Default configuration
DEFAULT_CONFIG = {
    "moonbeam_url": "http://10.0.0.63:11434",
    "vision_model": "moondream:latest",  # local Ollama vision model
    # The QuickCam (nodes 0/1). The person detector owns the C920 (2/3), and
    # the cameras refuse a second reader, so this list stays inside its own
    # camera's nodes.
    "camera_index": 0,
    "camera_fallbacks": [1],
    "frame_width": 640,
    "frame_height": 480,
    "jpeg_quality": 85,
    "request_timeout": 60,
    "prompt": "Describe what you see in this image in detail. Focus on people, objects, activities, and the general scene.",
}


class CameraVisionPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Camera vision plugin - captures camera frames and describes them via moonbeam."""

    def __init__(self):
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = DEFAULT_CONFIG.copy()
        self._cap = None
        self._cap_lock = threading.Lock()
        self._cap_index = None
        self._initialized = False
        self._preview_running = False
        self._preview_thread = None
        # Image generation suspends camera vision and leaves it off until
        # Adam explicitly resumes it. Unlike enabled=False, this still lets
        # the model call the camera plugin's own resume command.
        self._suspended = False

    def get_description(self) -> str:
        return ("Camera vision: captures frames from USB camera and sends them "
                "to a vision model on moonbeam for description. Model can call "
                "describe_camera to see what the camera sees, or send_snapshot "
                "to capture a still, show it in chat, and attach it to the "
                "next model turn so Adam can see it. Image generation suspends "
                "camera vision and leaves it off; call resume to turn it back "
                "on.")

    def get_commands(self) -> List[str]:
        return ["describe_camera", "ask_camera", "capture_frame",
                "send_snapshot", "get_camera_status", "toggle_preview",
                "resume"]

    def get_default_config(self) -> Dict[str, Any]:
        return DEFAULT_CONFIG.copy()

    def set_config(self, config: Dict[str, Any]):
        self.config.update(config)
        self.on_config_update()

    def on_config_update(self):
        # Re-initialize camera if config changed
        self._initialized = False
        if cv2 is not None:
            self._release_camera()

    def _release_camera(self):
        """Release the camera capture and close any native preview window."""
        self._preview_running = False
        thread = self._preview_thread
        if (thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join(timeout=1.0)
        self._preview_thread = None

        with self._cap_lock:
            if self._cap:
                self._cap.release()
                self._cap = None
            self._initialized = False
        try:
            cv2.destroyAllWindows()
        except Exception:
            pass

    def suspend(self, reason: str = "") -> Dict[str, Any]:
        """Release the camera and block camera commands until resumed.

        Image generation calls this so the camera is not held while the GPU
        is busy. It deliberately does not set enabled=False: the plugin stays
        addressable so Adam can call its own `resume` command later.
        """
        was_suspended = self._suspended
        self._suspended = True
        self._release_camera()
        note = f" ({reason})" if reason else ""
        print(f"[CameraVision] Suspended{note}; camera released.", flush=True)
        return {"ok": True, "suspended": True,
                "was_suspended": was_suspended}

    def resume(self) -> Dict[str, Any]:
        """Turn camera vision back on. The next camera command reopens it."""
        was_suspended = self._suspended
        self._suspended = False
        print("[CameraVision] Resumed; camera will open on next use.", flush=True)
        return {"ok": True, "suspended": False,
                "was_suspended": was_suspended,
                "message": "Camera vision is on; the camera will open on "
                           "the next camera command."}

    def _suspended_error(self) -> Dict[str, Any]:
        return {
            "ok": False,
            "suspended": True,
            "error": ("Camera vision is off after image generation. "
                      "Call CameraVisionPlugin.resume to turn it back on."),
        }

    def _init_camera(self) -> bool:
        """Initialize the camera capture. Returns True on success."""
        if self._suspended:
            return False
        with self._cap_lock:
            if self._cap is not None:
                return True  # Already initialized

            # Primary camera first, then its own fallbacks; never another
            # camera the person detector is holding.
            indices_to_try = []
            primary = self.config.get("camera_index")
            if primary is not None:
                indices_to_try.append(primary)
            for index in self.config.get("camera_fallbacks") or []:
                if index not in indices_to_try:
                    indices_to_try.append(index)

            for idx in indices_to_try:
                # Safely get V4L2 constant to avoid AttributeError if not present in cv2
                v4l2_const = getattr(cv2, 'CAP_V4L2', None)
                backends = [("V4L2", v4l2_const)] if v4l2_const is not None else []
                backends.append(("DEFAULT", None))

                for backend_name, backend_const in backends:
                    try:
                        if backend_const is None:
                            cap = cv2.VideoCapture(idx)
                        else:
                            cap = cv2.VideoCapture(idx, backend_const)
                    except Exception as e:
                        print(f"[CameraVision] Camera {idx} ({backend_name}) exception: {e}")
                        continue

                    if not cap.isOpened():
                        try:
                            cap.release()
                        except Exception:
                            pass
                        continue

                    # Verify we can read a frame
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        print(f"[CameraVision] Camera {idx} ({backend_name}) opened but cannot read frames")
                        try:
                            cap.release()
                        except Exception:
                            pass
                        continue

                    # Set properties
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.config["frame_width"])
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.config["frame_height"])
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

                    # Flush a few frames
                    for _ in range(3):
                        cap.read()

                    actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                    actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                    print(f"[CameraVision] Camera opened on index {idx} ({backend_name}): {actual_w}x{actual_h}")

                    self._cap = cap
                    self._cap_index = idx
                    self._initialized = True
                    return True

            print("[CameraVision] ERROR: Could not open any camera")
            return False

    def _capture_frame(self) -> Optional[bytes]:
        """Capture a single frame and return as JPEG bytes. Returns None on failure."""
        if not self._init_camera():
            return None

        with self._cap_lock:
            if self._cap is None:
                return None

            ret, frame = self._cap.read()
            if not ret or frame is None:
                print("[CameraVision] Failed to read frame")
                return None

            # Encode as JPEG
            encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), self.config["jpeg_quality"]]
            ok, buf = cv2.imencode(".jpg", frame, encode_params)
            if not ok:
                print("[CameraVision] Failed to encode frame as JPEG")
                return None

            return buf.tobytes()

    def _frame_to_base64(self, frame_bytes: bytes) -> str:
        """Convert frame bytes to base64 string."""
        return base64.b64encode(frame_bytes).decode("ascii")

    def _call_vision_model(self, image_b64: str, prompt: Optional[str] = None) -> Dict[str, Any]:
        """Send image to moonbeam vision model and return description."""
        url = self.config["moonbeam_url"].rstrip("/") + "/api/chat"
        model = self.config["vision_model"]
        prompt_text = prompt or self.config["prompt"]

        payload = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": prompt_text,
                    "images": [image_b64]
                }
            ],
            "stream": False,
            "options": {
                "temperature": 0.3,
                "num_predict": 512
            }
        }

        try:
            response = requests.post(
                url,
                json=payload,
                timeout=self.config["request_timeout"]
            )
            response.raise_for_status()
            data = response.json()
            
            # Extract content from Ollama response
            content = data.get("message", {}).get("content", "")
            if not content:
                content = data.get("response", "")
            
            return {"ok": True, "description": content.strip(), "model": model}
        except requests.exceptions.Timeout:
            return {"ok": False, "error": f"Request timeout after {self.config['request_timeout']}s"}
        except requests.exceptions.ConnectionError:
            return {"ok": False, "error": f"Cannot connect to moonbeam at {self.config['moonbeam_url']}"}
        except Exception as e:
            return {"ok": False, "error": f"Vision model error: {e}"}

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = (command or "").strip().lower()
        if self._suspended and cmd not in ("resume", "camera_on",
                                           "get_camera_status"):
            return self._suspended_error()
        if cmd in ("resume", "camera_on"):
            return self.resume()

        if cmd == "describe_camera":
            return self._cmd_describe_camera(args)
        if cmd == "ask_camera":
            return self._cmd_ask_camera(args)
        if cmd == "capture_frame":
            return self._cmd_capture_frame(args)
        if cmd in ("send_snapshot", "snapshot_to_chat", "show_snapshot"):
            return self._cmd_send_snapshot(args)
        if cmd == "get_camera_status":
            return self._cmd_get_camera_status(args)
        if cmd == "toggle_preview":
            return self._cmd_toggle_preview(args)

        return {"ok": False, "error": f"Unknown command: {command}"}

    def _cmd_describe_camera(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Capture a frame and get a description from the vision model.
        Args:
          prompt: optional custom prompt for the vision model
        """
        prompt = args.get("prompt") if args.get("prompt") else None

        # Capture frame
        frame_bytes = self._capture_frame()
        if frame_bytes is None:
            return {"ok": False, "error": "Failed to capture frame from camera"}

        # Convert to base64
        image_b64 = self._frame_to_base64(frame_bytes)

        # Call vision model
        result = self._call_vision_model(image_b64, prompt)

        if result.get("ok"):
            return {
                "ok": True,
                "description": result["description"],
                "model": result.get("model"),
                "timestamp": time.time()
            }
        else:
            return {"ok": False, "error": result.get("error", "Unknown error")}

    def _cmd_ask_camera(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Capture a frame and ask a specific question about the image.
        Args:
          question: the question to ask the vision model (required)
        """
        question = args.get("question")
        if not question:
            return {"ok": False, "error": "question parameter is required for ask_camera"}

        # Capture frame
        frame_bytes = self._capture_frame()
        if frame_bytes is None:
            return {"ok": False, "error": "Failed to capture frame from camera"}

        # Convert to base64
        image_b64 = self._frame_to_base64(frame_bytes)

        # Build prompt with the question
        prompt = f"Answer this question about the image: {question}"

        # Call vision model
        result = self._call_vision_model(image_b64, prompt)

        if result.get("ok"):
            return {
                "ok": True,
                "answer": result["description"],
                "question": question,
                "model": result.get("model"),
                "timestamp": time.time()
            }
        else:
            return {"ok": False, "error": result.get("error", "Unknown error")}

    def _cmd_capture_frame(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Capture a frame and return as base64 (for debugging)."""
        frame_bytes = self._capture_frame()
        if frame_bytes is None:
            return {"ok": False, "error": "Failed to capture frame from camera"}

        image_b64 = self._frame_to_base64(frame_bytes)
        return {
            "ok": True,
            "image_base64": image_b64,
            "size_bytes": len(frame_bytes),
            "timestamp": time.time()
        }

    def _cmd_send_snapshot(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Capture a still and return its path so the chat shows the image."""
        frame_bytes = self._capture_frame()
        if frame_bytes is None:
            return {"ok": False, "error": "Failed to capture frame from camera"}

        args = args if isinstance(args, dict) else {}
        try:
            snapshot_dir = os.path.join(BASE_DIR, "generated_images")
            os.makedirs(snapshot_dir, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
            path = os.path.join(
                snapshot_dir,
                "camera_snapshot_%s_%09d.jpg"
                % (stamp, time.time_ns() % 1_000_000_000))
            with open(path, "wb") as fh:
                fh.write(frame_bytes)
        except Exception as e:
            return {"ok": False, "error": f"Could not save camera snapshot: {e}"}

        note = str(args.get("caption") or args.get("note") or "").strip()
        caption = "Camera snapshot" + (f": {note[:160]}" if note else "")
        print(f"[CameraVision] Snapshot saved: {path}", flush=True)
        return {
            "ok": True,
            "image_path": path,
            "caption": caption,
            "prompt": note or "Snapshot from the USB camera",
            "show_to_model": True,
            "image_kind": "camera_snapshot",
            "edited": False,
            "size_bytes": len(frame_bytes),
            "timestamp": time.time(),
        }

    def preview_active(self) -> bool:
        """Whether the camera is being held open for a live preview."""
        return bool(self._preview_running and not self._suspended)

    def start_preview(self, native: bool = True) -> Dict[str, Any]:
        """Start the live preview without toggling an already-active one."""
        if self._suspended:
            return self._suspended_error()
        if self._preview_running:
            return {"ok": True, "preview_active": True,
                    "message": "Camera preview is already active."}

        if not self._init_camera():
            return {"ok": False, "error": "Could not initialize camera for preview."}

        self._preview_running = True
        if native:
            self._preview_thread = threading.Thread(
                target=self._preview_loop, name="camera-preview", daemon=True)
            self._preview_thread.start()
        mode = "window" if native else "web"
        print(f"[CameraVision] Preview started ({mode}).", flush=True)
        return {"ok": True, "preview_active": True,
                "message": "Camera preview started."}

    def stop_preview(self) -> Dict[str, Any]:
        """Stop the preview and release the camera."""
        self._release_camera()
        print("[CameraVision] Preview stopped; camera released.", flush=True)
        return {"ok": True, "preview_active": False,
                "message": "Camera preview stopped."}

    def preview_jpeg(self) -> Optional[bytes]:
        """Read one JPEG frame for the browser preview."""
        if self._suspended or not self._preview_running:
            return None
        with self._cap_lock:
            if self._cap is None:
                return None
            ret, frame = self._cap.read()
            if not ret or frame is None:
                return None
            ok, buf = cv2.imencode(
                ".jpg", frame,
                [int(cv2.IMWRITE_JPEG_QUALITY), int(self.config["jpeg_quality"])])
            return buf.tobytes() if ok else None

    def _cmd_toggle_preview(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Toggle the live camera preview window."""
        if self._preview_running:
            return self.stop_preview()
        return self.start_preview(native=not bool(args.get("web")))

    def _preview_loop(self):
        """Display the camera feed in a native OpenCV window."""
        window_name = "Sepian Camera Preview"
        shown = False
        try:
            while self._preview_running:
                with self._cap_lock:
                    if self._cap is None:
                        break
                    ret, frame = self._cap.read()

                if not ret or frame is None:
                    time.sleep(0.03)
                    continue

                if not shown:
                    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
                    cv2.resizeWindow(window_name, 800, 600)
                    shown = True
                    print("[CameraVision] Preview window opened.", flush=True)

                cv2.imshow(window_name, frame)
                # waitKey is essential for cv2.imshow to actually render
                key = cv2.waitKey(15) & 0xFF
                if key in (27, ord('q')):
                    self._preview_running = False
                    break
        except Exception as e:
            # The camera remains available to the browser preview even when
            # this process has no usable desktop display.
            print(f"[CameraVision] Native preview unavailable: {e}", flush=True)
        finally:
            if shown:
                try:
                    cv2.destroyWindow(window_name)
                except Exception:
                    pass
            print("[CameraVision] Preview loop stopped.", flush=True)


    def _cmd_get_camera_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Check camera availability."""
        if self._suspended:
            result = self._suspended_error()
            result.update({"camera_available": False, "preview_active": False})
            return result
        if cv2 is None:
            return {"ok": False, "camera_available": False, "error": "OpenCV (cv2) is not loaded"}

        if not self._init_camera():
            return {
                "ok": False,
                "camera_available": False,
                "error": "Camera not accessible"
            }

        with self._cap_lock:
            return {
                "ok": True,
                "camera_available": True,
                "camera_index": self._cap_index,
                "width": int(self._cap.get(getattr(cv2, 'CAP_PROP_FRAME_WIDTH', 3)) if self._cap else 0),
                "height": int(self._cap.get(getattr(cv2, 'CAP_PROP_FRAME_HEIGHT', 4)) if self._cap else 0),
                "fps": self._cap.get(getattr(cv2, 'CAP_PROP_FPS', 5)) if self._cap else 0,
                "preview_active": self._preview_running
            }

    def cleanup(self):
        """Clean up resources."""
        self._preview_running = False
        if self._preview_thread:
            self._preview_thread.join(timeout=1.0)
        self._release_camera()

def get_plugin():
    return CameraVisionPlugin()


# Standalone test
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Test CameraVisionPlugin")
    parser.add_argument("--model", default="moondream:latest", help="Vision model to use")
    parser.add_argument("--url", default="http://10.0.0.63:11434", help="Ollama URL")
    parser.add_argument("--camera", type=int, default=None, help="Camera index")
    args = parser.parse_args()

    plugin = CameraVisionPlugin()
    plugin.set_config({
        "moonbeam_url": args.url,
        "vision_model": args.model,
        "camera_index": args.camera
    })

    print(f"Testing CameraVisionPlugin with model {args.model} on {args.url}")
    print("Commands: describe_camera, ask_camera, capture_frame, send_snapshot, get_camera_status")
    print()

    # Test camera status
    print("=== Camera Status ===")
    print(json.dumps(plugin.execute("get_camera_status", {}), indent=2))
    print()

    # Test capture
    print("=== Capture Frame ===")
    result = plugin.execute("capture_frame", {})
    print(f"ok: {result.get('ok')}, size: {result.get('size_bytes')} bytes")
    print()

    # Test describe
    print("=== Describe Camera ===")
    result = plugin.execute("describe_camera", {})
    print(json.dumps(result, indent=2))
    print()

    # Test ask_camera
    print("=== Ask Camera ===")
    result = plugin.execute("ask_camera", {"question": "What color is the main object in the center?"})
    print(json.dumps(result, indent=2))

    plugin.cleanup()
