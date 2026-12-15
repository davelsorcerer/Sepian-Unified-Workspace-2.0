#!/usr/bin/env python3
"""
plugins/blink_cam_plugin.py - Blink cameras inside Sepian.

Talks to Amazon's Blink cameras through blinkpy (the community library; Blink
publishes no official API): live camera list, a fresh snapshot or clip on
demand, arm/disarm, battery, temperature and motion status.

Configuration (plugins/plugin_config.json):
  BlinkCamPlugin:
    enabled: true
    config:
      username: "${BLINK_EMAIL}"        # Blink account email
      password: "${BLINK_PASSWORD}"     # Blink account password
      token_file: "~/sepian_server_mount/blink_token.json"
      snapshot_dir: "~/Pictures/Sepian Blink"
      timeout: 90
      thumbnail_seconds: 60

Sign-in happens once: the Blink OAuth token is saved to token_file (mode 0600)
and reused, so the password is only needed when that token expires. Accounts
with two-factor authentication finish the sign-in in Sepian's Blink page (/blink)
by typing the code Blink emails; nothing prompts on the console.

The plugin keeps one Blink client on a private asyncio loop in a daemon thread,
because Sepian calls plugins synchronously while blinkpy is asynchronous.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import ssl
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sepian_plugin import SepianPlugin

try:  # blinkpy is optional so Sepian still starts without it
    from blinkpy.auth import Auth, BlinkTwoFARequiredError, LoginError
    from blinkpy.blinkpy import Blink
    BLINKPY_AVAILABLE = True
    BLINKPY_ERROR = ""
except Exception as exc:  # pragma: no cover - exercised on installs without it
    Auth = None  # type: ignore[assignment]
    Blink = None  # type: ignore[assignment]
    BlinkTwoFARequiredError = ()  # type: ignore[assignment]
    LoginError = ()  # type: ignore[assignment]
    BLINKPY_AVAILABLE = False
    BLINKPY_ERROR = str(exc)

PLUGIN_NAME = "BlinkCamPlugin"
DEFAULT_TIMEOUT = 90.0
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


_LIVESTREAM_PATCHED = False


def _harden_livestream() -> None:
    """Make blinkpy's live-stream reader read exactly the announced bytes.

    blinkpy 0.25 reads each immis payload with a single StreamReader.read(n),
    which returns as soon as *any* bytes arrive. If one TCP segment splits a
    payload, the session dies with "Insufficient data for payload: N bytes,
    expected M" and Blink closes the live view — which is what a camera that
    never streams looks like. Reading exactly n bytes keeps it in sync.
    """
    global _LIVESTREAM_PATCHED
    if _LIVESTREAM_PATCHED:
        return
    _LIVESTREAM_PATCHED = True
    try:
        from blinkpy.livestream import BlinkLiveStream
    except Exception:  # pragma: no cover - blinkpy missing
        return

    log = logging.getLogger("blinkpy.livestream")

    async def recv(self) -> None:
        """blinkpy's recv(), with exact reads."""
        reader = self.target_reader
        try:
            while not reader.at_eof():
                try:
                    header = await reader.readexactly(9)
                except asyncio.IncompleteReadError:
                    log.debug("Live stream closed by Blink")
                    break
                msgtype = header[0]
                payload_length = int.from_bytes(header[5:9], byteorder="big")
                if payload_length <= 0:
                    continue
                try:
                    payload = await reader.readexactly(payload_length)
                except asyncio.IncompleteReadError:
                    log.debug("Live stream closed mid-payload")
                    break
                # Only plain video packets that start on a TS sync byte.
                if msgtype != 0x00 or payload[0] != 0x47:
                    continue
                for writer in list(self.clients):
                    if not writer.is_closing():
                        writer.write(payload)
                        await writer.drain()
                await asyncio.sleep(0)
        except ssl.SSLError as exc:
            if getattr(exc, "reason", "") != "APPLICATION_DATA_AFTER_CLOSE_NOTIFY":
                log.exception("SSL error while receiving live video")
        except Exception:
            log.exception("Error while receiving live video")
        finally:
            self.target_writer.close()

    BlinkLiveStream.recv = recv


