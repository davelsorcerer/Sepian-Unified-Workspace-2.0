"""Tests for the video-call feature (VideoCallPlugin + chat panel).

Covers: contacts file round-trip and lookup semantics, Chrome argv,
DevToolsActivePort parsing, page-JS constants, plugin command surface
and dispatch (with a fake app), and source-level wiring of the chat panel in
sepianai.py — especially that Messenger does not resize or replace the
chat panel.
"""
import json
import os
import sys
import tempfile
import threading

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
import plugins.video_call_plugin as vcp
from plugins.video_call_plugin import (VideoCallPlugin, find_contact,
                                       parse_devtools_port)

# ---------------- contacts file ----------------
tmp = tempfile.mkdtemp(prefix="vctest_")
cp = os.path.join(tmp, "contacts.json")
check("missing contacts file -> empty list", vcp.load_contacts(cp) == [])
with open(cp, "w") as f:
    f.write("{not a list")
check("corrupt contacts file -> empty list", vcp.load_contacts(cp) == [])

sample = [{"name": "Alice Smith", "url": "https://www.messenger.com/t/1"},
          {"name": "Alice Jones", "url": "https://www.messenger.com/t/2"},
          {"name": "Bob", "url": "https://www.messenger.com/t/3"}]
vcp.save_contacts(sample, cp)
check("save/load round-trip", vcp.load_contacts(cp) == sample)
check("save creates parent dirs",
      os.path.isdir(os.path.dirname(cp)))

# ---------------- find_contact ----------------
m, e = find_contact(sample, "bob")
check("exact match (case-insensitive)",
      m is not None and m["name"] == "Bob" and e is None)
m, e = find_contact(sample, "  BOB  ")
check("exact match tolerates spacing", m is not None and m["name"] == "Bob")
m, e = find_contact(sample, "alice")
check("ambiguous first name is refused",
      m is None and e and "ambiguous" in e)
m, e = find_contact(sample, "smith")
check("unique substring resolves", m is not None
      and m["name"] == "Alice Smith")
m, e = find_contact(sample, "t/2")
check("substring of URL resolves", m is not None
      and m["name"] == "Alice Jones")
m, e = find_contact(sample, "nobody")
check("miss returns an error", m is None and e and "no contact" in e)
m, e = find_contact([], "x")
check("empty list explains how to add contacts", m is None
      and e and "sync_video_contacts" in e)
m, e = find_contact(sample, "")
check("empty name refused", m is None and e)

# ---------------- chrome argv ----------------
argv = vcp.chrome_argv("https://www.messenger.com/t/9", 100, 200, 600, 500,
                       9333, browser="/usr/bin/google-chrome",
                       profile="/tmp/prof")
check("app-mode url", "--app=https://www.messenger.com/t/9" in argv)
check("window positioned over the video frame",
      "--window-position=100,200" in argv)
check("window sized to the video frame", "--window-size=600,500" in argv)
check("remote debugging on our free port",
      "--remote-debugging-port=9333" in argv)
check("dedicated profile", "--user-data-dir=/tmp/prof" in argv)
check("camera allowed without Chrome prompt",
      "--use-fake-ui-for-media-stream" in argv)
check("autoplay without gesture",
      "--autoplay-policy=no-user-gesture-required" in argv)
check("first-run noise suppressed",
      "--no-first-run" in argv and "--noerrdialogs" in argv)
check("argv is a list (no shell interpolation)",
      all(" " not in a or a.startswith("--app=") for a in argv))

# ---------------- DevToolsActivePort ----------------
check("port file first line parsed",
      parse_devtools_port("9333\n/devtools/browser/abc\n") == 9333)
check("garbage port file -> None", parse_devtools_port("") is None)
check("non-numeric port file -> None",
      parse_devtools_port("x\ny\n") is None)
prof = os.path.join(tmp, "prof")
os.makedirs(prof, exist_ok=True)
with open(os.path.join(prof, "DevToolsActivePort"), "w") as f:
    f.write("9444\n/devtools/browser/z\n")
check("read_devtools_port from profile dir",
      vcp.read_devtools_port(prof) == 9444)
check("missing profile -> None", vcp.read_devtools_port(
    os.path.join(tmp, "nope")) is None)

# ---------------- page JS ----------------
check("sync JS targets thread links (e2ee + relative + absolute)",
      "(e2ee" in vcp.SYNC_JS and "[dir=auto]" in vcp.SYNC_JS)
check("sync JS drops nav-surface links (Chats/Archive/Marketplace)",
      "marketplace" in vcp.SYNC_JS and "isSurface" in vcp.SYNC_JS)
check("click JS clicks a candidate", "e.click()" in vcp.VIDEO_CLICK_JS)
check("click JS never ends the call",
      "end call" in vcp.VIDEO_CLICK_JS)  # in the skip list
check("click JS skips mute/volume controls",
      "mute" in vcp.VIDEO_CLICK_JS and "volume" in vcp.VIDEO_CLICK_JS)

# ---------------- plugin surface ----------------
pl = VideoCallPlugin()
check("commands registered",
      pl.get_commands() == ["open_video_contacts", "start_video_call",
                             "end_video_call", "sync_video_contacts",
                             "listen_for_calls", "answer_incoming_call",
                             "decline_incoming_call", "send_message"])
check("plugin has set_app binding", callable(getattr(pl, "set_app", None)))
check("unknown command refused",
      pl.execute("nope", {}).get("ok") is False)
r = pl.execute("start_video_call", {})
check("start refused when unbound to app",
      r.get("ok") is False and "bound" in (r.get("error") or ""))


class FakeApp:
    def __init__(self):
        self.scheduled = []

    def _after(self, ms, fn, *a):
        self.scheduled.append((ms, fn, a))

    def _video_contacts_dialog(self, *a):
        pass

    def _video_confirm_call(self, *a):
        pass

    def _video_pane_hide(self):
        pass

    def _display(self, *a):
        pass


fake = FakeApp()
check("open refuses when unbound",
      VideoCallPlugin().execute("open_video_contacts", {})
      .get("ok") is False)

pl.set_app(fake)
r = pl.execute("open_video_contacts", {})
check("open schedules the contacts dialog on the Tk thread",
      r.get("ok") is True and fake.scheduled
      and fake.scheduled[-1][1] == fake._video_contacts_dialog)
check("open reports contacts to the model",
      r.get("ok") is True and "contacts" in r and "note" in r)

vcp.CONTACTS_FILE = os.path.join(tmp, "contacts.json")
r = pl.execute("start_video_call", {"name": "bob"})
check("named start schedules the consent dialog",
      r.get("ok") is True and r.get("confirm_shown") is True
      and fake.scheduled[-1][1] == fake._video_confirm_call)
