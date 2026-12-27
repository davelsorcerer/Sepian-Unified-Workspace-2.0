#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lights houses for the web accounts.

Each signed-in account belongs to one house. ``home`` is the local network
of the computer that runs Sepian. Other houses have a small WiZ helper on a
device at that house; the helper polls this server and sends the WiZ UDP
commands on its own LAN.

The web UI only shows the house of the signed-in account. The server looks
that house up from the session itself and refuses every other house, so a
visitor cannot change the target by editing a request.
"""

from __future__ import annotations

import asyncio
import copy
import ipaddress
import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CONFIG_DIR = Path(os.path.expanduser("~/sepian_server_mount"))
HOUSES_FILE = CONFIG_DIR / "lights_houses.json"
HELPER_SCRIPT = Path(__file__).resolve().parent / "wiz_helper.py"

HOME_ID = "home"
HOME_NAME = "Home"
WIZ_PORT = 38899
POLL_WAIT_SECONDS = 12.0
ONLINE_SECONDS = 30.0
MAX_QUEUE = 300
MAX_DEVICES = 64
MAX_HOUSE_NAME = 40

LIGHT_ACTIONS = frozenset({
    "lights_all_off",
    "rainbow_lights_on",
    "rainbow_lights_beat_on",
    "rainbow_lights_off",
    "fire_lights_on",
    "fire_lights_beat_on",
    "fire_lights_off",
    "fade_lights_on",
    "fade_lights_beat_on",
    "fade_lights_off",
    "beat_lights_toggle",
    "beat_lights_on",
    "beat_lights_off",
    "beat_lights_mode",
})

EFFECTS = {
    "rainbow_lights": ("WizRainbowPlugin", "Rainbow lights"),
    "fire_lights": ("WizFirePlugin", "Fire lights"),
    "fade_lights": ("WizFadePlugin", "Fade lights"),
}

_HOUSE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_house_lock = threading.RLock()


class LightsError(Exception):
    """A house request the server refused, with a sentence for the page."""


def valid_house_id(value: Any) -> bool:
    return bool(_HOUSE_ID_RE.match(str(value or "").strip()))


def is_beat_action(name: Any) -> bool:
    text = str(name or "").strip()
    return text.startswith("beat_lights_") or text.endswith("_beat_on")


def _clean_house_name(value: Any) -> str:
    name = " ".join(str(value or "").split())
    if not name:
        raise LightsError("Give the house a name.")
    if len(name) > MAX_HOUSE_NAME:
        raise LightsError(
            f"A house name can be at most {MAX_HOUSE_NAME} characters.")
    return name


def _home_record() -> Dict[str, Any]:
    return {
        "id": HOME_ID,
        "name": HOME_NAME,
        "token": "",
        "devices": [],
        "created": 0.0,
        "updated": 0.0,
        "remote": False,
    }


def _read_index() -> Dict[str, Any]:
    try:
        with open(HOUSES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("houses"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"houses": {}}


def _write_index(data: Dict[str, Any]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    HOUSES_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(HOUSES_FILE.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, HOUSES_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _public_house(house_id: str, record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": house_id,
        "name": str(record.get("name") or house_id),
        "token": str(record.get("token") or ""),
        "devices": copy.deepcopy(record.get("devices") or []),
        "created": float(record.get("created") or 0.0),
        "updated": float(record.get("updated") or 0.0),
        "remote": True,
    }


def list_houses() -> List[Dict[str, Any]]:
    """Every house, always with the local Home house first."""
    with _house_lock:
        data = _read_index()
    homes = [_home_record()]
    others = [
        _public_house(house_id, record)
        for house_id, record in data["houses"].items()
        if isinstance(record, dict)
    ]
    others.sort(key=lambda h: (str(h.get("name") or "").lower(), h["id"]))
    return homes + others


def get_house(house_id: Any) -> Optional[Dict[str, Any]]:
    text = str(house_id or "").strip()
    if text == HOME_ID:
        return _home_record()
    if not valid_house_id(text):
        return None
    with _house_lock:
        data = _read_index()
    record = data["houses"].get(text)
    if not isinstance(record, dict):
        return None
    return _public_house(text, record)


def create_house(name: Any) -> Dict[str, Any]:
    clean = _clean_house_name(name)
    with _house_lock:
        data = _read_index()
        houses = data["houses"]
        base = re.sub(r"[^a-z0-9]+", "-", clean.lower()).strip("-")[:32] or "house"
        house_id = base
        attempt = 2
        while (house_id == HOME_ID or house_id in houses
               or not valid_house_id(house_id)):
            suffix = f"-{attempt}"
            house_id = (base[:32 - len(suffix)] + suffix).strip("-")
            attempt += 1
        now = time.time()
        record = {
            "name": clean,
            "token": secrets.token_urlsafe(24),
            "devices": [],
            "created": now,
            "updated": now,
        }
        houses[house_id] = record
        _write_index(data)
        return _public_house(house_id, record)


def rotate_token(house_id: Any) -> Dict[str, Any]:
    text = str(house_id or "").strip()
    if text == HOME_ID:
        raise LightsError("The Home house has no helper token.")
    with _house_lock:
        data = _read_index()
        record = data["houses"].get(text)
        if not isinstance(record, dict):
            raise LightsError("No house with that name.")
        record["token"] = secrets.token_urlsafe(24)
        record["updated"] = time.time()
        _write_index(data)
        return _public_house(text, record)


def delete_house(house_id: Any) -> Dict[str, Any]:
    text = str(house_id or "").strip()
    if text == HOME_ID:
        raise LightsError("The Home house cannot be deleted.")
    with _house_lock:
        data = _read_index()
        record = data["houses"].pop(text, None)
        if not isinstance(record, dict):
            raise LightsError("No house with that name.")
        _write_index(data)
        return _public_house(text, record)


def check_token(house_id: Any, token: Any) -> bool:
    text = str(house_id or "").strip()
    if not text or text == HOME_ID or not valid_house_id(text):
        return False
    with _house_lock:
        data = _read_index()
    record = data["houses"].get(text)
    if not isinstance(record, dict):
        return False
    stored = str(record.get("token") or "")
    supplied = str(token or "")
    if not stored or not supplied:
        return False
    return secrets.compare_digest(stored, supplied)


def _valid_lan_ip(value: Any) -> str:
    if value is None:
        return ""
    try:
        addr = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return ""
    if addr.version != 4:
        return ""
    if not (addr.is_private or addr.is_loopback or addr.is_link_local):
        return ""
    return str(addr)


def _device_type(module: str) -> str:
    text = str(module or "").lower()
    if any(token in text for token in ("socket", "plug", "sw1", "switch")):
        return "plug"
    if "fan" in text:
        return "fan"
    if any(token in text for token in ("rgb", "tw", "dw", "cw", "ww", "bulb")):
        return "light"
    return "device"


def _default_name(ip: str, module: str = "", mac: str = "") -> str:
    kind = _device_type(module)
    suffix = re.sub(r"[^0-9a-zA-Z]", "", mac)[-4:]
    if not suffix:
        suffix = ip.rsplit(".", 1)[-1]
    label = {"plug": "plug", "fan": "fan"}.get(kind, "light")
    return f"WiZ {label} {suffix}"


def _clean_devices(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for item in raw[:MAX_DEVICES * 2]:
        if not isinstance(item, dict):
            continue
        ip = _valid_lan_ip(item.get("ip") or item.get("host")
                           or item.get("address"))
        if not ip or ip in seen:
            continue
        seen.add(ip)
        module = str(item.get("module") or item.get("moduleName")
                     or "").strip()[:64]
        mac = str(item.get("mac") or "").strip().lower()[:32]
        name = str(item.get("name") or "").strip()[:64]
        if not name:
            name = _default_name(ip, module, mac)
        kind = str(item.get("type") or "").strip().lower()
        if kind not in ("light", "plug", "fan", "device"):
            kind = _device_type(module)
        out.append({
            "name": name,
            "ip": ip,
            "type": kind,
            "mac": mac,
            "module": module,
            "configured": True,
            "online": None,
        })
        if len(out) >= MAX_DEVICES:
            break
    return out


def set_devices(house_id: Any, raw: Any) -> List[Dict[str, Any]]:
    """Replace a house's bulbs with a helper's discovered list."""
    text = str(house_id or "").strip()
    if text == HOME_ID:
        raise LightsError("The Home house uses the local WizPlugin devices.")
    cleaned = _clean_devices(raw)
    with _house_lock:
        data = _read_index()
        record = data["houses"].get(text)
        if not isinstance(record, dict):
            raise LightsError("No house with that name.")
        previous = record.get("devices") or []
        if json.dumps(previous, sort_keys=True) != json.dumps(
                cleaned, sort_keys=True):
            record["devices"] = cleaned
            record["updated"] = time.time()
            _write_index(data)
        return copy.deepcopy(cleaned)


def action_house(account: Optional[Dict[str, Any]],
                 local_or_owner: bool = False) -> Tuple[str, str]:
    """Pick the house for a Lights menu action.

    An account always uses the house saved with it; no value from the
    request can change that. The machine that runs Sepian (with no account
    signed in) uses the local Home house.
    """
    if isinstance(account, dict) and account.get("key") is not None:
        house_id = str(account.get("house") or "").strip()
        if not house_id:
            return "", ("No house is assigned to this account. "
                        "Create one in Account, or ask the owner.")
        if get_house(house_id) is None:
            return "", ("The house for this account is no longer set up. "
                        "Create a new one in Account, or ask the owner.")
        return house_id, ""
    if local_or_owner:
        return HOME_ID, ""
    return "", "Sign in to use the lights."


class LightsService:
    """Runtime for helper houses and their colour effects."""

    def __init__(self, app: Any):
        self.app = app
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._states: Dict[str, Dict[str, Any]] = {}
        self._qlock = threading.RLock()
        self._plock = threading.Lock()
        self._remote_plugins: Dict[Tuple[str, str], Any] = {}

    # ---- helper connection -------------------------------------------------

    def _state(self, house_id: str) -> Dict[str, Any]:
        with self._qlock:
            st = self._states.get(house_id)
            if st is None:
                st = {
                    "queue": deque(),
                    "wake": None,
                    "last_seen": 0.0,
                    "pending": {},
                }
                self._states[house_id] = st
            return st

    def _mark_seen(self, house_id: str) -> None:
        with self._qlock:
            st = self._state(house_id)
            st["last_seen"] = time.time()
            if st.get("wake") is None:
                st["wake"] = asyncio.Event()
            st.setdefault("pending", {})

    def helper_online(self, house_id: Any) -> bool:
        text = str(house_id or "").strip()
        if text == HOME_ID:
            return True
        with self._qlock:
            st = self._states.get(text)
            last = float(st.get("last_seen") or 0.0) if st else 0.0
        return last > 0.0 and (time.time() - last) <= ONLINE_SECONDS

    def _require_helper(self, house_id: Any, token: Any) -> Dict[str, Any]:
        text = str(house_id or "").strip()
        if (not text or text == HOME_ID
                or not check_token(text, token)):
            raise LightsError("Unknown house or bad helper token.")
        house = get_house(text)
        if house is None:
            raise LightsError("Unknown house or bad helper token.")
        return house

    def _enqueue(self, house_id: str, cmd: Dict[str, Any]) -> None:
        with self._qlock:
            st = self._state(house_id)
            q = st["queue"]
            q.append(cmd)
            excess = len(q) - MAX_QUEUE
            if excess > 0:
                kept = deque()
                for item in q:
                    if excess > 0 and item.get("type") == "send":
                        excess -= 1
                        continue
                    kept.append(item)
                st["queue"] = kept
                while len(st["queue"]) > MAX_QUEUE:
                    st["queue"].popleft()
            wake = st.get("wake")
        loop = self._loop
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

    def _take(self, house_id: str) -> List[Dict[str, Any]]:
        with self._qlock:
            st = self._states.get(house_id)
            if not st or not st["queue"]:
                return []
            cmds = list(st["queue"])
            st["queue"].clear()
            return cmds

    def clear_sends(self, house_id: str) -> None:
        with self._qlock:
            st = self._states.get(house_id)
            if not st:
                return
            st["queue"] = deque(
                item for item in st["queue"]
                if item.get("type") != "send")

    def send_packets(self, house_id: str,
                     packets: List[Tuple[str, Any]]) -> None:
        """Queue WiZ UDP packets for a house's helper (called from threads)."""
        if not self.helper_online(house_id):
            raise OSError("The lights helper is not connected.")
        cleaned: List[Dict[str, Any]] = []
        for item in list(packets or [])[:MAX_DEVICES * 4]:
            try:
                ip, data = item[0], item[1]
            except Exception:
                continue
            ip = _valid_lan_ip(ip)
            if not ip:
                continue
            if isinstance(data, bytes):
                data = data.decode("utf-8", "replace")
            text = str(data or "")
            if not text or len(text) > 4096:
                continue
            cleaned.append({"ip": ip, "port": WIZ_PORT, "data": text})
        if cleaned:
            self._enqueue(house_id, {"type": "send", "packets": cleaned})

    async def helper_poll(self, house_id: Any, token: Any,
                          devices: Optional[List[Any]] = None
                          ) -> List[Dict[str, Any]]:
        """Long-poll: return queued commands for a helper, or [] on timeout."""
        house = self._require_helper(house_id, token)
        hid = house["id"]
        loop = asyncio.get_running_loop()
        self._loop = loop
        if isinstance(devices, list):
            try:
                set_devices(hid, devices)
            except LightsError:
                pass
        with self._qlock:
            st = self._state(hid)
            st["last_seen"] = time.time()
            if st.get("wake") is None:
                st["wake"] = asyncio.Event()
            wake = st["wake"]
            st.setdefault("pending", {})
        deadline = loop.time() + POLL_WAIT_SECONDS
        while True:
            cmds = self._take(hid)
            if cmds:
                return cmds
            remaining = deadline - loop.time()
            if remaining <= 0:
                return []
            wake.clear()
            cmds = self._take(hid)
            if cmds:
                return cmds
            try:
                await asyncio.wait_for(wake.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return []

    def helper_reply(self, house_id: Any, token: Any,
                     data: Any) -> Dict[str, Any]:
        house = self._require_helper(house_id, token)
        hid = house["id"]
        data = data if isinstance(data, dict) else {}
        with self._qlock:
            st = self._state(hid)
            st["last_seen"] = time.time()
        saved_devices = None
        if isinstance(data.get("devices"), list):
            try:
                saved_devices = set_devices(hid, data["devices"])
            except LightsError:
                saved_devices = None
        reply: Dict[str, Any] = {"ok": bool(data.get("ok"))}
        if data.get("error"):
            reply["error"] = str(data.get("error"))[:500]
        if "result" in data:
            reply["result"] = data.get("result")
        if "payload" in data:
            reply["payload"] = data.get("payload")
        if saved_devices is not None:
            reply["devices"] = saved_devices
        cmd_id = str(data.get("id") or "")
        with self._qlock:
            fut = st.get("pending", {}).pop(cmd_id, None)
        if fut is not None and not fut.done():
            fut.set_result(reply)
        return {"ok": True}

    async def _rpc(self, house_id: str, payload: Dict[str, Any],
                   timeout: float) -> Dict[str, Any]:
        loop = asyncio.get_running_loop()
        self._loop = loop
        with self._qlock:
            st = self._state(house_id)
            if st.get("wake") is None:
                st["wake"] = asyncio.Event()
            st.setdefault("pending", {})
        cmd = dict(payload)
        cmd_id = secrets.token_hex(8)
        cmd["id"] = cmd_id
        fut: asyncio.Future = loop.create_future()
        with self._qlock:
            st["pending"][cmd_id] = fut
        self._enqueue(house_id, cmd)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            return {"ok": False,
                    "error": "The lights helper did not reply in time."}
        finally:
            with self._qlock:
                st["pending"].pop(cmd_id, None)

    async def discover(self, house_id: Any) -> Dict[str, Any]:
        """Ask a remote helper to find the WiZ bulbs on its own network."""
        text = str(house_id or "").strip()
        house = get_house(text)
        if house is None or text == HOME_ID:
            return {"ok": False,
                    "error": "Choose a helper house to discover."}
        if not self.helper_online(text):
            return {"ok": False,
                    "error": (f"The helper for {house['name']} is not "
                              "connected.")}
        reply = await self._rpc(text, {"type": "discover"}, timeout=20.0)
        if not reply.get("ok"):
            return {"ok": False,
                    "error": reply.get("error") or "Discovery failed."}
        fresh = get_house(text) or house
        return {"ok": True, "devices": fresh.get("devices") or []}

    # ---- local Home devices ------------------------------------------------

    def home_devices(self) -> List[Dict[str, Any]]:
        manager = getattr(self.app, "plugin_manager", None)
        wiz = (manager.get_plugin("WizPlugin")
               if manager is not None and hasattr(manager, "get_plugin")
               else None)
        if wiz is None:
            return []
        try:
            devices = wiz._known_devices()
        except Exception:
            return []
        return [copy.deepcopy(d) for d in devices if isinstance(d, dict)]

    # ---- per-house effects for remote helper houses ------------------------

    def _build_house_wiz(self, house: Dict[str, Any]):
        try:
            from plugins.wiz_plugin import WizPlugin
        except Exception:  # pragma: no cover - plain plugin import path
            from wiz_plugin import WizPlugin

        service = self
        house_id = house["id"]
        devices = copy.deepcopy(house.get("devices") or [])

        class RemoteHouseWiz(WizPlugin):
            """A WizPlugin facade whose packets go through a house helper."""

            def __init__(self):
                super().__init__()
                self._service = service
                self._house_id = house_id
                self.config = {
                    "devices": devices,
                    "port": WIZ_PORT,
                    "auto_discover": False,
                }
                self.on_config_update()
                self._discovered = {}

            def send_packets(self, packets):
                self._service.send_packets(self._house_id, packets)

            def _udp_call(self, ip, method, params=None, timeout=None):
                return {"ok": False,
                        "error": ("Direct WiZ calls are not used for a "
                                  "helper house.")}

            def _discover(self):
                return {"ok": False,
                        "error": "Use Discover from the Lights houses page."}

        return RemoteHouseWiz()

    def _new_remote_plugin(self, house: Dict[str, Any], plugin_name: str,
                           shared: Any):
        clone = type(shared)()
        try:
            src_config = getattr(shared, "config", None)
            if isinstance(src_config, dict):
                clone.config = copy.deepcopy(src_config)
                updater = getattr(clone, "on_config_update", None)
                if callable(updater):
                    updater()
            clone._wiz = self._build_house_wiz(house)
            clone._app = None
            clone.status_callback = None
        except Exception as exc:
            raise LightsError(
                f"{plugin_name} could not start: {type(exc).__name__}: {exc}")
        return clone

    def _stop_remote_plugin(self, house_id: str,
                            plugin_name: str) -> Optional[Dict[str, Any]]:
        with self._plock:
            plugin = self._remote_plugins.pop((house_id, plugin_name), None)
        if plugin is None:
            return None
        try:
            result = plugin.execute("stop", {}) or {}
        except Exception as exc:
            result = {"ok": False,
                      "error": f"{type(exc).__name__}: {exc}"}
        self.clear_sends(house_id)
        return result

    def perform_remote_action(self, house_id: str, name: str,
                              data: Optional[Dict[str, Any]] = None
                              ) -> Dict[str, Any]:
        """Run one Lights menu action for a remote helper house."""
        house = get_house(house_id)
        if house is None or house_id == HOME_ID:
            return {"ok": False, "error": "Unknown house."}
        if name not in LIGHT_ACTIONS:
            return {"ok": False, "error": "Unknown lights action."}
        if is_beat_action(name):
            return {
                "ok": False,
                "running": False,
                "message": ("Beat lights use the audio at Sepian's computer "
                            "and work for the Home house only."),
            }

        if name == "lights_all_off":
            stopped: List[str] = []
            for plugin_name, label in EFFECTS.values():
                with self._plock:
                    plugin = self._remote_plugins.get((house_id, plugin_name))
                if plugin is None:
                    continue
                try:
                    status = plugin.execute("status", {}) or {}
                except Exception:
                    status = {}
                self._stop_remote_plugin(house_id, plugin_name)
                if status.get("running"):
                    stopped.append(label)
            message = (("Stopped: " + ", ".join(stopped)) if stopped
                       else "No light effect was running")
            return {"ok": True, "stopped": stopped, "message": message}

        for key, (plugin_name, label) in EFFECTS.items():
            if not name.startswith(key + "_"):
                continue
            if name.endswith("_off"):
                result = self._stop_remote_plugin(house_id, plugin_name)
                if result is not None and not result.get("ok", True):
                    return {
                        "ok": False,
                        "running": True,
                        "message": result.get("error", f"{label} failed"),
                    }
                return {"ok": True, "running": False,
                        "message": f"{label} off"}

            # Only the plain _on actions remain: beat variants were refused
            # above, so a remote helper never needs the server's audio.
            if not self.helper_online(house_id):
                return {
                    "ok": False,
                    "running": False,
                    "message": (f"The lights helper for {house['name']} is "
                                "not connected."),
                }
            devices = list(house.get("devices") or [])
            if not any(str(d.get("type") or "") != "plug"
                       for d in devices):
                return {
                    "ok": False,
                    "running": False,
                    "message": (f"No WiZ lights are known for {house['name']}. "
                                "Use Discover on the Lights houses page after "
                                "the helper connects."),
                }
            manager = getattr(self.app, "plugin_manager", None)
            shared = (manager.get_plugin(plugin_name)
                      if manager is not None
                      and hasattr(manager, "get_plugin") else None)
            if shared is None:
                return {"ok": False, "running": False,
                        "message": f"{label} plugin is not loaded"}
            for other_key, (other_plugin, _other_label) in EFFECTS.items():
                if other_key != key:
                    self._stop_remote_plugin(house_id, other_plugin)
            self._stop_remote_plugin(house_id, plugin_name)
            try:
                clone = self._new_remote_plugin(house, plugin_name, shared)
            except LightsError as exc:
                return {"ok": False, "running": False,
                        "message": f"{label} failed: {exc}"}
            with self._plock:
                self._remote_plugins[(house_id, plugin_name)] = clone
            try:
                result = clone.execute("start", {"beat": False}) or {}
            except Exception as exc:
                result = {"ok": False,
                          "error": f"{type(exc).__name__}: {exc}"}
            if not result.get("ok"):
                self._stop_remote_plugin(house_id, plugin_name)
                return {
                    "ok": False,
                    "running": False,
                    "message": result.get("error") or f"{label} failed",
                }
            return {"ok": True, "running": True,
                    "message": f"{label} on",
                    "status": result.get("status")}
        return {"ok": False, "running": False,
                "message": "Unknown Lights action"}

    def delete_house(self, house_id: Any) -> Dict[str, Any]:
        """Stop its effects, drop the runtime state, then delete the house."""
        text = str(house_id or "").strip()
        if get_house(text) is None:
            raise LightsError("No house with that name.")
        with self._plock:
            keys = [k for k in self._remote_plugins if k[0] == text]
        for hid, plugin_name in keys:
            self._stop_remote_plugin(hid, plugin_name)
        with self._qlock:
            self._states.pop(text, None)
        return delete_house(text)

    def close(self) -> None:
        with self._plock:
            keys = list(self._remote_plugins)
        for house_id, plugin_name in keys:
            self._stop_remote_plugin(house_id, plugin_name)
