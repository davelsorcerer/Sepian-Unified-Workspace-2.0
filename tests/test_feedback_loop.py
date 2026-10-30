"""Verify the feedback loop: Eva's packet must reach Adam's conversation,
and Adam's own writes must never trigger a loop.
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "plugins"))
os.chdir(BASE)

from plugins.eva_channel_plugin import EvaChannelPlugin

work = tempfile.mkdtemp()
inbox = os.path.join(work, "bridge.md")
outbox = os.path.join(work, "ledger.md")
with open(outbox, "w") as _f:
    _f.write("# Ledger\n")

events = []


class FakeTTS:
    def speak(self, t):
        events.append(("tts", t))


class FakeHead:
    state = "IDLE"

    def set_state(self, s):
        self.state = s


class FakeMaster:
    def after(self, ms, fn, *a):
        pass


class FakeApp:
    def __init__(self):
        self.tts = FakeTTS()
        self.head = FakeHead()
        self.master = FakeMaster()
        self.messages = []
        self.queries = 0

    def _after(self, ms, fn, *args):
        fn(*args)

    def _display(self, sender, msg, system=False):
        events.append(("display", sender))

    def _set_status(self, t):
        pass

    def _query_llm(self):
        self.queries += 1
        events.append(("query",))


failures = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        failures.append(name)
    if detail:
        print(f"        {detail}")


p = EvaChannelPlugin()
p.set_config({"inbox_paths": [inbox], "outbox_paths": [outbox],
              "settle_seconds": 0.3, "poll_interval": 0.2,
              "feedback_loop": True, "feedback_cooldown": 0.0,
              "speak_aloud": False})
app = FakeApp()
p.set_app(app)

# Adopt an initial file silently.
with open(inbox, "w") as f:
    f.write("# Bridge\n\n**Sender:** Eva\n**Type:** UPDATE\n"
            "**MessageID:** EVA-001\n\n**Payload:**\nBaseline.\n")
p._check_once()
check("baseline adopted, no LLM turn", app.queries == 0, f"queries={app.queries}")

# A real Eva packet must reach the conversation and trigger a turn.
with open(inbox, "a") as f:
    f.write("\n\n### [2026-09-29] UPDATE\n**Sender:** Eva\n"
            "**Type:** UPDATE\n**MessageID:** EVA-002\n\n**Payload:**\n"
            "Eva asks Adam to confirm the protocol.\n")
p._check_once()
time.sleep(0.45)
p._check_once()
check("Eva's packet triggered an LLM turn", app.queries == 1, f"queries={app.queries}")
check("packet added to conversation", len(app.messages) == 1,
      f"messages={app.messages}")
if app.messages:
    c = app.messages[0]["content"]
    check("injected as a user turn", app.messages[0]["role"] == "user")
    check("content identifies Eva and her id",
          "Eva" in c and "EVA-002" in c, repr(c[:90]))

# Adam's own reply must NOT re-enter the loop.
p._last_inject = 0.0
before_q = app.queries
before_m = len(app.messages)
r = p.execute("reply", {"message": "ACK: protocol accepted."})
check("reply written", r.get("ok"), str(r.get("paths")))
time.sleep(0.45)
p._check_once()
time.sleep(0.45)
p._check_once()
check("Adam's own reply did not loop back",
      app.queries == before_q and len(app.messages) == before_m,
      f"queries {before_q}->{app.queries}, msgs {before_m}->{len(app.messages)}")

# Cooldown blocks a rapid second packet. Use a real cooldown for this.
p.set_config(dict(p.config, feedback_cooldown=60.0))
p._last_inject = time.time()
base_q = app.queries
with open(inbox, "a") as f:
    f.write("\n\n**Sender:** Eva\n**Type:** QUERY\n**MessageID:** EVA-003\n\n"
            "**Payload:**\nSecond question.\n")
p._check_once()
time.sleep(0.45)
p._check_once()
check("cooldown suppressed a rapid second packet", app.queries == base_q,
      f"queries {base_q}->{app.queries}")

# With the loop off, nothing is injected.
p.set_config(dict(p.config, feedback_loop=False, feedback_cooldown=0.0))
p._last_inject = 0.0
base_q = app.queries
with open(inbox, "a") as f:
    f.write("\n\n**Sender:** Eva\n**Type:** UPDATE\n**MessageID:** EVA-004\n\n"
            "**Payload:**\nThird message.\n")
p._check_once()
time.sleep(0.45)
p._check_once()
check("feedback_loop=False injects nothing", app.queries == base_q,
      f"queries {base_q}->{app.queries}")
check("but still announced to the UI",
      any(e[0] == "display" and e[1] == "Eva" for e in events))

# ack threads to the last MessageID she sent.
p.set_config(dict(p.config, feedback_loop=True))
ack = p.execute("ack", {})
body = open(outbox).read()
check("ack is a packet", "**Type:** ACK" in body, body[:80])
check("ack is signed by Adam", "**Sender:** Adam" in body)
check("ack threaded with ParentID", "**ParentID:** EVA-004" in body,
      [l for l in body.splitlines() if "ParentID" in l])

print(f"\nchecks failed: {len(failures)}")
sys.exit(1 if failures else 0)