check("named start resolves the contact for the model",
      r.get("contact") == "Bob")
r = pl.execute("start_video_call", {"name": "nobody"})
check("unknown contact start refused cleanly", r.get("ok") is False)
r = pl.execute("start_video_call", {"url": "https://www.messenger.com/t/7",
                                    "name": "Direct"})
check("url start bypasses the file",
      r.get("ok") is True and r.get("contact") == "Direct")

r = pl.execute("end_video_call", {})
check("end with nothing running still succeeds", r.get("ok") is True)
check("end hides the video pane via _after",
      any(fn == fake._video_pane_hide for _, fn, _ in fake.scheduled))
check("shutdown with no browser is safe", pl.shutdown() is True)

# ---------------- sepianai wiring ----------------
src = "".join(open(_p, encoding="utf-8").read()
              for _p in [os.path.join(BASE, _n) for _n in ("sepian_text.py", "sepian_llm.py", "sepian_env.py", "sepian_defaults.py", "sepian_audio.py", "sepian_tts.py", "sepian_head.py", "sepian_cli.py", "sepian_app_ui.py", "sepian_app_llm.py", "sepian_app_console.py", "sepian_app_core.py", "sepian_app_approval.py", "sepian_app_voice.py", "sepianai.py")])
for sym in ("def _after_result", "def _video_pane_geometry",
            "def _video_pane_show", "def _video_pane_hide",
            "def _video_contacts_dialog", "def _video_confirm_call"):
    check(f"{sym} present", sym in src)

console_src = open(os.path.join(BASE, "sepian_app_console.py"),
                   encoding="utf-8").read()
_i0 = console_src.find("def _video_pane_hide")
_i1 = console_src.find("def _video_contacts_dialog", _i0)
_hide = console_src[_i0:_i1]
check("hide does not reparent or destroy the chat",
      "grid_forget" not in _hide and ".destroy()" not in _hide)

_i0 = console_src.find("def _video_pane_show")
_show = console_src[_i0:console_src.find("def _video_pane_hide", _i0)]
check("show leaves the existing chat layout unchanged",
      "grid_forget" not in _show and "tk.Frame" not in _show
      and "return self._video_pane_geometry()" in _show)
check("chat geometry comes from the existing right panel",
      "panel = self.right_panel" in console_src
      and "winfo_rootx" in console_src
      and "_video_frame" not in console_src)


class _ChatPanel:
    def update_idletasks(self):
        pass

    def winfo_rootx(self):
        return 12

    def winfo_rooty(self):
        return 34

    def winfo_width(self):
        return 640

    def winfo_height(self):
        return 720


_chat_app = object.__new__(SepianApp)
_chat_app.right_panel = _ChatPanel()
check("Messenger geometry uses the full chat panel without resizing it",
      _chat_app._video_pane_show() == (12, 34, 640, 720))
check("hiding the call pane leaves the chat layout untouched",
      _chat_app._video_pane_hide() is None)

_i0 = src.find("def _on_close")
_oc = src[_i0:src.find("def _video_contacts_dialog", _i0)
          if src.find("def _video_contacts_dialog", _i0) != -1
          else src.find("def _register_approval_modal", _i0)]
# _on_close moved after the video section; scope it to the next def.
_i1 = src.find("\n    def ", _i0 + 10)
_oc = src[_i0:_i1]
check("app close shuts the video browser down (no orphan)",
      "VideoCallPlugin" in _oc and "shutdown" in _oc)

_core_src = open(os.path.join(BASE, "sepian_app_core.py"),
                 encoding="utf-8").read()
check("app no longer reserves video-pane widgets",
      "_video_frame" not in _core_src and "_video_wrap" not in _core_src)
check("_after_result marshals worker results via _after + event",
      "threading.Event()" in src[src.find("def _after_result"):
                                  src.find("def _video_pane_geometry")])
check("plugin file auto-loads (matches *_plugin.py)",
      os.path.exists(os.path.join(BASE, "plugins",
                                  "video_call_plugin.py")))

# ---------------- incoming-call watcher ----------------
check("incoming JS looks for answer + decline controls",
      "answer" in vcp.INCOMING_JS.lower()
      and "decline" in vcp.INCOMING_JS.lower()
      and "role=dialog" in vcp.INCOMING_JS)
check("incoming JS extracts a caller name", "name" in vcp.INCOMING_JS)
check("click templates fully substituted",
      "__TARGET__" not in vcp.ANSWER_CLICK_JS
      and "__TARGET__" not in vcp.DECLINE_CLICK_JS)
check("answer click targets answer",
      'which = "answer"' in vcp.ANSWER_CLICK_JS)
check("decline click targets decline",
      'which = "decline"' in vcp.DECLINE_CLICK_JS)
check("both click actions actually click",
      ".click();" in vcp.ANSWER_CLICK_JS
      and ".click();" in vcp.DECLINE_CLICK_JS)

check("incoming parse: ringing call",
      vcp.parse_incoming('{"answer": true, "decline": true, '
                         '"name": "Alice"}')
      == {"answer": True, "decline": True, "name": "Alice"})
check("incoming parse: nothing ringing -> None",
      vcp.parse_incoming("null") is None
      and vcp.parse_incoming(None) is None
      and vcp.parse_incoming("") is None
      and vcp.parse_incoming("garbage") is None)
check("incoming parse: non-dict json -> None",
      vcp.parse_incoming("[1, 2]") is None)
check("incoming parse: answer:false -> None",
      vcp.parse_incoming('{"answer": false}') is None)
check("incoming parse: missing name tolerated",
      vcp.parse_incoming('{"answer": true}')
      == {"answer": True, "decline": False, "name": ""})
check("incoming parse: name capped at 80",
      len(vcp.parse_incoming('{"answer":true,"name":"%s"}'
                             % ("x" * 300))["name"]) == 80)

check("decision: ringing + auto + ready -> answer",
      vcp.answer_decision({"answer": True}, True, True) == "answer")
check("decision: auto but devices not ready -> blocked "
      "(never expose the real camera)",
      vcp.answer_decision({"answer": True}, True, False) == "blocked")
check("decision: ringing without auto -> notify",
      vcp.answer_decision({"answer": True}, False, True) == "notify"
      and vcp.answer_decision({"answer": True}, False, False) == "notify")
check("decision: nothing ringing -> ignore",
      vcp.answer_decision(None, True, True) == "ignore"
      and vcp.answer_decision({"answer": False}, True, True) == "ignore")

# dispatch routes (methods stubbed — no browser side effects)
pl._cmd_listen = lambda a: {"ok": True, "via": "listen", "args": a}
check("listen_for_calls dispatches with args intact",
      pl.execute("listen_for_calls", {"auto_answer": True})
      == {"ok": True, "via": "listen", "args": {"auto_answer": True}})
