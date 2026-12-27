"""A spoken prompt cancels a silent subconscious run and is answered next."""

import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sepian_app_llm import AppLLM
from sepian_app_voice import AppVoice

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Voice:
    def __init__(self):
        self._tts_active = threading.Event()
        self.last_speaker = None

    def known_speaker_names(self):
        return ["David"]


class Boundary:
    def clear_speaker(self):
        pass

    def for_user(self, *args, **kwargs):
        pass

    def for_unknown_speaker(self):
        pass


def voice_app(turn_active, subconscious):
    app = object.__new__(AppVoice)
    app.voice = Voice()
    app.boundary = Boundary()
    app.cfg = {"voice_id_enabled": True, "boundary_user": "David"}
    app._turn_active = turn_active
    app._subconscious_turn = subconscious
    app.cancel_event = threading.Event()
    return app


print("Spoken prompt stops a silent background run")

app = voice_app(True, True)
speaker = {"name": "David", "confidence": "high"}
app._on_command("Adam, tell me a joke.", speaker, direct=True)
check(app.cancel_event.is_set(), "the silent run is cancelled")
pending = getattr(app, "_pending_voice_prompt", None)
check(pending is not None and pending[0] == "Adam, tell me a joke.",
      "the spoken prompt is held", pending)
check(pending is not None and pending[1] == speaker
      and pending[1] is not speaker, "the speaker snapshot is copied", pending)
check(pending is not None and pending[2] is True and pending[3] is not None,
      "direct and origin are kept", pending)

print("A normal reply in flight is still protected")

app = voice_app(True, False)
app._on_command("Adam, tell me a joke.", {"name": "David"}, direct=True)
check(not app.cancel_event.is_set(),
      "a normal reply is not cancelled by speech")
check(getattr(app, "_pending_voice_prompt", None) is None,
      "no prompt is queued during a normal reply")


print("The held prompt is replayed after the old run unwinds")


class Llm:
    def __init__(self):
        self.calls = []
        self._pending_voice_prompt = ("Adam, tell me a joke.",
                                      {"name": "David"}, True, "origin-1")
        self._shutting_down = False

    def _after(self, _delay, fn, *args):
        self.calls.append((fn.__name__, args))

    def _on_command(self, *args):
        pass


llm = Llm()
replayed = AppLLM._replay_pending_voice_prompt(llm)
check(replayed is True, "the pending prompt triggers a replay")
check(len(llm.calls) == 1 and llm.calls[0][0] == "_on_command"
      and llm.calls[0][1][0] == "Adam, tell me a joke."
      and llm.calls[0][1][1] == {"name": "David"}
      and llm.calls[0][1][2] is True
      and llm.calls[0][1][3] is False,
      "it re-enters the normal command path after the old turn", llm.calls)
check(llm._pending_voice_prompt is None, "the prompt is consumed once")
check(AppLLM._replay_pending_voice_prompt(llm) is False,
      "a second replay does nothing")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for failure in FAILURES:
        print("  -", failure)
    sys.exit(1)
print("ALL PASS")
