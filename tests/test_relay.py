"""Test PeerRelay: silence when irrelevant, answers when relevant, no loops."""
import json
import os
import sys
import threading
import http.server
import socketserver
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from peer_relay import PeerRelay

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


# ---- stub LLM -------------------------------------------------------------
class Stub(http.server.BaseHTTPRequestHandler):
    reply = "NO"
    def log_message(self, *a):
        pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        Stub.prompts.append(json.loads(raw).get("prompt", ""))
        body = json.dumps({"response": Stub.reply}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


Stub.prompts = []
srv = socketserver.TCPServer(("127.0.0.1", 0), Stub)
URL = f"http://127.0.0.1:{srv.server_address[1]}/api/generate"
threading.Thread(target=srv.serve_forever, daemon=True).start()


class FakeSul:
    def __init__(self, up=True):
        self._up = up
        self.sent = []
    def is_connected(self):
        return self._up
    def send(self, m):
        self.sent.append(m)
        return True


class FakeApp:
    def __init__(self):
        self.shown = []
    def _after(self, ms, fn, *a):
        fn(*a)
    def _display(self, sender, msg, system=False):
        self.shown.append((sender, msg))


def make_relay(reply, up=True, enabled=True):
    Stub.reply = reply
    sul = FakeSul(up)
    app = FakeApp()
    r = PeerRelay(app=app, bus=None, sul=sul, node_name="Adam",
                  peer_name="Eva", llm_url=URL, llm_model="m",
                  enabled=enabled)
    return r, sul, app


# ---- 1. silence when irrelevant -------------------------------------------
r, sul, app = make_relay("NO - I have nothing specific about that.")
handled = r.handle_peer_packet({
    "sender": "Eva", "event_name": "peer_speak",
    "payload": {"utterance": "what is the weather like?"}})
check("irrelevant peer speech is handled", handled)
check("no reply sent when peer has nothing", not sul.sent,
      f"sent {len(sul.sent)}")

# ---- 2. answers when relevant --------------------------------------------
r, sul, app = make_relay(
    "YES\nEva's audit log shows the last sync was 12 minutes ago.")
handled = r.handle_peer_packet({
    "sender": "Eva", "event_name": "peer_speak",
    "payload": {"utterance": "when did Eva last sync?"}})
shares = [m for m in sul.sent if m["event_name"] == "peer_share"]
check("relevant peer speech gets a reply", len(shares) == 1,
      f"sent {len(sul.sent)}")
if shares:
    check("reply names this node as sender",
          shares[0]["sender"] == "Adam")
    check("reply carries the useful text",
          "12 minutes" in shares[0]["payload"]["text"],
          shares[0]["payload"]["text"][:60])
check("UI shows the shared info", any("shared with" in s for s, _ in app.shown),
      str(app.shown))

# ---- 3. a share is terminal: shown, never re-judged, never bounced -------
injected = []
r, sul, app = make_relay("NO - nothing to add")
r.inject = injected.append
handled = r.handle_peer_packet({
    "sender": "Eva", "event_name": "peer_share",
    "payload": {"text": "the ledger was updated at 22:48"}})
check("inbound share is accepted", handled)
check("inbound share is NOT re-judged by our own model",
      not [m for m in sul.sent], f"sent {len(sul.sent)}")
check("inbound share reaches the UI", bool(app.shown), str(app.shown))
check("inbound share reaches the conversation", len(injected) == 1,
      str(injected))

# A relayed echo of our own words must still never come back.
r, sul, app = make_relay("YES something")
handled = r.handle_peer_packet({
    "sender": "Eva", "event_name": "peer_share",
    "payload": {"text": "echo of my own words", "relayed": True}})
check("relayed packet is accepted but not re-relayed",
      handled and not sul.sent, f"sent {len(sul.sent)}")

# ---- 4. round cap ---------------------------------------------------------
r, sul, app = make_relay("YES useful fact")
for i in range(6):
    r.handle_peer_packet({"sender": "Eva", "event_name": "peer_speak",
                          "payload": {"utterance": f"question {i}"}})
check("round cap stops a conversation ping-ponging", len(sul.sent) <= 3,
      f"{len(sul.sent)} replies sent (cap 3)")

# A share arriving after the cap is spent must still be shown, never dropped.
app2_before = len(app.shown)
r.handle_peer_packet({"sender": "Eva", "event_name": "peer_share",
                      "payload": {"text": "still worth hearing"}})
check("share is surfaced even after the round cap is spent",
      len(app.shown) > app2_before)

# ---- 5. outbound cooldown -------------------------------------------------
r, sul, app = make_relay("NO")
r.on_user_speech("first thing")
r.on_user_speech("second thing immediately")
sends = [m for m in sul.sent if m["event_name"] == "peer_speak"]
check("rapid speech does not relay every turn", len(sends) == 1,
      f"{len(sends)} relayed")
r.new_session()
check("new_session re-arms the relay", r.on_user_speech("x") is True)

# ---- 6. link down ---------------------------------------------------------
r, sul, app = make_relay("YES", up=False)
check("speech is not relayed when the link is down",
      r.on_user_speech("hello?") is False)
check("status reports the link state",
      "link down" in r.status(), r.status())

# ---- 7. peer_note is one-way ---------------------------------------------
r, sul, app = make_relay("YES should not fire")
handled = r.handle_peer_packet({
    "sender": "Eva", "event_name": "peer_note",
    "payload": {"text": "maintenance window at 22:00"}})
check("peer_note never triggers a reply", handled and not sul.sent)
check("peer_note is shown in the UI",
      any("maintenance" in m for _, m in app.shown))

# ---- 8. LLM unavailable stays silent --------------------------------------
r, sul, app = make_relay("YES")
r.llm_url = "http://127.0.0.1:1/api/generate"
handled = r.handle_peer_packet({
    "sender": "Eva", "event_name": "peer_speak",
    "payload": {"utterance": "anything?"}})
check("unavailable LLM means silence, not invention",
      handled and not sul.sent, f"sent {len(sul.sent)}")

# ---- 9. truncation -------------------------------------------------------
r, sul, app = make_relay("YES " + "x" * 5000)
r.handle_peer_packet({"sender": "Eva", "event_name": "peer_speak",
                      "payload": {"utterance": "y" * 5000}})
check("a reply was produced for the truncation check", bool(sul.sent))
if sul.sent:
    reply_text = sul.sent[0]["payload"]["text"]
    check("reply text is truncated", len(reply_text) <= 500,
          f"len={len(reply_text)}")
r2, sul2, _ = make_relay("NO")
r2.on_user_speech("z" * 5000)
if sul2.sent:
    check("outbound utterance is truncated",
          len(sul2.sent[0]["payload"]["utterance"]) <= 600,
          f"len={len(sul2.sent[0]['payload']['utterance'])}")

srv.shutdown()
print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