pl._cmd_pickup = lambda a: {"ok": True, "via": "pickup"}
check("answer_incoming_call dispatches",
      pl.execute("answer_incoming_call", {}) == {"ok": True,
                                                 "via": "pickup"})
pl._cmd_decline = lambda a: {"ok": True, "via": "decline"}
check("decline_incoming_call dispatches",
      pl.execute("decline_incoming_call", {}) == {"ok": True,
                                                  "via": "decline"})

# source wiring
vsrc = open(os.path.join(BASE, "plugins", "video_call_plugin.py"),
            encoding="utf-8").read()
check("watcher starts alongside the browser",
      vsrc.count("self._start_watcher()") >= 4)  # 3 in _ensure_browser + listen
check("watcher stops on shutdown",
      "_watch_stop.set()" in vsrc[vsrc.find("def shutdown"):])
check("auto-answer gated on virtual devices via VirtualCamPlugin",
      '"VirtualCamPlugin"' in vsrc and "_devices_ready" in vsrc)
check("default config exposes auto_answer",
      pl.get_default_config().get("auto_answer") is False)
check("pickup refuses with no page / no ring (unit)",
      "no messenger page open" in vsrc
      and "no incoming call ringing right now" in vsrc)

# ---------------- sending messages ----------------
from plugins.video_call_plugin import (normalize_thread_url,
                                       normalize_message_text,
                                       parse_thread_state, parse_composer_text,
                                       composer_is_empty)

u, e = normalize_thread_url("https://www.messenger.com/t/12345?ref=x")
check("thread url canonical",
      u == "https://www.messenger.com/t/12345/" and e is None, repr((u, e)))
u, e = normalize_thread_url("https://www.messenger.com/e2ee/t/99/")
check("e2ee thread url accepted",
      u == "https://www.messenger.com/e2ee/t/99/" and e is None)
u, e = normalize_thread_url("/t/7")
check("relative thread path accepted",
      u == "https://www.messenger.com/t/7/" and e is None)
check("non-messenger url refused",
      normalize_thread_url("https://evil.example/t/1")[0] is None)
check("non-thread messenger url refused",
      normalize_thread_url("https://www.messenger.com/")[0] is None)
check("http thread url refused",
      normalize_thread_url("http://www.messenger.com/t/1")[0] is None)
b, e = normalize_message_text("  hello there\r\nsecond  ")
check("message trimmed with newlines normalised",
      b == "hello there\nsecond" and e is None, repr((b, e)))
check("empty message refused", normalize_message_text(" \n ")[0] is None)
check("too long message refused",
      normalize_message_text("x" * 5000)[0] is None)
check("composer empty helper strips zero-width",
      composer_is_empty(" \u200b\ufeff ") is True
      and composer_is_empty("hi") is False)
check("thread state parse",
      parse_thread_state('{"state":"ready","label":"Message"}')
      == {"state": "ready", "label": "Message", "title": "", "url": ""})
check("thread state rejects junk",
      parse_thread_state("nope") is None
      and parse_thread_state('{"state":"weird"}') is None)
check("composer text parse",
      parse_composer_text('{"state":"ready","text":"hi"}') == "hi"
      and parse_composer_text('{"state":"missing"}') is None)
check("send JS looks for the contenteditable/role=textbox composer",
      "contenteditable" in vcp.THREAD_STATE_JS
      and 'role="textbox"' in vcp.THREAD_STATE_JS
      and "password" in vcp.THREAD_STATE_JS)
check("send button JS matches Send / Enter-to-send labels",
      "press enter to send" in vcp.SEND_BUTTON_JS.lower())
_hl = vcp.chrome_argv("https://www.messenger.com/t/1", 0, 0, 10, 10, 9001,
                      browser="/usr/bin/chrome", profile="/tmp/p",
                      headless=True)
check("headless argv opens the URL without an app window",
      "--headless=new" in _hl and "https://www.messenger.com/t/1" in _hl
      and "--app=https://www.messenger.com/t/1" not in _hl)
p_send = VideoCallPlugin()
r = p_send.execute("send_message", {})
check("send_message without a recipient refused",
      r.get("ok") is False and "contact name" in (r.get("error") or ""))
r = p_send.execute("send_message", {"name": "Alice", "message": "   "})
check("send_message with empty text refused",
      r.get("ok") is False and "empty" in (r.get("error") or ""))
r = p_send.execute("send_message", {"url": "https://evil.example/t/1",
                                    "message": "hi"})
check("send_message with a non-messenger url refused", r.get("ok") is False)
check("send_message reuses the live browser or launches headless",
      "launch_headless(" in vsrc and "close_browser_proc(" in vsrc
      and "type_and_send(" in vsrc)
check("keyboard input uses trusted CDP Input events",
      "Input.insertText" in vsrc and "Input.dispatchKeyEvent" in vsrc
      and "Input.dispatchMouseEvent" in vsrc)
check("send_message succeeds only when the message box empties",
      "_wait_composer_empty" in vsrc
      and "the message stayed in the message box" in vsrc)
check("send_message refuses while a call is active or ringing",
      "a Messenger call is active" in vsrc
      and "a Messenger call is ringing" in vsrc)
check("web view opens Messenger in a normal window when it has no pane",
      "def _pane_geometry" in vsrc and "return (80, 60, 1100, 820)" in vsrc)
import prompts as _prompts
_messenger_block = _prompts.messenger_prompt([VideoCallPlugin()]) or ""
check("system prompt teaches send_message with its args",
      "send_message" in _messenger_block and "args.name" not in _messenger_block
      and '"message"' in _messenger_block)
check("build_system_prompt includes the Messenger block",
      "FACEBOOK MESSENGER MESSAGES" in _prompts.build_system_prompt(
          {}, [VideoCallPlugin()]))

# ---------------- Chrome 154 CDP compatibility ----------------
check("chrome argv allows any DevTools origin",
      "--remote-allow-origins" in " ".join(
          vcp.chrome_argv("https://x/", 0, 0, 10, 10, 9000)))
check("cdp_eval suppresses the Origin header (Chrome 154 403)",
      "suppress_origin=True" in vsrc)
check("browser_close prefers /json/version over the absent port file",
      "/json/version" in vsrc[vsrc.find("def browser_close"):
                              vsrc.find("# Page JS")])
check("discovery recovers the port via /proc (no DevToolsActivePort file)",
      vsrc.count("find_profile_port()") >= 2)  # _ensure_browser + _live_port
check("the launch path probes the port it requested instead of waiting "
      "for Chrome's absent DevToolsActivePort file",
      "p = port if port_alive(port) else read_devtools_port()" in vsrc)

