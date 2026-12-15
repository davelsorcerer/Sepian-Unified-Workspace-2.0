#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rainbow_lights.py - walk the rainbow around the WiZ lights.

Every interval seconds (three by default) exactly ONE light moves on to its
next colour of the rainbow - red, orange, yellow, green, blue, indigo,
violet, then back to red - while the other lights hold the colour they are
on. The change therefore travels from bulb to bulb instead of the whole
room changing at once.

It speaks WiZ's local UDP protocol directly (port 38899, method
"setPilot"), so it needs no cloud account, no Home Assistant and no
third-party package - just Python 3 and the lights on the same LAN.

Usage
-----
    ./rainbow_lights.py                     # the 5 configured lights, 3s
    ./rainbow_lights.py --interval 5        # slower
    ./rainbow_lights.py --device 10.0.0.13  # one bulb (repeatable)
    ./rainbow_lights.py --cycles 5          # five single-light changes
    ./rainbow_lights.py --mode all          # every bulb changes together
    ./rainbow_lights.py --brightness 60     # dimmer
    ./rainbow_lights.py --list              # show the colours and lights
    ./rainbow_lights.py --dry-run           # print without touching them

Devices come from --device flags, else from plugins/plugin_config.json
(WizPlugin.config.devices), else from a broadcast discovery on the LAN.
The walk follows WizRainbowPlugin.config.order (041a, 7cca, d052, e08d,
a61e) when it is set; --order overrides it.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
from typing import Dict, List, Tuple

WIZ_PORT = 38899
DEFAULT_INTERVAL_S = 3.0

# red, orange, yellow, green, blue, indigo, violet
RAINBOW: List[Tuple[str, Tuple[int, int, int]]] = [
    ("red", (255, 0, 0)),
    ("orange", (255, 127, 0)),
    ("yellow", (255, 255, 0)),
    ("green", (0, 255, 0)),
    ("blue", (0, 0, 255)),
    ("indigo", (75, 0, 130)),
    ("violet", (148, 0, 211)),
]

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "plugins", "plugin_config.json")


def devices_from_config(path: str = CONFIG_PATH) -> List[Dict[str, str]]:
    """Read the bulbs WizPlugin already knows about."""
    try:
        with open(path, encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError):
        return []
    entries = ((config.get("WizPlugin") or {}).get("config") or {}).get("devices") or []
    devices: List[Dict[str, str]] = []
    if isinstance(entries, dict):
        entries = [{"name": name, "ip": ip} for name, ip in entries.items()]
    for entry in entries:
        if isinstance(entry, str):
            entry = {"ip": entry}
        if not isinstance(entry, dict):
            continue
        ip = str(entry.get("ip") or entry.get("host") or "").strip()
        if not ip:
            continue
        if str(entry.get("type") or "light").strip().lower() != "light":
            continue
        devices.append({"name": str(entry.get("name") or ip).strip(), "ip": ip})
    return devices


def order_from_config(path: str = CONFIG_PATH) -> List[str]:
    """The rotation order, as bulb names or IPs."""
    try:
        with open(path, encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError):
        return []
    order = ((config.get("WizRainbowPlugin") or {}).get("config") or {}).get("order") or []
    if isinstance(order, str):
        order = order.replace(",", " ").split()
    return [str(key).strip() for key in order if str(key).strip()]


def apply_order(devices: List[Dict[str, str]], keys: List[str]) -> List[Dict[str, str]]:
    """Sort bulbs into the given order, matching on name or IP."""
    keys = [str(key).strip().lower() for key in keys or [] if str(key).strip()]
    if not keys:
        return devices

    def rank(device: Dict[str, str]) -> int:
        ip = str(device.get("ip") or "").lower()
        name = str(device.get("name") or "").lower()
        for position, key in enumerate(keys):
            if key == ip or key in name:
                return position
        return len(keys)

    return sorted(devices, key=rank)


