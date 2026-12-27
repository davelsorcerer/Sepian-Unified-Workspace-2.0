#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wiz_helper.py - let Sepian control the WiZ lights at another house.

Run this on a device that is on the same local network as the WiZ bulbs
there (a PC, a Raspberry Pi, or an Android phone with Termux):

    python wiz_helper.py --server https://your-sepian-address \
        --house cabin --token THE_HOUSE_TOKEN

Get the house id, the token, and this script from the web page:
System/Account -> "Houses and accounts..." (it asks for the owner password).

The helper uses only the Python standard library. It polls Sepian, finds
WiZ bulbs on its own local network, and sends the WiZ UDP commands Sepian
queues for its house. No VPN or port forwarding is needed: the helper makes
outgoing HTTPS requests only. Another house cannot use this helper's token.

Security notes:
  * The token is a secret. Prefer the SEPIAN_LIGHTS_TOKEN environment
    variable if other people can see your command line.
  * Only private LAN IPv4 addresses and packets up to 4 KB are sent.
"""

import argparse
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request

WIZ_PORT = 38899
POLL_TIMEOUT = 45
REPLY_TIMEOUT = 15
MAX_PACKET = 4096


def valid_lan_ip(value):
    try:
        addr = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return ""
    if addr.version != 4:
        return ""
    if not (addr.is_private or addr.is_link_local):
        return ""
    return str(addr)


def device_type(module):
    text = str(module or "").lower()
    if any(token in text for token in ("socket", "plug", "sw1", "switch")):
        return "plug"
    if "fan" in text:
        return "fan"
    if any(token in text for token in ("rgb", "tw", "dw", "cw", "ww", "bulb")):
        return "light"
    return "device"


def default_name(ip, module="", mac=""):
    kind = device_type(module)
    suffix = re.sub(r"[^0-9a-zA-Z]", "", str(mac or ""))[-4:]
    if not suffix:
        suffix = str(ip).rsplit(".", 1)[-1]
    label = {"plug": "plug", "fan": "fan"}.get(kind, "light")
    return "WiZ %s %s" % (label, suffix)


def local_ip():
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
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


def broadcast_targets():
    targets = ["255.255.255.255"]
    ip = local_ip()
    if ip:
        try:
            broadcast = str(ipaddress.ip_network(
                "%s/24" % ip, strict=False).broadcast_address)
            if broadcast not in targets:
                targets.append(broadcast)
        except ValueError:
            pass
    return targets


def discover_devices(timeout=1.5, port=WIZ_PORT):
    """Broadcast WiZ probes on this LAN and return the bulbs that answer."""
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", 0))
        sock.settimeout(0.25)
    except OSError as exc:
        if sock is not None:
            sock.close()
        print("[helper] could not open a discovery socket: %s" % exc,
              flush=True)
        return []

    targets = broadcast_targets()
    payloads = [
        json.dumps({"method": "getSystemConfig", "params": {}}).encode("utf-8"),
        json.dumps({"method": "getPilot", "params": {}}).encode("utf-8"),
    ]
    found = {}
    try:
        for _attempt in range(2):
            for target in targets:
                for payload in payloads:
                    try:
                        sock.sendto(payload, (target, int(port)))
                    except OSError:
                        pass
        deadline = time.monotonic() + max(0.3, float(timeout))
        while time.monotonic() < deadline:
            try:
                data, address = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                packet = json.loads(data.decode("utf-8", "replace"))
            except (ValueError, UnicodeError):
                continue
            if not isinstance(packet, dict):
                continue
            result = packet.get("result")
            if not isinstance(result, dict):
                continue
            ip = valid_lan_ip(address[0])
            if not ip:
                continue
            entry = found.setdefault(ip, {
                "name": "", "ip": ip, "type": "device",
                "mac": "", "module": "",
            })
            mac = str(result.get("mac") or "").strip().lower()
            module = str(result.get("moduleName") or result.get("module")
                         or "").strip()
            if mac:
                entry["mac"] = mac[:32]
            if module:
                entry["module"] = module[:64]
                entry["type"] = device_type(module)
            if not entry.get("name"):
                entry["name"] = default_name(
                    ip, entry.get("module") or "",
                    entry.get("mac") or "")
    finally:
        sock.close()
    return sorted(found.values(),
                  key=lambda item: (item["name"].lower(), item["ip"]))


def send_packets(port, packets):
    """Send a batch of WiZ UDP packets on this helper's local network."""
    try:
        port = int(port or WIZ_PORT)
    except (TypeError, ValueError):
        port = WIZ_PORT
    if not (1 <= port <= 65535):
        port = WIZ_PORT
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for item in packets or []:
            if not isinstance(item, dict):
                continue
            ip = valid_lan_ip(item.get("ip"))
            if not ip:
                continue
            text = str(item.get("data") or "")
            if not text or len(text.encode("utf-8", "replace")) > MAX_PACKET:
                continue
            try:
                sock.sendto(text.encode("utf-8", "replace"), (ip, port))
            except OSError as exc:
                print("[helper] send to %s failed: %s" % (ip, exc),
                      flush=True)
    except OSError as exc:
        print("[helper] could not open a UDP socket: %s" % exc, flush=True)
    finally:
        if sock is not None:
            sock.close()