# find_profile_port against a fake /proc tree (Chrome 154 joins argv
# with SPACES in /proc; other processes keep the standard NULs — cover
# both formats plus the profile-prefix collision guard).
def _cmdline(root, pid, *extra, sep=b"\0"):
    d = os.path.join(root, str(pid))
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "cmdline"), "wb") as f:
        f.write(sep.join(a.encode() for a in extra) + b"\0")

_prof = str(vcp.PROFILE_DIR)
_pp = os.path.join(tmp, "fakeproc")
_cmdline(_pp, 100, "/opt/google/chrome/chrome", f"--user-data-dir={_prof}",
         "--type=zygote")                        # helper (NUL): profile, no port
_cmdline(_pp, 101, "/opt/google/chrome/chrome", f"--user-data-dir={_prof}",
         "--remote-debugging-port=9555", sep=b" ")   # main (space-joined)
_cmdline(_pp, 102, "/opt/google/chrome/chrome",
         "--user-data-dir=/some/other/profile",
         "--remote-debugging-port=9666")         # not our browser
check("find_profile_port: recovers the port from cmdline",
      vcp.find_profile_port(proc_dir=_pp) == 9555)
check("find_profile_port: other profiles ignored",
      vcp.find_profile_port(profile="/nonexistent/profile",
                            proc_dir=_pp) is None)
check("find_profile_port: missing /proc dir -> None",
      vcp.find_profile_port(proc_dir=os.path.join(tmp, "nope")) is None)
_pp2 = os.path.join(tmp, "fakeproc2")
_cmdline(_pp2, 7, "/opt/google/chrome/chrome", f"--user-data-dir={_prof}")
check("find_profile_port: profile match without port flag -> None",
      vcp.find_profile_port(proc_dir=_pp2) is None)
_pp3 = os.path.join(tmp, "fakeproc3")
_cmdline(_pp3, 9, "/opt/google/chrome/chrome", f"--user-data-dir={_prof}_bak",
         "--remote-debugging-port=9777", sep=b" ")
check("find_profile_port: profile that merely extends ours rejected",
      vcp.find_profile_port(proc_dir=_pp3) is None)

# ---------------- camera routing + messenger targeting ----------------
# Chrome's first page target is about:blank in app mode — ring
# detection and clicks must go to the messenger page instead.
class _FakeResp:
    def __init__(self, payload):
        self._p = payload
    def json(self):
        return self._p

_real_req = vcp.requests

class _FakeReq:
    def __init__(self, payload):
        self._p = payload
    def get(self, url, timeout=None):
        return _FakeResp(self._p)

_blank = {"type": "page", "url": "about:blank",
          "webSocketDebuggerUrl": "ws://x/blank"}
_newtab = {"type": "page", "url": "chrome://newtab/",
           "webSocketDebuggerUrl": "ws://x/newtab"}
_msn = {"type": "page", "url": "https://www.messenger.com/t/42/",
        "webSocketDebuggerUrl": "ws://x/msn"}
_bg = {"type": "background_page", "url": "https://www.messenger.com/x",
       "webSocketDebuggerUrl": "ws://x/bg"}

vcp.requests = _FakeReq([_blank, _newtab, _msn, _bg])
check("cdp_page_ws prefers the messenger page over about:blank",
      vcp.cdp_page_ws(1234) == "ws://x/msn")
vcp.requests = _FakeReq([_blank, _newtab])
check("cdp_page_ws falls back to the first page when messenger is closed",
      vcp.cdp_page_ws(1234) == "ws://x/blank")
vcp.requests = _FakeReq([_bg])
check("cdp_page_ws ignores non-page targets",
      vcp.cdp_page_ws(1234) is None)
vcp.requests = _FakeReq("not-a-list")
check("cdp_page_ws: garbage payload -> None",
      vcp.cdp_page_ws(1234) is None)
vcp.requests = _real_req

# getUserMedia routing: Chrome grabs the FIRST camera (the real C920),
# so the patch must re-point video at the Adam device and audio at the
# Adam mic before the page's own call starts.
check("gum patch prefers the Adam virtual camera by label",
      "/adam virtual/i" in vcp.MEDIA_PATCH_JS)
check("gum patch leaves AUDIO alone (caller hears Adam through the TV, "
      "picked up by the regular mic)",
      "audioinput" not in vcp.MEDIA_PATCH_JS
      and "c.audio" not in vcp.MEDIA_PATCH_JS)
check("gum patch wraps navigator.mediaDevices.getUserMedia",
      "md.getUserMedia = function" in vcp.MEDIA_PATCH_JS)
check("gum patch falls back to the page's constraints when no Adam device",
      "return orig(c)" in vcp.MEDIA_PATCH_JS)
check("gum patch is idempotent",
      "__adamGumPatch" in vcp.MEDIA_PATCH_JS)
check("gum patch registered for future navigations",
      "Page.addScriptToEvaluateOnNewDocument" in vsrc)
check("gum patch installed when reusing a live browser",
      vsrc.count("install_gum_patch(") >= 5)  # reuse + launch + start + both answers
check("gum patch installed before auto-answer clicks",
      "install_gum_patch(ws or port)  # caller must see the avatar"
      in vsrc)
check("gum patch accepts the ring's own ws URL",
      "isinstance(port, str)" in vsrc)

# Ring detection: the phantom ring (a thread-list container whose nested
# text held the word "answer" -> answer:true forever, which latched
# `ringing` and swallowed every real call) must be gone, and the ring
# may mount on either page.
check("incoming JS only matches short-own-label controls",
      "own(" in vcp.INCOMING_JS and "length <= 60" in vcp.INCOMING_JS)
check("incoming JS no longer scans generic [aria-label] containers",
      "button,[role=button],[role=menuitem]" in vcp.INCOMING_JS
      and "[role=button],[aria-label]" not in vcp.INCOMING_JS)
check("click JS uses the same short-own-label rule",
      "own(" in vcp._CLICK_TMPL
      and "button,[role=button],[role=menuitem]" in vcp._CLICK_TMPL
      and "[role=button],[aria-label]" not in vcp._CLICK_TMPL)
check("ring probing walks every page (messenger first)",
      "find_ring" in vsrc and "page_targets(" in vsrc)
check("watch loop clicks the ring's own page",
      'clicked = trusted_click(ws, "answer")' in vsrc)
check("pickup/decline take the ring page ws",
      vsrc.count("port, inc, ws = self._incoming_now()") == 2
      and 'trusted_click(ws, "answer")' in vsrc
      and 'trusted_click(ws, "decline")' in vsrc)

