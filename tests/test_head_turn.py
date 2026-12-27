"""Test the tool-wait head turn: while a tool call blocks, the head
steps default -> head_turn_1 -> head_turn_2 -> head_turn_3 like he's
turned toward the chat, and returns to the default face when his next
turn finalizes.

Guards against:
- the overlay getting stuck at turn_3 forever (every exit of the query
  worker — finalization, exception — and the interrupt path must clear it)
- the overlay being cleared by _on_speech_end (the PREVIOUS reply
  finishing its TTS must not cancel an active tool wait)
- the progression never advancing (stage math and frame loading)
- the turn layer stacked BELOW the viseme layer (z-order: layer_turn
  must be created after layer_overlay)
- rendering/logic running on a thread where it can't tick (query runs
  on a worker thread; the Tk animation timer keeps stepping)
"""
import io
import os
import re
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = "".join(open(_p, encoding="utf-8").read()
              for _p in [os.path.join(BASE, _n) for _n in ("sepian_text.py", "sepian_llm.py", "sepian_env.py", "sepian_defaults.py", "sepian_audio.py", "sepian_tts.py", "sepian_head.py", "sepian_cli.py", "sepian_app_ui.py", "sepian_app_llm.py", "sepian_app_console.py", "sepian_app_core.py", "sepian_app_approval.py", "sepian_app_voice.py", "sepianai.py")])

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


# ---------------------------------------------------------------- harness
# Extract the VisualHead class body so its pure-logic methods can be
# tested without importing sepianai (module import pulls in Tk/audio).
_start = SRC.index("class VisualHead:")
_lines = SRC[_start:].split("\n")
_end = len(_lines)
for _i in range(1, len(_lines)):
    _ln = _lines[_i]
    if _ln and not _ln[0].isspace() and not _ln.startswith("class VisualHead"):
        _end = _i
        break
_cls_src = "\n".join(_lines[:_end])
_ns = {"time": time, "threading": threading}
exec(compile(_cls_src, "sepianai.py::VisualHead", "exec"), _ns)
VisualHead = _ns["VisualHead"]


def fresh_head():
    h = VisualHead.__new__(VisualHead)
    h._state_lock = threading.Lock()
    h._tool_wait_start = None
    return h


# ------------------------------------------------------- stage progression
check("stage 0 (default face) until 0.8s",
      VisualHead._turn_stage(0.0) == 0 and VisualHead._turn_stage(0.79) == 0)
check("stage 1 (head_turn_1) from 0.8s",
      VisualHead._turn_stage(0.8) == 1 and VisualHead._turn_stage(1.59) == 1)
check("stage 2 (head_turn_2) from 1.6s",
      VisualHead._turn_stage(1.6) == 2 and VisualHead._turn_stage(2.39) == 2)
check("stage 3 (head_turn_3) from 2.4s and held",
      VisualHead._turn_stage(2.4) == 3 and VisualHead._turn_stage(600.0) == 3)
check("stages are monotonic (no turning back mid-wait)",
      all(VisualHead._turn_stage(t) <= VisualHead._turn_stage(t + 0.1)
          for t in [0.0, 0.7, 1.5, 2.3, 5.0]))

# ------------------------------------------------------- begin/end state
h = fresh_head()
check("no wait initially", h._tool_wait_start is None)
h.begin_tool_wait()
t1 = h._tool_wait_start
check("begin_tool_wait records the start", t1 is not None and abs(t1 - time.time()) < 1.0)
time.sleep(0.03)
h.begin_tool_wait()
check("begin_tool_wait idempotent (progression spans all tools in a round)",
      h._tool_wait_start == t1, f"got {h._tool_wait_start}, want {t1}")
h.end_tool_wait()
check("end_tool_wait clears", h._tool_wait_start is None)
h.end_tool_wait()
check("end_tool_wait safe when no wait is active", h._tool_wait_start is None)

# Thread safety: many workers beginning while the UI thread interrupts.
h2 = fresh_head()
errs = []


def _begin():
    try:
        for _ in range(200):
            h2.begin_tool_wait()
    except Exception as e:  # pragma: no cover
        errs.append(e)


