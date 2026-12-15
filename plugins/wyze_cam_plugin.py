#!/usr/bin/env python3
"""
plugins/wyze_cam_plugin.py - Wyze cameras inside Sepian.

Uses wyze-sdk, the community Python client for Wyze's cloud. Wyze has no
official public API for cameras: since July 2023 a login also needs an API
key and key ID from https://developer-api-console.wyze.com/ (free, one key
per account, valid for a year). Accounts with two-factor authentication need
the authenticator-app (TOTP) secret; Wyze's emailed/SMS codes are not part of
the SDK's login flow.

What Sepian gets: the camera list with online/power state, firmware and model,
latest motion/sound events per camera, turn on / turn off / restart, a current
still, and a spoken phrase through the camera's speaker. Wyze's cloud does not
hand out stills or a stream to this API, so the still is grabbed as one frame
of the camera's RTSP stream on the local bridge (./wyze_bridge.sh); without the
bridge the snapshot fails with a note saying so. Talkback also needs the
bridge: it plays speech through go2rtc's speaker backchannel on the camera's
existing KVS session (tools/go2rtc-wyze-talkback), so the camera mic keeps
flowing back on the same connection.

Configuration (plugins/plugin_config.json):
  WyzeCamPlugin:
    enabled: true
    config:
      username: "${WYZE_EMAIL}"
      password: "${WYZE_PASSWORD}"
      key_id: "${WYZE_KEY_ID}"          # API key id from the developer console
      api_key: "${WYZE_API_KEY}"        # API key
      totp_key: "${WYZE_TOTP_KEY}"      # optional, for 2FA accounts
      token_file: "~/sepian_server_mount/wyze_token.json"
      event_days: 1
      speak_voice: "en-GB-RyanNeural"   # edge-tts voice for Adam
      speak_volume: 100                 # Adam's audio level, 0-200 percent
      speak_timeout: 75                 # includes synthesis, signaling, playback
      bridge_container: "sepian-wyze-bridge"

The page (/wyze) can sign in instead, and the access/refresh tokens plus the
API key pair are cached in token_file (mode 0600) so the password is only
needed when the refresh token expires. The password is never written to disk.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from sepian_plugin import SepianPlugin

try:  # optional import so Sepian still starts without wyze-sdk
    from wyze_sdk import Client
    from wyze_sdk.errors import WyzeClientConfigurationError
    WYZE_SDK_AVAILABLE = True
    WYZE_SDK_ERROR = ""
except Exception as exc:  # pragma: no cover - installs without the sdk
    Client = None  # type: ignore[assignment]

    class WyzeClientConfigurationError(Exception):
        pass

    WYZE_SDK_AVAILABLE = False
    WYZE_SDK_ERROR = str(exc)

PLUGIN_NAME = "WyzeCamPlugin"
DEFAULT_RTSP_BASE = "rtsp://127.0.0.1:8554"


def camera_slug(name: str) -> str:
    """The bridge's stream name for a camera: 'Garage Cam' -> 'garage_cam'."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(name or "").lower()).strip("_")
    return slug or "camera"


class WyzeCamError(RuntimeError):
    """Something went wrong talking to Wyze (or before we could)."""


def expand_env(value: Any) -> Any:
    """Expand ${VAR} references from the environment, recursively."""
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


KEY_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def looks_like_key_id(value: str) -> bool:
    """Wyze's API ID is a UUID."""
    return bool(KEY_ID_RE.match(str(value or "").strip()))


def looks_like_api_key(value: str) -> bool:
    """Wyze's API key is a long alphanumeric token with no dashes."""
    text = str(value or "").strip()
    return (len(text) >= 32 and "-" not in text and " " not in text
            and text.isalnum())


def normalize_keys(key_id: str, api_key: str) -> tuple:
    """Accept the API key and ID in either order.

    The developer console lists the pair in whichever order it likes, so when
    the two boxes were filled the other way round (the UUID pasted as the key
    and the token pasted as the ID) swap them back.
    """
    key_id = str(key_id or "").strip()
    api_key = str(api_key or "").strip()
    if looks_like_api_key(key_id) and looks_like_key_id(api_key):
        return api_key, key_id
    return key_id, api_key


def mask_secret(value: str) -> str:
    text = str(value or "")
    return f"…{text[-4:]}" if len(text) > 8 else ""


def clamp_volume(value: Any, default: int = 100) -> int:
    """Adam's speech level: 0-200 percent, 100 when the value is unusable."""
    try:
        number = int(round(float(str(value).strip().rstrip("%"))))
    except (TypeError, ValueError):
        return default
    return max(0, min(200, number))


def bool_setting(value: Any) -> Optional[bool]:
    """Turn Wyze's '1'/'0' property values into a bool, or None if absent."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("1", "true", "on"):
        return True
    if text in ("0", "false", "off"):
        return False
    return None


def spotlight_state(value: Any) -> str:
    """Wyze's spotlight_status/P1056: 1 on, 2 off, 0 auto."""
    text = str(value).strip() if value is not None else ""
    return {"1": "on", "2": "off", "0": "auto"}.get(text, "unknown")