# find_ring against fake pages: messenger page silent, facebook page
# ringing -> the facebook ws must be returned (multi-page probing).
_cdp_backup = vcp.cdp_eval
vcp.requests = _FakeReq([_blank, _msn, {"type": "page",
                        "url": "https://www.facebook.com/",
                        "webSocketDebuggerUrl": "ws://x/fb"}])
def _fake_eval(ws, expr, timeout=6.0):
    if ws == "ws://x/fb":
        return json.dumps({"answer": True, "decline": True,
                           "name": "Alexander F Sall", "vis": True})
    return None
vcp.cdp_eval = _fake_eval
_r = vcp.find_ring(4321)
check("find_ring: ring on the facebook page is found",
      _r is not None and _r[0] == "ws://x/fb"
      and _r[1]["name"] == "Alexander F Sall")
vcp.cdp_eval = lambda ws, expr, timeout=6.0: None
check("find_ring: nobody ringing -> None",
      vcp.find_ring(4321) is None)
check("find_ring: no port -> None",
      vcp.find_ring(None) is None)
vcp.cdp_eval = _cdp_backup
vcp.requests = _real_req

# The plugin_config.json files are local state (gitignored), so a fresh
# clone does not have them. When one exists, its arming is checked.
_cfg_path = os.path.join(BASE, "plugins", "plugin_config.json")
_cfg = None
if os.path.exists(_cfg_path):
    _cfg = json.load(open(_cfg_path))
if isinstance(_cfg, dict) and isinstance(_cfg.get("VideoCallPlugin"), dict):
    check("plugins/plugin_config.json arms VideoCallPlugin auto_answer",
          _cfg.get("VideoCallPlugin", {}).get("config", {}).get("auto_answer")
          is True)
else:
    print("[SKIP] plugins/plugin_config.json has no VideoCallPlugin entry")
_root_cfg_path = os.path.join(BASE, "plugin_config.json")
_root_cfg = None
if os.path.exists(_root_cfg_path):
    _root_cfg = json.load(open(_root_cfg_path))
if (isinstance(_cfg, dict) and isinstance(_root_cfg, dict)
        and "VideoCallPlugin" in _cfg):
    check("root plugin_config.json arms VideoCallPlugin the same way",
          _root_cfg.get("VideoCallPlugin") == _cfg.get("VideoCallPlugin"))
else:
    print("[SKIP] root plugin_config.json is not present")
# The config_file assignment is deliberately wrapped across lines (it now
# picks the in-tree file when present and writable, else the user's copy),
# so match the two fragments that carry the contract rather than one
# exact line of source.
_src = "".join(open(os.path.join(BASE, _n), encoding="utf-8").read()
               for _n in ("sepian_text.py", "sepian_llm.py", "sepian_env.py",
                          "sepian_defaults.py", "sepian_audio.py",
                          "sepian_tts.py", "sepian_head.py", "sepian_cli.py",
                          "sepian_app_ui.py", "sepian_app_llm.py",
                          "sepian_app_console.py", "sepian_app_core.py",
                          "sepian_app_approval.py", "sepian_app_voice.py",
                          "sepianai.py"))
check("app reads the plugins/ config file",
      '_cfg_local = os.path.join(self.plugin_manager.plugin_dir,' in _src
      and "self.plugin_manager.config_file = _cfg_local" in _src)

# Auto-arm: with auto_answer configured, the watcher + devices must come
# up on our own after a restart — the first live call went unanswered
# because the listener only ever started from a spoken command.
pl2 = VideoCallPlugin()
check("no auto-arm when auto-answer is off",
      pl2._maybe_auto_arm() is None and not pl2._auto_enabled())
_armed = []
pl2._app = type("A", (), {"_after": lambda self, ms, fn: _armed.append(ms),
                         "plugin_manager": None})()
pl2.config = {"auto_answer": True}
_ran_on = []
pl2._auto_prepare_devices = lambda: _ran_on.append(
    threading.current_thread().name)
pl2._cmd_listen = lambda a: _ran_on.append("listen")
pl2._maybe_auto_arm()
check("auto-arm schedules a delayed arm when armed", _armed == [5000])
pl2._app._after = lambda ms, fn: fn()
pl2._maybe_auto_arm()
check("the scheduled arm prepares devices, then listens, off the Tk thread",
      _ran_on[-1] == "listen" and _ran_on[0] != "MainThread")
check("auto-arm arms the listener and prepares devices",
      "_auto_prepare_devices()" in vsrc and "self._cmd_listen({})" in vsrc)
check("auto-arm failure is announced, never fatal",
      "auto-arm did not start" in vsrc and "auto-arm failed" not in vsrc
      and "_notify" in vsrc)
check("watcher retries device prep once before refusing a ring",
      vsrc.count("_auto_prepare_devices()") >= 2
      and "blocked" in vsrc)

# ---- regression: a restart leaves the sinks but not the mover ----
# adam_tts/adam_mic are PulseAudio modules that SURVIVE an app restart,
# but the mover (`pactl subscribe`) is a thread inside VirtualCamPlugin
# and dies with the process. Gating device prep on sink existence alone
# therefore skipped start_virtual_audio on every restart after the
# first: no mover existed to move TTS onto adam_tts, the readiness gate
# stayed False, and auto-answer was blocked even though a ring WAS
# detected. Observed live as:
#     [video] watch: ring detected name='Alexander'
#     [video] watch: decision=blocked auto=True ready=False
# The gate must look at the mover, which is per-process, not the sinks,
# which are not. _devices_ready() is False throughout so prep proceeds.
class _FakeVC:
    def __init__(self, status):
        self.status = status
        self.calls = []

    def execute(self, cmd, args):
        self.calls.append(cmd)
        return self.status if cmd == "virtual_cam_status" else {"ok": True}


def _prep_calls(status):
    vc = _FakeVC(status)
    app = type("A", (), {})()
    app.plugin_manager = type("PM", (), {})()
    app.plugin_manager.get_plugin = lambda n, _vc=vc: _vc
    p = VideoCallPlugin()
    p.set_app(app)
    p._auto_prepare_devices()
    return vc.calls


def _vc_status(feeder_running, tts, mic, mover):
    # Mirrors VirtualCamPlugin.describe_status()'s shape exactly.
    return {"ok": True,
            "video": {"module_loaded": True,
                      "feeder_running": feeder_running},
            "audio": {"tts_sink": tts, "mic_sink": mic,
                      "loopbacks": 3, "mover": mover},
            "ready": False}


check("device prep leaves audio alone when sinks AND mover are both up",
      "start_virtual_audio" not in _prep_calls(_vc_status(True, True,
                                                          True, True)))
check("device prep restarts audio when the sinks survived but the mover "
      "did not (the restart bug)",
      "start_virtual_audio" in _prep_calls(_vc_status(True, True,
                                                      True, False)))
