"""Prove the reverse direction: Eva -> Adam, over the real nodes."""
import subprocess
import sys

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

# A tiny script to run ON Eva: connect to Adam's test port and send.
eva_sender = r'''
import sys, time
sys.path.insert(0, ".")
from sepian_sul import SepianSUL
c = SepianSUL(host="10.0.0.137", port=9997, is_server=False, name="Eva")
c.start()
for _ in range(40):
    if c.is_connected():
        break
    time.sleep(0.1)
ok = c.send({"event_name": "eva_to_adam",
             "payload": {"text": "hi Adam", "blob": "E" * 40000}})
print("EVA_SENT", ok, "connected", c.is_connected())
time.sleep(1.5)
c.stop()
'''

# On Adam: listen as a SUL server, then trigger Eva to send.
adam_server = r'''
import sys, os, time, subprocess
sys.path.insert(0, ".")
from sepian_sul import SepianSUL
got = []
srv = SepianSUL(host="0.0.0.0", port=9997, is_server=True, name="Adam")
srv.on_message_received = got.append
srv.start()
time.sleep(1.0)
subprocess.run(["scp", "-i", os.path.expanduser("~/.ssh/id_ed25519_eva"),
                "-o", "BatchMode=yes", "/tmp/opencode/eva_sender.py",
                "davel@10.0.0.131:/tmp/eva_sender.py"],
               capture_output=True, text=True, timeout=60)
r = subprocess.run(["ssh", "-i", os.path.expanduser("~/.ssh/id_ed25519_eva"),
                    "-o", "BatchMode=yes", "davel@10.0.0.131",
                    "cd ~/EvaLegionApple && timeout 25 ./venv/bin/python "
                    "/tmp/eva_sender.py"],
                   capture_output=True, text=True, timeout=90)
print(r.stdout.strip())
time.sleep(2)
print("ADAM_RECEIVED", [g.get("event_name") for g in got])
print("ADAM_SAW_SENDER", [g.get("sender") for g in got])
for g in got:
    if g.get("payload", {}).get("blob"):
        print("BLOB_LEN", len(g["payload"]["blob"]))
srv.stop()
'''

with open("/tmp/opencode/eva_sender.py", "w") as f:
    f.write(eva_sender)

r = subprocess.run([PY, "-c", adam_server], capture_output=True, text=True,
                   timeout=200)
print(r.stdout.strip())
if r.stderr.strip():
    print("stderr:", r.stderr.strip()[-300:])
sys.exit(0 if "ADAM_RECEIVED ['eva_to_adam']" in r.stdout else 1)