def discover(timeout: float = 3.0) -> List[Dict[str, str]]:
    """Broadcast a WiZ probe and collect every bulb that answers."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", 0))
    sock.settimeout(0.25)
    found: Dict[str, Dict[str, str]] = {}
    try:
        for payload in ("getSystemConfig", "getPilot"):
            packet = json.dumps({"method": payload, "params": {}}).encode()
            try:
                sock.sendto(packet, ("255.255.255.255", WIZ_PORT))
            except OSError:
                pass
        deadline = time.monotonic() + max(0.5, timeout)
        while time.monotonic() < deadline:
            try:
                data, address = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                reply = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(reply, dict) or not isinstance(reply.get("result"), dict):
                continue
            ip = address[0]
            module = str(reply["result"].get("moduleName") or "")
            found[ip] = {"name": f"WiZ {ip} ({module})" if module else f"WiZ {ip}", "ip": ip}
    finally:
        sock.close()
    return sorted(found.values(), key=lambda item: item["ip"])


def set_colour(devices: List[Dict[str, str]], rgb: Tuple[int, int, int],
               brightness: int = 100, dry_run: bool = False,
               sock: socket.socket | None = None) -> int:
    """Send one colour to the given devices; returns packets sent."""
    if dry_run:
        return 0
    params = {"state": True, "r": rgb[0], "g": rgb[1], "b": rgb[2],
              "dimming": max(10, min(100, brightness))}
    packet = json.dumps({"method": "setPilot", "params": params}).encode("utf-8")
    own_socket = sock is None
    if sock is None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
    sent = 0
    try:
        for device in devices:
            try:
                sock.sendto(packet, (device["ip"], WIZ_PORT))
                sent += 1
            except OSError as exc:
                print(f"  ! {device['ip']}: {exc}", file=sys.stderr, flush=True)
    finally:
        if own_socket:
            sock.close()
    return sent


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Walk the rainbow around the WiZ lights, one bulb at a time.")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S,
                        help="seconds between single-light changes (default 3)")
    parser.add_argument("--brightness", type=int, default=100,
                        help="brightness 10-100 (default 100)")
    parser.add_argument("--mode", choices=("chase", "all"), default="chase",
                        help="chase = one bulb at a time (default); "
                             "all = every bulb changes together")
    parser.add_argument("--device", action="append", default=[],
                        metavar="IP", help="bulb IP; repeat for several")
    parser.add_argument("--cycles", type=int, default=0,
                        help="single-light changes before stopping (0 = forever)")
    parser.add_argument("--start", type=int, default=0,
                        help="index in the rainbow to begin at (0 = red)")
    parser.add_argument("--order", default="",
                        help="comma-separated bulb names/IPs in rotation order "
                             "(default: WizRainbowPlugin.config.order)")
    parser.add_argument("--config", default=CONFIG_PATH,
                        help="plugin_config.json to read the bulbs from")
    parser.add_argument("--discover", action="store_true",
                        help="find bulbs by broadcast instead of the config")
    parser.add_argument("--list", action="store_true",
                        help="list the colours and lights, then exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="print each step without sending anything")
    args = parser.parse_args(argv)

    names = ", ".join(f"{position + 1}.{name}"
                      for position, (name, _rgb) in enumerate(RAINBOW))

    if args.device:
        devices = [{"name": ip, "ip": ip} for ip in args.device]
    elif args.discover:
        print("Discovering WiZ bulbs on the LAN...", flush=True)
        devices = discover()
    else:
        devices = devices_from_config(args.config)

    order_keys = [key for key in args.order.replace(",", " ").split() if key]
    if not order_keys:
        order_keys = order_from_config(args.config)
    devices = apply_order(devices, order_keys)

    if args.list:
        print("Rainbow:", names)
        print("Mode:", args.mode,
              "(one bulb at a time)" if args.mode == "chase" else "(all together)")
        print("Interval:", f"{args.interval:g}s")
        print(f"Lights ({len(devices)}), in rotation order:")
        for position, device in enumerate(devices or [], 1):
            print(f"  {position}. {device['name']} at {device['ip']}")
        if not devices:
            print("  none found - pass --device <ip> or --discover")
        return 0

    if not devices:
        print("No WiZ lights found. Pass --device <ip> (repeatable), use "
              "--discover, or add them under WizPlugin in "
              f"{args.config}.", file=sys.stderr)
        return 1

    brightness = max(10, min(100, args.brightness))
    interval = max(0.2, args.interval)
    mode_note = ("one bulb changes at a time" if args.mode == "chase"
                 else "every bulb changes together")
    print(f"Rainbow over {len(devices)} light(s), {len(RAINBOW)} colours, "
          f"{mode_note}, every {interval:g}s at {brightness}% brightness"
          f"{' (dry run)' if args.dry_run else ''}.", flush=True)
    for device in devices:
        print(f"  {device['name']} ({device['ip']})", flush=True)

    start = args.start % len(RAINBOW)
    positions = [start] * len(devices)
    steps = 0
    cursor = 0
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        # Paint the starting colour on every bulb so the walk begins from
        # one known colour instead of whatever they held before.
        for index, device in enumerate(devices):
            set_colour([device], RAINBOW[positions[index]][1], brightness,
                       args.dry_run, sock=sock)
        print(f"  all lights set to {RAINBOW[start][0]}", flush=True)

        while True:
            stamp = time.strftime("%H:%M:%S")
            if args.mode == "all":
                position = (steps + start) % len(RAINBOW)
                position = (position + 1) % len(RAINBOW)
                name, rgb = RAINBOW[position]
                sent = set_colour(devices, rgb, brightness, args.dry_run, sock=sock)
                positions = [position] * len(devices)
                where = "dry run" if args.dry_run else f"{sent} light(s)"
                print(f"{stamp}  all lights -> {name:<6} rgb{rgb}  ({where})",
                      flush=True)
            else:
                cursor = cursor % len(devices)
                position = (positions[cursor] + 1) % len(RAINBOW)
                positions[cursor] = position
                name, rgb = RAINBOW[position]
                device = devices[cursor]
                sent = set_colour([device], rgb, brightness, args.dry_run, sock=sock)
                where = "dry run" if args.dry_run else ("sent" if sent else "no reply")
                print(f"{stamp}  bulb {cursor + 1}/{len(devices)} "
                      f"{device['name']:<16} -> {name:<6} rgb{rgb}  ({where})",
                      flush=True)
                cursor += 1
            steps += 1
            if args.cycles and steps >= args.cycles:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        print(f"\nStopped after {steps} change(s).", flush=True)
        return 0
    finally:
        sock.close()
    print(f"Finished after {steps} change(s).", flush=True)
    for index, device in enumerate(devices):
        print(f"  {device['name']}: {RAINBOW[positions[index]][0]}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