check("device prep starts both camera and audio when nothing is running",
      set(_prep_calls(_vc_status(False, False, False, False)))
      >= {"start_avatar_camera", "start_virtual_audio"})
_vcs = open(os.path.join(BASE, "plugins", "virtual_cam_plugin.py")).read()
check("the mover is started from within start_virtual_audio itself",
      "_mover_loop" in _vcs and "_mover_thread" in _vcs)
check("auto-answer gate requires the mover, not just the sinks",
      "audio_ready = tts and mic and loops >= 2 and mover" in _vcs)
check("virtual mic start does NOT hijack the system default mic by default",
      'set_default_mic' in open(os.path.join(BASE, "plugins",
                                             "virtual_cam_plugin.py")
                                ).read())
_vsrc = open(os.path.join(BASE, "plugins", "virtual_cam_plugin.py")).read()
_flip = _vsrc[_vsrc.find("set_def = bool("):][:400]
check("the set-default-source flip is gated behind config.set_default_mic",
      "set_def = bool(" in _flip
      and 'if set_def:' in _flip
      and "set-default-source" in _flip)

# ---- the black-camera bug ------------------------------------------------ #
# This box is GNOME on Wayland. Xwayland never presents anything back into
# X's framebuffer, so x11grab of the REAL display reads an empty root
# window — measured across the whole 1280x720 desktop at mean luminance
# 0.02, wallpaper included. The feeder used to inherit DISPLAY (":0",
# because the app is a real X client) and therefore wrote PURE BLACK into
# /dev/video10: every video caller saw a black rectangle where Adam should
# have been, and no test caught it because they only checked that ffmpeg
# stayed alive. The avatar is now rendered on a private Xvfb display by
# head_renderer.py and grabbed from there.
_vcs2 = open(os.path.join(BASE, "plugins", "virtual_cam_plugin.py")).read()
check("the feeder grabs a private display, never the inherited DISPLAY",
      "disp=HEAD_DISPLAY" in _vcs2
      and 'disp=os.environ.get("DISPLAY"' not in _vcs2)
check("a private display + renderer are defined",
      'HEAD_DISPLAY = os.environ.get("SEPIAN_HEAD_DISPLAY"' in _vcs2
      and "HEAD_SOCK" in _vcs2 and "HEAD_RENDERER" in _vcs2)
check("ffmpeg_feed_argv still defaults to an OFFSCREEN display",
      'disp: str = ":1"' in _vcs2)
check("the private display is brought up before the feeder launches",
      _vcs2.find("self._ensure_head_display() or self._ensure_head_renderer()")
      < _vcs2.find("ffmpeg_feed_argv(x, y, w, h, device=dev"))
check("start_avatar_camera starts the state mirror",
      "_start_head_mirror()" in _vcs2)
check("stopping the camera stops the mirror too",
      _vcs2.find("def _cmd_stop_cam")
      < _vcs2.find("self._mirror_stop.set()", _vcs2.find("def _cmd_stop_cam")))
_hr = os.path.join(BASE, "head_renderer.py")
check("head_renderer.py exists", os.path.exists(_hr))
if os.path.exists(_hr):
    _hs = open(_hr).read()
    check("the renderer binds its DISPLAY before importing Tk",
          _hs.find('os.environ["DISPLAY"] = ARGS.display')
          < _hs.find("import tkinter as tk"))
    check("the renderer drives a real VisualHead",
          "VisualHead" in _hs and "update_animation" in _hs)
    check("the renderer's socket is private to this user",
          "os.chmod(self.sock_path, 0o600)" in _hs)
    check("the renderer applies commands on the Tk thread",
          "self.root.after(0, self._apply, cmd)" in _hs)
    try:
        compile(_hs, _hr, "exec")
        check("head_renderer.py compiles", True)
    except SyntaxError as e:
        check(f"head_renderer.py compiles ({e})", False)

# The capture rect is the renderer's own window at 0,0 — NOT the app
# canvas's screen position, which lives on the real display.
check("the capture rect is the private display's origin",
      "geo = (0, 0, HEAD_W, HEAD_H)" in _vcs2)

# Call-scoped mic routing: Chrome hides monitor sources from
# enumerateDevices and binds its capture device at STARTUP, so neither a
# late pactl flip nor a JS patch can reach it. PULSE_SOURCE (a
# per-process Pulse default) is the only lever that works — and it
# leaves the system default alone, so Adam keeps hearing David.
# Messenger's real ring UI (observed live): a control labelled
# "Incoming call", a "Decline", and an ICON-ONLY accept button with no
# accessible name. The old /\banswer\b/ detector missed every real call
# because of it — these pin the anchors the new detector relies on.
check("incoming JS anchors on the ringing-call UI, not an 'answer' word",
      "incoming" in vcp.INCOMING_JS.lower()
      and "is calling" in vcp.INCOMING_JS)
check("incoming JS finds the accept control structurally "
      "(icon-only buttons included)",
      "ACCEPT" in vcp.INCOMING_JS and "DECLINE" in vcp.INCOMING_JS
      and "!RING.test(own(e))" in vcp.INCOMING_JS)
check("incoming JS requires a Decline in the same widget before "
      "answering (the pair only exists while a call is coming in)",
      "if (!dec) continue;" in vcp.INCOMING_JS
      and "if (!accept) return null;" in vcp.INCOMING_JS)
check("caller name falls back to the 'X is calling' title",
      "is calling" in vcp.INCOMING_JS and "document.title" in vcp.INCOMING_JS)
check("the click JS shares the structural accept/decline logic",
      "RING.test(own(e))" in vcp._CLICK_TMPL
      and "!RING.test(own(e))" in vcp._CLICK_TMPL
      and "icon-only" in vcp._CLICK_TMPL)
check("the ring label itself can never be clicked as accept",
      "e !== dec" in vcp.INCOMING_JS
      and "e !== dec" in vcp._CLICK_TMPL
      and "!RING.test(own(e))" in vcp._CLICK_TMPL)
check("the caller name is still extracted from the ring widget",
      "host.innerText" in vcp.INCOMING_JS)
check("click JS matches on the same Accept/Decline pair",
      "ACCEPT.test(own(e))" in vcp._CLICK_TMPL
      and "DECLINE.test(own(e))" in vcp._CLICK_TMPL)
check("the call window fills the screen while the video pane is open "
      "(Messenger hides video in the small chat frame)",
      "def _call_bounds" in vsrc and "winfo" not in vsrc
      and 'get_geometry()' in vsrc
      and '"left": 0, "top": 0' in vsrc)