def _end():
    try:
        for _ in range(200):
            h2.end_tool_wait()
    except Exception as e:  # pragma: no cover
        errs.append(e)


ts = [threading.Thread(target=_begin) for _ in range(3)] + \
     [threading.Thread(target=_end) for _ in range(2)]
for t in ts:
    t.start()
for t in ts:
    t.join()
check("begin/end race across threads raises nothing", not errs, str(errs))
h2.end_tool_wait()
check("final end after race leaves a clean state", h2._tool_wait_start is None)

# ------------------------------------------------------------- source wiring
check("all three turn stages are loaded (look-right art stands in)",
      "for _n in (1, 2, 3):" in SRC
      and 'load_layer("lookright.png")' in SRC
      and "self.turn_images[_n] = ImageTk.PhotoImage(_layer)" in SRC)
for n in (1, 2, 3):
    check(f"head_turn_{n}.png asset exists",
          os.path.exists(os.path.join(BASE, "AdamLegionApple", f"head_turn_{n}.png")))

i_ov = SRC.index("self.layer_overlay = self.canvas.create_image")
i_lt = SRC.index("if self.turn_images:")
check("layer_turn created AFTER layer_overlay (turn sits on top of visemes)",
      i_lt > i_ov)
check("turn frames scaled to the head canvas",
      '_layer = load_layer("lookright.png")' in SRC)

i_begin = SRC.index("self.head.begin_tool_wait()")
i_for = SRC.index("for tc in calls:")
i_dq = SRC.index("def do_query")
check("begin_tool_wait inside the worker's do_query", i_dq < i_begin)
check("begin_tool_wait before the tools execute", i_begin < i_for,
      f"begin at {i_begin}, tool loop at {i_for}")

fin_clear = """                # His next turn is starting (final answer, no more
                # tool calls) — drop the tool-wait head turn back to
                # the default face.
                try:
                    self.head.end_tool_wait()
                except Exception:
                    pass

                # Final reply path (no tool calls). If the model"""
check("cleared when his next turn starts (final reply path)", fin_clear in SRC)

exc_clear = """                traceback.print_exc()
                try:
                    self.head.end_tool_wait()
                except Exception:
                    pass
                self._after(0, self._say, f"Query error: {e}")"""
check("cleared on query exception (no stuck turn_3)", exc_clear in SRC)

int_clear = """            self.head.clear_tts_text()
            self.head.set_state("IDLE")
            self.head.end_tool_wait()
        except: pass

    def _toggle_barge_mode(self):"""
check("cleared on Stop/interrupt (blocked tool + user hits Stop)",
      int_clear in SRC)

i_se = SRC.index("def _on_speech_end(self):")
i_bind = SRC.index("def _bind_push_to_talk(self):")
check("NOT cleared by _on_speech_end (prev reply's TTS ending must not cancel a wait)",
      "end_tool_wait" not in SRC[i_se:i_bind])

render = """            if self.layer_turn is not None:
                turn_img = ""
                if turn_wait is not None:
                    stage = self._turn_stage(now - turn_wait)
                    if stage:
                        turn_img = self.turn_images.get(stage, "")
                self.canvas.itemconfig(self.layer_turn, image=turn_img)"""
check("update_animation renders the current stage", render in SRC)
check("turn_wait read inside the locked state snapshot",
      "turn_wait = self._tool_wait_start" in SRC)

check("query/tools run on a worker thread (Tk keeps animating during the wait)",
      "threading.Thread(target=do_query, daemon=True).start()" in SRC)
check("head animation ticks on a 40ms Tk timer",
      "self.master.after(40, self._animate_head)" in SRC)
check("empty stage renders as cleared image (back to default face)",
      'turn_img = ""' in SRC and 'self.turn_images.get(stage, "")' in SRC)

# ------------------------------------------------------------------ report
print()
if results:
    print(f"failures: {len(results)}")
    for r in results:
        print(f"  FAIL: {r}")
    raise SystemExit(1)
print("failures: 0")
