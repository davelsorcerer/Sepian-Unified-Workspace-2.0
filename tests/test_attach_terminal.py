"""Tests for text-file attachments and the T> terminal chat mode.

Covers: block format, truncation flag + notice, dedupe by name, binary
rejection, text-file end-to-end attach, T> execution (output, exit code,
empty command), and source-level wiring of the menu/mode/state.
"""
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail and not cond:
        print(f"        {detail}")


import sepianai
from sepianai import SepianApp


class Fake:
    pass


def make(limit=60):
    f = Fake()
    f.cfg = {"attach_max_bytes": limit}
    f._pending_files = []
    f.said = []
    f._say = lambda m: f.said.append(m)
    f._update_attach_preview = lambda: None
    f._append_text_file = lambda *a: SepianApp._append_text_file(f, *a)
    f.terminal_lines = []
    f._display_terminal = lambda l: f.terminal_lines.append(l)
    # T> results must reach the model: history + save hook
    f.messages = []
    f.save_count = 0
    f._save_chat_history = lambda: setattr(f, "save_count", f.save_count + 1)
    return f


# ---------------- file attach ----------------
f = make()
SepianApp._append_text_file(f, "notes.txt", "hello world", "/nonexistent")
check("text file appended", len(f._pending_files) == 1)
check("content stored", f._pending_files[0]["text"] == "hello world")
check("no truncation flag on small file", not f._pending_files[0]["truncated"])

f = make(limit=20)
SepianApp._append_text_file(f, "big.txt", "x" * 500, "/nonexistent")
e = f._pending_files[0]
check("over-limit file truncated", e["truncated"] and len(e["text"]) < 500,
      str(e)[:80])
check("truncation reported to user",
      any("truncated" in m for m in f.said), str(f.said))

f = make()
SepianApp._append_text_file(f, "a.txt", "one", "/nonexistent")
SepianApp._append_text_file(f, "a.txt", "two", "/nonexistent")
check("re-attach same name replaces (dedupe)",
      len(f._pending_files) == 1 and f._pending_files[0]["text"] == "two")

files = [{"name": "a.py", "size": 10, "text": "print(1)", "truncated": False},
         {"name": "b.txt", "size": 999, "text": "tail", "truncated": True}]
blk = SepianApp._build_file_block(make(), files)
check("block has file headers",
      "[Attached file: a.py \u2014 10 bytes]" in blk, repr(blk[:80]))
check("block marks truncation", ", TRUNCATED]" in blk)
check("block wraps content with real newlines",
      "print(1)" in blk and "\n<<<begin>>>\n" in blk
      and "\n<<<end>>>" in blk and "\\n" not in blk, repr(blk))
check("empty list -> empty block",
      SepianApp._build_file_block(make(), []) == "")

# binary rejection via _attach_one (NUL bytes in first 8k)
tmp = tempfile.NamedTemporaryFile(suffix=".bin", delete=False)
tmp.write(b"PK\x03\x04binary junk\x00\x00")
tmp.close()
f = make()
SepianApp._attach_one(f, tmp.name)
check("binary file rejected",
      not f._pending_files and any("binary" in m for m in f.said), str(f.said))
os.unlink(tmp.name)

# text file end-to-end via _attach_one
tmp = tempfile.NamedTemporaryFile(suffix=".txt", delete=False, mode="w")
tmp.write("def hi():\n    return 42\n")
tmp.close()
f = make(limit=30000)
SepianApp._attach_one(f, tmp.name)
check("text file attached end-to-end",
      len(f._pending_files) == 1 and "return 42" in f._pending_files[0]["text"],
      str(f.said))
os.unlink(tmp.name)

# ---------------- terminal chat ----------------
f = make()
SepianApp._run_terminal_line(f, "T> echo hello-terminal")
check("T> line echoed with $ prompt",
      f.terminal_lines[:1] == ["$ echo hello-terminal"], str(f.terminal_lines))
check("command output captured",
      any("hello-terminal" in l for l in f.terminal_lines),
      str(f.terminal_lines))
check("successful command has no exit-code line",
      not any("exit code" in l for l in f.terminal_lines),
      str(f.terminal_lines))
check("T> result appended to model history as one user message",
      len(f.messages) == 1 and f.messages[0]["role"] == "user"
      and "T> echo hello-terminal" in f.messages[0]["content"]
      and "[terminal result]" in f.messages[0]["content"]
      and "hello-terminal" in f.messages[0]["content"],
      str(f.messages))
