"""Regression: barge-in must never double a reply.

The bug: the voice loop's barge block accepted a bare "stop"/"adam" and
then dispatched on_command, so the node transcribed its own TTS echo and
answered itself. Every reply appeared twice, spoken twice.

These assertions cover both halves: the matcher is strict, and no barge
path dispatches a command.
"""
import ast
import re
import sys
import os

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


src = "".join(open(_p, encoding="utf-8").read()
              for _p in [os.path.join(os.path.dirname(os.path.dirname(                       os.path.abspath(__file__))), _n) for _n in ("sepian_text.py", "sepian_llm.py", "sepian_env.py", "sepian_defaults.py", "sepian_audio.py", "sepian_tts.py", "sepian_head.py", "sepian_cli.py", "sepian_app_ui.py", "sepian_app_llm.py", "sepian_app_console.py", "sepian_app_core.py", "sepian_app_approval.py", "sepian_app_voice.py", "sepianai.py")])

# ---- 1. no command dispatch from any barge path --------------------------
# Extract the EXACT barge branch via AST. A character window would bleed
# into the next branch, which legitimately handles real speech.
import ast

tree = ast.parse(src)
barge_node = None
for node in ast.walk(tree):
    if isinstance(node, ast.If) and "_tts_active.is_set()" in ast.unparse(node.test):
        if "barge_in_enabled" in ast.unparse(node.test):
            barge_node = node
            break
check("found the barge branch in the voice loop", barge_node is not None)
seg = ast.unparse(barge_node) if barge_node is not None else ""
check("barge branch does not CALL on_command",
      '_call("on_command"' not in seg,
      "the node was answering its own TTS echo")
check("barge branch makes no speech-recognition call",
      "_transcribe_frames" not in seg,
      "wake barge-in is owned by the plugin, not a second path here")
check("barge branch cannot wake the voice loop twice",
      '_call("on_wake_word"' not in seg)

# Nothing anywhere may combine a bare "stop" keyword with on_command.
loose = re.findall(r'\["stop"[^\]]*\]', src)
check("no bare 'stop' keyword barge list remains", not loose, str(loose))

# ---- 2. the strict matcher -----------------------------------------------
# Exercise VoiceManager._barge_is_wake without constructing the whole app.
# The extraction window starts at _contains_wake (not at _barge_is_wake)
# because the corrected barge matcher now delegates to _wake_close /
# _wake_ratio_min / _one_edit_apart, and a FakeVM that stubbed only the
# old _fuzzy_match died with AttributeError the moment they appeared.
ns = {}
src_vm = src[src.index("class VoiceManager"):]
start = src_vm.index("    def _contains_wake(self, text):")
end = src_vm.index("    def _frames_to_wav(self, frames):", start)
body = src_vm[start:end]

import difflib
exec("import re\nimport difflib\nfrom difflib import SequenceMatcher\n"
     "class FakeVM:\n"
     "    WAKE_VARIANTS = {}\n"
     + body, ns)
FakeVM = ns["FakeVM"]
vm = FakeVM()
vm.config = {"wake_word": "adam"}

genuine = ["adam", "adam wait", "adam stop", "hey adam", "hey adam stop",
           "sorry adam stop", "addam stop", "ok adam", "wait adam stop"]
for t in genuine:
    check(f"genuine: {t!r}", vm._barge_is_wake(t))

must_not = [
    "stop", "please stop", "the answer is four", "sure one moment",
    "I will stop there", "Elias did Adam or Darlox he made",
    "ones that land the best Adam Star", "I think Adam would agree",
    "", "yeah go on", "that is great",
]
for t in must_not:
    check(f"must not trigger: {t!r}", not vm._barge_is_wake(t))

# ---- 3. empty/short audio can never reach Whisper ------------------------
check("_transcribe_frames rejects short audio",
      "sum(len(f) for f in frames) < self._sample_rate" in src,
      "0-sample WAVs were raising reshape errors")

# ---- 4. the plugin owns wake barge-in ------------------------------------
plug = open("plugins/aec_vad_plugin.py").read()
check("plugin has no VAD-only TTS stop",
      "barge_speech_frames >= need" not in plug)
check("plugin only stops TTS while it is still playing",
      "if not voice._tts_active.is_set():" in plug
      and "return" in plug[plug.index("if not voice._tts_active.is_set():"):][:80])
check("plugin compares the transcript against the text it is speaking",
      "_tts_spoken_text" in plug
      and 'if wake and wake in spoken:' in plug,
      "self-echo must never stop playback")
check("plugin buffers the RAW mic for the wake check, not the AEC output",
      "wake_chunks.append(data)" in plug,
      "AEC output measures ~0.0003 RMS and only produces hallucinations")

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