check("the call window grows whenever the video pane is open, so a call "
      "David starts by hand also renders video",
      vsrc.count("self._open_call_window(") >= 4
      and vsrc.count("self._open_call_window(") == vsrc.count(
          "def _open_call_window") + 4
      and "Browser.setWindowBounds" in vsrc)
check("setWindowBounds success is 'not None' (it answers with {})",
      "is not None" in vsrc[vsrc.find("def set_window_bounds"):
                            vsrc.find("def browser_close")])
check("ending a call restores the chat-pane window",
      "self._restore_call_window(self._live_port())" in vsrc
      and "_video_pane_geometry" in vsrc)
check("a connected call self-reports what video is carrying",
      "VIDEO_REPORT_JS" in vsrc and "_announce_video(ws)" in vsrc
      and "playing" in vcp.VideoCallPlugin.VIDEO_REPORT_JS)

check("the watcher recovers a browser that closed itself instead of "
      "exiting (that deafened every call after the first)",
      "def _reopen_browser" in vsrc
      and "self._reopen_browser()" in vsrc
      and "break  # browser closed" not in vsrc)
check("a ring UI that never clears cannot silence later calls",
      "ring_since" in vsrc and "ring_since > 45.0" in vsrc)
check("the reopen path announces itself in chat",
      "messenger window closed itself" in vsrc)

check("accept and decline must live in ONE small widget (a page-level "
      "container paired a real Decline with the header's 'Join video "
      "chat' and clicked a profile link)",
      "n > 8" in vcp.INCOMING_JS and "document.body" in vcp.INCOMING_JS
      and "widgets.sort" in vcp.INCOMING_JS)
check("icon-only accept buttons are eligible (no label required)",
      "own(e).length <= 60" in vcp.INCOMING_JS
      and "good.length === 1" in vcp.INCOMING_JS)
check("the call plugin never hijacks the system default mic "
      "(rejected: it deafens Adam's own capture)",
      '"set-default-source"' not in vsrc
      and 'env["PULSE_SOURCE"]' not in vsrc)
check("the snd-aloop card is optional, not a readiness gate",
      "ALOOP_CARD" in open(os.path.join(BASE, "plugins",
                                        "virtual_cam_plugin.py")).read())

# ---------------- caller greeting on connect ---------------------------
import time as _t

from plugins.video_call_plugin import (format_greeting,
                                       DEFAULT_CALL_GREETING,
                                       GREET_DELAY as _DEFAULT_GREET_DELAY)

check("default greeting names the caller",
      format_greeting(DEFAULT_CALL_GREETING, "Alexander")
      == "Hey Alexander, I'm here.")
check("greeting survives an unnamed caller (no dangling 'Hey ,')",
      format_greeting(DEFAULT_CALL_GREETING, "")
      == "Hey there, I'm here.")
check("empty template falls back to the default, never silence",
      format_greeting("", "Sam") == "Hey Sam, I'm here.")
check("template without the placeholder is spoken as-is",
      format_greeting("The usual greeting.", "Sam")
      == "The usual greeting.")
check("stray whitespace is collapsed",
      format_greeting("  Hi   {caller}  ", "Sam") == "Hi Sam")


class _TTS:
    def __init__(self):
        self.spoken = []

    def speak(self, text, *a, **kw):
        self.spoken.append(text)


def _greeter_app():
    app = FakeApp()
    app.tts = _TTS()
    return app


vcp.GREET_DELAY = 0.02      # keep the suite fast; restore in `finally`
try:
    p = VideoCallPlugin()
    papp = _greeter_app()
    p.set_app(papp)
    p._enter_call(caller="Alexander")
    _t.sleep(0.2)
    check("answering greets the caller exactly once",
          papp.tts.spoken == ["Hey Alexander, I'm here."],
          f"got {papp.tts.spoken}")
    p._enter_call(caller="Somebody Else")   # already in call -> guard
    _t.sleep(0.1)
    check("a second _enter_call does not greet again",
          papp.tts.spoken == ["Hey Alexander, I'm here."],
          f"got {papp.tts.spoken}")
    p._exit_call()
    check("exiting the call cancels any pending greeting",
          p._greet_timer is None)

    # The call drops (or is declined) inside the delay window: nobody is
    # left on the line, so Adam must not greet an empty room.
    q = VideoCallPlugin()
    qapp = _greeter_app()
    q.set_app(qapp)
    q._enter_call(caller="Sam")
    q._exit_call()
    _t.sleep(0.15)
    check("a call that ends during the delay never greets an empty room",
          qapp.tts.spoken == [], f"got {qapp.tts.spoken}")

    # No TTS bound (early boot): must degrade to silence, not raise.
    r = VideoCallPlugin()
    r.set_app(FakeApp())          # no .tts attribute
    r._enter_call(caller="Sam")
    _t.sleep(0.15)
    check("greeting with no TTS bound is a silent no-op",
          r._in_call is True)
    r._exit_call()
finally:
    vcp.GREET_DELAY = _DEFAULT_GREET_DELAY

_vsrc = open(vcp.__file__, encoding="utf8").read()
check("both answer paths pass the caller's name to _enter_call",
      _vsrc.count("_enter_call(caller=") == 2,
      f"got {_vsrc.count('_enter_call(caller=')}")
check("the greeting is scheduled from _enter_call only (once per call)",
      _vsrc.count("self._schedule_greeting(caller)") == 1)
check("shutdown leaves the call, which cancels the greeting",
      '_exit_call(" shutting down")' in _vsrc)
check("greeting is advertised in the plugin's default config",
      "greeting" in VideoCallPlugin().get_default_config())
if isinstance(_root_cfg, dict) and isinstance(
        _root_cfg.get("VideoCallPlugin"), dict):
    check("the greeting is set in the live plugin config",
          _root_cfg["VideoCallPlugin"]["config"].get("greeting")
          == DEFAULT_CALL_GREETING)
else:
    print("[SKIP] root plugin_config.json is not present")

# ---------------- incoming Facebook messages ----------------
from plugins.video_call_plugin import (parse_messages,
                                       parse_messages_payload)

check("messages JS reads unread chat rows and the open thread",
      "unread" in vcp.MESSAGES_JS.lower()
      and '[role="main"]' in vcp.MESSAGES_JS
      and '[dir=auto]' in vcp.MESSAGES_JS
      and '[dir="auto"]' in vcp.MESSAGES_JS)
check("messages JS refuses to read the login page",
      "ready: false" in vcp.MESSAGES_JS
      and 'input[type="password"]' in vcp.MESSAGES_JS)
check("messages JS skips Adam's own side of the thread",
      "> mid" in vcp.MESSAGES_JS and "own message" in vcp.MESSAGES_JS)