check("history saved after T> (same as a normal user turn)",
      f.save_count == 1, str(f.save_count))

f = make()
SepianApp._run_terminal_line(f, "T> false")
check("nonzero exit reported",
      any("exit code 1" in l for l in f.terminal_lines), str(f.terminal_lines))
check("exit code included in what the model sees",
      f.messages and "[exit code 1]" in f.messages[0]["content"],
      str(f.messages))

f = make()
SepianApp._run_terminal_line(f, "T>")
check("bare T> runs nothing", f.terminal_lines == [], str(f.terminal_lines))
check("bare T> appends nothing to history", f.messages == [], str(f.messages))

f = make()
SepianApp._run_terminal_line(f, "T> printf 'l1\\nl2\\n'")
check("multi-line output preserved",
      "l1" in f.terminal_lines and "l2" in f.terminal_lines,
      str(f.terminal_lines))
check("multi-line output preserved in history",
      f.messages and "l1" in f.messages[0]["content"]
      and "l2" in f.messages[0]["content"], str(f.messages))

# timeout and error paths must still tell the model what happened
import subprocess as _sp_mod
_orig_run = _sp_mod.run


def _timeout(*a, **k):
    raise _sp_mod.TimeoutExpired(cmd="sleep 99", timeout=30)


def _boom(*a, **k):
    raise RuntimeError("simulated failure")


try:
    _sp_mod.run = _timeout
    f = make()
    SepianApp._run_terminal_line(f, "T> sleep 99")
finally:
    _sp_mod.run = _orig_run
check("timeout shown in chat",
      "[timeout after 30s]" in f.terminal_lines, str(f.terminal_lines))
check("timeout reported to the model",
      f.messages and "[timeout after 30s]" in f.messages[0]["content"]
      and "(no output)" in f.messages[0]["content"]
      and "T> sleep 99" in f.messages[0]["content"],
      str(f.messages))

try:
    _sp_mod.run = _boom
    f = make()
    SepianApp._run_terminal_line(f, "T> anything")
finally:
    _sp_mod.run = _orig_run
check("run failure reported to the model",
      f.messages and "[error: simulated failure]" in f.messages[0]["content"],
      str(f.messages))

# ---------------- source wiring ----------------
src = "".join(open(_p, encoding="utf-8").read()
              for _p in [os.path.join(BASE, _n) for _n in ("sepian_text.py", "sepian_llm.py", "sepian_env.py", "sepian_defaults.py", "sepian_audio.py", "sepian_tts.py", "sepian_head.py", "sepian_cli.py", "sepian_app_ui.py", "sepian_app_llm.py", "sepian_app_console.py", "sepian_app_core.py", "sepian_app_approval.py", "sepian_app_voice.py", "sepianai.py")])
check("menu has Terminal Chat checkbutton",
      'label="Terminal Chat  (T> runs a command)"' in src)
check("T> prefix routed to terminal in _send",
      'text.startswith("T>")' in src and "_run_terminal_line(text)" in src)
check("terminal state initialised from config",
      'self.terminal_chat = bool(self.cfg.get("terminal_chat", False))' in src)
check("terminal chat persisted on toggle",
      'self.cfg["terminal_chat"] = self.terminal_chat' in src)
check("chat has monospace terminal tag", 'tag_config("terminal"' in src)
check("attach accepts multiple files", "askopenfilenames" in src)
check("attach button uses new handler", "command=self._attach_from_file" in src)
check("send builds file block", "_build_file_block(files)" in src)
check("send guard covers pending files",
      "not self._pending_image and not self._pending_files" in src)
check("old image-only handler removed",
      "_attach_image_from_file" not in src)
check("terminal runs bounded (timeout)", "timeout=30" in src and
      src[src.find("def _run_terminal_line"):].count("timeout=30") == 1)
check("terminal output capped", "cap = 8000" in src)

# T> result visibility to the model (scoped to the method body)
_i0 = src.find("def _run_terminal_line")
_i1 = src.find("def _on_close", _i0)
_rt = src[_i0:_i1]
check("method body carries the [terminal result] marker for the model",
      "[terminal result]" in _rt)
