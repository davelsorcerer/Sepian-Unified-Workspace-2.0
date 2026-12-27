"""Live bidirectional relay over the real network.

Adam offers Eva a copy of what David said. Eva decides with her model
whether she holds anything relevant, and if so volunteers it back.

Two questions are used: one Eva should answer, one she should not. The
second is the important half — a relay that always answers is just noise.
"""
import json
import os
import socket
import subprocess
import sys
import time

ADAM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = f"{ADAM}/venv/bin/python"
KEY = os.path.expanduser("~/.ssh/id_ed25519_eva")


def _can_connect(host, port, timeout=2.0):
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


if not os.path.exists(KEY) or not _can_connect("10.0.0.131", 9999):
    print("SKIP: needs the Eva SSH key and a reachable relay at 10.0.0.131")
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

questions = [
    # Eva should have something to say: it references her own artifacts.
    ("what happened to the sepian_broadcast.log file you tried to create?", "answer"),
    # Nothing to say: too generic, nothing specific to contribute.
    ("hello there", "silence"),
]

for text, expect in questions:
    got.clear()
    c.send({"sender": "Adam", "event_name": "peer_speak",
            "payload": {"utterance": text, "from": "Adam"}})
    deadline = time.time() + 70
    share = None
    while time.time() < deadline:
        for m in got:
            if m.get("event_name") == "peer_share":
                share = m
        if share:
            break
        time.sleep(1.0)
    if expect == "answer":
        print("EXPECTED_ANSWER", "GOT" if share else "SILENT",
              json.dumps((share or {}).get("payload", {}))[:220])
    else:
        print("EXPECTED_SILENCE", "GOT_SHARE" if share else "SILENT")
    time.sleep(14)   # clear Eva's relay cooldown between probes
c.stop()
'''

r = subprocess.run([PY, "-u", "-c", client], capture_output=True, text=True,
                   timeout=280, cwd=ADAM)
print(r.stdout.strip())
if r.returncode != 0:
    print("stderr:", r.stderr.strip()[-400:])

lines = r.stdout
answered = "EXPECTED_ANSWER GOT " in lines
stayed_quiet = "EXPECTED_SILENCE SILENT" in lines
print(f"\n[{'PASS' if answered else 'FAIL'}] Eva volunteers when she has something")
print(f"[{'PASS' if stayed_quiet else 'FAIL'}] Eva stays silent when she does not")
sys.exit(0 if (answered and stayed_quiet) else 1)