def post_json(url, payload, timeout):
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Sepian-WiZ-Helper/1",
        })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            try:
                return response.status, json.loads(body)
            except ValueError:
                return response.status, {"ok": False,
                                         "error": "Server sent no JSON."}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"ok": False, "error": body[:200]}


def run_helper(server, house, token, port=WIZ_PORT, discover_timeout=1.5):
    server = str(server or "").rstrip("/")
    house = str(house or "").strip()
    token = str(token or "").strip()
    if not server or not house or not token:
        print("The --server, --house and --token values are all needed.")
        return 2

    devices = None
    discovered = False
    backoff = 2.0
    print("[helper] house %r -> %s" % (house, server), flush=True)

    while True:
        try:
            if not discovered:
                devices = discover_devices(discover_timeout, port)
                discovered = True
                print("[helper] found %d WiZ device(s) on this network"
                      % len(devices), flush=True)

            body = {"house": house, "token": token}
            if devices is not None:
                body["devices"] = devices
            status, data = post_json(
                server + "/api/lights/helper/poll", body, POLL_TIMEOUT)
            if status in (401, 403):
                print("[helper] the server refused this house or token: %s"
                      % (data.get("error") if isinstance(data, dict) else ""),
                      flush=True)
                return 2
            if status != 200 or not isinstance(data, dict) or not data.get("ok"):
                raise RuntimeError(
                    (data.get("error") if isinstance(data, dict) else "")
                    or ("HTTP %s" % status))
            backoff = 2.0
            for cmd in data.get("commands") or []:
                if not isinstance(cmd, dict):
                    continue
                kind = cmd.get("type")
                if kind == "send":
                    send_packets(cmd.get("port", port),
                                 cmd.get("packets") or [])
                elif kind == "discover":
                    devices = discover_devices(discover_timeout, port)
                    print("[helper] found %d WiZ device(s) on this network"
                          % len(devices), flush=True)
                    post_json(
                        server + "/api/lights/helper/reply",
                        {"house": house, "token": token,
                         "id": cmd.get("id"), "ok": True,
                         "devices": devices},
                        REPLY_TIMEOUT)
                elif kind == "ping":
                    post_json(
                        server + "/api/lights/helper/reply",
                        {"house": house, "token": token,
                         "id": cmd.get("id"), "ok": True},
                        REPLY_TIMEOUT)
        except KeyboardInterrupt:
            print("\n[helper] stopped", flush=True)
            return 0
        except Exception as exc:
            print("[helper] %s; retrying in %.0fs"
                  % (exc, backoff), flush=True)
            try:
                time.sleep(backoff)
            except KeyboardInterrupt:
                print("\n[helper] stopped", flush=True)
                return 0
            backoff = min(10.0, backoff * 1.5)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Connect this device's WiZ lights to a Sepian house.")
    parser.add_argument(
        "--server", required=True,
        help="Sepian web address, for example https://example.com")
    parser.add_argument(
        "--house", required=True, help="House id shown on the houses page")
    parser.add_argument(
        "--token", default=os.environ.get("SEPIAN_LIGHTS_TOKEN", ""),
        help="House helper token (or set SEPIAN_LIGHTS_TOKEN)")
    parser.add_argument(
        "--port", type=int, default=WIZ_PORT,
        help="WiZ UDP port (default %d)" % WIZ_PORT)
    parser.add_argument(
        "--discover-timeout", type=float, default=1.5,
        help="Seconds to listen for WiZ discovery replies (default 1.5)")
    args = parser.parse_args(argv)
    return run_helper(args.server, args.house, args.token,
                      args.port, args.discover_timeout)


if __name__ == "__main__":
    sys.exit(main())
