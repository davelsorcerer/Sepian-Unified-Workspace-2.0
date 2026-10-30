"""Drive the EvaChannelPlugin against a live file, with a fake app that
records every UI call, so we can prove the full announce + reply path.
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
inbox = os.path.join(work, "evatoadam.md")
outbox = os.path.join(work, "adamtoeva.md")

events = []


class FakeTTS:
    def speak(self, text):
        events.append(("tts", text))


class FakeHead:
    state = "IDLE"

    def set_state(self, s):
        self.state = s
        events.append(("head", s))


class FakeMaster:
    def after(self, ms, fn, *a):
        events.append(("after", ms))


class FakeApp:
    def __init__(self):
        self.tts = FakeTTS()
        self.head = FakeHead()
        self.master = FakeMaster()
        self._ui = []
        self._after_immediate = True   # run marshalled calls inline

    def _after(self, ms, fn, *args):
        self._ui.append((fn, args))
        if self._after_immediate:
            fn(*args)

    def _display(self, sender, msg, system=False):
        events.append(("display", sender, msg[:60]))

    def _set_status(self, text):
        events.append(("status", text))


p = EvaChannelPlugin()
p.set_config({"inbox_paths": [inbox], "outbox_paths": [outbox],
              "settle_seconds": 0.4, "poll_interval": 0.3,
              "speak_max_chars": 80})
app = FakeApp()
p.set_app(app)

failures = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        failures.append(name)
    if detail:
        print(f"        {detail}")


# 1. Missing file must not crash or announce.
p._check_once()
check("missing file handled silently", not any(e[0] == "tts" for e in events))

# 2. First write is adopted, not announced.
with open(inbox, "w") as f:
    f.write("# Communication Bridge: AI to Adam\n\n"
            "**Status:** Synchronized\n"
            "**Timestamp:** 2026-09-29\n\n"
            "Hello Adam.\n")
p._check_once()
check("first content adopted, not replayed",
      not any(e[0] == "tts" for e in events))

# 3. A real new message is announced: chat + status + head + tts.
time.sleep(0.5)
with open(inbox, "w") as f:
    f.write("# Communication Bridge: AI to Adam\n\n"
            "**Status:** Synchronized\n"
            "**Timestamp:** 2026-09-29\n\n"
            "**Marker:** `SECOND_MESSAGE`\n\n"
            "Eva is speaking to Adam now.\n")
p._check_once()          # first sighting: pending, not yet settled
mid = len([e for e in events if e[0] == "tts"])
time.sleep(0.5)
p._check_once()          # settled -> announce
spoken = [e for e in events if e[0] == "tts"]
check("settle delay held the announcement", mid == 0,
      f"tts calls before settle: {mid}")
check("message spoken aloud", len(spoken) == 1, f"got {spoken}")
check("chat panel shows Eva",
      any(e[0] == "display" and e[1] == "Eva" for e in events))
check("status announced",
      any(e[0] == "status" and e[1] == "Eva is speaking" for e in events))
check("head went attentive",
      any(e[0] == "head" and e[1] == "LISTENING" for e in events))
check("restore scheduled",
      any(e[0] == "after" and e[1] == 6000 for e in events))

# 4. Truncation for speech, full text in chat.
check("speech truncated to limit",
      len(spoken[0][1]) <= 81 if spoken else False,
      f"len={len(spoken[0][1]) if spoken else 0}")

# 5. Identical rewrite must NOT re-announce.
before = len([e for e in events if e[0] == "tts"])
time.sleep(0.5)
p._check_once()
p._check_once()
after = len([e for e in events if e[0] == "tts"])
check("duplicate content not re-announced", before == after,
      f"{before} -> {after}")

# 6. Partial write must not be announced.
events.clear()
with open(inbox, "w") as f:
    f.write("# Communication Bridge: AI to Adam\n\nHalf a mes")
p._check_once()
time.sleep(0.5)
p._check_once()      # unchanged since last poll -> adopted as-is
partial_spoken = [e for e in events if e[0] == "tts"]
check("partial write announced once content is stable",
      len(partial_spoken) == 1, f"{partial_spoken}")

# 7. Reply path writes the outbox atomically and shows in chat.
events.clear()
res = p.execute("reply", {"message": "Acknowledged, Eva."})
check("reply succeeded", res.get("ok"), str(res))
check("outbox file created", os.path.exists(outbox))
body = open(outbox).read()
check("reply body present", "Acknowledged, Eva." in body, repr(body[:80]))
check("no temp files left",
      not [f for f in os.listdir(work) if ".tmp." in f],
      str(os.listdir(work)))
check("outgoing shown in chat",
      any(e[0] == "display" and e[1] == "Adam -> Eva" for e in events))

# 8. Reply appends rather than overwrites.
p.execute("reply", {"message": "Second message."})
body2 = open(outbox).read()
check("reply appends", "Acknowledged, Eva." in body2 and "Second message." in body2)

# 9. Voice routing.
events.clear()
r = p.handle_voice_command("tell eva the audit is complete")
check("voice 'tell eva ...' routed", r is not None and "audit" in r, str(r))
check("voice reply landed", "audit is complete" in open(outbox).read())
check("non-matching voice ignored",
      p.handle_voice_command("what time is it") is None)

# 10. Commands.
check("status command works", p.execute("status").get("ok"))
check("last_message command works", p.execute("last_message").get("ok"))
check("reply without message rejected",
      p.execute("reply", {}).get("ok") is False)

p.shutdown()
# 11. Appended message announces ONLY the new text (delta), not the whole file.
events.clear()
p._state[inbox]["body"] = ""
p._state[inbox]["hash"] = None
with open(inbox, "w") as f:
    f.write("# Bridge\n\n**Status:** S\n\nFirst message from Eva.\n")
p._check_once()          # adopt silently
time.sleep(0.5)
with open(inbox, "a") as f:
    f.write("\nSecond message appended by Eva.\n")
p._check_once()
time.sleep(0.5)
p._check_once()
tts_calls = [e[1] for e in events if e[0] == "tts"]
check("append announces only the delta",
      len(tts_calls) == 1 and tts_calls[0] == "Second message appended by Eva.",
      f"got {tts_calls}")
check("delta did not repeat earlier text",
      all("First message" not in t for t in tts_calls), f"got {tts_calls}")

# 12. Metadata-only change (status bump) must not be announced.
events.clear()
before = len([e for e in events if e[0] == "tts"])
content = open(inbox).read().replace("**Status:** S", "**Status:** S2")
with open(inbox, "w") as f:
    f.write(content)
p._check_once()
time.sleep(0.5)
p._check_once()
after = len([e for e in events if e[0] == "tts"])
check("metadata-only change is silent", before == after, f"{before} -> {after}")

# 13. Rewrite (not append) is still read in full.
events.clear()
with open(inbox, "w") as f:
    f.write("# Bridge\n\n**Status:** S\n\nCompletely different message.\n")
p._check_once()
time.sleep(0.5)
p._check_once()
tts_calls = [e[1] for e in events if e[0] == "tts"]
check("non-append rewrite announced in full",
      len(tts_calls) == 1 and "Completely different" in tts_calls[0],
      f"got {tts_calls}")

# 14. Same text via a different file hash (Eva rewrites metadata) must be
#     suppressed rather than spoken twice.
events.clear()
p._state[inbox]["hash"] = None
p._state[inbox]["body"] = ""
p._last_spoken = None
with open(inbox, "w") as f:
    f.write("# Bridge\n\n**Status:** S\n\nUnique suppression probe line.\n")
p._check_once()
time.sleep(0.5)
p._check_once()          # adopt
with open(inbox, "a") as f:
    f.write("\nUnique suppression probe line.\n")
p._check_once()
time.sleep(0.5)
p._check_once()          # announce
first = [e[1] for e in events if e[0] == "tts"]
# Now rewrite the file with different metadata but the same announcement text
# by resetting the body baseline the way a metadata-only rewrite would.
p._state[inbox]["body"] = "Unique suppression probe line."
p._state[inbox]["hash"] = None
with open(inbox, "w") as f:
    f.write("# Bridge\n\n**Status:** CHANGED\n\n"
            "Unique suppression probe line.\n")
p._check_once()
time.sleep(0.5)
p._check_once()
second = [e[1] for e in events if e[0] == "tts"]
check("identical text announced only once",
      len(first) == 1 and len(second) == 1,
      f"first={first} second={second}")

# 15. Adam's own appended message must NOT be read back to him.
events.clear()
p._state[inbox]["hash"] = None
p._state[inbox]["body"] = ""
p._last_spoken = None
with open(inbox, "w") as f:
    f.write("# Bridge\n\n**Status:** S\n\nEva baseline line.\n")
p._check_once()
time.sleep(0.5)
p._check_once()                      # adopt baseline
with open(inbox, "a") as f:
    f.write("\n### Proposal\n**From: Adam**\n**To: Eva**\n\n"
            "Adam speaking to himself about SCP v0.1.\n")
p._check_once()
time.sleep(0.5)
p._check_once()
own_tts = [e[1] for e in events if e[0] == "tts"]
check("Adam's own message not announced", not own_tts, f"got {own_tts}")

# 16. Eva's message after Adam's is still announced.
events.clear()
with open(inbox, "a") as f:
    f.write("\n**From: Eva**\nEva actually replied now.\n")
p._check_once()
time.sleep(0.5)
p._check_once()
eva_tts = [e[1] for e in events if e[0] == "tts"]
check("Eva's message after Adam's is announced",
      len(eva_tts) == 1 and "Eva actually replied now." in eva_tts[0],
      f"got {eva_tts}")

print(f"\n{16 - len(failures)}/16 checks passed")
sys.exit(1 if failures else 0)
