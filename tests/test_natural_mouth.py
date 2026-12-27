#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_natural_mouth.py -- the mouth follows natural language, not spelling.

Guards the natural lip-sync change:
- words move through sounds: digraphs (sh/th/ph/ck), vowel groups
  (ee/oo/ai), a silent final e, soft c and x make one or two speech
  shapes, not one jump per letter
- letters with different mouths stay different: l keeps the tongue (L),
  n/d/t use the small K opening, S/Z use the spread E (wide) mouth, and
  TH shows the tongue like L
- punctuation and word gaps close the mouth (None) for a pause
- a viseme never repeats twice in a row inside a word
- the track is fitted to the TTS clip length, and the mouth rests closed
  after the end instead of freezing open (WebHead + VisualHead)
- a spoken TTS part sets the head text to that part before lip sync
- WebHead sends head updates at about 25 fps while the lips move
- the page has a second mouth layer and cross-fades between shapes; a
  pause in speech shows the closed-lip mouth and the resting face shows
  the photo smile with no mouth layer on top

Run:  ./venv/bin/python tests/test_natural_mouth.py
No Tk, no model, no network.
"""

import os
import sys
import threading
import time
from types import SimpleNamespace

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, WS)

from sepian_tts import text_to_viseme_sequence
from sepian_web_app import WebHead, FaceAssets
from sepian_app_core import AppCore

FAILURES = []
ALLOWED = {"AEI", "O", "U", "E", "F", "K", "L", "M", "S", "SH", "TH", "R"}


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def shapes(text):
    return [v for v, _ in text_to_viseme_sequence(text) if v]


print("Natural language mouth animation")


def read(rel):
    with open(os.path.join(WS, rel), encoding="utf-8") as fh:
        return fh.read()


tts_src = read("sepian_tts.py")
head_src = read("sepian_head.py")
web_src = read("sepian_web_app.py")
core_src = read("sepian_app_core.py")
app_js = read("web/app.js")
index_html = read("web/index.html")
app_css = read("web/app.css")

# ---- shapes follow the sounds -------------------------------------------
check(shapes("hello") == ["AEI", "E", "L", "O"],
      "hello: breath opens, e, one l move, o", shapes("hello"))
check(shapes("ship") == ["SH", "E", "M"],
      "ship: sh is one shape, not s + h", shapes("ship"))
check(shapes("think") == ["TH", "E", "K"],
      "think: th is TH, and n + k share one small K mouth",
      shapes("think"))
check(shapes("make") == ["M", "AEI", "K"],
      "make: the silent final e makes no shape", shapes("make"))
check(shapes("through") == ["TH", "R", "O"],
      "through: th + r + ough", shapes("through"))
check(shapes("fox") == ["F", "O", "K", "S"],
      "fox: x is k + s", shapes("fox"))
check(shapes("city") == ["S", "E", "K", "E"],
      "city: soft c is S, t is the small K mouth, y is a vowel",
      shapes("city"))
check(shapes("letter") == ["L", "E", "K", "E", "R"],
      "letter: l keeps the tongue L mouth, t moves to K",
      shapes("letter"))
check(shapes("no") == ["K", "O"] and shapes("to") == ["K", "O"],
      "n and t no longer show the tongue",
      (shapes("no"), shapes("to")))
check(shapes("low")[0] == "L",
      "l still shows the tongue (L)", shapes("low"))
check(FaceAssets.VISEME_ASSETS["S"][0] == "mouth-wide.png",
      "S/Z use the spread smile mouth, not the K opening")
check(FaceAssets.VISEME_ASSETS["TH"][0] == "mouth-l.png",
      "TH shows the tongue like L")
check(FaceAssets.VISEME_ASSETS["M"][0] == "mouth-closed.png",
      "M/B/P use the closed-lip mouth")
check(shapes("letter") == shapes("leter"),
      "letter: a repeated consonant moves one time", shapes("letter"))
check(shapes("hello") != ["S", "SH", "E", "L", "L", "O"],
      "no longer one mouth step per letter")

# ---- pauses and gaps belong to natural speech ----------------------------
seq = text_to_viseme_sequence("yes. no")
pauses = [ms for v, ms in seq if v is None]
check(any(ms >= 280 for ms in pauses),
      "full stop closes the mouth for a sentence pause", pauses)
seq_comma = text_to_viseme_sequence("yes, no")
comma_pauses = [ms for v, ms in seq_comma if v is None]
check(any(120 <= ms < 280 for ms in comma_pauses),
      "comma closes the mouth for a shorter pause", comma_pauses)
seq_words = text_to_viseme_sequence("hi there")
gap = [ms for v, ms in seq_words if v is None]
check(gap and max(gap) < 120,
      "a word gap is a short closed mouth", gap)

# ---- clean sequence ------------------------------------------------------
sample = ("Hello there! This is Adam speaking to you, with natural "
          "language and a clear mouth.")
full = text_to_viseme_sequence(sample)
check(all(v is None or v in ALLOWED for v, _ in full),
      "every emitted shape is a known viseme key")
repeats = [i for i in range(1, len(full))
           if full[i][0] is not None and full[i][0] == full[i - 1][0]]
check(not repeats, "no two identical shapes in a row", repeats)

# ---- normal speaking pace ------------------------------------------------
talk = text_to_viseme_sequence("I am here.")
talk_ms = sum(ms for _, ms in talk)
check(550 <= talk_ms <= 1600,
      "a short phrase lasts about as long as speech", talk_ms)

# ---- fitted to the real audio length ------------------------------------
target = 3000
fitted = text_to_viseme_sequence(sample, target)
fitted_ms = sum(ms for _, ms in fitted)
check(abs(fitted_ms - target) <= 60,
      "track scales to the TTS clip length", fitted_ms)

# ---- WebHead: fit, rest closed, faster updates while speaking -----------
sent = []
wh = WebHead({}, sent.append)
wh.set_tts_text("Hello there.")
wh.start_lip_sync(2.0, time.time())
seq_ms = sum(ms for _, ms in wh._viseme_seq)
check(abs(seq_ms - 2000) <= 40,
      "WebHead fits the mouth track to the spoken clip", seq_ms)
check(wh._current_viseme(time.time() + 0.05) is not None,
      "WebHead shows a shape while the clip plays")
check(wh._current_viseme(time.time() + 5.0) is None,
      "WebHead rests closed after the clip ends")
check("return seq[-1][0]" not in web_src.split("def _current_viseme")[1]
      .split("def start_link_client")[0],
      "WebHead no longer freezes on the last shape")

sent.clear()
wh2 = WebHead({}, sent.append)
wh2._last_sent = None
wh2._last_sent_at = time.time() - 0.05
wh2._lip_active = False
wh2.publish()
check(len(sent) == 0, "idle head updates stay at the 10 fps limit")
wh2._last_sent = None
wh2._last_sent_at = time.time() - 0.05
wh2._lip_active = True
wh2.publish()
check(len(sent) == 1, "moving lips send head updates at about 25 fps")
check('0.03 if self._lip_active' in web_src,
      "WebHead publish throttle names the lip-sync rate")

# ---- VisualHead rests closed too ----------------------------------------
vis = head_src.split("def _get_current_viseme")[1].split("def update_animation")[0]
check("if elapsed_ms >= total_seq_ms:" in vis and "return None" in vis,
      "VisualHead rests closed past the end of the track")
check("position_ms = elapsed_ms % total_seq_ms" not in vis,
      "VisualHead no longer loops the mouth while speaking")

# ---- each spoken part sets its own text for the mouth -------------------
calls = []


class FakeHead:
    def set_tts_text(self, text):
        calls.append(("text", text))

    def start_lip_sync(self, duration, start):
        calls.append(("start", duration, start))


class FakeTTS:
    def __init__(self, text):
        self.current_text = text
        self.current_text_lock = threading.Lock()


fake = SimpleNamespace(head=FakeHead(), tts=FakeTTS("A spoken part."))
AppCore._on_tts_audio_event(fake, "start", 1.5, 99.0)
check(calls[:2] == [("text", "A spoken part."), ("start", 1.5, 99.0)],
      "the TTS part text reaches the head before lip sync", calls)
calls.clear()
fake2 = SimpleNamespace(head=FakeHead(), tts=FakeTTS(""))
AppCore._on_tts_audio_event(fake2, "start", 1.0, 50.0)
check(calls == [("start", 1.0, 50.0)],
      "an empty TTS text leaves the old head text alone", calls)

# ---- page: two mouth layers cross-fade ----------------------------------
check('id="face-viseme-b"' in index_html,
      "index.html has the second mouth layer")
check("function setVisemeLayers" in app_js
      and 'setVisemeLayers(visemeUrl)' in app_js
      and 'setLayer("face-viseme"' not in app_js,
      "the page draws the mouth through setVisemeLayers")
check('for (const id of ["face-viseme", "face-viseme-b"])' in app_js,
      "both mouth layers get the combo offset")
check("for (const url of Object.values(face.visemes || {}))" in app_js,
      "mouth shapes are preloaded before a sentence starts")
check("#face-viseme, #face-viseme-b" in app_css
      and "#face-viseme-b.on" in app_css,
      "both mouth layers have the fade CSS")
check("transition: opacity 0.07s linear" in app_css,
      "the mouth cross-fade is short enough for speech")
check('const closedMouth = (moodShown && moodMouths)' in app_js
      and 'speaking ? closedMouth : ""' in app_js,
      "a speech pause shows the closed-lip mouth; rest shows the smile")
check("idleMouth" not in app_js,
      "the resting face no longer puts a mouth layer over the photo smile")
desktop_src = read("desktop_avatar.py")
check('"S": "wide", "SH": "funnel", "TH": "l"' in desktop_src,
      "the desktop body uses the same natural mouth map")
check('mouth = "mouth-closed.png"' not in desktop_src,
      "the desktop rest face shows the photo smile")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for f in FAILURES:
        print("  -", f)
    sys.exit(1)
print("ALL PASS")
