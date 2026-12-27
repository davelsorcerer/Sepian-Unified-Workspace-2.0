"""Tests for the beat-detecting WiZ light plugin.

No audio device, network or running app: the detector is fed synthetic
frames, and the UDP socket is replaced with a recorder so the packet
shape is checked without touching real bulbs.

Run:  ./venv/bin/python tests/test_beat_lights_plugin.py
"""
import json
import os
import sys
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plugins.homo_beat_lights_plugin import BeatDetector, HomoBeatLightsPlugin


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label +
          (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        raise SystemExit(1)


class FakeWiz:
    port = 38899

    def _resolve_targets(self, args):
        return ([{"name": "WiZ light 041a", "ip": "10.0.0.13", "type": "light"},
                 {"name": "WiZ light 7cca", "ip": "10.0.0.219", "type": "light"}], None)


class FakeSocket:
    def __init__(self):
        self.packets = []

    def setblocking(self, _flag):
        pass

    def sendto(self, data, address):
        self.packets.append((json.loads(data.decode("utf-8")), address))

    def close(self):
        pass


print("Beat detector")

quiet = np.zeros(1024, dtype=np.float32)
loud = np.full(1024, 0.45, dtype=np.float32)
louder = np.full(1024, 0.9, dtype=np.float32)

det = BeatDetector(sensitivity=1.8, min_gap_ms=220, min_rms=0.01)
beats = [det.push(quiet, now=0.01 * i) for i in range(40)]
check(not any(beats), "silence produces no beats", sum(beats))

check(det.push(loud, now=0.5), "a sudden onset is a beat")
check(not det.push(louder, now=0.55),
      "a second onset inside the refractory gap is ignored")
check(det.push(loud, now=0.9), "the next onset after the gap is a beat")
check(det.beats == 2, "two beats total", det.beats)
check(det.bpm == 0, "BPM waits for enough beats", det.bpm)
check(det.push(loud, now=1.3), "a third onset is a beat")
check(abs(det.bpm - 150) <= 3,
      "0.4s-spaced beats read as ~150 BPM", det.bpm)

steady = BeatDetector(sensitivity=1.8, min_gap_ms=220, min_rms=0.01)
steady_beats = sum(steady.push(loud, now=0.1 * i) for i in range(30))
check(steady_beats == 0,
      "a steady loud tone is not a beat (no onset)", steady_beats)

print("Plugin")

plugin = HomoBeatLightsPlugin()
check(plugin.name == "HomoBeatLightsPlugin", "plugin name")
check(plugin.get_commands() == ["start", "stop", "status", "pulse", "set_mode",
                                "sample"],
      "command surface", plugin.get_commands())
check(plugin._rgb("#ff0000") == (255, 0, 0), "hex palette entry parses")
check(plugin._rgb("red") == (255, 0, 0), "named palette entry parses")
check(plugin._rgb("0, 128, 255") == (0, 128, 255), "rgb-string palette entry parses")

status = plugin.execute("status", {})
check(status["ok"] and status["running"] is False, "status works before start", status)

bad = plugin.execute("nonsense", {})
check(not bad["ok"] and "Unknown" in bad["error"], "unknown command is rejected", bad)

plugin._wiz = FakeWiz()
pulse = plugin.execute("pulse", {"dry_run": True})
check(pulse["ok"] and pulse["sent"] == 0, "dry-run pulse sends nothing", pulse)
check(pulse["devices"] == ["WiZ light 041a", "WiZ light 7cca"],
      "dry-run pulse resolves the lights", pulse)

sock = FakeSocket()
with mock.patch("plugins.homo_beat_lights_plugin.socket.socket",
                return_value=sock):
    live = plugin.execute("pulse", {"dry_run": False})

check(live["ok"] and live["sent"] == 2, "live pulse sends to both lights", live)
check(len(sock.packets) == 2, "one UDP packet per light", len(sock.packets))
method = sock.packets[0][0]
check(method.get("method") == "setPilot", "packet uses setPilot", method)
params = method.get("params", {})
check(params.get("state") is True and params.get("dimming") == 100,
      "packet turns the light on at full brightness", params)
check(all(key in params for key in ("r", "g", "b")),
      "packet carries an RGB colour", params)
check(sock.packets[0][1][1] == 38899, "packet goes to the WiZ UDP port",
      sock.packets[0][1])
check(sock.packets[0][0]["params"] != sock.packets[1][0]["params"],
      "the two lights get different palette steps")

bad_mode = plugin.execute("set_mode", {"mode": "disco"})
check(not bad_mode["ok"] and "Unknown mode" in bad_mode["error"],
      "unknown mode is rejected", bad_mode)

pulse_mode = plugin.execute("set_mode", {"mode": "pulse"})
check(pulse_mode["ok"] and pulse_mode["mode"] == "pulse",
      "pulse mode is selected", pulse_mode)
check(plugin.execute("status", {})["mode"] == "pulse", "status reports the mode")

sock2 = FakeSocket()
with mock.patch("plugins.homo_beat_lights_plugin.socket.socket",
                return_value=sock2):
    plugin._send_beat(0)
    plugin._send_beat(1)
first = sock2.packets[0][0]["params"]      # beat 0, light A
second = sock2.packets[2][0]["params"]     # beat 1, light A
check(first.get("state") is True, "pulse mode lights the first beat", first)
check(second.get("state") is False, "pulse mode kills the next beat", second)

back = plugin.execute("set_mode", {"mode": "colour"})
check(back["ok"] and back["mode"] == "colour", "colour mode is selected back", back)

stop = plugin.execute("stop", {})
check(stop["ok"] and stop["already_stopped"], "stop before start is harmless", stop)

print("\nALL PASS")