check("method body saves history like a normal user turn",
      'self.messages.append({"role": "user",' in _rt
      and "self._save_chat_history()" in _rt)
check("timeout and error notes go into history too",
      "[timeout after 30s]" in _rt and "[error: {e}]" in _rt)
check("T> branch returns before any model query",
      src[src.find('text.startswith("T>")'):src.find('text.startswith("T>")') + 200]
      .find("_query_llm") == -1)

# ------------- interactive T> commands (embedded terminal pane) ------------
I = SepianApp._is_interactive_command
check("nano needs a terminal", I(Fake(), "nano"))
check("sudo nano needs a terminal", I(Fake(), "sudo nano"))
check("env-wrapped nano needs a terminal",
      I(Fake(), 'env FOO=1 nano -w file.txt'))
check("htop needs a terminal", I(Fake(), "htop -d 5"))
check("vim needs a terminal", I(Fake(), "vim /etc/hosts"))
check("bare bash opens a shell", I(Fake(), "bash"))
check("bash -c stays batch", not I(Fake(), 'bash -c "echo hi"'))
check("bare python opens a shell", I(Fake(), "python"))
check("python script stays batch", not I(Fake(), "python x.py"))
check("python -c stays batch", not I(Fake(), 'python -c "print(1)"'))
check("ls stays batch", not I(Fake(), "ls -la"))
check("echo stays batch", not I(Fake(), "echo hi"))
check("empty is batch", not I(Fake(), ""))
check("unbalanced quote does not crash", I(Fake(), "nano 'oops") is not None)

_p = None
try:
    _p = SepianApp._build_terminal_script(Fake(), "nano /tmp/x")
    _body = open(_p).read()
    check("script runs the command verbatim", "nano /tmp/x" in _body)
    check("script captures the exit code", "ec=$?" in _body)
    check("script waits for Enter before closing", "read -r" in _body)
    check("script has a bash shebang", _body.startswith("#!/bin/bash"))
    check("script is executable", os.access(_p, os.X_OK))
finally:
    if _p:
        try:
            os.unlink(_p)
        except OSError:
            pass

# source-level wiring of the pane
check("send routes interactive T> to the pane",
      "_is_interactive_command(text[2:])" in src
      and "_run_interactive_terminal(text)" in src)
check("batch T> still used for normal commands",
      "self._run_terminal_line(text)" in src)
_i0 = src.find("def _run_interactive_terminal")
_in = src[_i0:src.find("def _run_terminal_line", _i0)]
check("pane embeds xterm with -into", '"-into"' in _in
      and "winfo_id()" in _in)
check("pane sizes itself from the chat font", "linespace" in _in
      and "measure(\"M\")" in _in)
check("pane swaps out the chat widget", "self.chat.pack_forget()" in _in)
check("pane guards a second run (one at a time)",
      "close the running terminal first" in _in)
check("pane fail path restores the chat",
      "Could not open terminal" in _in)
_iw = src.find("def _watch_terminal")
_watch = src[_iw:src.find("def _kill_terminal", _iw)]
check("watcher unlinks the temp script and hops to Tk via _after",
      "os.unlink(script)" in _watch and "self._after(0, self._close_terminal_pane" in _watch)
_iq = src.find("def _close_terminal_pane")
_close = src[_iq:src.find("def _run_terminal_line", _iq)]
check("close repacks the chat", "self.chat.pack(" in _close)
check("close tells the model about the session",
      "[terminal result]" in _close and "interactive session" in _close
      and "self._save_chat_history()" in _close)
_ioc = src.find("def _on_close")
_oc = src[_ioc:src.find("def _register_approval_modal", _ioc)]
check("app close terminates a live xterm (no orphan)",
      "_term_proc" in _oc and ".terminate()" in _oc)
check("interactive sets are importable from sepianai",
      hasattr(sepianai, "INTERACTIVE_CMDS") and "nano" in sepianai.INTERACTIVE_CMDS
      and hasattr(sepianai, "TERM_WRAPPERS"))
_xt = os.path.join(BASE, "tools", "xtype.py")
if os.path.exists(_xt):
    _xt_src = open(_xt).read()
    check("xtype can press Ctrl chords (nano exit)",
          "Control_L" in _xt_src and "ctrl_kc" in _xt_src)
    check("xtype maps Escape/Backspace", "Escape" in _xt_src
          and "BackSpace" in _xt_src)

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