def command_bool(args: Dict[str, Any]) -> Optional[bool]:
    """Read on/state/value from a tool call without treating 'false' as true."""
    if "on" in args and args.get("on") is not None:
        raw = args.get("on")
    else:
        raw = args.get("state", args.get("value"))
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("1", "true", "on", "enable", "enabled", "yes"):
        return True
    if text in ("0", "false", "off", "disable", "disabled", "no"):
        return False
    return None


def voice_on_off(text: str) -> Optional[bool]:
    if any(word in text for word in (" off", "disable", "stop", "mute")):
        return False
    if any(word in text for word in (" on", "enable", "start")):
        return True
    return None


def event_time(value: Any) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def event_kind(event: Any) -> str:
    alarm = getattr(event, "alarm_type", None)
    describe = getattr(alarm, "describe", None)
    if callable(describe):
        try:
            return str(describe())
        except Exception:
            pass
    return str(alarm or "Event")


def event_tags(event: Any) -> List[str]:
    tags = []
    for tag in (getattr(event, "tags", None) or []):
        description = getattr(tag, "description", None)
        text = description or getattr(tag, "name", None) or str(tag)
        if text and text.lower() != "nothing":
            tags.append(str(text))
    return tags


class WyzeCamPlugin(SepianPlugin):
    """Wyze cameras: camera list, power, restart and recent events."""

    def __init__(self) -> None:
        super().__init__()
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = self.get_default_config()
        self._lock = threading.RLock()
        self._client = None
        self._last_error = ""
        self._connect_attempt = 0.0
        self.username = ""
        self.password = ""
        self.key_id = ""
        self.api_key = ""
        self.totp_key = ""
        self.token_path = Path(os.path.expanduser(
            "~/sepian_server_mount/wyze_token.json"))
        self.timeout = 30.0
        self.event_days = 1
        self.snapshot_dir = Path(os.path.expanduser(
            "~/Pictures/Sepian Wyze"))
        self.speak_voice = "en-GB-RyanNeural"
        self.speak_volume = 100
        self._volume_loaded = False
        self.speak_timeout = 75.0
        self.bridge_container = "sepian-wyze-bridge"
        self._speak_lock = threading.Lock()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin surface
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Wyze cameras: camera list with online/power state, latest "
                "motion and sound events, motion and sound detection "
                "settings, spotlight status, turn on/off or restart, "
                "snapshot - a current still the caller can actually see - "
                "and speak, which says a phrase through the camera speaker "
                "via the local bridge. Adam's speech volume is adjustable; "
                "the camera's own speaker volume is fixed by firmware. "
                "Needs a Wyze API key and key ID; open /wyze to sign in.")

    def get_commands(self) -> List[str]:
        return [
            "status", "list_cameras", "turn_on", "turn_off", "restart",
            "events", "settings", "motion", "sound", "spotlight", "volume",
            "snapshot", "speak", "refresh", "connect", "disconnect",
        ]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "username": "${WYZE_EMAIL}",
            "password": "${WYZE_PASSWORD}",
            "key_id": "${WYZE_KEY_ID}",
            "api_key": "${WYZE_API_KEY}",
            "totp_key": "${WYZE_TOTP_KEY}",
            "token_file": "~/sepian_server_mount/wyze_token.json",
            "rtsp_base": DEFAULT_RTSP_BASE,
            "snapshot_dir": "~/Pictures/Sepian Wyze",
            "timeout": 30,
            "event_days": 1,
            "speak_voice": "en-GB-RyanNeural",
            "speak_volume": "",
            "speak_timeout": 75,
            "bridge_container": "sepian-wyze-bridge",
        }

    def on_config_update(self) -> None:
        self.config = expand_env(self.config or {})
        self.username = str(self.config.get("username") or "").strip()
        self.password = str(self.config.get("password") or "")
        self.key_id = str(self.config.get("key_id") or "").strip()
        self.api_key = str(self.config.get("api_key") or "").strip()
        self.totp_key = str(self.config.get("totp_key") or "").strip()
        token = str(self.config.get("token_file") or "").strip()
        if token:
            self.token_path = Path(os.path.expanduser(token))
        try:
            self.timeout = float(self.config.get("timeout") or 30)
        except (TypeError, ValueError):
            self.timeout = 30.0
        try:
            self.event_days = max(0, int(self.config.get("event_days") or 1))
        except (TypeError, ValueError):
            self.event_days = 1
        shots = str(self.config.get("snapshot_dir") or "").strip()
        if shots:
            self.snapshot_dir = Path(os.path.expanduser(shots))
        self.speak_voice = str(
            self.config.get("speak_voice") or "en-GB-RyanNeural").strip()
        configured_volume = str(self.config.get("speak_volume") or "").strip()
        if configured_volume:
            self.speak_volume = clamp_volume(configured_volume)
            self._volume_loaded = True
        elif not self._volume_loaded:
            self.speak_volume = clamp_volume(
                self._load_prefs().get("speak_volume", self.speak_volume))
            self._volume_loaded = True
        try:
            self.speak_timeout = max(30.0, min(120.0, float(
                self.config.get("speak_timeout") or 75)))
        except (TypeError, ValueError):
            self.speak_timeout = 75.0
        self.bridge_container = str(
            self.config.get("bridge_container") or "sepian-wyze-bridge").strip()

    # ------------------------------------------------------------------
    # Small plumbing
    # ------------------------------------------------------------------

    def _load_token(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.token_path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_token(self) -> None:
        """Cache tokens and the API key pair, never the password."""
        client = self._client
        if client is None:
            return
        data = {
            "token": getattr(client, "_token", "") or "",
            "refresh_token": getattr(client, "_refresh_token", "") or "",
            "email": self.username,
            "key_id": self.key_id,
            "api_key": self.api_key,
            "totp_key": self.totp_key,
            "saved_at": time.time(),
        }
        try:
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.token_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1))
            os.chmod(tmp, 0o600)
            tmp.replace(self.token_path)
        except OSError as exc:
            self._last_error = f"Could not save the Wyze token: {exc}"

    def _prefs_path(self) -> Path:
        return self.token_path.with_name("wyze_prefs.json")

    def _load_prefs(self) -> Dict[str, Any]:
        try:
            data = json.loads(self._prefs_path().read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_prefs(self) -> None:
        """Keep page settings such as Adam's speech volume across restarts."""
        path = self._prefs_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"speak_volume": self.speak_volume}, indent=1))
            os.chmod(tmp, 0o600)
            tmp.replace(path)
        except OSError as exc:
            self._last_error = f"Could not save the Wyze settings: {exc}"

    def set_speak_volume(self, level: Any) -> int:
        self.speak_volume = clamp_volume(level, self.speak_volume)
        self._volume_loaded = True
        self._save_prefs()
        return self.speak_volume

    def _connected(self) -> bool:
        return self._client is not None and bool(
            getattr(self._client, "_token", None))

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    def _login(self, email: str = "", password: str = "",
               key_id: str = "", api_key: str = "",
               totp_key: str = "") -> None:
        if not WYZE_SDK_AVAILABLE:
            raise WyzeCamError(
                "wyze-sdk is not installed. Run: ./venv/bin/pip install wyze-sdk")

        cached = self._load_token()
        user = (email or self.username or cached.get("email") or "").strip()
        secret = password or self.password
        key = (key_id or self.key_id or cached.get("key_id") or "").strip()
        api = (api_key or self.api_key or cached.get("api_key") or "").strip()
        totp = (totp_key or self.totp_key or cached.get("totp_key") or "").strip()

        key, api = normalize_keys(key, api)

        if not key or not api:
            raise WyzeCamError(
                "Wyze needs an API key and key ID. Create one at "
                "developer-api-console.wyze.com, then paste both here.")
        if not user or (not secret and not cached.get("refresh_token")):
            raise WyzeCamError(
                "Add the Wyze email and password (or a saved token).")

        self._client = None
        client = None
        # A cached refresh token avoids asking for the password again.
        if cached.get("refresh_token"):
            try:
                client = Client(
                    refresh_token=cached["refresh_token"],
                    key_id=key, api_key=api, totp_key=totp or None,
                    timeout=int(self.timeout))
                client.refresh_token()
            except Exception as exc:
                client = None
                self._last_error = f"Wyze refresh failed: {exc}"

        if client is None:
            if not secret:
                raise WyzeCamError(
                    "That Wyze token expired. Enter the password to sign in again.")
            try:
                client = Client(email=user, password=secret, key_id=key,
                                api_key=api, totp_key=totp or None,
                                timeout=int(self.timeout))
            except Exception as exc:
                raise WyzeCamError(f"Wyze sign-in failed: {exc}") from exc

        if not getattr(client, "_token", None):
            raise WyzeCamError("Wyze refused the sign-in. Check the email and password.")
        self._client = client
        self.username = user
        self.key_id = key
        self.api_key = api
        self.totp_key = totp
        self.password = secret or self.password
        self._last_error = ""
        self._save_token()

    def _connect_if_configured(self) -> None:
        """Try a sign-in when credentials exist, at most once a minute."""
        if self._connected():
            return
        cached = self._load_token()
        has_creds = bool(self.username and self.password)
        if not has_creds and not cached.get("refresh_token"):
            return
        if time.time() - self._connect_attempt < 60:
            return
        self._connect_attempt = time.time()
        try:
            self._login()
        except WyzeCamError as exc:
            self._last_error = str(exc)

    def _require_client(self):
        self._connect_if_configured()
        if not self._connected():
            raise WyzeCamError(
                self._last_error or
                "Wyze is not connected yet. Open the Wyze Cameras page and "
                "sign in with an API key and key ID.")
        return self._client

    # ------------------------------------------------------------------
    # State and actions
    # ------------------------------------------------------------------

    def _camera(self, name: str = ""):
        client = self._require_client()
        try:
            cameras = list(client.cameras.list())
        except Exception as exc:
            raise WyzeCamError(f"Could not read the Wyze cameras: {exc}") from exc
        if not cameras:
            raise WyzeCamError("Wyze reported no cameras on this account.")
        wanted = str(name or "").strip().lower()
        if not wanted:
            return cameras[0]
        for camera in cameras:
            if str(camera.nickname or "").lower() == wanted:
                return camera
        for camera in cameras:
            if wanted in str(camera.nickname or "").lower():
                return camera
        raise WyzeCamError(f"No Wyze camera called {name!r}.")

    def _recent_events(self, macs: List[str]) -> Dict[str, Dict[str, Any]]:
        """Newest event per camera MAC, best effort."""
        if not macs or not self.event_days:
            return {}
        client = self._client
        if client is None:
            return {}
        try:
            events = list(client.events.list(
                device_ids=macs,
                begin=datetime.now() - timedelta(days=self.event_days),
                end=datetime.now(),
                limit=20,
                order_by=2,
            ))
        except Exception:
            return {}
        newest: Dict[str, Dict[str, Any]] = {}
        for event in events:
            mac = str(getattr(event, "mac", "") or "")
            if not mac:
                continue
            stamp = event_time(getattr(event, "time", 0))
            if mac in newest and newest[mac]["at"] >= stamp:
                continue
            newest[mac] = {
                "at": stamp,
                "kind": event_kind(event),
                "tags": event_tags(event),
            }
        return newest

    def _power_states(self) -> Dict[str, bool]:
        """Raw power_switch per camera MAC.

        Newer cameras (HL_CAM4 and friends) report their power switch as
        device_params["power_switch"]; wyze-sdk's Camera.is_on only looks for
        the older P3 property, so it stays False for them no matter what the
        camera is doing. Read the raw field when it is there and let the
        parsed property stand when it is not.
        """
        client = self._client
        if client is None:
            return {}
        try:
            devices = list(client.cameras._list_devices())
        except Exception:
            return {}
        states: Dict[str, bool] = {}
        for device in devices:
            if not isinstance(device, dict):
                continue
            params = device.get("device_params")
            if not isinstance(params, dict) or "power_switch" not in params:
                continue
            states[str(device.get("mac") or "")] = str(
                params.get("power_switch")).strip().lower() in ("1", "true")
        return states

    def _raw_params(self, mac: str) -> Dict[str, Any]:
        client = self._client
        if client is None:
            return {}
        try:
            for device in client.cameras._list_devices():
                if not isinstance(device, dict):
                    continue
                if str(device.get("mac") or "") == mac:
                    params = device.get("device_params")
                    return params if isinstance(params, dict) else {}
        except Exception:
            return {}
        return {}

    def _api_properties(self, camera) -> Dict[str, str]:
        """The camera's legacy property list (P1047, P1048, P1056)."""
        client = self._client
        if client is None:
            return {}
        try:
            api = client.cameras._api_client()
            response = api.get_device_property_list(
                mac=str(camera.mac), model=str(camera.product.model))
        except Exception:
            return {}
        data = getattr(response, "data", response)
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            data = data["data"]
        items = data.get("property_list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return {}
        values: Dict[str, str] = {}
        for item in items:
            if not isinstance(item, dict) or not item.get("pid"):
                continue
            values[str(item["pid"])] = str(item.get("value", ""))
        return values

    def _camera_settings(self, camera) -> Dict[str, Any]:
        """Motion/sound toggles and the spotlight's current state.

        P1047 is event-recording motion and P1048 is event-recording sound;
        both are writable through Wyze's legacy property API. The v4's
        spotlight is only readable there: P1056 writes are acknowledged but
        ignored, so the page shows its state and points at the Wyze app.
        """
        props = self._api_properties(camera)
        raw = self._raw_params(str(camera.mac))
        motion = bool_setting(props.get("P1047"))
        sound = bool_setting(props.get("P1048"))
        spot_value = raw.get("spotlight_status")
        if spot_value is None:
            spot_value = props.get("P1056")
        spotlight = spotlight_state(spot_value)
        return {
            "motion": motion,
            "sound": sound,
            "spotlight": spotlight,
            "motion_supported": motion is not None,
            "sound_supported": sound is not None,
            "spotlight_supported": spotlight != "unknown",
            "spotlight_controllable": False,
        }

    def _set_camera_property(self, camera: str, pid: str, value: str,
                             what: str) -> str:
        target = self._camera(camera)
        client = self._require_client()
        try:
            api = client.cameras._api_client()
            response = api.set_device_property(
                mac=str(target.mac), model=str(target.product.model),
                pid=pid, value=str(value))
            self._check_response(response, what)
        except WyzeCamError:
            raise
        except Exception as exc:
            raise WyzeCamError(f"Wyze refused that: {exc}") from exc
        return str(target.nickname or target.mac)

    def _state(self) -> Dict[str, Any]:
        cameras: List[Dict[str, Any]] = []
        connected = self._connected()
        cached = self._load_token()
        cached_key = str(cached.get("key_id") or "")
        cached_api = str(cached.get("api_key") or "")
        cached_refresh = str(cached.get("refresh_token") or "")
        if connected:
            try:
                raw = list(self._client.cameras.list())
            except Exception as exc:
                self._last_error = f"Could not read the Wyze cameras: {exc}"
                raw = []
            events = self._recent_events([str(c.mac) for c in raw])
            power = self._power_states()
            for camera in raw:
                mac = str(camera.mac or "")
                product = getattr(camera, "product", None)
                cameras.append({
                    "name": str(camera.nickname or mac),
                    "mac": mac,
                    "model": str(getattr(product, "model", "") or ""),
                    "logo": str(getattr(product, "logo_url", "") or ""),
                    "online": bool(camera.is_online),
                    "on": power.get(mac, bool(getattr(camera, "is_on", False))),
                    "firmware": str(getattr(camera, "firmware_version", "") or ""),
                    "last_event": events.get(mac),
                    "settings": self._camera_settings(camera),
                })
        return {
            "ok": True,
            "connected": connected,
            "account": self.username,
            "cameras": cameras,
            "error": self._last_error,
            "updated_at": time.time(),
            "event_days": self.event_days,
            "speak_volume": self.speak_volume,
            "setup": {
                "has_username": bool(self.username),
                "has_password": bool(self.password),
                "has_api_key": bool(
                    (self.api_key and self.key_id)
                    or (cached_key and cached_api)),
                "keys_cached": bool(cached_key and cached_api),
                "key_id_hint": mask_secret(self.key_id or cached_key),
                "has_token": bool(cached_refresh),
                "token_file": str(self.token_path),
                "sdk": WYZE_SDK_AVAILABLE,
                "sdk_error": WYZE_SDK_ERROR,
            },
        }

    def live_source(self, camera: str = "") -> Dict[str, Any]:
        """RTSP URL for a camera on the local Wyze bridge, when it is running.

        wyze-sdk cannot stream; the bridge (./wyze_bridge.sh) publishes each
        camera as rtsp://127.0.0.1:8554/<camera_name_with_underscores>.
        """
        base = str((self.config or {}).get("rtsp_base") or "").strip()
        base = base or DEFAULT_RTSP_BASE
        parsed = urlparse(base)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 8554
        try:
            with socket.create_connection((host, port), timeout=2):
                pass
        except OSError:
            return {
                "ok": False,
                "source": "",
                "error": ("The Wyze bridge is not running. On the computer, run "
                          "./wyze_bridge.sh start, then press Live again."),
            }
        return {
            "ok": True,
            "source": f"{base.rstrip('/')}/{camera_slug(camera)}",
            "error": "",
        }

    # ------------------------------------------------------------------
    # Stills
    # ------------------------------------------------------------------

    def _snapshot_name(self, camera: str) -> str:
        """Resolve the camera's nickname, tolerating a dead cloud session.

        The still itself comes from the bridge, so a camera name the user
        already gave is enough even when Wyze's cloud login has expired.
        """
        try:
            target = self._camera(camera)
            return str(target.nickname or target.mac or camera)
        except WyzeCamError:
            if str(camera or "").strip():
                return str(camera).strip()
            raise

    def _capture_frame(self, camera: str) -> Path:
        """Grab the camera's current frame from the local bridge as a JPEG."""
        source = self.live_source(camera)
        if not source.get("ok"):
            raise WyzeCamError(source.get("error") or
                               "The Wyze bridge is not running.")
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise WyzeCamError(
                "ffmpeg is needed to snapshot a Wyze camera. Install it with: "
                "sudo apt-get install -y ffmpeg")
        folder = Path(os.path.expanduser(str(self.snapshot_dir)))
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WyzeCamError(f"Could not create {folder}: {exc}") from exc
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = folder / f"{camera_slug(camera)}-{stamp}.jpg"
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-rtsp_transport", "tcp", "-i", source["source"],
            "-frames:v", "1", "-q:v", "2", "-y", str(target),
        ]
        try:
            done = subprocess.run(command, capture_output=True, timeout=25)
        except subprocess.TimeoutExpired as exc:
            raise WyzeCamError(
                f"{camera} did not send a frame in time. The bridge may still "
                "be waking the camera up; try again in a moment.") from exc
        if done.returncode != 0 or not target.is_file():
            detail = (done.stderr or b"").decode("utf-8", "replace").strip()
            detail = detail.splitlines()[-1] if detail else "no frame"
            raise WyzeCamError(f"Could not grab a frame from {camera}: {detail}")
        return target

    def web_snapshot(self, camera: str = "") -> Dict[str, Any]:
        """Save a current still and return its path."""
        with self._lock:
            try:
                name = self._snapshot_name(camera)
                path = self._capture_frame(name)
            except WyzeCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            self._last_error = ""
            return {
                "ok": True,
                "camera": name,
                "path": str(path),
                "timestamp": time.time(),
            }

    def web_state(self) -> Dict[str, Any]:
        with self._lock:
            self._connect_if_configured()
            return self._state()

    def web_refresh(self) -> Dict[str, Any]:
        with self._lock:
            try:
                self._require_client()
            except WyzeCamError as exc:
                self._last_error = str(exc)
            state = self._state()
            state["ok"] = True
            return state

    def web_connect(self, email: str = "", password: str = "",
                    key_id: str = "", api_key: str = "",
                    totp_key: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                self._login(email, password, key_id, api_key, totp_key)
            except WyzeCamError as exc:
                self._last_error = str(exc)
                state = self._state()
                state["ok"] = False
                state["error"] = str(exc)
                return state
            state = self._state()
            state["ok"] = True
            state["connected"] = True
            return state

    def web_disconnect(self) -> Dict[str, Any]:
        """Sign out but keep the saved API key pair, so signing back in only
        needs the email and password."""
        with self._lock:
            try:
                if self._client is not None:
                    self._client.logout()
            except Exception:
                pass
            self._client = None
            kept = self._load_token()
            keys = {
                "key_id": self.key_id or str(kept.get("key_id") or ""),
                "api_key": self.api_key or str(kept.get("api_key") or ""),
                "totp_key": self.totp_key or str(kept.get("totp_key") or ""),
                "email": self.username or str(kept.get("email") or ""),
            }
            try:
                if keys["key_id"] and keys["api_key"]:
                    self.token_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self.token_path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(keys, indent=1))
                    os.chmod(tmp, 0o600)
                    tmp.replace(self.token_path)
                elif self.token_path.exists():
                    self.token_path.unlink()
            except OSError:
                pass
            state = self._state()
            state["ok"] = True
            state["error"] = ""
            return state

    def _check_response(self, response, what: str) -> None:
        """Raise when Wyze answers with an error code instead of SUCCESS."""
        data = response if isinstance(response, dict) else getattr(
            response, "data", None)
        if not isinstance(data, dict):
            return
        code = str(data.get("code") or "").strip()
        if code in ("", "0", "1", "200"):
            return
        message = str(data.get("msg") or "no reason given")
        raise WyzeCamError(f"Wyze could not {what}: {message}")

    def _power(self, on: bool, camera: str) -> str:
        target = self._camera(camera)
        client = self._require_client()
        try:
            if on:
                response = client.cameras.turn_on(
                    device_mac=target.mac, device_model=target.product.model)
            else:
                response = client.cameras.turn_off(
                    device_mac=target.mac, device_model=target.product.model)
            self._check_response(
                response, "turn the camera on" if on else "turn the camera off")
        except WyzeCamError:
            raise
        except Exception as exc:
            raise WyzeCamError(f"Wyze refused that: {exc}") from exc
        return str(target.nickname or target.mac)

    def web_power(self, on: bool, camera: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                name = self._power(bool(on), camera)
            except WyzeCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            state = self._state()
            state["ok"] = True
            state["camera"] = name
            return state

    def web_motion(self, on: bool, camera: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                name = self._set_camera_property(
                    camera, "P1047", "1" if on else "0",
                    "change motion detection")
            except WyzeCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            state = self._state()
            state["ok"] = True
            state["camera"] = name
            state["spoken"] = (
                f"Motion detection on the Wyze {name} is "
                f"{'on' if on else 'off'}.")
            return state

    def web_sound(self, on: bool, camera: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                name = self._set_camera_property(
                    camera, "P1048", "1" if on else "0",
                    "change sound detection")
            except WyzeCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            state = self._state()
            state["ok"] = True
            state["camera"] = name
            state["spoken"] = (
                f"Sound detection on the Wyze {name} is "
                f"{'on' if on else 'off'}.")
            return state

    def web_volume(self, level: Any = 100) -> Dict[str, Any]:
        with self._lock:
            value = self.set_speak_volume(level)
            state = self._state()
            state["ok"] = True
            state["spoken"] = f"Adam's Wyze speech volume is {value} percent."
            return state

    def _restart(self, camera: str) -> str:
        target = self._camera(camera)
        client = self._require_client()
        try:
            response = client.cameras.restart(
                device_mac=target.mac, device_model=target.product.model)
            self._check_response(response, "restart the camera")
        except WyzeCamError:
            raise
        except Exception as exc:
            raise WyzeCamError(f"Wyze refused the restart: {exc}") from exc
        return str(target.nickname or target.mac)

    def web_restart(self, camera: str = "") -> Dict[str, Any]:
        with self._lock:
            try:
                name = self._restart(camera)
            except WyzeCamError as exc:
                self._last_error = str(exc)
                return {"ok": False, "error": str(exc)}
            state = self._state()
            state["ok"] = True
            state["camera"] = name
            return state

    # ------------------------------------------------------------------
    # Commands (Adam / voice)
    # ------------------------------------------------------------------

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        command = str(command or "").strip().lower()
        args = args or {}
        camera = str(args.get("camera") or "")
        if command in ("status", "list_cameras", "cameras"):
            with self._lock:
                self._connect_if_configured()
                state = self._state()
            state["spoken"] = self._describe(state)
            return state
        if command == "refresh":
            return self.web_refresh()
        if command == "connect":
            return self.web_connect(
                str(args.get("email") or ""), str(args.get("password") or ""),
                str(args.get("key_id") or ""), str(args.get("api_key") or ""),
                str(args.get("totp_key") or ""))
        if command == "disconnect":
            return self.web_disconnect()
        if command in ("settings", "camera_settings"):
            with self._lock:
                self._connect_if_configured()
                state = self._state()
            state["spoken"] = self._describe_settings(state)
            return state
        if command in ("motion", "motion_detection"):
            value = command_bool(args)
            if value is None:
                with self._lock:
                    self._connect_if_configured()
                    state = self._state()
                state["spoken"] = self._describe_settings(state)
                return state
            return self.web_motion(value, camera)
        if command in ("sound", "sound_detection"):
            value = command_bool(args)
            if value is None:
                with self._lock:
                    self._connect_if_configured()
                    state = self._state()
                state["spoken"] = self._describe_settings(state)
                return state
            return self.web_sound(value, camera)
        if command == "spotlight":
            with self._lock:
                self._connect_if_configured()
                state = self._state()
            state["spoken"] = self._describe_settings(state)
            if command_bool(args) is not None:
                state["ok"] = False
                state["error"] = (
                    "Wyze's cloud API reports the spotlight state but does "
                    "not accept spotlight changes on this camera. Use the "
                    "Wyze app for the spotlight.")
                state["spoken"] = state["error"]
            return state
        if command == "volume":
            raw = args.get("level", args.get("value", args.get("percent")))
            if raw is None or str(raw).strip() == "":
                with self._lock:
                    self._connect_if_configured()
                    state = self._state()
                state["spoken"] = self._describe_settings(state)
                return state
            return self.web_volume(raw)
        if command in ("speak", "say", "talk"):
            return self._speak(
                str(args.get("text") or ""), camera,
                str(args.get("voice") or ""))
        if command in ("turn_on", "on", "turn_off", "off"):
            on = command in ("turn_on", "on")
            result = self.web_power(on, camera)
            if result.get("ok"):
                result["spoken"] = (
                    f"Wyze {result['camera']} turned {'on' if on else 'off'}.")
            return result
        if command in ("restart", "reboot"):
            result = self.web_restart(camera)
            if result.get("ok"):
                result["spoken"] = f"Restarting Wyze {result['camera']}."
            return result
        if command in ("snapshot", "take_snapshot", "still", "picture"):
            with self._lock:
                try:
                    name = self._snapshot_name(camera)
                    path = self._capture_frame(name)
                except WyzeCamError as exc:
                    self._last_error = str(exc)
                    return {"ok": False, "error": str(exc)}
                self._last_error = ""
            # show_to_model makes the app attach the JPEG to Adam's next
            # model turn, so he can describe what the camera actually sees
            # instead of only quoting a file path.
            return {
                "ok": True,
                "camera": name,
                "path": str(path),
                "image_path": str(path),
                "caption": f"Wyze {name} snapshot",
                "prompt": f"Snapshot from the Wyze camera {name}",
                "show_to_model": True,
                "image_kind": "camera_snapshot",
                "edited": False,
                "timestamp": time.time(),
                "spoken": f"Took a snapshot from the Wyze {name}.",
            }
        if command == "events":
            with self._lock:
                self._connect_if_configured()
                state = self._state()
            events = [(c["name"], c.get("last_event")) for c in state["cameras"]
                      if c.get("last_event")]
            if not events:
                state["spoken"] = "No recent Wyze events."
            else:
                text = "; ".join(
                    f"{name}: {time.strftime('%H:%M', time.localtime(event['at']))}"
                    f" {event['kind']}" for name, event in events)
                state["spoken"] = f"Recent Wyze events — {text}."
            return state
        return {"ok": False, "error": f"Unknown Wyze command: {command}"}

    def _speak(self, text: str, camera: str = "", voice: str = "") -> Dict[str, Any]:
        """Say a phrase through the camera speaker via the bridge's KVS path."""
        text = " ".join(str(text or "").split())
        if not text:
            return {"ok": False, "error": "What should Adam say?"}
        if len(text) > 500:
            return {"ok": False, "error": "Keep the spoken phrase under 500 characters."}

        try:
            cam = self._camera(camera)
            name = str(cam.nickname or camera)
        except WyzeCamError as exc:
            if not camera:
                return {"ok": False, "error": str(exc)}
            # A bridge stream slug can work even when the cloud token is stale.
            name = camera
            self._last_error = str(exc)
        stream = camera_slug(name)

        script = Path(__file__).resolve().with_name("wyze_talkback.py")
        python = Path(__file__).resolve().parents[1] / "venv" / "bin" / "python"
        if not python.exists():
            python = Path(sys.executable)
        if not script.exists():
            return {"ok": False, "error": "The Wyze talkback helper is missing."}

        timeout = max(30.0, float(self.speak_timeout or 75.0))
        connect_timeout = min(20.0, max(8.0, timeout - 35.0))
        max_seconds = min(25.0, max(5.0, timeout - 30.0))
        command = [
            str(python), str(script),
            "--camera", stream,
            "--text", text,
            "--voice", voice or self.speak_voice or "en-GB-RyanNeural",
            "--volume", str(self.speak_volume),
            "--container", self.bridge_container or "sepian-wyze-bridge",
            "--timeout", str(connect_timeout),
            "--max-seconds", str(max_seconds),
        ]
        with self._speak_lock:
            try:
                completed = subprocess.run(
                    command, capture_output=True, text=True, timeout=timeout,
                    cwd=str(Path(__file__).resolve().parents[1]))
            except subprocess.TimeoutExpired:
                return {"ok": False, "camera": name,
                        "error": "Wyze talkback timed out before the camera answered."}
            except OSError as exc:
                return {"ok": False, "camera": name,
                        "error": f"Could not start Wyze talkback: {exc}"}

        data: Dict[str, Any] = {}
        for line in reversed((completed.stdout or "").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                data = parsed
                break
        if not data:
            detail = " ".join((completed.stderr or "").strip().split())
            if len(detail) > 300:
                detail = detail[-300:]
            return {"ok": False, "camera": name,
                    "error": detail or "The Wyze talkback helper returned no result."}
        if not data.get("ok"):
            return {"ok": False, "camera": name,
                    "error": data.get("error") or "Wyze talkback failed."}
        return {
            "ok": True,
            "camera": name,
            "stream": stream,
            "text": text,
            "packets": data.get("packets", 0),
            "seconds": data.get("seconds", 0),
            "camera_audio": bool(data.get("camera_audio")),
            "spoken": f"Spoke through the Wyze {name}.",
        }

    def _describe_settings(self, state: Dict[str, Any]) -> str:
        cameras = state.get("cameras") or []
        if not state.get("connected"):
            return state.get("error") or "Wyze is not connected yet."
        if not cameras:
            return "Wyze is connected, but no cameras showed up."
        parts = []
        for camera in cameras:
            settings = camera.get("settings") or {}
            bits = [str(camera.get("name") or "camera")]
            for key, label in (("motion", "motion detection"),
                               ("sound", "sound detection")):
                value = settings.get(key)
                if value is not None:
                    bits.append(f"{label} {'on' if value else 'off'}")
            spotlight = settings.get("spotlight")
            if spotlight not in (None, "unknown"):
                bits.append(f"spotlight {spotlight}")
            parts.append(", ".join(bits))
        volume = state.get("speak_volume", self.speak_volume)
        return (
            "Wyze settings — " + "; ".join(parts)
            + f". Adam's speech volume is {volume} percent. The spotlight "
              "is read-only through Wyze's cloud API; use the Wyze app to "
              "change it."
        )

    def _describe(self, state: Dict[str, Any]) -> str:
        cameras = state.get("cameras") or []
        if not state.get("connected"):
            return state.get("error") or "Wyze is not connected yet."
        if not cameras:
            return "Wyze is connected, but no cameras showed up."
        parts = []
        for camera in cameras:
            bits = [camera["name"]]
            bits.append("online" if camera["online"] else "offline")
            bits.append("on" if camera["on"] else "off")
            event = camera.get("last_event")
            if event:
                bits.append(
                    f"last {event['kind'].lower()} at "
                    + time.strftime("%H:%M", time.localtime(event["at"])))
            parts.append(", ".join(bits))
        return f"{len(cameras)} Wyze cameras: " + "; ".join(parts) + "."

    def handle_voice_command(self, text: str) -> Optional[str]:
        """Only "wyze" phrases are handled, so other commands stay untouched."""
        lowered = str(text or "").lower().strip()
        if "wyze" not in lowered and "wyzecam" not in lowered:
            return None
        camera = self._camera_from_text(lowered)
        speech = self._speech_from_text(lowered)
        if speech:
            result = self.execute("speak", {"text": speech, "camera": camera})
            return result.get("spoken") or result.get("error")
        if "motion" in lowered and "event" not in lowered:
            value = voice_on_off(lowered)
            args = {"camera": camera}
            if value is not None:
                args["on"] = value
            result = self.execute("motion", args)
            return result.get("spoken") or result.get("error")
        if "sound" in lowered and "event" not in lowered:
            value = voice_on_off(lowered)
            args = {"camera": camera}
            if value is not None:
                args["on"] = value
            result = self.execute("sound", args)
            return result.get("spoken") or result.get("error")
        if "spotlight" in lowered:
            value = voice_on_off(lowered)
            args = {"camera": camera}
            if value is not None:
                args["on"] = value
            result = self.execute("spotlight", args)
            return result.get("spoken") or result.get("error")
        if "volume" in lowered:
            match = re.search(r"\b(\d{1,3})\b", lowered)
            args = {"level": int(match.group(1))} if match else {}
            result = self.execute("volume", args)
            return result.get("spoken") or result.get("error")
        if any(word in lowered for word in ("restart", "reboot")):
            result = self.execute("restart", {"camera": camera})
            return result.get("spoken") or result.get("error")
        if any(word in lowered for word in ("turn off", "off the", "switch off")):
            result = self.execute("turn_off", {"camera": camera})
            return result.get("spoken") or result.get("error")
        if any(word in lowered for word in ("turn on", "on the", "switch on")):
            result = self.execute("turn_on", {"camera": camera})
            return result.get("spoken") or result.get("error")
        if any(word in lowered for word in
               ("snapshot", "still", "picture", "take a look")):
            result = self.execute("snapshot", {"camera": camera})
            return result.get("spoken") or result.get("error")
        if "event" in lowered or "motion" in lowered:
            result = self.execute("events", {})
            return result.get("spoken") or result.get("error")
        if any(word in lowered for word in ("camera", "cameras", "status")):
            return self.execute("status", {}).get("spoken")
        return None

    def _speech_from_text(self, lowered: str) -> str:
        """Extract a phrase from 'say ... through the wyze cam'."""
        patterns = (
            r"(?:say|speak|tell\s+(?:them|him|her)|announce)\s+(.+?)\s+"
            r"(?:through|over|on|to)\s+(?:the\s+)?"
            r"(?:wyze(?:\s*cam(?:era)?)?|wyzecam)\b",
            r"(?:speak|say|talk)\s+(?:through|over|to)\s+(?:the\s+)?"
            r"(?:wyze(?:\s*cam(?:era)?)?|wyzecam)\b[:,\s]*(.+)",
        )
        for pattern in patterns:
            match = re.search(pattern, lowered, flags=re.IGNORECASE)
            if not match:
                continue
            speech = match.group(1).strip(" .,:;")
            speech = re.sub(r"^to\s+", "", speech, flags=re.IGNORECASE)
            if speech:
                return speech[:500]
        return ""

    def _camera_from_text(self, lowered: str) -> str:
        client = self._client
        if client is None:
            return ""
        try:
            for camera in client.cameras.list():
                name = str(camera.nickname or "").lower()
                if name and name in lowered:
                    return str(camera.nickname)
        except Exception:
            return ""
        return ""
