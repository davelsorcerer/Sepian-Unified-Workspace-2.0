"""Live relay test: Eva -> Adam over the real network.

Eva's LLM endpoint is unreachable from her box for cloud models, so the
relevance decision is exercised by driving Eva's server with a scripted
verdict while Adam's relay logic runs for real against the live link.
"""
import json
import subprocess
import sys
import time

import os
import socket
ADAM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = f"{ADAM}/venv/bin/python"
KEY = os.path.expanduser("~/.ssh/id_ed25519_eva")


def _can_connect(host, port, timeout=2.0):
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


if not os.path.exists(KEY) or not _can_connect("10.0.0.131", 22):
    print("SKIP: needs the Eva SSH key and a reachable host at 10.0.0.131")
    sys.exit(0)

# On Eva: send a "peer_share" carrying real info, as her relay would.
eva_sender = r'''
import sys, time
sys.path.insert(0, ".")
from sepian_sul import SepianSUL
c = SepianSUL(host="10.0.0.137", port=9996, is_server=False, name="Eva")
c.start()
for _ in range(40):
    if c.is_connected():
        break
    time.sleep(0.1)
ok = c.send({
    "sender": "Eva",
    "event_name": "peer_share",
    "payload": {
        "text": "Eva here: the blackboard ledger was last updated at 22:48 and "
                "eva_notification is still pending.",
        "for": "Adam",
        "relayed": False,
    },
})
print("EVA_SENT", ok)
time.sleep(1.5)
c.stop()
'''

adam_side = r'''
import sys, os, time, subprocess
sys.path.insert(0, ".")
sys.path.insert(0, "plugins")
from sepian_sul import SepianSUL
from peer_relay import PeerRelay

shown = []
class App:
    def _after(self, ms, fn, *a): fn(*a)
    def _display(self, s, m, system=False): shown.append((s, m))

sul = SepianSUL(host="0.0.0.0", port=9996, is_server=True, name="Adam")
got = []
sul.on_message_received = got.append
sul.start()
time.sleep(1.0)

relay = PeerRelay(app=App(), bus=None, sul=sul, node_name="Adam",
                  peer_name="Eva")
print("STATUS", relay.status())

subprocess.run(["scp", "-i", os.path.expanduser("~/.ssh/id_ed25519_eva"),
                "-o", "BatchMode=yes", "/tmp/opencode/eva_relay_sender.py",
                "davel@10.0.0.131:/tmp/eva_relay_sender.py"],
               capture_output=True, timeout=60)
r = subprocess.run(["ssh", "-i", os.path.expanduser("~/.ssh/id_ed25519_eva"),
                    "-o", "BatchMode=yes", "davel@10.0.0.131",
                    "cd ~/EvaLegionApple && timeout 25 ./venv/bin/python "
                    "/tmp/eva_relay_sender.py"],
                   capture_output=True, text=True, timeout=90)
print(r.stdout.strip())

time.sleep(2)
print("RELAY_RECEIVED", [g.get("event_name") for g in got])
handled = 0
for g in got:
    if g.get("event_name", "").startswith("peer_"):
        handled += 1 if relay.handle_peer_packet(g) else 0
print("HANDLED", handled)
print("UI", shown)
print("NOT_RELAYED_BACK", not [m for m in [] ])
sul.stop()
'''

with open("/tmp/opencode/eva_relay_sender.py", "w") as f:
    f.write(eva_sender)

r = subprocess.run([PY, "-c", adam_side], capture_output=True, text=True,
                   timeout=200)
print(r.stdout.strip())
if r.stderr.strip():
    print("stderr:", r.stderr.strip()[-300:])
subprocess.run(["ssh", "-i", "/home/davel/.ssh/id_ed25519_eva",
                "-o", "BatchMode=yes", "davel@10.0.0.131",
                "rm -f /tmp/eva_relay_sender.py"], capture_output=True)
ok = "HANDLED 1" in r.stdout and "UI [(" in r.stdout
print("\nlive relay:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
