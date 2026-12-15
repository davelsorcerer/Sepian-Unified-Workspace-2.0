#!/usr/bin/env python3
"""
plugins/wiz_plugin.py - WiZ smart lights and plugs over local UDP

Talks directly to WiZ devices on UDP port 38899. No Home Assistant,
cloud account, or third-party package is required.

Configure known devices in plugins/plugin_config.json:
  "WizPlugin": {
    "enabled": true,
    "config": {
      "devices": [
        {"name": "Living room lamp", "ip": "192.168.1.50", "type": "light"},
        {"name": "Desk plug", "ip": "192.168.1.51", "type": "plug"}
      ],
      "broadcast_addresses": ["192.168.1.255"],
      "default_device": "Living room lamp",
      "timeout": 2.0,
      "discovery_timeout": 3.0
    }
  }

devices may also be a name -> IP mapping:
  "devices": {"Living room lamp": "192.168.1.50"}

With no devices configured, call the discover command. WiZ devices answer
broadcast getSystemConfig/getPilot probes and the plugin remembers them
for the life of the process.
"""

import ipaddress
import json
import re
import socket
import time
from typing import Any, Dict, List, Optional, Tuple

from sepian_plugin import SepianPlugin

WIZ_PORT = 38899
DEFAULT_TIMEOUT = 2.0
DEFAULT_DISCOVERY_TIMEOUT = 3.0
MIN_DIMMING = 10
MIN_TEMP = 2200
MAX_TEMP = 6500

# WiZ's built-in scene ids. Names are normalised for lookup, so
# "wake up", "wakeup", and "wake-up" all resolve to scene 9.
SCENE_NAMES = {
    1: "Ocean",
    2: "Romance",
    3: "Sunset",
    4: "Party",
    5: "Fireplace",
    6: "Cozy",
    7: "Forest",
    8: "Pastel",
    9: "Wake up",
    10: "Bedtime",
    11: "Warm white",
    12: "Daylight",
    13: "Cool white",
    14: "Night light",
    15: "Focus",
    16: "Relax",
    17: "True colors",
    18: "TV time",
    19: "Plant growth",
    20: "Spring",
    21: "Summer",
    22: "Fall",
    23: "Winter",
    24: "Deep dive",
    25: "Jungle",
    26: "Mojito",
    27: "Club",
    28: "Christmas",
    29: "Halloween",
    30: "Candlelight",
    31: "Golden white",
    32: "Pulse",
    33: "Steampunk",
    34: "Diwali",
    35: "Midnight",
    36: "Desert",
    37: "Sunrise",
    38: "Twilight",
}

NAMED_COLORS = {
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
    "white": (255, 255, 255),
    "warm": (255, 180, 120),
    "warm white": (255, 180, 120),
    "cool": (180, 210, 255),
    "cool white": (180, 210, 255),
    "yellow": (255, 255, 0),
    "orange": (255, 128, 0),
    "magenta": (255, 0, 255),
    "purple": (128, 0, 255),
    "pink": (255, 105, 180),
    "cyan": (0, 255, 255),
    "teal": (0, 128, 128),
    "lavender": (180, 140, 255),
    "amber": (255, 191, 0),
    "crimson": (220, 20, 60),
    "navy": (0, 0, 128),
    "forest": (34, 139, 34),
    "salmon": (250, 128, 114),
    "ivory": (255, 255, 240),
    "gold": (255, 215, 0),
    "aqua": (0, 255, 255),
}


def _norm_name(value: Any) -> str:
    """Normalise a device, scene, or colour name for matching."""
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _scene_ids() -> Dict[str, int]:
    ids = {str(scene_id): scene_id for scene_id in SCENE_NAMES}
    for scene_id, name in SCENE_NAMES.items():
        ids[_norm_name(name)] = scene_id
    # Common aliases people use instead of the exact scene names.
    ids.update({
        "wake up": 9,
        "wakeup": 9,
        "wake": 9,
        "tv": 18,
        "television": 18,
        "true color": 17,
        "true colours": 17,
        "nightlight": 14,
        "candle": 30,
        "candle light": 30,
        "golden": 31,
        "deepdive": 24,
        "plant": 19,
        "relaxing": 16,
    })
    return ids


SCENE_IDS = _scene_ids()


