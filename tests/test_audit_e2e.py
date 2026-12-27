"""End-to-end audit round trip over the real network.

Adam sends a request_ai_audit for a harmless edit, Eva's live service
evaluates it with her local Ollama model, and Adam receives an
audit_result with a usable verdict.
"""
import json
import subprocess
import sys
import time

import os
import socket
ADAM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = f"{ADAM}/venv/bin/python"


def _can_connect(host, port, timeout=2.0):
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


if not _can_connect("10.0.0.131", 9999):
    print("SKIP: Eva's relay is not reachable at 10.0.0.131:9999")
    sys.exit(0)

client = r'''
import sys, time, json
sys.path.insert(0, ".")
from sepian_sul import SepianSUL

got = []
c = SepianSUL(host="10.0.0.131", port=9999, is_server=False, name="Adam")
c.on_message_received = got.append
c.start()
for _ in range(80):
    if c.is_connected():
        break
    time.sleep(0.1)
print("CONNECTED", c.is_connected())

payload = {
    "edit_id": "E2E-1",
    "kind": "PROPOSE",
    "path": "/home/davel/notes.txt",
    "rationale": "add a friendly greeting to a notes file",
    "diff": "--- a/notes.txt\n+++ b/notes.txt\n@@\n+Hello from Adam.\n",
}
print("SENT", c.send({"event_name": "request_ai_audit", "payload": payload}))

deadline = time.time() + 150
while time.time() < deadline:
    for m in got:
        if m.get("event_name") == "audit_result":
            print("VERDICT", json.dumps(m.get("payload", {}))[:400])
            sys.exit(0)
    time.sleep(1.0)
print("TIMEOUT: no audit_result within 150s")
print("received:", [g.get("event_name") for g in got])
sys.exit(1)
'''

r = subprocess.run([PY, "-c", client], capture_output=True, text=True,
                   timeout=220)
print(r.stdout.strip())
if "VERDICT" in r.stdout:
    v = json.loads(r.stdout.split("VERDICT ", 1)[1].split("\n")[0])
    verdict = v.get("verdict")
    print(f"\nverdict: {verdict}")
    print("in contract:", verdict in ("approve", "reject", "manual"))
    sys.exit(0 if verdict in ("approve", "reject", "manual") else 1)
sys.exit(1)
