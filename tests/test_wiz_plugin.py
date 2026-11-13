#!/usr/bin/env python3
"""Tests for the direct-to-device WiZ smart-home plugin.

The UDP transport and LAN discovery are faked, so these tests never send a
packet or need a real WiZ device. They cover config parsing, target matching,
power/brightness/color/temperature/scene packet shapes, and discovery merging.
"""

import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from plugins.wiz_plugin import WizPlugin, SCENE_IDS

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class FakeWiz(WizPlugin):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.discover_calls = 0
        self.pilot = {"state": False, "dimming": 50, "temp": 3000,
                      "r": 255, "g": 255, "b": 255}

    def _discover(self):
        self.discover_calls += 1
        return {"ok": True, "count": 0, "devices": []}

    def _udp_call(self, ip, method, params=None, timeout=None):
        self.calls.append((ip, method, dict(params or {})))
        if method == "getPilot":
            return {"ok": True, "result": dict(self.pilot)}
        if method == "setPilot":
            self.pilot.update(params or {})
            return {"ok": True, "result": {"success": True}}
        return {"ok": False, "error": f"unexpected method {method}"}


def last_set(p):
    for call in reversed(p.calls):
        if call[1] == "setPilot":
            return call
    return (None, None, {})


print("--- metadata and config ---")
p = FakeWiz()
check("description names WiZ", "wiz" in p.get_description().lower())
check("description says local/no HA",
      "local" in p.get_description().lower()
      and "home assistant" in p.get_description().lower())
check("all expected commands are exposed",
      {"discover", "list_devices", "status", "turn_on", "turn_off",
       "toggle", "set_brightness", "set_color", "set_temp",
       "set_scene"}.issubset(set(p.get_commands())))

p.set_config({
    "devices": [
        {"name": "Living room lamp", "ip": "10.0.0.50", "type": "light"},
        {"name": "Desk plug", "ip": "10.0.0.51", "type": "plug"},
    ],
    "default_device": "Desk plug",
})
check("list config parsed both devices", len(p._known_devices()) == 2)
check("configured device has configured flag",
      all(d.get("configured") for d in p._known_devices()))

p.set_config({"devices": {"Bedroom lamp": "10.0.0.52"}})
check("name -> IP mapping is accepted",
      p._known_devices()[0]["name"] == "Bedroom lamp"
      and p._known_devices()[0]["ip"] == "10.0.0.52")

p.set_config({"devices": [{"name": "Bad", "ip": "example.com"}]})
check("hostnames/non-LAN entries are rejected",
      not p._known_devices() and any("invalid" in w.lower()
                                     for w in p._warnings))

print("\n--- target matching ---")
p = FakeWiz()
p.set_config({"devices": [
    {"name": "Living room lamp", "ip": "10.0.0.50"},
    {"name": "Desk plug", "ip": "10.0.0.51"},
]})
p.auto_discover = False
res = p.execute("turn_on", {"device": "living room lamp"})
check("turn_on returns ok", res.get("ok") is True, str(res))
ip, method, params = last_set(p)
check("name matching uses the right IP", ip == "10.0.0.50", ip)
check("turn_on sends state=true", params.get("state") is True, str(params))

res = p.execute("turn_on", {"ip": "10.0.0.51"})
check("manual IP targeting works", res.get("ok") is True, str(res))
check("manual IP reaches that device", last_set(p)[0] == "10.0.0.51")

res = p.execute("turn_on", {"device": "all"})
check("all targets both configured devices", res.get("count") == 2, str(res))

res = p.execute("turn_on", {"device": "not a real lamp"})
check("unknown target fails clearly",
      res.get("ok") is False and "Known devices" in res.get("error", ""),
      str(res))

print("\n--- power and brightness ---")
p = FakeWiz()
p.set_config({"devices": [{"name": "Lamp", "ip": "10.0.0.50"}]})
p.execute("set_brightness", {"device": "Lamp", "percent": 40})
check("brightness sends state=true and dimming=40",
      last_set(p)[2] == {"state": True, "dimming": 40}, str(last_set(p)))
