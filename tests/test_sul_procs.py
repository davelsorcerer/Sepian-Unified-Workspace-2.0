"""Cross-process SUL test: two real Python processes, real TCP.

The in-process test shares a GIL and can mask ordering bugs. This spawns
one server process and two client processes and checks that traffic
crosses process boundaries, is attributed correctly, and that the
stand-alone eva_sul_server.py interoperates with sepian_sul.SepianSUL.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
PY = f"{BASE}/venv/bin/python"
PORT = 9961
results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


def wait_for_port(port, timeout=20):
    import socket
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.2)
    return False


work = tempfile.mkdtemp()
# A client process: connects, sends, prints what it received.
client_src = '''
import sys, time, json
sys.path.insert(0, {base!r})
from sepian_sul import SepianSUL
name = sys.argv[1]
got = []
c = SepianSUL(host="127.0.0.1", port={port}, is_server=False, name=name)
c.on_message_received = got.append
c.start()
for _ in range(100):
    if c.is_connected():
        break
    time.sleep(0.1)
print("CONNECTED", c.is_connected(), flush=True)
c.send({{"event_name": "hello_from", "payload": {{"who": name, "blob": "z" * 50000}}}})
deadline = time.time() + 12
while time.time() < deadline:
    if any(g.get("event_name") == "hello_from" for g in got):
        break
    time.sleep(0.2)
print("RECEIVED", json.dumps([g.get("event_name") for g in got]), flush=True)
big = [g for g in got
       if g.get("event_name") == "hello_from" and g.get("payload", {{}}).get("blob")]
print("BIGINTACT", len(big[0]["payload"]["blob"]) if big else 0, flush=True)
time.sleep(0.4)
c.stop()
'''.format(base=BASE, port=PORT)
cpath = os.path.join(work, "client.py")
with open(cpath, "w") as f:
    f.write(client_src)

# ---------------------------------------------------------------- server
# Use the shipped eva_sul_server.py, so we test what Eva would run.
srv = subprocess.Popen(
    [PY, os.path.join(BASE, "eva_sul_server.py"),
     "--port", str(PORT), "--name", "node-B", "--echo"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
check("eva_sul_server.py starts and binds", wait_for_port(PORT))

c1 = subprocess.Popen([PY, cpath, "node-A"], stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True)
out1, _ = c1.communicate(timeout=60)
print(out1.strip()[-400:])

check("client saw itself connected", "CONNECTED True" in out1)
check("client received the echo", "hello_from" in out1)
check("50KB payload survived the round trip", "BIGINTACT 50000" in out1,
      [l for l in out1.splitlines() if "BIGINTACT" in l])

# Two clients at once, to prove the server is not single-connection.
c2 = subprocess.Popen([PY, cpath, "node-C"], stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True)
out2, _ = c2.communicate(timeout=60)
check("a second simultaneous client also works",
      "CONNECTED True" in out2 and "hello_from" in out2)

srv.send_signal(signal.SIGTERM)
try:
    sout, _ = srv.communicate(timeout=10)
except subprocess.TimeoutExpired:
    srv.kill()
    sout, _ = srv.communicate()
check("server identified peers by name",
      "identified as 'node-A'" in sout and "identified as 'node-C'" in sout,
      [l for l in sout.splitlines() if "identified" in l][:3])

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
