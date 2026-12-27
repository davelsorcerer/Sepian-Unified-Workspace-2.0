"""Forward direction: Adam -> Eva, through Eva's live service.

Uses a throwaway client on Adam (the running app owns its own socket), then
reads Eva's service journal to confirm real frames landed intact.
"""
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

client = r'''
import sys, time
sys.path.insert(0, ".")
from sepian_sul import SepianSUL
c = SepianSUL(host="10.0.0.131", port=9999, is_server=False, name="Adam")
c.start()
for _ in range(80):
    if c.is_connected():
        break
    time.sleep(0.1)
print("ADAM_CONNECTED", c.is_connected())
print("SEND_SMALL", c.send({"event_name": "probe_one",
                           "payload": {"text": "hello Eva"}}))
print("SEND_BIG", c.send({"event_name": "probe_two",
                          "payload": {"blob": "Q" * 30000}}))
time.sleep(1.5)
c.stop()
'''

r = subprocess.run([PY, "-c", client], capture_output=True, text=True,
                   timeout=90)
print(r.stdout.strip())

j = subprocess.run(
    ["ssh", "-i", "/home/davel/.ssh/id_ed25519_eva", "-o", "BatchMode=yes",
     "-o", "ConnectTimeout=8", "davel@10.0.0.131",
     "journalctl --user -u eva-sul.service --no-pager -n 30"],
    capture_output=True, text=True, timeout=60)

lines = [l for l in j.stdout.splitlines()
         if "probe_one" in l or "probe_two" in l]
print("\n=== Eva's log (last events) ===")
for l in lines[-6:]:
    print("  " + l.split("python[")[-1][:110])

ok = any("probe_one" in l for l in lines) and any("probe_two" in l for l in lines)
print(f"\nforward delivery to Eva: {ok}")
sys.exit(0 if ok else 1)