p.execute("set_brightness", {"device": "Lamp", "percent": 0})
check("zero brightness turns the device off",
      last_set(p)[2] == {"state": False}, str(last_set(p)))

p.execute("turn_off", {"device": "Lamp"})
check("turn_off sends state=false",
      last_set(p)[2] == {"state": False}, str(last_set(p)))

p.pilot = {"state": False}
res = p.execute("toggle", {"device": "Lamp"})
check("toggle from off sends state=true",
      res.get("ok") is True and last_set(p)[2] == {"state": True}, str(res))
check("toggle reports the previous state", res.get("was_on") is False, str(res))

p.pilot = {"state": True}
res = p.execute("toggle", {"device": "Lamp"})
check("toggle from on sends state=false",
      res.get("ok") is True and last_set(p)[2] == {"state": False}, str(res))

print("\n--- color, temperature, scenes ---")
p = FakeWiz()
p.set_config({"devices": [{"name": "Lamp", "ip": "10.0.0.50"}]})
p.execute("set_color", {"device": "Lamp", "color": "blue"})
check("named blue becomes RGB(0,0,255)",
      last_set(p)[2] == {"state": True, "r": 0, "g": 0, "b": 255},
      str(last_set(p)))
p.execute("set_color", {"device": "Lamp", "r": 12, "g": 34, "b": 56})
check("explicit RGB is forwarded",
      (last_set(p)[2].get("r"), last_set(p)[2].get("g"),
       last_set(p)[2].get("b")) == (12, 34, 56), str(last_set(p)))

p.execute("set_temp", {"device": "Lamp", "kelvin": 3000})
check("temperature sends 3000K",
      last_set(p)[2] == {"state": True, "temp": 3000}, str(last_set(p)))
p.execute("set_temp", {"device": "Lamp", "kelvin": 9000})
check("temperature is clamped to WiZ's upper range",
      last_set(p)[2].get("temp") == 6500, str(last_set(p)))

res = p.execute("set_scene", {"device": "Lamp", "scene": "Sunset"})
check("scene name resolves to id 3",
      res.get("ok") is True and last_set(p)[2].get("sceneId") == 3,
      str(res))
check("Sunset is in the scene table", SCENE_IDS.get("sunset") == 3)

res = p.execute("set_scene", {"device": "Lamp", "scene": "not a scene"})
check("unknown scene fails", res.get("ok") is False, str(res))

print("\n--- status and discovery merging ---")
p = FakeWiz()
p.set_config({"devices": [{"name": "Lamp", "ip": "10.0.0.50"}]})
p.pilot = {"state": True, "dimming": 73, "temp": 2700,
           "r": 10, "g": 20, "b": 30, "sceneId": 3}
res = p.execute("status", {"device": "Lamp"})
check("status returns normalized state",
      res.get("ok") is True
      and res["state"]["on"] is True
      and res["state"]["brightness"] == 73
      and res["state"]["color"] == {"r": 10, "g": 20, "b": 30},
      str(res))

p = FakeWiz()
p._discovered = {}
p._merge_discovered(
    "10.0.0.60",
    {"mac": "aa:bb:cc:dd:ee:60", "moduleName": "ESP01_SHRGB1C_31"},
    "getSystemConfig",
)
merged = p._known_devices()
check("discovery adds an unconfigured device", len(merged) == 1, str(merged))
check("discovery infers a light", merged[0]["type"] == "light", str(merged))
check("discovery defaults a usable name",
      merged[0]["name"].startswith("WiZ light"), str(merged[0]))
check("discovery marks it online", merged[0]["online"] is True)
p._merge_discovered("10.0.0.60", {"state": True, "dimming": 20}, "getPilot")
check("discovery caches pilot state",
      p._known_devices()[0]["pilot"].get("state") is True)

p = FakeWiz()
p.auto_discover = False
res = p.execute("turn_on", {"ip": "10.0.0.99"})
check("an explicit IP works without configured devices",
      res.get("ok") is True and last_set(p)[0] == "10.0.0.99", str(res))

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
    sys.exit(1)