check("messages JS filters delivery/system noise",
      "active now" in vcp.MESSAGES_JS
      and "message sent" in vcp.MESSAGES_JS)

_ready, _msgs = parse_messages_payload(json.dumps({
    "ready": True,
    "messages": [
        {"from": "David Bednarz", "text": "  hi   Adam ",
         "url": "https://www.messenger.com/e2ee/t/1187500027016105/"},
        {"from": "David Bednarz", "text": "hi Adam",
         "url": "https://www.messenger.com/e2ee/t/1187500027016105/"},
        {"from": "", "text": "skip me"},
        "not a dict",
    ],
}))
check("message payload parsed, deduped and normalised",
      _ready is True and len(_msgs) == 1
      and _msgs[0]["from"] == "David Bednarz"
      and _msgs[0]["text"] == "hi Adam"
      and _msgs[0]["url"]
      == "https://www.messenger.com/e2ee/t/1187500027016105/",
      repr(_msgs))
check("message payload key is stable",
      _msgs and _msgs[0]["key"]
      == "https://www.messenger.com/e2ee/t/1187500027016105/|David Bednarz|hi Adam")
check("logged-out page is not ready",
      parse_messages_payload('{"ready": false, "messages": []}')
      == (False, []))
check("junk message payload -> not ready / empty",
      parse_messages_payload(None) == (False, [])
      and parse_messages_payload("garbage") == (False, [])
      and parse_messages("null") == [])
check("bare list payload still accepted",
      parse_messages('[{"from":"Bob","text":"yo"}]')
      == [{"key": "|Bob|yo", "from": "Bob", "text": "yo",
           "url": ""}])
check("bad thread url is dropped, message kept",
      parse_messages('{"ready":true,"messages":[{"from":"Bob",'
                     '"text":"yo","url":"https://evil.example/t/1"}]}')
      == [{"key": "|Bob|yo", "from": "Bob", "text": "yo",
           "url": ""}])
check("watch_messages is on by default",
      VideoCallPlugin().get_default_config().get("watch_messages") is True)


class _MsgApp:
    def __init__(self):
        self._turn_active = False
        self.messages = []
        self.shown = []
        self.began = 0
        self.queries = 0

    def _after(self, ms, fn, *a):
        fn(*a)

    def _display(self, *args):
        self.shown.append(args)

    def _begin_user_turn(self):
        self.began += 1

    def _query_llm(self):
        self.queries += 1


_mp = VideoCallPlugin()
_mapp = _MsgApp()
_mp.set_app(_mapp)
_real_eval_port = vcp.cdp_eval_port
try:
    vcp.cdp_eval_port = lambda port, expr, timeout=6.0: json.dumps(
        {"ready": True, "messages": [
            {"from": "David", "text": "old unread",
             "url": "https://www.messenger.com/e2ee/t/7/"}]})
    _mp._poll_incoming_messages(1)
    check("first logged-in scan is a silent baseline",
          _mp._messages_ready is True and not _mp._pending_messages)
    _mp._flush_pending_messages()
    check("baseline messages are never handed to Adam",
          _mapp.queries == 0 and _mapp.messages == [])

    vcp.cdp_eval_port = lambda port, expr, timeout=6.0: json.dumps(
        {"ready": True, "messages": [
            {"from": "David", "text": "old unread",
             "url": "https://www.messenger.com/e2ee/t/7/"},
            {"from": "David", "text": "new hello",
             "url": "https://www.messenger.com/e2ee/t/7/"}]})
    _mp._poll_incoming_messages(1)
    check("a new message is queued once", len(_mp._pending_messages) == 1)
    _mp._poll_incoming_messages(1)
    check("the same message is not queued twice",
          len(_mp._pending_messages) == 1)

    _mapp._turn_active = True
    _mp._flush_pending_messages()
    check("a running turn defers the incoming message",
          _mapp.queries == 0 and len(_mp._pending_messages) == 1)
    _mapp._turn_active = False
    _mp._flush_pending_messages()
    check("free turn receives the message as a user turn",
          _mapp.queries == 1 and len(_mapp.messages) == 1
          and _mapp.messages[0]["role"] == "user"
          and "Facebook Messenger message from David"
          in _mapp.messages[0]["content"]
          and "new hello" in _mapp.messages[0]["content"]
          and "send_message" in _mapp.messages[0]["content"])
    check("sender's name is shown in chat, not as a system note",
          _mapp.shown and _mapp.shown[0][0] == "David"
          and _mapp.shown[0][1] == "new hello"
          and _mapp.shown[0][2] is False and _mapp.shown[0][3] is True,
          repr(_mapp.shown))
    _mp._flush_pending_messages()
    check("queue is empty after dispatch",
          not _mp._pending_messages and _mapp.queries == 1)

    # The login page must not set the baseline; a message arriving after
    # login is still announced.
    _lp = VideoCallPlugin()
    _lapp = _MsgApp()
    _lp.set_app(_lapp)
    vcp.cdp_eval_port = lambda port, expr, timeout=6.0: json.dumps(
        {"ready": False, "messages": []})
    _lp._poll_incoming_messages(1)
    check("logged-out poll leaves the baseline unset",
          _lp._messages_ready is False)
    vcp.cdp_eval_port = lambda port, expr, timeout=6.0: json.dumps(
        {"ready": True, "messages": [
            {"from": "David", "text": "old unread from before",
             "url": "https://www.messenger.com/e2ee/t/7/"}]})
    _lp._poll_incoming_messages(1)
    _lp._flush_pending_messages()
    check("first logged-in scan after login is the baseline",
          _lp._messages_ready is True and _lapp.queries == 0)
    vcp.cdp_eval_port = lambda port, expr, timeout=6.0: json.dumps(
        {"ready": True, "messages": [
            {"from": "David", "text": "old unread from before",
             "url": "https://www.messenger.com/e2ee/t/7/"},
            {"from": "David", "text": "first after login",
             "url": "https://www.messenger.com/e2ee/t/7/"}]})
    _lp._poll_incoming_messages(1)
    _lp._flush_pending_messages()
    check("a new message after login is delivered",
          _lapp.queries == 1 and "first after login" in
          _lapp.messages[0]["content"])
finally:
    vcp.cdp_eval_port = _real_eval_port

check("watch loop polls messages and flushes them when no call rings",
      "self._poll_incoming_messages(port)" in vsrc
      and "self._flush_pending_messages()" in vsrc)
check("incoming messages are held during a call",
      "if app is None or self._in_call:" in vsrc)
_prompt_incoming = _prompts.messenger_prompt([VideoCallPlugin()]) or ""
check("system prompt teaches incoming Messenger messages",
      "[Facebook Messenger message from" in _prompt_incoming
      and "send_message" in _prompt_incoming)

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
