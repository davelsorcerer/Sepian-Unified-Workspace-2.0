"""Test the wake-word barge echo guard.

The mechanism: the plugin knows the text it is currently speaking. If a
transcript contains the wake word but that text does not, the user said it
— a real interruption. If the text does contain it, the transcript is our
own echo and must be ignored.

This is what makes barge-in work at all here, because AEC provides almost
no suppression (~0.2 dB) so the microphone genuinely hears the reply.
"""
import sys
import os
import threading
import time

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class Tts:
    def __init__(self):
        self.stopped = 0
        self.stop_flag = threading.Event()

    def stop(self):
        self.stopped += 1
        self.stop_flag.set()


class Voice:
    def __init__(self, rate=16000):
        self._sample_rate = rate
        self._tts_active = threading.Event()
        self._post_tts_until = 0.0
        self._frames_lock = threading.Lock()
        self._current_frames = []
        self._echo_buffer_seconds = 2.5
        self.tts = Tts()
        self.config = {"wake_word": "adam"}
        self.transcript = ""
        self.events = []
        self._barge_in_enabled = True
        self.barge_mode = True
        self._call = self._dispatch

    def _dispatch(self, name, *a):
        self.events.append(name)

    def _transcribe_frames(self, frames):
        return self.transcript

    def _fuzzy_match(self, a, b):
        from difflib import SequenceMatcher
        if not a or not b:
            return False
        if abs(len(a) - len(b)) > 2:
            return False
        return SequenceMatcher(None, a, b).ratio() >= 0.775


def plugin():
    from plugins.aec_vad_plugin import AecVadPlugin
    p = AecVadPlugin()
    p.config = {"aec_barge_diagnostics": False}
    p._voice_manager = None
    p.on_config_update()
    p.barge_wake_check = True
    p.barge_min_rms = 0.02
    p.barge_max_words = 14
    p.barge_wake_lead_words = 0
    p._barge_check_busy = False
    return p


LOUD = (np.ones(32000, dtype=np.int16) * 9000).tobytes()


def run(spoken_text, transcript, tts_active=True, barge_in=True,
        barge_mode=True):
    v = Voice()
    v.transcript = transcript
    v._barge_in_enabled = barge_in
    v.barge_mode = barge_mode
    if tts_active:
        v._tts_active.set()
    p = plugin()
    p._voice_manager = v
    p._tts_spoken_text = spoken_text.lower()
    p._wake_barge_worker([LOUD], v)
    return v


# ---- 1. the user interrupts: wake word absent from our own reply ---------
v = run("here is the answer to your question", "adam stop talking")
check("user saying the wake word stops playback", v.tts.stopped == 1,
      f"stopped={v.tts.stopped}")
check("wake event is dispatched", "on_wake_word" in v.events, str(v.events))

v = run("i appreciate that david", "okay adam wait")
check("wake word mid-sentence still works (lead=0)", v.tts.stopped == 1,
      f"stopped={v.tts.stopped}")

v = run("the weather is sunny today", "hey adam are you there")
check("'hey adam' works", v.tts.stopped == 1)

# ---- 2. our own echo: wake word IS in the reply we are speaking ----------
v = run("i asked adam about it earlier", "adam is the one who knows")
check("our own echo is ignored", v.tts.stopped == 0,
      f"stopped={v.tts.stopped} (reply contained the name)")
check("no wake event for our own echo", "on_wake_word" not in v.events)

v = run("as i told adam yesterday", "so i told adam yesterday")
check("echo of a name inside our reply is ignored", v.tts.stopped == 0)

# ---- 3. either live switch off disables wake barge ----------------------
v = run("unrelated reply", "adam stop", barge_in=False)
check("barge-in setting off blocks wake barge", v.tts.stopped == 0,
      f"stopped={v.tts.stopped}")

v = run("unrelated reply", "adam stop", barge_mode=False)
check("barge mode off blocks wake barge", v.tts.stopped == 0,
      f"stopped={v.tts.stopped}")

# ---- 4. ordinary speech must never stop anything ------------------------
for spoken, tr in [
    ("here is a long answer about many things", "the answer is four"),
    ("i appreciate that david", "sure one moment please"),
    ("let me explain the situation clearly", "yeah go on"),
]:
    v = run(spoken, tr)
    check(f"no stop for {tr!r}", v.tts.stopped == 0)

# ---- 4. guards -----------------------------------------------------------
v = Voice()
v.transcript = "adam stop"
v._tts_active.set()
p = plugin()
p._voice_manager = v
p._tts_spoken_text = "unrelated"
p._wake_barge_worker([(np.zeros(32000, dtype=np.int16)).tobytes()], v)
check("silence does not stop playback", v.tts.stopped == 0)

v = run("unrelated", "adam stop", tts_active=False)
check("nothing fires after TTS already ended", v.tts.stopped == 0)

# ---- 5. the voice loop must not do a second wake check -------------------
src = "".join(open(_p, encoding="utf-8").read()
              for _p in [os.path.join(BASE, _n) for _n in ("sepian_text.py", "sepian_llm.py", "sepian_env.py", "sepian_defaults.py", "sepian_audio.py", "sepian_tts.py", "sepian_head.py", "sepian_cli.py", "sepian_app_ui.py", "sepian_app_llm.py", "sepian_app_console.py", "sepian_app_core.py", "sepian_app_approval.py", "sepian_app_voice.py", "sepianai.py")])
i = src.index("and (self._tts_active.is_set() or time.time() < self._post_tts_until)")
seg = src[i:i + 1500]
check("voice loop does not transcribe during TTS",
      "_transcribe_frames" not in seg,
      "the plugin owns wake barge-in")
check("voice loop does not dispatch a command",
      '_call("on_command"' not in seg)
check("voice loop does not dispatch a second wake event",
      '_call("on_wake_word"' not in seg)

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
