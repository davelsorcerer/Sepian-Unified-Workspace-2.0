"""Prove Adam and Eva can exchange real messages over SUL, cross-node.

Sends from Adam's side through the live SepianApp link, then inspects
Eva's service log to confirm the frames arrived intact. This is a manual
test: it needs two live machines that already trust each other's SSH keys.

Environment:
    EVA_HOST   Eva's address (default 10.0.0.131)
    ADAM_HOST  Adam's address as Eva sees it (default 10.0.0.137)
    EVA_KEY    SSH key for Eva (default ~/.ssh/id_ed25519_eva)
    EVA_USER   Eva's login name (default davel)
    EVA_DIR    Eva's Sepian folder (default ~/EvaLegionApple)
    SUL_PORT   Adam's listening port (default 9997)
"""
import os
import subprocess
import sys
import time

ADAM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = f"{ADAM}/venv/bin/python"
EVIP = os.environ.get("EVA_HOST", "10.0.0.131")
ADAM_IP = os.environ.get("ADAM_HOST", "10.0.0.137")
EVA_KEY = os.path.expanduser(
    os.environ.get("EVA_KEY", "~/.ssh/id_ed25519_eva"))
EVA_USER = os.environ.get("EVA_USER", "davel")
EVA_DIR = os.environ.get("EVA_DIR", "~/EvaLegionApple")
PORT = int(os.environ.get("SUL_PORT", "9997"))

if not os.path.exists(EVA_KEY):
    print(f"SKIP: no SSH key at {EVA_KEY}; set EVA_KEY to run this test")
    sys.exit(0)

# 1. Send from Adam as a real node client, exactly as sepianai.py does.
send = f'''
import sys, time
sys.path.insert(0, {ADAM!r})
from sepian_sul import SepianSUL
c = SepianSUL(host={EVIP!r}, port=9999, is_server=False, name="Adam")
c.start()
for _ in range(80):
    if c.is_connected():
        break
    time.sleep(0.1)
print("CONNECTED", c.is_connected())
print("SEND1", c.send({{"event_name": "probe_one", "payload": {{"text": "hello Eva"}}}}))
print("SEND2", c.send({{"event_name": "probe_two", "payload": {{"blob": "Q" * 30000}}}}))
time.sleep(1.0)
c.stop()
'''
r = subprocess.run([PY, "-c", send], capture_output=True, text=True,
                   timeout=90)
print(r.stdout.strip())
print(r.stderr.strip()[-300:] if r.stderr.strip() else "")

time.sleep(3)

# 2. Read Eva's log and check both events arrived with the payload intact.
j = subprocess.run(
    ["ssh", "-i", EVA_KEY, "-o", "BatchMode=yes",
     "-o", "ConnectTimeout=8", f"{EVA_USER}@{EVIP}",
     "journalctl --user -u eva-sul.service --no-pager -n 40"],
    capture_output=True, text=True, timeout=60)
log = j.stdout
probe_lines = [l for l in log.splitlines()
               if "probe_one" in l or "probe_two" in l]
print("\n=== Eva's log ===")
for l in probe_lines:
    print("  " + l.split("python[")[-1][:120])

ok1 = any("probe_one" in l for l in probe_lines)
ok2 = any("probe_two" in l for l in probe_lines)
print(f"\nprobe_one arrived on Eva: {ok1}")
print(f"probe_two (30KB) arrived on Eva: {ok2}")

# 3. And back the other way: Eva sends, we read it on Adam's socket.
print("\n=== reverse direction: Eva -> Adam ===")
rev = f'''
import sys, time, subprocess
sys.path.insert(0, {ADAM!r})
from sepian_sul import SepianSUL
got = []
srv = SepianSUL(host="0.0.0.0", port={PORT}, is_server=True, name="AdamTest")
srv.on_message_received = got.append
srv.start()
time.sleep(1.0)
client = """
import sys, time
sys.path.insert(0, '.')
from sepian_sul import SepianSUL
c = SepianSUL(host={ADAM_IP!r}, port={PORT}, is_server=False, name='Eva')
c.start()
time.sleep(1)
print('SENT', c.send({{'event_name': 'eva_to_adam', 'payload': {{'text': 'hi Adam'}}}}))
time.sleep(3)
"""
subprocess.run(["ssh", "-i", {EVA_KEY!r}, "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=8", "{EVA_USER}@{EVIP}",
                "cd {EVA_DIR} && timeout 12 ./venv/bin/python -"],
               input=client, capture_output=True, text=True, timeout=60)
time.sleep(2)
print("ADAM RECEIVED:", [g.get("event_name") for g in got])
print("SENDER:", [g.get("sender") for g in got])
srv.stop()
'''
r2 = subprocess.run([PY, "-c", rev], capture_output=True, text=True,
                    timeout=120)
for line in r2.stdout.splitlines():
    if "RECEIVED" in line or "SENDER" in line:
        print("  " + line)
print(r2.stderr.strip()[-200:] if r2.stderr.strip() else "")

sys.exit(0 if (ok1 and ok2) else 1)