class BlinkCamError(RuntimeError):
    """Something went wrong talking to Blink (or before we could)."""


class BlinkNeedsCode(BlinkCamError):
    """Blink wants the two-factor code it just sent."""


def expand_env(value: Any) -> Any:
    """Expand ${VAR} references from the environment, recursively.

    Unresolved placeholders become empty strings so a missing BLINK_EMAIL is
    not mistaken for an email address; '$$' escapes a literal dollar.
    """
    if isinstance(value, str):
        expanded = value.replace("$$", "__SEPIAN_DOLLAR__")
        expanded = os.path.expandvars(expanded)
        expanded = expanded.replace("__SEPIAN_DOLLAR__", "$")
        return re.sub(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", "", expanded)
    if isinstance(value, dict):
        return {key: expand_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [expand_env(item) for item in value]
    return value


def slugify_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return slug or "camera"


def parse_iso(value: Any) -> float:
    """Blink timestamps arrive as epoch seconds or ISO-ish strings."""
    if value in (None, "", 0):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    text = str(value).replace("Z", "+00:00")
    try:
        from datetime import datetime
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return 0.0


class _Worker:
    """One asyncio loop in a daemon thread, so blinkpy can stay async."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run, name="blink-async", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def call(self, coro, timeout: float = DEFAULT_TIMEOUT):
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout)


class BlinkCamPlugin(SepianPlugin):
    """Blink cameras: snapshots, clips, arm/disarm and status."""

    def __init__(self) -> None:
        super().__init__()
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = self.get_default_config()
        self._worker: Optional[_Worker] = None
        self._lock = threading.RLock()
        self._blink = None
        self._session = None
        self._pending: Optional[Tuple[Any, Any]] = None
        self._live_stream = None
        self._live_task = None
        self._live_url = ""
        self._live_camera = ""
        self._live_started = 0.0
        self._last_error = ""
        self._last_success = 0.0
        self._connect_attempt = 0.0
        self.username = ""
        self.password = ""
        self.token_path = Path(os.path.expanduser(
            "~/sepian_server_mount/blink_token.json"))
        self.snapshot_dir = Path(os.path.expanduser(
            "~/Pictures/Sepian Blink"))
        self.timeout = DEFAULT_TIMEOUT
        self.thumbnail_seconds = 60
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin surface
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Blink cameras: camera list, snapshots and clips, arm/disarm, "
                "battery, temperature and motion status. Open /blink to see "
                "them, or ask Adam for a snapshot.")

    def get_commands(self) -> List[str]:
        return [
            "status", "list_cameras", "snapshot", "clip", "arm", "disarm",
            "refresh", "connect", "disconnect",
        ]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "username": "${BLINK_EMAIL}",
            "password": "${BLINK_PASSWORD}",
            "token_file": "~/sepian_server_mount/blink_token.json",
            "snapshot_dir": "~/Pictures/Sepian Blink",
            "timeout": DEFAULT_TIMEOUT,
            "thumbnail_seconds": 60,
        }

    def on_config_update(self) -> None:
        self.config = expand_env(self.config or {})
        self.username = str(self.config.get("username") or "").strip()
        self.password = str(self.config.get("password") or "")
        token = str(self.config.get("token_file") or "").strip()
        if token:
            self.token_path = Path(os.path.expanduser(token))
        shots = str(self.config.get("snapshot_dir") or "").strip()
        if shots:
            self.snapshot_dir = Path(os.path.expanduser(shots))
        try:
            self.timeout = float(self.config.get("timeout") or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT
        try:
            self.thumbnail_seconds = int(
                self.config.get("thumbnail_seconds") or 60)
        except (TypeError, ValueError):
            self.thumbnail_seconds = 60

    # ------------------------------------------------------------------
    # Small plumbing
    # ------------------------------------------------------------------

    def _ensure_worker(self) -> _Worker:
        if self._worker is None:
            self._worker = _Worker()
        return self._worker

    def _ensure_dir(self, path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _load_token(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.token_path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_token_sync(self, blink) -> None:
        """Persist the OAuth token so the password is a one-time cost."""
        try:
            data = dict(blink.auth.login_attributes)
        except Exception:
            return
        # The password is deliberately not written back to disk.
        data.pop("password", None)
        try:
            self._ensure_dir(self.token_path.parent)
            tmp = self.token_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1))
            os.chmod(tmp, 0o600)
            tmp.replace(self.token_path)
        except OSError as exc:
            self._last_error = f"Could not save the Blink token: {exc}"

    # ------------------------------------------------------------------
    # Connection lifecycle (runs on the worker loop)
    # ------------------------------------------------------------------

    async def _drop_client(self) -> None:
        pending, self._pending = self._pending, None
        if pending:
            session, _blink = pending
            try:
                await session.close()
            except Exception:
                pass
        session, self._session = self._session, None
        self._blink = None
        if session is not None:
            try:
                await session.close()
            except Exception:
                pass

    async def _login(self, email: str = "", password: str = "",
                     code: str = ""):
        """Create a client, sign in, and remember it for later calls."""
        if not BLINKPY_AVAILABLE:
            raise BlinkCamError(
                "blinkpy is not installed. Run: ./venv/bin/pip install blinkpy")

        if code:
            return await self._finish_2fa(code)

        await self._drop_client()
        import aiohttp  # imported here so the plugin imports cheaply
        session = aiohttp.ClientSession()
        login_data = self._load_token()
        user = (email or self.username).strip()
        secret = password or self.password
        if user:
            login_data["username"] = user
        if secret:
            login_data["password"] = secret
        if not login_data.get("username") and not login_data.get("refresh_token"):
            await session.close()
            raise BlinkCamError(
                "Add your Blink email and password on the Blink Cameras page "
                "(or set BLINK_EMAIL and BLINK_PASSWORD).")

        blink = Blink(session=session)
        blink.auth = Auth(login_data=login_data, no_prompt=True,
                          session=session)
        try:
            started = await blink.start()
        except BlinkTwoFARequiredError:
            self._pending = (session, blink)
            raise BlinkNeedsCode(
                "Blink sent a two-factor code. Enter it to finish connecting.")
        except Exception as exc:
            await session.close()
            raise BlinkCamError(f"Blink sign-in failed: {exc}") from exc

        if not started or not getattr(blink, "available", False):
            await session.close()
            raise BlinkCamError(
                "Blink refused the sign-in. Check the email and password "
                "(and the 2FA code if you use one).")

        self._blink = blink
        self._session = session
        self._last_error = ""
        self._last_success = time.time()
        self._save_token_sync(blink)
        if getattr(blink, "cameras", None) is None or not blink.cameras:
            try:
                await blink.refresh(force=True)
            except Exception as exc:
                self._last_error = f"Blink signed in but the camera list failed: {exc}"
        return blink

    async def _finish_2fa(self, code: str):
        pending, self._pending = self._pending, None
        if not pending:
            raise BlinkCamError(
                "That code expired. Press Connect again to get a new one.")
        session, blink = pending
        try:
            ok = await blink.send_2fa_code(str(code).strip())
        except Exception as exc:
            await session.close()
            raise BlinkCamError(f"Blink rejected the code: {exc}") from exc
        if not ok or not getattr(blink, "available", False):
            await session.close()
            raise BlinkCamError("Blink rejected that code. Try connecting again.")
        self._blink = blink
        self._session = session
        self._last_error = ""
        self._last_success = time.time()
        self._save_token_sync(blink)
        return blink

    async def _client(self, force_new: bool = False):
        if self._blink is not None and not force_new and self._blink.available:
            return self._blink
        return await self._login()

    def _connected(self) -> bool:
        return bool(self._blink is not None and self._blink.available)

    def _require_client(self):
        """Connect when possible, or explain why the action cannot run."""
        self._connect_if_configured()
        if not self._connected():
            raise BlinkCamError(
                self._last_error or
                "Blink is not connected yet. Open the Blink Cameras page and "
                "sign in, or set BLINK_EMAIL and BLINK_PASSWORD.")
        return self._blink

    def _call(self, coro, timeout: Optional[float] = None):
        return self._ensure_worker().call(coro, timeout or self.timeout)

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _camera(self, name: str = ""):
        """Find a camera by name (case-insensitive, substring welcome)."""
        blink = self._blink
        if blink is None:
            raise BlinkCamError("Not connected to Blink yet.")
        cameras = dict(getattr(blink, "cameras", {}) or {})
        if not cameras:
            raise BlinkCamError("Blink reported no cameras on this account.")
        wanted = str(name or "").strip().lower()
        if not wanted:
            return next(iter(cameras.values()))
        for camera_name, camera in cameras.items():
            if str(camera_name).lower() == wanted:
                return camera
        for camera_name, camera in cameras.items():
            if wanted in str(camera_name).lower():
                return camera
        raise BlinkCamError(f"No Blink camera called {name!r}.")

    def _state_sync(self) -> Dict[str, Any]:
        blink = self._blink
        cameras: List[Dict[str, Any]] = []
        sync_modules: List[Dict[str, Any]] = []
        if blink is not None and getattr(blink, "available", False):
            for name, module in (getattr(blink, "sync", {}) or {}).items():
                sync_modules.append({
                    "name": str(name),
                    "armed": bool(getattr(module, "arm", False)),
                    "online": bool(getattr(module, "online", False)),
                })
            for name, camera in (getattr(blink, "cameras", {}) or {}).items():
                attributes = getattr(camera, "attributes", {}) or {}
                last_record = parse_iso(
                    attributes.get("last_record") or getattr(camera, "last_record", None))
                clips = attributes.get("recent_clips") or []
                last_motion = last_record
                if isinstance(clips, list) and clips:
                    newest = clips[-1]
                    if isinstance(newest, dict):
                        last_motion = max(
                            last_motion,
                            parse_iso(newest.get("created_at") or newest.get("time")))
                cameras.append({
                    "name": str(name),
                    "type": str(attributes.get("type") or "camera"),
                    "armed": bool(attributes.get("motion_enabled")),
                    "online": bool(getattr(camera, "online", False)),
                    "motion": bool(attributes.get("motion_detected")),
                    "battery": attributes.get("battery"),
                    "battery_voltage": attributes.get("battery_voltage"),
                    "temperature_c": attributes.get("temperature_c"),
                    "wifi": attributes.get("wifi_strength"),
                    "sync_module": str(attributes.get("sync_module") or ""),
                    "last_motion": last_motion or None,
                    "image": self._cached_image_name(name),
                })
        return {
            "ok": True,
            "connected": self._connected(),
            "needs_code": self._pending is not None,
            "account": self.username,
            "cameras": cameras,
            "sync_modules": sync_modules,
            "live": self._live_snapshot(),
            "image_dir": str(self.snapshot_dir),
            "error": self._last_error,
            "updated_at": time.time(),
            "setup": {
                "has_username": bool(self.username),
                "has_password": bool(self.password),
                "has_token": bool(self._load_token().get("refresh_token")),
                "token_file": str(self.token_path),
                "blinkpy": BLINKPY_AVAILABLE,
                "blinkpy_error": BLINKPY_ERROR,
            },
        }

    def _cached_image_name(self, camera_name: str) -> str:
        path = self.snapshot_dir / f"{slugify_name(camera_name)}.jpg"
        return path.name if path.is_file() else ""

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return self._state_sync()

    def _connect_if_configured(self) -> None:
        """Try a login when credentials exist, at most once a minute."""
        if self._connected() or self._pending is not None:
            return
        token = self._load_token()
        if not (self.username or token.get("refresh_token")):
            return
        if time.time() - self._connect_attempt < 60:
            return
        self._connect_attempt = time.time()
        try:
            self._call(self._client())
        except BlinkNeedsCode:
            pass
        except BlinkCamError as exc:
            self._last_error = str(exc)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def web_state(self) -> Dict[str, Any]:
        """State for the Blink page; connects lazily when configured."""
        with self._lock:
            if not self._connected() and self._pending is None:
                self._connect_if_configured()
            state = self._state_sync()
            state["ok"] = True
            return state

    def web_refresh(self) -> Dict[str, Any]:
        with self._lock:
            try:
                self._call(self._refresh())
            except BlinkNeedsCode as exc:
                self._last_error = str(exc)
            except BlinkCamError as exc:
                self._last_error = str(exc)
            state = self._state_sync()
            return state

    async def _refresh(self):
        blink = await self._client()
        await blink.refresh(force=True)
        self._last_success = time.time()
        return blink

    def web_connect(self, email: str = "", password: str = "",
                    code: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                self._call(self._login(email, password, code))
                self._last_error = ""
            except BlinkNeedsCode as exc:
                self._last_error = str(exc)
                state = self._state_sync()
                state["ok"] = True
                state["needs_code"] = True
                state["error"] = str(exc)
                return state
            except BlinkCamError as exc:
                self._last_error = str(exc)
                state = self._state_sync()
                state["ok"] = False
                state["error"] = str(exc)
                return state
            state = self._state_sync()
            state["ok"] = True
            state["connected"] = True
            return state

    def web_disconnect(self) -> Dict[str, Any]:
        with self._lock:
            self._call(self._drop_client())
            state = self._state_sync()
            state["ok"] = True
            state["error"] = ""
            return state

    async def _thumb(self, camera, force: bool):
        path = self._ensure_dir(self.snapshot_dir) / (
            slugify_name(camera.name) + ".jpg")
        fresh = (path.is_file()
                 and time.time() - path.stat().st_mtime < self.thumbnail_seconds)
        if fresh and not force:
            return path
        if not getattr(camera, "thumbnail", None):
            try:
                await camera.snap_picture()
            except Exception:
                pass
        await camera.image_to_file(str(path))
        if not path.is_file():
            raise BlinkCamError(f"{camera.name} did not send a picture.")
        return path

    def web_image(self, camera: str = "", force: bool = False
                  ) -> Optional[Path]:
        """Latest still for a camera, downloaded at most every thumbnail_seconds."""
        with self._lock:
            try:
                self._require_client()
                cam = self._camera(camera)
                path = self._call(self._thumb(cam, force))
                return path if path.is_file() else None
            except BlinkCamError as exc:
                self._last_error = str(exc)
                return None

    async def _snapshot(self, camera, tagged: bool):
        await camera.snap_picture()
        await asyncio.sleep(2)
        try:
            await self._blink.refresh(force_cache=True)
        except Exception:
            pass
        folder = self._ensure_dir(self.snapshot_dir)
        latest = folder / f"{slugify_name(camera.name)}.jpg"
        await camera.image_to_file(str(latest))
        target = latest
        if tagged:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            target = folder / f"{slugify_name(camera.name)}-{stamp}.jpg"
            try:
                shutil.copyfile(latest, target)
            except OSError:
                target = latest
        if not target.is_file():
            raise BlinkCamError(f"{camera.name} did not send a picture.")
        return target

    def web_snapshot(self, camera: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                self._require_client()
                cam = self._camera(camera)
                path = self._call(self._snapshot(cam, tagged=True))
            except BlinkCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            self._last_success = time.time()
            return {
                "ok": True,
                "camera": cam.name,
                "path": str(path),
                "image": f"/api/blink/image?camera={cam.name}",
            }

    async def _clip(self, camera, tagged: bool):
        await camera.record()
        await asyncio.sleep(6)
        try:
            await self._blink.refresh(force=True)
        except Exception:
            pass
        clip_url = getattr(camera, "clip", None)
        if not clip_url:
            raise BlinkCamError(
                f"{camera.name} recorded no clip yet; try again in a moment.")
        folder = self._ensure_dir(self.snapshot_dir)
        stamp = time.strftime("%Y%m%d-%H%M%S") if tagged else "latest"
        target = folder / f"{slugify_name(camera.name)}-{stamp}.mp4"
        await camera.video_to_file(str(target))
        if not target.is_file():
            raise BlinkCamError(f"{camera.name} did not send the clip.")
        return target

    def web_clip(self, camera: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                self._require_client()
                cam = self._camera(camera)
                path = self._call(self._clip(cam, tagged=True))
            except BlinkCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "camera": cam.name, "path": str(path)}

    # ------------------------------------------------------------------
    # Live view
    # ------------------------------------------------------------------

    def live_url(self) -> str:
        """tcp:// address of the running live stream, or '' when it is not."""
        stream = self._live_stream
        if stream is None or not getattr(stream, "is_serving", False):
            return ""
        return self._live_url

    def _live_snapshot(self) -> Dict[str, Any]:
        url = self.live_url()
        return {"active": bool(url), "camera": self._live_camera if url else ""}

    def web_live_state(self) -> Dict[str, Any]:
        with self._lock:
            state = self._live_snapshot()
            state["ok"] = True
            return state

    def web_live_start(self, camera: str = "") -> Dict[str, Any]:
        """Open Blink's live view for a camera and keep the relay running."""
        with self._lock:
            try:
                self._require_client()
                cam = self._camera(camera)
            except BlinkCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            if self.live_url() and self._live_camera == cam.name:
                state = self._live_snapshot()
                state["ok"] = True
                return state
            self._clear_live()
            try:
                stream, url = self._call(self._open_live(cam), timeout=60)
            except Exception as exc:
                message = f"{cam.name} would not open a live view: {exc}"
                self._last_error = message
                return {"ok": False, "error": message}
            self._live_stream = stream
            self._live_url = url
            self._live_camera = cam.name
            self._live_started = time.time()
            self._last_success = self._live_started
            self._last_error = ""
            state = self._live_snapshot()
            state["ok"] = True
            return state

    async def _open_live(self, camera):
        """Ask Blink for an immis session and serve it on a loopback port."""
        _harden_livestream()
        try:
            stream = await camera.init_livestream()
        except NotImplementedError as exc:
            raise BlinkCamError(
                "Blink answered with an RTSP address for this camera, which "
                "this page cannot relay.") from exc
        except (KeyError, TypeError) as exc:
            raise BlinkCamError(
                "Blink refused a live session — the camera has to be online "
                "and awake. Check the Blink app, then try again.") from exc
        await stream.start("127.0.0.1", 0)
        # Keep the task referenced: feed() runs for as long as the session does.
        self._live_task = asyncio.ensure_future(stream.feed())
        # Surface a failed handshake here instead of as an empty relay later.
        await asyncio.sleep(2.0)
        if not stream.is_serving:
            raise BlinkCamError("Blink closed the live view right away.")
        return stream, stream.url

    def web_live_stop(self) -> Dict[str, Any]:
        with self._lock:
            self._clear_live()
            return {"ok": True, "active": False, "camera": ""}

    def _clear_live(self) -> None:
        stream, task = self._live_stream, self._live_task
        self._live_stream = None
        self._live_task = None
        self._live_url = ""
        self._live_camera = ""
        self._live_started = 0.0
        if stream is None and task is None:
            return
        try:
            self._call(self._close_live(stream, task), timeout=15)
        except Exception:
            pass

    async def _close_live(self, stream, task) -> None:
        try:
            if stream is not None:
                stream.stop()
        finally:
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    async def _arm(self, armed: bool, camera: str):
        if camera:
            cam = self._camera(camera)
            await cam.async_arm(bool(armed))
            return [cam.name]
        names = []
        for _name, module in (self._blink.sync or {}).items():
            await module.async_arm(bool(armed))
            names.append(str(_name))
        if not names:
            for name, cam in (self._blink.cameras or {}).items():
                await cam.async_arm(bool(armed))
                names.append(str(name))
        return names

    def web_arm(self, armed: bool, camera: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                self._require_client()
                names = self._call(self._arm(bool(armed), camera))
            except BlinkCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            state = self._state_sync()
            state["ok"] = True
            state["armed_targets"] = names
            return state

    # ------------------------------------------------------------------
    # Commands (Adam / voice)
    # ------------------------------------------------------------------

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        command = str(command or "").strip().lower()
        args = args or {}
        try:
            if command in ("status", "list_cameras", "cameras"):
                self._connect_if_configured()
                state = self._state_sync()
                state["spoken"] = self._describe(state)
                return state
            if command == "refresh":
                return self.web_refresh()
            if command == "connect":
                return self.web_connect(
                    str(args.get("email") or ""),
                    str(args.get("password") or ""),
                    str(args.get("code") or ""))
            if command == "disconnect":
                return self.web_disconnect()
            if command == "snapshot":
                self._connect_if_configured()
                result = self.web_snapshot(str(args.get("camera") or ""))
                if result.get("ok"):
                    result["spoken"] = (
                        f"Saved a snapshot from {result['camera']}.")
                return result
            if command in ("clip", "record"):
                self._connect_if_configured()
                result = self.web_clip(str(args.get("camera") or ""))
                if result.get("ok"):
                    result["spoken"] = f"Saved a clip from {result['camera']}."
                return result
            if command in ("arm", "disarm"):
                self._connect_if_configured()
                camera = str(args.get("camera") or "")
                result = self.web_arm(command == "arm", camera)
                if result.get("ok"):
                    where = (camera or "all cameras")
                    result["spoken"] = (
                        f"Blink {'armed' if command == 'arm' else 'disarmed'}: {where}.")
                return result
            return {"ok": False, "error": f"Unknown Blink command: {command}"}
        except BlinkCamError as exc:
            self._last_error = str(exc)
            return {"ok": False, "error": str(exc)}

    def _describe(self, state: Dict[str, Any]) -> str:
        cameras = state.get("cameras") or []
        if not state.get("connected"):
            return state.get("error") or "Blink is not connected yet."
        if not cameras:
            return "Blink is connected, but no cameras showed up."
        parts = []
        for camera in cameras:
            bits = [camera["name"]]
            bits.append("armed" if camera.get("armed") else "disarmed")
            battery = camera.get("battery")
            if battery:
                bits.append(f"battery {battery}")
            if camera.get("temperature_c") is not None:
                bits.append(f"{camera['temperature_c']}°C")
            parts.append(", ".join(bits))
        return f"{len(cameras)} Blink cameras: " + "; ".join(parts) + "."

    def handle_voice_command(self, text: str) -> Optional[str]:
        """Arm, disarm, snapshot and status for "blink" phrases only."""
        lowered = str(text or "").lower().strip()
        if "blink" not in lowered:
            return None
        if not self._connected():
            self._connect_if_configured()
        if not self._connected():
            return ("Blink is not connected. Open Sepian's Blink Cameras page "
                    "to sign in.") if "camera" in lowered else None

        camera = self._camera_from_text(lowered)
        if any(word in lowered for word in ("disarm", "turn off", "off the")):
            result = self.execute("disarm", {"camera": camera})
            return result.get("spoken") or result.get("error")
        if "arm" in lowered:
            result = self.execute("arm", {"camera": camera})
            return result.get("spoken") or result.get("error")
        if any(word in lowered for word in ("snapshot", "picture", "photo",
                                           "show me", "look")):
            result = self.execute("snapshot", {"camera": camera})
            return result.get("spoken") or result.get("error")
        if any(word in lowered for word in ("camera", "cameras", "status")):
            return self.execute("status", {}).get("spoken")
        return None

    def _camera_from_text(self, lowered: str) -> str:
        if self._blink is None:
            return ""
        for name in (getattr(self._blink, "cameras", {}) or {}):
            if str(name).lower() in lowered:
                return str(name)
        return ""
