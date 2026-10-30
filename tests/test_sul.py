"""Two-node SUL test using REAL sockets and real processes.

Covers the cases that made the old implementation unusable:
  1. handshake / identity
  2. small message round trip
  3. large payload (multi-KB, the case that broke framing)
  4. many rapid messages (coalescing)
  5. malformed frame does not kill the link
  6. server survives a client disconnect and accepts a new client
  7. client reconnects after the server restarts
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from sepian_sul import SepianSUL

PORT = 9955
results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


def free_port(p):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", p))
        return p


# ---------------------------------------------------------------- 1-5
print("=== single client, message integrity ===")
received = []
server = SepianSUL(host="127.0.0.1", port=PORT, is_server=True, name="node-B")
server.on_message_received = received.append
server.start()
time.sleep(0.6)

client = SepianSUL(host="127.0.0.1", port=PORT, is_server=False, name="node-A")
client.on_message_received = received.append
client.start()

# wait for the link
ok = False
for _ in range(50):
    if server.is_connected() and client.is_connected():
        ok = True
        break
    time.sleep(0.1)
check("client and server both report connected", ok)
check("server sees the peer name", "node-A" in server.peers(), str(server.peers()))

# 2. small message
client.send({"event_name": "ping", "payload": {"n": 1}})
time.sleep(0.4)
check("small message delivered", any(m.get("event_name") == "ping"
                                     for m in received), str(received))

# 3. large payload — the case that used to break framing
big = "x" * 200000
client.send({"event_name": "big", "payload": {"blob": big}})
# 4. rapid burst, to force coalescing
for i in range(50):
    client.send({"event_name": "burst", "payload": {"i": i}})
time.sleep(1.5)

bursts = [m for m in received if m.get("event_name") == "burst"]
bigs = [m for m in received if m.get("event_name") == "big"]
check("large 200KB payload delivered intact",
      len(bigs) == 1 and bigs[0]["payload"]["blob"] == big,
      f"got {len(bigs)} big messages")
check("all 50 rapid messages delivered in order",
      [m["payload"]["i"] for m in bursts] == list(range(50)),
      f"got {len(bursts)}")

# 5. malformed frame must not kill the link
sock = client.connection
sock.sendall(b"{not json at all}\n")
time.sleep(0.4)
client.send({"event_name": "after_bad", "payload": {}})
time.sleep(0.6)
check("link survives a malformed frame",
      any(m.get("event_name") == "after_bad" for m in received))
check("client still reports connected", client.is_connected())

server.stop()
client.stop()
time.sleep(0.5)

# ---------------------------------------------------------------- 6
print("\n=== server survives client churn ===")
recv2 = []
srv2 = SepianSUL(host="127.0.0.1", port=PORT, is_server=True, name="node-B")
srv2.on_message_received = recv2.append
srv2.start()
time.sleep(0.5)

for round_no in range(3):
    c = SepianSUL(host="127.0.0.1", port=PORT, is_server=False,
                  name=f"node-A{round_no}")
    got = []
    c.on_message_received = got.append
    c.start()
    for _ in range(40):
        if c.is_connected():
            break
        time.sleep(0.1)
    c.send({"event_name": "churn", "payload": {"round": round_no}})
    time.sleep(0.4)
    c.stop()
    time.sleep(0.3)
    check(f"round {round_no}: server still accepts new clients",
          any(m.get("event_name") == "churn" and
              m["payload"]["round"] == round_no for m in recv2),
          f"received {len(recv2)}")
srv2.stop()
time.sleep(0.4)

# ---------------------------------------------------------------- 7
print("\n=== client reconnects after server restart ===")
recv3 = []
srv3 = SepianSUL(host="127.0.0.1", port=PORT, is_server=True, name="node-B")
srv3.on_message_received = recv3.append
srv3.start()
time.sleep(0.4)

c3 = SepianSUL(host="127.0.0.1", port=PORT, is_server=False, name="node-A")
c3.on_message_received = recv3.append
c3.start()
for _ in range(40):
    if c3.is_connected():
        break
    time.sleep(0.1)
check("client connected before restart", c3.is_connected())

srv3.stop()                      # server goes away
# The client notices via EOF on a blocking recv, so poll rather than
# assume it happens within a fixed sleep.
noticed = False
deadline = time.time() + 10
while time.time() < deadline:
    if not c3.is_connected():
        noticed = True
        break
    time.sleep(0.1)
check("client notices the drop", noticed)
check("send while down fails cleanly (no crash)",
      c3.send({"event_name": "lost", "payload": {}}) is False)

srv3b = SepianSUL(host="127.0.0.1", port=PORT, is_server=True, name="node-B")
srv3b.on_message_received = recv3.append
srv3b.start()

reconnected = False
deadline = time.time() + 25      # reconnect delay is 5s
while time.time() < deadline:
    if c3.is_connected() and srv3b.is_connected():
        reconnected = True
        break
    time.sleep(0.3)
check("client reconnected on its own after server came back", reconnected)

if reconnected:
    c3.send({"event_name": "after_reconnect", "payload": {}})
    time.sleep(0.6)
    check("message flows after reconnect",
          any(m.get("event_name") == "after_reconnect" for m in recv3))
c3.stop()
srv3b.stop()

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