class WizPlugin(SepianPlugin):
    """Control WiZ lights and plugs locally over UDP.

    Configured devices keep their friendly names. When a bulb has moved to a
    new DHCP address, a failed command triggers one discovery pass and the
    bulb is matched again by MAC address, so the saved IP self-heals.
    """

    COLOUR_EFFECTS = (
        "WizRainbowPlugin",
        "WizFirePlugin",
        "WizFadePlugin",
        "HomoBeatLightsPlugin",
    )

    def __init__(self):
        super().__init__()
        self.port = WIZ_PORT
        self.timeout = DEFAULT_TIMEOUT
        self.discovery_timeout = DEFAULT_DISCOVERY_TIMEOUT
        self.discovery_attempts = 3
        self.retries = 1
        self.broadcast_addresses: List[str] = []
        self.default_device = ""
        self.auto_discover = True
        self._configured: List[dict] = []
        self._discovered: Dict[str, dict] = {}
        self._last_discovery_error = ""
        self._last_discovery_at = 0.0
        self._warnings: List[str] = []
        self._min_temp = MIN_TEMP
        self._max_temp = MAX_TEMP
        self._app = None

    # ------------------------------------------------------------------
    # Plugin metadata / config
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return "WiZ smart lights and plugs over local UDP (no Home Assistant)"

    def set_app(self, app) -> None:
        """Keep the app so a direct colour can stop running light effects."""
        self._app = app

    def get_commands(self) -> List[str]:
        return [
            "discover",
            "list_devices",
            "status",
            "turn_on",
            "turn_off",
            "toggle",
            "set_brightness",
            "set_color",
            "set_temp",
            "set_scene",
        ]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "devices": [],
            "broadcast_addresses": [],
            "default_device": "",
            "timeout": DEFAULT_TIMEOUT,
            "discovery_timeout": DEFAULT_DISCOVERY_TIMEOUT,
            "discovery_attempts": 3,
            "retries": 1,
            "auto_discover": True,
        }

    def on_config_update(self):
        cfg = self.config if isinstance(self.config, dict) else {}
        self.port = self._int_in_range(cfg.get("port"), WIZ_PORT, 1, 65535)
        self.timeout = self._float_in_range(
            cfg.get("timeout"), DEFAULT_TIMEOUT, 0.2, 30.0)
        self.discovery_timeout = self._float_in_range(
            cfg.get("discovery_timeout"), DEFAULT_DISCOVERY_TIMEOUT, 0.5, 30.0)
        self.discovery_attempts = self._int_in_range(
            cfg.get("discovery_attempts"), 3, 1, 10)
        self.retries = self._int_in_range(cfg.get("retries"), 1, 0, 5)
        self.default_device = str(cfg.get("default_device") or "").strip()
        self.auto_discover = bool(cfg.get("auto_discover", True))

        self.broadcast_addresses = []
        raw_addresses = cfg.get("broadcast_addresses") or []
        if isinstance(raw_addresses, str):
            raw_addresses = [raw_addresses]
        for address in raw_addresses:
            ip = self._valid_ip(address)
            if ip and ip not in self.broadcast_addresses:
                self.broadcast_addresses.append(ip)

        self._configured, self._warnings = self._parse_devices(
            cfg.get("devices") or [])
        for warning in self._warnings:
            print(f"[WizPlugin] {warning}", flush=True)

    @staticmethod
    def _int_in_range(value, default, low, high):
        try:
            return max(low, min(high, int(value)))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _float_in_range(value, default, low, high):
        try:
            return max(low, min(high, float(value)))
        except (TypeError, ValueError):
            return default

    def _parse_devices(self, raw) -> Tuple[List[dict], List[str]]:
        """Accept either a list of device dicts or a name -> IP mapping."""
        devices: List[dict] = []
        warnings: List[str] = []
        entries: List[Any] = []

        if isinstance(raw, dict):
            if any(key in raw for key in ("ip", "host", "address")):
                entries = [raw]
            else:
                for name, value in raw.items():
                    if isinstance(value, str):
                        entries.append({"name": name, "ip": value})
                    elif isinstance(value, dict):
                        item = dict(value)
                        item.setdefault("name", name)
                        entries.append(item)
                    else:
                        warnings.append(
                            f"Ignored WiZ device {name!r}: expected an IP or dict")
        elif isinstance(raw, list):
            entries = raw
        elif raw:
            warnings.append("devices must be a list or a name -> IP mapping")

        seen = set()
        for item in entries:
            if isinstance(item, str):
                text = item.strip()
                if "=" in text:
                    name, ip = text.split("=", 1)
                    item = {"name": name.strip(), "ip": ip.strip()}
                else:
                    item = {"ip": text}
            if not isinstance(item, dict):
                warnings.append("Ignored WiZ device entry that was not a dict or IP")
                continue

            ip = self._valid_ip(
                item.get("ip") or item.get("host") or item.get("address"))
            if not ip:
                warnings.append(
                    f"Ignored WiZ device {item.get('name')!r}: invalid or "
                    "non-LAN IPv4 address")
                continue
            if ip in seen:
                continue
            seen.add(ip)

            module = str(item.get("module") or item.get("module_name") or "").strip()
            mac = str(item.get("mac") or "").strip().lower()
            name = str(item.get("name") or "").strip()
            if not name:
                name = self._default_name(ip, module, mac)
            kind = str(item.get("type") or "").strip().lower()
            if not kind:
                kind = self._device_type(module)

            devices.append({
                "name": name,
                "ip": ip,
                "type": kind,
                "mac": mac,
                "module": module,
                "configured": True,
                "online": None,
            })
        return devices, warnings

    @staticmethod
    def _valid_ip(value) -> str:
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

    @staticmethod
    def _device_type(module: str) -> str:
        text = str(module or "").lower()
        if any(token in text for token in ("socket", "plug", "sw1", "switch")):
            return "plug"
        if "fan" in text:
            return "fan"
        if any(token in text for token in ("rgb", "tw", "dw", "cw", "ww", "bulb")):
            return "light"
        return "device"

    def _default_name(self, ip: str, module: str = "", mac: str = "") -> str:
        kind = self._device_type(module)
        suffix = re.sub(r"[^0-9a-zA-Z]", "", mac)[-4:]
        if not suffix:
            suffix = ip.rsplit(".", 1)[-1]
        label = {"plug": "plug", "fan": "fan"}.get(kind, "light")
        return f"WiZ {label} {suffix}"

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    @staticmethod
    def _local_ip() -> str:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            # No packet is sent; this only asks the routing table for the
            # local address that would be used.
            sock.connect(("8.8.8.8", 80))
            value = sock.getsockname()[0]
            if value and not value.startswith("127."):
                return value
        except OSError:
            pass
        finally:
            if sock is not None:
                sock.close()
        try:
            value = socket.gethostbyname(socket.gethostname())
            if value and not value.startswith("127."):
                return value
        except OSError:
            pass
        return ""

    def _broadcast_targets(self) -> List[str]:
        targets = ["255.255.255.255"]
        for address in self.broadcast_addresses:
            if address not in targets:
                targets.append(address)
        local_ip = self._local_ip()
        if local_ip:
            try:
                broadcast = str(ipaddress.ip_network(
                    f"{local_ip}/24", strict=False).broadcast_address)
                if broadcast not in targets:
                    targets.append(broadcast)
            except ValueError:
                pass
        return targets

    def _merge_discovered(self, ip: str, result: dict, method: str = ""):
        ip = self._valid_ip(ip)
        if not ip or not isinstance(result, dict):
            return
        device = self._discovered.setdefault(ip, {
            "name": "",
            "ip": ip,
            "type": "device",
            "mac": "",
            "module": "",
            "configured": False,
        })
        mac = str(result.get("mac") or "").strip().lower()
        module = str(result.get("moduleName") or result.get("module") or "").strip()
        if mac:
            device["mac"] = mac
        if module:
            device["module"] = module
            device["type"] = self._device_type(module)
        if not device.get("name"):
            device["name"] = self._default_name(ip, module, mac)
        device["online"] = True
        device["last_seen"] = time.time()
        if method == "getPilot":
            device["pilot"] = dict(result)
        else:
            device["system"] = dict(result)

    def _discover(self) -> dict:
        """Broadcast WiZ probes and merge every reply into the cache."""
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", 0))
            sock.settimeout(0.25)
        except OSError as exc:
            if sock is not None:
                sock.close()
            return {
                "ok": False,
                "error": f"Could not open a UDP discovery socket: {exc}",
            }

        self._discovered = {}
        self._last_discovery_at = time.monotonic()
        errors = []
        payloads = [
            ("getSystemConfig", {}),
            ("getPilot", {}),
        ]
        targets = self._broadcast_targets()
        try:
            for _attempt in range(self.discovery_attempts):
                for target in targets:
                    for method, params in payloads:
                        packet = json.dumps({
                            "method": method,
                            "params": params,
                        }).encode("utf-8")
                        try:
                            sock.sendto(packet, (target, self.port))
                        except OSError as exc:
                            errors.append(str(exc))

            deadline = time.monotonic() + self.discovery_timeout
            while time.monotonic() < deadline:
                try:
                    data, address = sock.recvfrom(65535)
                except socket.timeout:
                    continue
                except OSError as exc:
                    errors.append(str(exc))
                    break
                try:
                    payload = json.loads(data.decode("utf-8", "replace"))
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                result = payload.get("result")
                if not isinstance(result, dict):
                    continue
                method = str(payload.get("method") or "")
                self._merge_discovered(address[0], result, method)
        finally:
            sock.close()

        self._last_discovery_error = "; ".join(sorted(set(errors)))[:400]
        devices = self._known_devices()
        out = {
            "ok": True,
            "count": len(devices),
            "devices": devices,
        }
        if not devices:
            out["warning"] = (
                "No WiZ devices responded. Check that the device is on the "
                "same LAN, that local control is enabled in the WiZ app, and "
                "that UDP port 38899 is not blocked. You can also add a "
                "device's IP under WizPlugin.config.devices."
            )
        if errors and self._last_discovery_error:
            out["warning"] = (
                out.get("warning", "") + " "
                f"Some probes failed: {self._last_discovery_error}"
            ).strip()
        return out

    # ------------------------------------------------------------------
    # UDP transport
    # ------------------------------------------------------------------

    def _udp_call(self, ip: str, method: str, params: Optional[dict] = None,
                  timeout: Optional[float] = None) -> dict:
        ip = self._valid_ip(ip)
        if not ip:
            return {"ok": False, "error": f"Invalid LAN IPv4 address: {ip!r}"}
        timeout = self.timeout if timeout is None else max(0.2, float(timeout))
        packet = json.dumps({
            "method": method,
            "params": params or {},
        }).encode("utf-8")

        sock = None
        last_error = ""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(min(timeout, 1.0))
            for _attempt in range(max(1, self.retries + 1)):
                try:
                    sock.sendto(packet, (ip, self.port))
                except OSError as exc:
                    last_error = str(exc)
                    continue

                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    remaining = max(0.05, deadline - time.monotonic())
                    sock.settimeout(min(0.5, remaining))
                    try:
                        data, address = sock.recvfrom(65535)
                    except socket.timeout:
                        continue
                    except OSError as exc:
                        last_error = str(exc)
                        break
                    if address[0] != ip:
                        continue
                    try:
                        payload = json.loads(data.decode("utf-8", "replace"))
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if "error" in payload:
                        return {
                            "ok": False,
                            "error": f"WiZ error: {payload.get('error')}",
                        }
                    result = payload.get("result")
                    if not isinstance(result, dict):
                        result = {}
                    if result.get("success") is False:
                        return {"ok": False, "error": "WiZ rejected the request"}
                    return {
                        "ok": True,
                        "result": result,
                        "method": payload.get("method", method),
                    }
        finally:
            if sock is not None:
                sock.close()

        detail = f" ({last_error})" if last_error else ""
        return {
            "ok": False,
            "error": (
                f"No response from WiZ device at {ip}:{self.port}{detail}. "
                "Check that it is powered on and on the same LAN."
            ),
        }

    def _cache_pilot(self, device: dict, params: dict):
        ip = device.get("ip")
        if not ip:
            return
        cached = self._discovered.setdefault(ip, {
            "name": device.get("name") or ip,
            "ip": ip,
            "type": device.get("type") or "device",
            "mac": device.get("mac") or "",
            "module": device.get("module") or "",
            "configured": bool(device.get("configured")),
        })
        cached["online"] = True
        pilot = cached.setdefault("pilot", {})
        params = params or {}
        # Colour, white temperature and scene are mutually exclusive on WiZ
        # bulbs. Drop the old mode so status does not report both.
        if any(key in params for key in ("r", "g", "b")):
            for key in ("temp", "sceneId"):
                pilot.pop(key, None)
        elif "temp" in params:
            for key in ("r", "g", "b", "sceneId"):
                pilot.pop(key, None)
        elif "sceneId" in params:
            for key in ("temp", "r", "g", "b"):
                pilot.pop(key, None)
        for key, value in params.items():
            pilot[key] = value

    @staticmethod
    def _ok_result(device: dict, params: dict, response: dict) -> dict:
        return {
            "ok": True,
            "device": device.get("name"),
            "ip": device["ip"],
            "applied": dict(params),
            "result": response.get("result", {}),
        }

    def _send_to_targets(self, targets: List[dict], params: dict) -> dict:
        results: List[dict] = []
        pending: List[Tuple[dict, dict]] = []
        for device in targets:
            response = self._udp_call(device["ip"], "setPilot", params)
            if response.get("ok"):
                self._cache_pilot(device, params)
                results.append(self._ok_result(device, params, response))
            else:
                pending.append((device, response))

        # A bulb that changed IP after a router restart still keeps its MAC.
        # Discover once, move the stale target to the new address and retry.
        if pending and self.auto_discover and self._refresh_target_ips(
                [device for device, _response in pending]):
            still_pending: List[Tuple[dict, dict]] = []
            for device, _old_response in pending:
                response = self._udp_call(device["ip"], "setPilot", params)
                if response.get("ok"):
                    self._cache_pilot(device, params)
                    results.append(self._ok_result(device, params, response))
                else:
                    still_pending.append((device, response))
            pending = still_pending

        for device, response in pending:
            results.append({
                "ok": False,
                "device": device.get("name"),
                "ip": device["ip"],
                "error": response.get("error", "WiZ request failed"),
            })

        if not results:
            return {"ok": False, "error": "No WiZ devices matched"}
        if len(results) == 1:
            single = results[0]
            if not single.get("ok"):
                single["hint"] = self._unreachable_hint()
            return single
        out = {
            "ok": all(item.get("ok") for item in results),
            "count": len(results),
            "results": results,
        }
        if not any(item.get("ok") for item in results):
            out["hint"] = self._unreachable_hint()
        return out

    def _unreachable_hint(self) -> str:
        """Say where this computer is, so a network mismatch is obvious."""
        local = self._local_ip()
        where = f" This computer is at {local}." if local else ""
        return (
            f"No WiZ device answered.{where} The bulbs may have new IP "
            "addresses or be on another network. Connect this computer to "
            "the same Wi-Fi as the bulbs, then run WizPlugin.discover."
        )

    @staticmethod
    def _device_suffix(device: dict) -> str:
        """Last four characters of the MAC, or of the name as a fallback."""
        mac = re.sub(r"[^0-9a-f]", "", str(device.get("mac") or "").lower())
        if len(mac) >= 4:
            return mac[-4:]
        name = _norm_name(device.get("name")).replace(" ", "")
        return name[-4:] if name else ""

    @classmethod
    def _same_device(cls, first: dict, second: dict) -> bool:
        mac = re.sub(r"[^0-9a-f]", "", str(first.get("mac") or "").lower())
        other_mac = re.sub(
            r"[^0-9a-f]", "", str(second.get("mac") or "").lower())
        if mac and other_mac:
            return mac == other_mac
        suffix = cls._device_suffix(first)
        return bool(suffix) and suffix == cls._device_suffix(second)

    def _match_discovered(self, device: dict) -> Optional[dict]:
        for candidate in self._discovered.values():
            if self._same_device(device, candidate):
                return candidate
        return None

    def _refresh_target_ips(self, devices: List[dict]) -> bool:
        """Discover once and move stale targets to their new address."""
        if not self.auto_discover or not devices:
            return False
        if (not self._discovered
                or time.monotonic() - self._last_discovery_at > 2.0):
            self._discover()
        changed = False
        for device in devices:
            match = self._match_discovered(device)
            if not match or match.get("ip") == device.get("ip"):
                continue
            old_ip = device.get("ip")
            device["ip"] = match["ip"]
            device["online"] = True
            for key in ("mac", "module", "type"):
                if not device.get(key) and match.get(key):
                    device[key] = match[key]
            for configured in self._configured:
                if configured is device:
                    continue
                if (configured.get("ip") == old_ip
                        or self._same_device(configured, device)):
                    configured["ip"] = match["ip"]
            print(
                f"[Wiz] {device.get('name') or 'device'} moved "
                f"{old_ip} -> {match['ip']}",
                flush=True,
            )
            changed = True
        return changed

    # ------------------------------------------------------------------
    # Device lookup / target resolution
    # ------------------------------------------------------------------

    def _known_devices(self) -> List[dict]:
        devices: List[dict] = []
        used_ips = set()
        for configured in self._configured:
            device = dict(configured)
            discovered = self._discovered.get(device["ip"], {})
            if not discovered:
                moved = self._match_discovered(device)
                if moved:
                    device["ip"] = moved["ip"]
                    discovered = moved
            for key in ("mac", "module", "type", "pilot", "last_seen"):
                if not device.get(key) and discovered.get(key):
                    device[key] = discovered[key]
            if discovered:
                device["online"] = True
            devices.append(device)
            used_ips.add(device["ip"])
        for ip, discovered in self._discovered.items():
            if ip in used_ips:
                continue
            device = dict(discovered)
            device.setdefault("name", self._default_name(ip))
            device.setdefault("type", "device")
            device["configured"] = False
            devices.append(device)
        devices.sort(key=lambda item: str(item.get("name", "")).lower())
        return devices

    def _ensure_devices(self) -> List[dict]:
        if not self._configured and not self._discovered and self.auto_discover:
            self._discover()
        return self._known_devices()

    @staticmethod
    def _arg(args: dict, *names):
        for name in names:
            value = (args or {}).get(name)
            if value is not None and str(value).strip() != "":
                return value
        return None

    @staticmethod
    def _looks_like_ip(value) -> bool:
        try:
            ipaddress.ip_address(str(value).strip())
            return True
        except ValueError:
            return False

    def _resolve_targets(self, args: dict) -> Tuple[List[dict], Optional[str]]:
        args = args if isinstance(args, dict) else {}
        target = self._arg(
            args, "device", "device_name", "name", "target", "ip", "host", "room")
        target = str(target).strip() if target is not None else ""
        if not target:
            target = self.default_device

        devices = self._ensure_devices()

        if target.lower() in ("all", "*", "everything"):
            if not devices:
                return [], self._no_devices_message()
            return devices, None

        if not target:
            if len(devices) == 1:
                return [devices[0]], None
            if not devices:
                return [], self._no_devices_message()
            names = ", ".join(str(item.get("name", "?")) for item in devices[:8])
            return [], (
                "Specify a WiZ device by name or IP. Known devices: " + names)

        if self._looks_like_ip(target):
            ip = self._valid_ip(target)
            if not ip:
                return [], f"Refusing non-LAN WiZ address: {target}"
            for device in devices:
                if device.get("ip") == ip:
                    return [device], None
            return [{
                "name": f"WiZ {ip}",
                "ip": ip,
                "type": "device",
                "mac": "",
                "module": "",
                "configured": False,
                "online": None,
            }], None

        needle = _norm_name(target)
        scored = []
        for device in devices:
            name = _norm_name(device.get("name"))
            ip = str(device.get("ip", "")).lower()
            mac = str(device.get("mac", "")).lower()
            score = 0
            if needle == name or needle == ip:
                score = 100
            elif needle and needle in name:
                score = 80
            elif name and name in needle:
                score = 70
            elif needle and needle in mac:
                score = 50
            if score:
                scored.append((score, device))

        if not scored:
            # The device may have just come online with a name that was not
            # in the cache yet. Try one fresh discovery before giving up.
            if self.auto_discover and not self._discovered:
                self._discover()
                devices = self._known_devices()
                for device in devices:
                    name = _norm_name(device.get("name"))
                    ip = str(device.get("ip", "")).lower()
                    if needle and (needle in name or needle == ip):
                        scored.append((80, device))
            if not scored:
                names = ", ".join(str(item.get("name", "?")) for item in devices[:8])
                return [], (
                    f"No WiZ device matched {target!r}. "
                    f"Known devices: {names or 'none'}. Call WizPlugin.discover "
                    "or add the device's IP in plugin settings.")
        scored.sort(key=lambda item: (-item[0], str(item[1].get("name", "")).lower()))
        best_score = scored[0][0]
        best = [item[1] for item in scored if item[0] == best_score]
        if len(best) > 1:
            names = ", ".join(str(item.get("name", "?")) for item in best)
            return [], (
                f"{target!r} matches more than one WiZ device ({names}); "
                "use the exact name or IP.")
        return [scored[0][1]], None

    def _no_devices_message(self) -> str:
        return (
            "No WiZ devices are configured or discovered. Call WizPlugin.discover "
            "or add device IPs under WizPlugin.config.devices in "
            "plugins/plugin_config.json.")

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def execute(self, command: str, args: dict) -> dict:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if cmd in ("scan", "find"):
            cmd = "discover"
        elif cmd in ("devices", "list"):
            cmd = "list_devices"
        elif cmd in ("get_state", "state"):
            cmd = "status"
        elif cmd in ("on", "power_on"):
            cmd = "turn_on"
        elif cmd in ("off", "power_off"):
            cmd = "turn_off"
        elif cmd in ("dim", "brightness"):
            cmd = "set_brightness"
        elif cmd in ("color", "colour"):
            cmd = "set_color"
        elif cmd in ("temperature", "white", "set_white"):
            cmd = "set_temp"

        handler = {
            "discover": self._cmd_discover,
            "list_devices": self._cmd_list_devices,
            "status": self._cmd_status,
            "turn_on": self._cmd_turn_on,
            "turn_off": self._cmd_turn_off,
            "toggle": self._cmd_toggle,
            "set_brightness": self._cmd_set_brightness,
            "set_color": self._cmd_set_color,
            "set_temp": self._cmd_set_temp,
            "set_scene": self._cmd_set_scene,
        }.get(cmd)
        if handler is None:
            return {
                "ok": False,
                "error": (
                    f"Unknown WizPlugin command {command!r}. Available: "
                    + ", ".join(self.get_commands())),
            }
        try:
            return handler(args) or {"ok": False, "error": "No result"}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _cmd_discover(self, args: dict) -> dict:
        result = self._discover()
        if result.get("ok"):
            self.notify_status(f"WiZ: {result.get('count', 0)} device(s)")
        return result

    def _cmd_list_devices(self, args: dict) -> dict:
        if bool(args.get("refresh", False)):
            fresh = self._discover()
            if not fresh.get("ok"):
                return fresh
        elif not self._configured and not self._discovered:
            self._discover()
        devices = self._known_devices()
        if bool(args.get("with_state", False)):
            for device in devices:
                response = self._udp_call(device["ip"], "getPilot")
                if not response.get("ok") and self._refresh_target_ips([device]):
                    response = self._udp_call(device["ip"], "getPilot")
                if response.get("ok"):
                    self._cache_pilot(device, response.get("result", {}))
        return {
            "ok": True,
            "count": len(devices),
            "devices": devices,
            "warnings": self._warnings,
        }

    def _cmd_status(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        results = []
        for device in targets:
            response = self._udp_call(device["ip"], "getPilot")
            if not response.get("ok") and self._refresh_target_ips([device]):
                response = self._udp_call(device["ip"], "getPilot")
            if not response.get("ok"):
                results.append({
                    "ok": False,
                    "device": device.get("name"),
                    "ip": device["ip"],
                    "error": response.get("error", "WiZ request failed"),
                })
                continue
            pilot = response.get("result", {})
            self._cache_pilot(device, pilot)
            results.append({
                "ok": True,
                "device": device.get("name"),
                "ip": device["ip"],
                "state": self._format_state(pilot),
            })
        if not results:
            return {"ok": False, "error": "No WiZ devices matched"}
        if len(results) == 1:
            return results[0]
        return {
            "ok": all(item.get("ok") for item in results),
            "count": len(results),
            "results": results,
        }

    @staticmethod
    def _format_state(pilot: dict) -> dict:
        pilot = pilot if isinstance(pilot, dict) else {}
        state = {"on": bool(pilot.get("state", False))}
        if "dimming" in pilot:
            state["brightness"] = pilot.get("dimming")
        if "temp" in pilot:
            state["temp"] = pilot.get("temp")
        if any(key in pilot for key in ("r", "g", "b")):
            state["color"] = {
                "r": pilot.get("r", 0),
                "g": pilot.get("g", 0),
                "b": pilot.get("b", 0),
            }
        if "sceneId" in pilot:
            state["scene_id"] = pilot.get("sceneId")
            state["scene"] = SCENE_NAMES.get(pilot.get("sceneId"))
        if "speed" in pilot:
            state["speed"] = pilot.get("speed")
        state["pilot"] = pilot
        return state

    def _cmd_turn_on(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        params = {"state": True}
        pct = self._percent(args)
        if pct is not None:
            params["dimming"] = max(MIN_DIMMING, pct)
        temp = self._arg(args, "kelvin", "temp", "temperature")
        if temp is not None:
            temp, error = self._kelvin(temp)
            if error:
                return {"ok": False, "error": error}
            params["temp"] = temp
        color = self._arg(args, "color", "colour", "color_name", "rgb",
                          "rgb_color", "rgb_value")
        if color is not None:
            parsed = self._parse_color(color)
            if parsed is None:
                return {"ok": False, "error": self._color_error()}
            params.pop("temp", None)
            params.update({"r": parsed[0], "g": parsed[1], "b": parsed[2]})
        stopped = self._stop_effects() if (temp is not None or color is not None) else []
        result = self._send_to_targets(targets, params)
        if stopped and isinstance(result, dict):
            result["stopped_effects"] = stopped
        return result

    def _cmd_turn_off(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        return self._send_to_targets(targets, {"state": False})

    def _cmd_toggle(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        results = []
        for device in targets:
            current = self._udp_call(device["ip"], "getPilot")
            if not current.get("ok") and self._refresh_target_ips([device]):
                current = self._udp_call(device["ip"], "getPilot")
            if not current.get("ok"):
                results.append({
                    "ok": False,
                    "device": device.get("name"),
                    "ip": device["ip"],
                    "error": current.get("error", "Could not read device state"),
                })
                continue
            pilot = current.get("result", {})
            if "state" not in pilot:
                results.append({
                    "ok": False,
                    "device": device.get("name"),
                    "ip": device["ip"],
                    "error": "Device did not report an on/off state",
                })
                continue
            new_state = not bool(pilot.get("state"))
            sent = self._send_to_targets([device], {"state": new_state})
            if sent.get("ok"):
                sent["was_on"] = bool(pilot.get("state"))
            results.append(sent)
        if len(results) == 1:
            return results[0]
        return {
            "ok": all(item.get("ok") for item in results),
            "count": len(results),
            "results": results,
        }

    def _cmd_set_brightness(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        pct = self._percent(args)
        if pct is None:
            return {
                "ok": False,
                "error": "percent (0-100) is required for set_brightness",
            }
        if pct == 0:
            return self._send_to_targets(targets, {"state": False})
        return self._send_to_targets(
            targets, {"state": True, "dimming": max(MIN_DIMMING, pct)})

    def _cmd_set_color(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}

        color = self._arg(args, "color", "colour", "color_name", "rgb",
                          "rgb_color", "rgb_value")
        if color is not None:
            parsed = self._parse_color(color)
        else:
            try:
                parsed = (
                    max(0, min(255, int(args.get("r")))),
                    max(0, min(255, int(args.get("g")))),
                    max(0, min(255, int(args.get("b")))),
                )
            except (TypeError, ValueError):
                parsed = None
        if parsed is None:
            return {"ok": False, "error": self._color_error()}

        params = {"state": True, "r": parsed[0], "g": parsed[1], "b": parsed[2]}
        pct = self._percent(args)
        if pct is not None:
            params["dimming"] = max(MIN_DIMMING, pct)
        stopped = self._stop_effects()
        result = self._send_to_targets(targets, params)
        if stopped and isinstance(result, dict):
            result["stopped_effects"] = stopped
        return result

    def _stop_effects(self) -> List[str]:
        """Stop running colour effects so a direct colour stays put."""
        manager = getattr(self._app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return []
        stopped: List[str] = []
        for name in self.COLOUR_EFFECTS:
            plugin = manager.get_plugin(name)
            if plugin is None or plugin is self:
                continue
            try:
                status = plugin.execute("status", {})
                if not (isinstance(status, dict) and status.get("running")):
                    continue
                plugin.execute("stop", {})
                stopped.append(name)
                print(
                    f"[Wiz] stopped {name} so the direct colour stays put",
                    flush=True,
                )
            except Exception as exc:
                print(f"[Wiz] could not stop {name}: {exc}", flush=True)
        return stopped

    def _cmd_set_temp(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        temp, error = self._kelvin(
            self._arg(args, "kelvin", "temp", "temperature"))
        if error:
            return {"ok": False, "error": error}
        params = {"state": True, "temp": temp}
        pct = self._percent(args)
        if pct is not None:
            params["dimming"] = max(MIN_DIMMING, pct)
        stopped = self._stop_effects()
        result = self._send_to_targets(targets, params)
        if stopped and isinstance(result, dict):
            result["stopped_effects"] = stopped
        return result

    def _cmd_set_scene(self, args: dict) -> dict:
        targets, error = self._resolve_targets(args)
        if error:
            return {"ok": False, "error": error}
        value = self._arg(args, "scene_id", "scene", "name", "effect")
        if value is None:
            return {"ok": False, "error": "scene_id or scene name is required"}
        key = _norm_name(value)
        if key in SCENE_IDS:
            scene_id = SCENE_IDS[key]
        elif str(value).strip().isdigit() and int(value) in SCENE_NAMES:
            scene_id = int(value)
        else:
            return {
                "ok": False,
                "error": (
                    f"Unknown WiZ scene {value!r}. Known scenes: "
                    + ", ".join(f"{sid} {name}" for sid, name in SCENE_NAMES.items())),
            }
        params = {"state": True, "sceneId": scene_id}
        speed = self._arg(args, "speed")
        if speed is not None:
            try:
                params["speed"] = max(10, min(200, int(speed)))
            except (TypeError, ValueError):
                return {"ok": False, "error": "speed must be 10-200"}
        pct = self._percent(args)
        if pct is not None:
            params["dimming"] = max(MIN_DIMMING, pct)
        stopped = self._stop_effects()
        result = self._send_to_targets(targets, params)
        if stopped and isinstance(result, dict):
            result["stopped_effects"] = stopped
        return result

    # ------------------------------------------------------------------
    # Small parsing helpers
    # ------------------------------------------------------------------

    def _percent(self, args: dict) -> Optional[int]:
        value = self._arg(args, "percent", "brightness", "dimming", "level")
        if value is None:
            return None
        try:
            return max(0, min(100, int(float(str(value).strip().rstrip("%")))))
        except (TypeError, ValueError):
            return None

    def _kelvin(self, value) -> Tuple[Optional[int], Optional[str]]:
        if value is None:
            return None, "kelvin (2200-6500) is required"
        try:
            temp = int(float(str(value).strip().lower().rstrip("k")))
        except (TypeError, ValueError):
            return None, "kelvin must be a number between 2200 and 6500"
        if not 1000 <= temp <= 10000:
            return None, "kelvin must be a number between 2200 and 6500"
        return max(self._min_temp, min(self._max_temp, temp)), None

    @staticmethod
    def _color_error() -> str:
        return (
            "color must be a named colour, #RRGGBB, an [r, g, b] list, "
            "or separate r/g/b values 0-255")

    def _parse_color(self, value) -> Optional[Tuple[int, int, int]]:
        if isinstance(value, (list, tuple)) and len(value) >= 3:
            try:
                return tuple(max(0, min(255, int(v))) for v in value[:3])
            except (TypeError, ValueError):
                return None
        if isinstance(value, dict):
            try:
                return (
                    max(0, min(255, int(value.get("r", 255)))),
                    max(0, min(255, int(value.get("g", 255)))),
                    max(0, min(255, int(value.get("b", 255)))),
                )
            except (TypeError, ValueError):
                return None
        if not isinstance(value, str):
            return None

        text = value.strip().lower()
        if not text:
            return None
        named = NAMED_COLORS.get(_norm_name(text))
        if named:
            return named

        text = text.strip("[]()")
        if text.startswith("#"):
            text = text[1:]
        if len(text) == 3 and all(ch in "0123456789abcdef" for ch in text):
            text = "".join(ch * 2 for ch in text)
        if len(text) == 6 and all(ch in "0123456789abcdef" for ch in text):
            try:
                return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
            except ValueError:
                return None
        if "," in text:
            try:
                parts = [int(part.strip()) for part in text.split(",")]
                if len(parts) >= 3:
                    return tuple(max(0, min(255, part)) for part in parts[:3])
            except ValueError:
                return None
        return None


if __name__ == "__main__":  # smoke test
    plugin = WizPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
