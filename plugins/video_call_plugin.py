#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
video_call_plugin.py — video calls right in the chat window.

Facebook exposes no API for placing Messenger calls, so the only honest
way to do this is to open the REAL messenger.com in a `--app` Chrome
window positioned over the existing chat panel, without changing the
Sepian chat layout, and drive it through Chrome's DevTools Protocol (CDP).

Commands (via plugin.execute(command, args)):
    open_video_contacts  -> opens the clickable contacts picker; the
                            USER chooses who to call (pick = consent).
    start_video_call     -> args: name (matched against the contacts
                            file) or url. Shows a one-click confirm
                            (camera + mic consent), then opens the
                            thread in the chat area and best-effort
                            presses the video-call button.
    end_video_call       -> closes the browser, restores the full chat.
    sync_video_contacts  -> reads the conversation list off the open
                            (logged-in) messenger page into the file.
    listen_for_calls     -> opens messenger (if needed) and watches for
                            INCOMING calls; args: auto_answer (bool).
                            While any messenger page is open the watcher
                            runs by default (notify-only); auto-answer
                            only fires when the virtual camera + mic are
                            ready (never silently exposes the real cam).
    answer_incoming_call -> pick up the currently ringing call (this
                            IS the per-call consent).
    decline_incoming_call-> refuse the currently ringing call.
    send_message         -> args: name (matched against the contacts file)
                            or url, message. Sends a Facebook Messenger
                            message from David's logged-in session: opens
                            the thread, types the text and presses Enter.
                            Reuses the open Messenger browser or starts a
                            short hidden one on the same profile.

Incoming messages: while the watcher runs, new messages sent to Adam on
Messenger (unread conversations and new bubbles in the open thread) are
shown in the chat and handed to Adam's conversation so he can answer. The
first scan is a silent baseline, so old unread chats are not replayed.

Contacts live in ~/sepian_server_mount/video_contacts.json:
    [{"name": "Alice", "url": "https://www.messenger.com/t/<thread>"}]
The browser profile (sepian_server_mount/video_profile) keeps the
Facebook login across runs — the user logs in ONCE.

Pure helpers are module-level so tests can import them without Tk.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

try:
    from sepian_plugin import SepianPlugin
except Exception:  # standalone import for unit testing
    SepianPlugin = object  # type: ignore

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore


PLUGIN_NAME = "VideoCallPlugin"

# Read at call time (tests patch these).
CONTACTS_FILE = Path.home() / "sepian_server_mount" / "video_contacts.json"
PROFILE_DIR = Path.home() / "sepian_server_mount" / "video_profile"
CHROME_BIN = "google-chrome"

# Chrome's window frame vs. content origin: --window-size/-position may
# or may not include the titlebar depending on the WM. Tuned against a
# live screenshot (see the video-call e2e); adjust here if decorations
# change.
DECOR_DX = 0
DECOR_DY = 0


# --------------------------------------------------------------------- #
# Contacts file (pure)
# --------------------------------------------------------------------- #

def load_contacts(path: Optional[Path] = None) -> List[Dict[str, str]]:
    """Read the contacts file. Missing/corrupt files -> empty list."""
    p = Path(path or CONTACTS_FILE)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out = []
    for c in data:
        if isinstance(c, dict) and (c.get("name") or c.get("url")):
            out.append({"name": str(c.get("name") or "").strip(),
                        "url": str(c.get("url") or "").strip()})
    return out


def save_contacts(contacts: List[Dict[str, str]],
                  path: Optional[Path] = None) -> None:
    p = Path(path or CONTACTS_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(contacts, indent=2), encoding="utf-8")
    tmp.replace(p)


def find_contact(contacts: List[Dict[str, str]],
                 name: str) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Resolve a user-typed name to exactly one contact.

    Exact (case-insensitive) match wins; otherwise a unique substring of
    the name or URL. Ambiguity and misses return an error string so the
    model can ask the user to pick instead of guessing.
    """
    if not contacts:
        return None, ("contacts list is empty — add contacts to "
                      "video_contacts.json or run sync_video_contacts")
    n = (name or "").strip().casefold()
    if not n:
        return None, "empty contact name"
    exact = [c for c in contacts
             if (c.get("name") or "").strip().casefold() == n]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, f"multiple contacts named {name!r} — be more specific"
    subs = [c for c in contacts
            if n in (c.get("name") or "").strip().casefold()
            or n in (c.get("url") or "").casefold()]
    if len(subs) == 1:
        return subs[0], None
    if len(subs) > 1:
        names = ", ".join((c.get("name") or "?") for c in subs)
        return None, f"ambiguous ({names}) — pick one"
    return None, f"no contact matching {name!r}"


# --------------------------------------------------------------------- #
# Browser / DevTools plumbing (pure where possible)
# --------------------------------------------------------------------- #

def chrome_bin() -> str:
    for c in (CHROME_BIN, "google-chrome-stable", "chromium",
              "chromium-browser"):
        p = shutil.which(c)
        if p:
            return p
    return CHROME_BIN


def chrome_argv(url: str, x: int, y: int, w: int, h: int, port: int,
                browser: Optional[str] = None,
                profile: Optional[Path] = None,
                headless: bool = False) -> List[str]:
    """argv for an app-mode Chrome window covering the chat panel.

    With headless=True a short hidden browser is started instead (used
    for sending a message when no Messenger window is open).
    """
    args = [browser or chrome_bin()]
    if headless:
        args.append("--headless=new")
    args.append(url if headless else f"--app={url}")
    return args + [
        f"--user-data-dir={profile or PROFILE_DIR}",
        f"--window-position={x + DECOR_DX},{y + DECOR_DY}",
        f"--window-size={w},{h}",
        f"--remote-debugging-port={port}",
        # Chrome >=111 rejects DevTools websockets whose Origin isn't
        # allow-listed (403). The client also suppresses its Origin
        # header (see cdp_eval), but keep the flag so any origin works.
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
        "--noerrdialogs",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        # Let the video call use camera/mic without Chrome's own prompt
        # stealing a click (the app already asked for consent).
        "--use-fake-ui-for-media-stream",
        "--autoplay-policy=no-user-gesture-required",
        "--disable-features=Translate",
    ]


def parse_devtools_port(text: str) -> Optional[int]:
    """First line of Chrome's DevToolsActivePort file -> int port."""
    try:
        return int((text or "").strip().splitlines()[0])
    except Exception:
        return None


def read_devtools_port(profile: Optional[Path] = None) -> Optional[int]:
    f = Path(profile or PROFILE_DIR) / "DevToolsActivePort"
    try:
        return parse_devtools_port(f.read_text(encoding="utf-8"))
    except Exception:
        return None


def find_profile_port(profile: Optional[Path] = None,
                      proc_dir: str = "/proc") -> Optional[int]:
    """Recover a running Chrome's --remote-debugging-port from /proc.

    Chrome 154 on this box does NOT leave a DevToolsActivePort file
    behind, so read_devtools_port() can't rediscover a browser this
    process didn't start (e.g. after an app restart). Matching our
    unique --user-data-dir in cmdline finds it; helper processes carry
    the profile arg too but not the port flag, so only candidates with
    the flag qualify. Parsing is substring-based (not NUL-splitting)
    because this Chrome joins its argv with SPACES in /proc. The
    caller must port_alive() the result.
    """
    marker = f"--user-data-dir={Path(profile or PROFILE_DIR)}"
    port_key = "--remote-debugging-port="
    try:
        pids = [d for d in os.listdir(proc_dir) if d.isdigit()]
    except Exception:
        return None
    for pid in pids:
        try:
            with open(os.path.join(proc_dir, pid, "cmdline"), "rb") as fh:
                raw = fh.read().decode("utf-8", "replace")
        except Exception:
            continue
        i = raw.find(marker)
        if i < 0:
            continue
        end = i + len(marker)
        # Whole-token match: reject profiles that merely extend ours.
        if end < len(raw) and raw[end] not in (" ", "\0"):
            continue
        j = raw.find(port_key)
        if j < 0:
            continue
        digits = ""
        for ch in raw[j + len(port_key):]:
            if not ch.isdigit():
                break
            digits += ch
        if digits:
            return int(digits)
    return None


def free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def port_alive(port: Optional[int]) -> bool:
    if not port or requests is None:
        return False
    try:
        return requests.get(f"http://127.0.0.1:{port}/json/version",
                            timeout=0.6).ok
    except Exception:
        return False


def page_targets(port: int, timeout: float = 2.0) -> List[Dict[str, Any]]:
    """All page targets on a live port, messenger.com pages first."""
    if requests is None:
        return []
    try:
        targets = requests.get(f"http://127.0.0.1:{port}/json",
                               timeout=timeout).json()
    except Exception:
        return []
    if not isinstance(targets, list):
        return []
    pages = [t for t in targets
             if isinstance(t, dict) and t.get("type") == "page"
             and t.get("webSocketDebuggerUrl")]
    return (sorted(pages, key=lambda t: 0 if "messenger.com" in
                   (t.get("url") or "") else 1))


def cdp_page_ws(port: int, timeout: float = 2.0) -> Optional[str]:
    """WebSocket URL of the messenger page target on a live port.

    app-mode Chrome opens with about:blank FIRST, so "the first page"
    is the wrong one: ring detection, Answer clicks and the video-call
    click would all silently evaluate against a blank document (the
    page returns null and parse_incoming never fires). Prefer the
    messenger.com page; fall back to the first page only if there is
    no messenger page open (e.g. contacts sync)."""
    pages = page_targets(port, timeout)
    return pages[0]["webSocketDebuggerUrl"] if pages else None


def trusted_click(ws: Optional[str], target: str = "answer") -> Optional[str]:
    """Click a ringing-call control with a TRUSTED input event.

    Messenger's call buttons are pointer-driven: a synthetic
    `el.click()` is reported as "clicked accept" yet no call connects,
    because the page's pointer/mouse handlers never see it. So resolve
    the control's centre (ANSWER_POINT_JS) and dispatch real mouse
    events through CDP Input, which the page cannot tell apart from a
    human click. Falls back to the synthetic click if anything is
    missing. Returns a short description of what happened.
    """
    if not ws:
        return None
    raw = cdp_eval(ws, _click_js(target, "point"), 5.0)
    try:
        pt = json.loads(raw) if isinstance(raw, str) and raw.startswith("{") \
            else None
    except Exception:
        pt = None
    if not pt or "x" not in pt:
        return cdp_eval(ws, _click_js(target, "click"), 4.0)
    x, y = int(pt["x"]), int(pt["y"])
    base = {"x": x, "y": y, "button": "left", "clickCount": 1,
            "buttons": 1}
    cdp_command(ws, "Input.dispatchMouseEvent",
                dict(base, type="mouseMoved", buttons=0))
    ok = cdp_command(ws, "Input.dispatchMouseEvent",
                     dict(base, type="mousePressed"))
    cdp_command(ws, "Input.dispatchMouseEvent",
                {"x": x, "y": y, "button": "left", "clickCount": 1,
                 "buttons": 0, "type": "mouseReleased"})
    if ok is None:
        return cdp_eval(ws, _click_js(target, "click"), 4.0)
    return (f"trusted click at ({x},{y}) on "
            f"{pt.get('label') or '(icon-only)'}")


def find_ring(port: Optional[int]) -> Optional[Tuple[str, dict]]:
    """First page that reports a ringing call -> (ws_url, parse dict).

    The incoming-call UI can mount on the facebook.com tab instead of
    messenger.com, so every page is probed (messenger first) — checking
    only one page means a ring there is never seen. No match -> None."""
    if not port:
        return None
    for t in page_targets(port):
        ws = t.get("webSocketDebuggerUrl")
        if not ws:
            continue
        inc = parse_incoming(cdp_eval(ws, INCOMING_JS, 2.5))
        if inc:
            return ws, inc
    return None


def cdp_eval(ws_url: str, expression: str,
             timeout: float = 6.0) -> Optional[str]:
    """Runtime.evaluate over CDP -> the expression's value (or None)."""
    try:
        import websocket
    except Exception:
        return None
    ws = None
    try:
        # Chrome >=111 403s websockets that carry an Origin header it
        # doesn't allow-list; sending NO Origin is always accepted.
        ws = websocket.create_connection(ws_url, timeout=timeout,
                                         suppress_origin=True)
        ws.send(json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True,
                       "awaitPromise": True},
        }))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                res = msg.get("result", {}).get("result", {})
                return res.get("value")
    except Exception:
        return None
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def cdp_eval_port(port: Optional[int], expression: str,
                  timeout: float = 6.0) -> Optional[str]:
    if not port:
        return None
    ws = cdp_page_ws(port)
    if not ws:
        return None
    return cdp_eval(ws, expression, timeout)


def browser_ws_url(port: Optional[int]) -> Optional[str]:
    """The browser-level DevTools websocket (for Browser.* commands)."""
    if not port or requests is None:
        return None
    try:
        return requests.get(f"http://127.0.0.1:{port}/json/version",
                            timeout=2.0).json().get("webSocketDebuggerUrl")
    except Exception:
        return None


def set_window_bounds(port: Optional[int], bounds: Dict[str, Any]) -> bool:
    """Browser.setWindowBounds — resize/move the call window.

    Messenger's call UI collapses the video in a small window. Answering
    therefore opens the window at a usable call size; ending a call
    restores it over the full-size chat panel.
    """
    ws = browser_ws_url(port)
    if not ws:
        return False
    wid = None
    for t in page_targets(port):
        r = cdp_command(ws, "Browser.getWindowForTarget",
                        {"targetId": t.get("id")})
        if isinstance(r, dict) and r.get("windowId"):
            wid = r["windowId"]
            break
    if wid is None:
        return False
    # Browser.setWindowBounds answers with {} on success, so "not None"
    # is the success test (bool({}) would report a failure that worked).
    return cdp_command(ws, "Browser.setWindowBounds",
                       {"windowId": wid, "bounds": bounds}) is not None


def browser_close(port: Optional[int]) -> bool:
    """Gracefully close a Chrome we don't own a Popen handle for."""
    if not port or requests is None:
        return False
    # Prefer the HTTP endpoint: Chrome 154 doesn't leave a
    # DevToolsActivePort file behind, so the file path alone can't
    # close a browser we inherited from a previous run.
    browser_ws = None
    try:
        browser_ws = requests.get(
            f"http://127.0.0.1:{port}/json/version", timeout=2.0
        ).json().get("webSocketDebuggerUrl")
    except Exception:
        browser_ws = None
    if not browser_ws:
        try:
            lines = (Path(PROFILE_DIR) / "DevToolsActivePort").read_text(
                encoding="utf-8").splitlines()
            browser_ws = lines[1]
        except Exception:
            return False
    try:
        import websocket
        ws = websocket.create_connection(browser_ws, timeout=2.0,
                                         suppress_origin=True)
        ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
        try:
            ws.recv()
        except Exception:
            pass  # Chrome drops the socket as it exits — that's success
        ws.close()
        return True
    except Exception:
        return False


# --------------------------------------------------------------------- #
# Page JS (best-effort — Messenger's DOM is React soup)
# --------------------------------------------------------------------- #

# Click the first visible control that looks like the video-call button.
VIDEO_CLICK_JS = """
(() => {
  const want = /(video call|start video|video chat|video|call)/i;
  const skip = /(mute|speaker|volume|end call|leave)/i;
  const els = [...document.querySelectorAll(
      '[aria-label], [title], [data-tooltip]')];
  for (const e of els) {
    const txt = (e.getAttribute('aria-label') || e.getAttribute('title')
                 || e.getAttribute('data-tooltip') || '');
    if (want.test(txt) && !skip.test(txt) && e.offsetParent !== null) {
      e.click();
      return 'clicked: ' + txt.slice(0, 80);
    }
  }
  return 'no video-call button found (press the video icon manually)';
})()
"""

# Collect conversation links + titles from an open messenger page.
# Messenger's current UI uses RELATIVE hrefs (/e2ee/t/<id>/, /t/<id>/)
# and glues name+preview inside each row — so match on the href shape,
# split the name from [dir=auto] children, and drop nav-surface links
# (Chats/Archive/Marketplace/Requests, which reuse the active id).
SYNC_JS = """
(() => {
  const out = {}, score = {};
  const isSurface = (s) =>
      /^(chats|archive|inbox|messenger|marketplace|requests)$/i.test(s)
      || s.includes('\u00b7');
  const clean = (s) => (s || '').trim().replace(/\\s+/g, ' ')
      .replace(/^(open )?(chat|conversation) with\\s*/i, '').slice(0, 80);
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.getAttribute('href') || '';
    const m = href.match(/\\/(e2ee\\/)?t\\/(\\d+)/);
    if (!m) continue;
    if (/\\/(marketplace|requests|archived)\\/t\\//.test(href)) continue;
    const aria = (a.getAttribute('aria-label') || '').trim();
    let name = '';
    for (const el of a.querySelectorAll('[dir=auto]')) {
      const t = clean(el.textContent);
      if (t && !isSurface(t)) { name = t; break; }
    }
    if (!name) {
      const t = clean(aria || a.getAttribute('title') || '');
      if (t && !isSurface(t)) name = t;
    }
    if (!name) continue;
    // e2ee conversation rows outrank surface tabs sharing the id.
    const s = (m[1] ? 4 : 1) + (aria ? -3 : 1);
    if (!(m[2] in score) || s > score[m[2]]) {
      score[m[2]] = s;
      out[m[2]] = {name: name, url: location.origin + href.split('?')[0]};
    }
  }
  const res = {};
  for (const k in out) res[out[k].name] = out[k].url;
  return JSON.stringify(res);
})()
"""


# Detect a ringing incoming call. Messenger shows Answer/Decline
# controls with accessible names; the modal also carries the caller's
# name. Best-effort (React soup) — returns JSON or null.
INCOMING_JS = """
(() => {
  const vis = (e) => (e.offsetParent !== null) || e.getClientRects().length > 0;
  const own = (e) => ((e.getAttribute('aria-label') || e.textContent || '') + '')
      .replace(/\\s+/g, ' ').trim();
  const CTL = 'button,[role=button],[role=menuitem]';
  // Messenger's incoming-call UI, observed live 2026-10-02:
  //   "Decline" + an accept control labelled "Accept" OR "Join video
  //   chat", the tab title reads "<Caller> is calling", and the accept
  //   button is sometimes icon-only. Nothing is ever labelled "answer".
  //
  // The accept and decline controls MUST live in the same widget: a page
  // also carries unrelated "Join video chat" (chat header) and "Call
  // back" (call log) buttons, and pairing a real Decline with one of
  // those clicked a profile link instead of answering.
  const ACCEPT = /^(accept|answer|join|join video chat|join voice call|connect)\\b/i;
  const DECLINE = /^(decline|reject|ignore)\\b/i;
  const RING = /incoming\\s+(video\\s+|voice\\s+)?call|ringing|calling you|is calling/i;

  // Candidate widgets: every dialog, plus the ancestors of any Decline
  // control (Messenger often renders the ring without role=dialog).
  // Small widgets only, and never body/html: a page-level container
  // trivially holds both the real Decline and an unrelated "Join video
  // chat" in the chat header, which is how a profile link got clicked
  // instead of answering. Smallest-first wins.
  const widgets = [];
  const add = (e) => {
    if (!e || e === document.body || e === document.documentElement) return;
    if (widgets.includes(e)) return;
    let n = 0;
    try { n = e.querySelectorAll(CTL).length; } catch (x) { return; }
    if (n === 0 || n > 8) return;
    widgets.push(e);
  };
  for (const d of document.querySelectorAll('[role=dialog]')) add(d);
  for (const e of document.querySelectorAll(CTL)) {
    if (vis(e) && DECLINE.test(own(e))) {
      add(e.parentElement);
      add(e.parentElement && e.parentElement.parentElement);
    }
  }
  widgets.sort((a, b) => a.querySelectorAll(CTL).length
                       - b.querySelectorAll(CTL).length);

  let accept = null, decline = null, host = null;
  for (const w of widgets) {
    // No label filter here: Messenger's accept button is sometimes
    // icon-only (no accessible name at all), and requiring a label is
    // exactly what made a real ring undetectable.
    const ctl = [...w.querySelectorAll(CTL)].filter((e) => vis(e)
        && own(e).length <= 60);
    if (!ctl.length) continue;
    const dec = ctl.find((e) => DECLINE.test(own(e)));
    if (!dec) continue;
    const good = ctl.filter((e) => e !== dec && !DECLINE.test(own(e))
                             && !RING.test(own(e)));
    const acc = good.find((e) => ACCEPT.test(own(e)));
    // Either a labelled accept, or (icon-only case) a single other
    // control in this widget.
    const pick = acc || (good.length === 1 ? good[0] : null);
    if (pick) { accept = pick; decline = dec; host = w; break; }
  }
  if (!accept) return null;

  // Caller name: the tab title is reliable while ringing ("Alexander is
  // calling"); the widget text is a fallback (it is mostly UI chrome).
  let name = '';
  const title = (document.title || '').replace(/^\\(\\d+\\)\\s*/, '').trim();
  const tm = title.match(/^(.{1,60}?)\\s*(?:is calling|messaged you)/i);
  if (tm) name = tm[1].trim();
  if (!name && host && host.innerText) {
    const CHROME = /end-to-end|encrypted|messenger|skip to|search|chats|marketplace|requests|notifications|active now/i;
    const lines = host.innerText.split(/\\n+/).map((s) => s.trim())
        .filter((s) => s.length > 1 && s.length < 70);
    name = lines.find((s) => !RING.test(s) && !CHROME.test(s)
        && !/^(answer|accept|decline|reject|join|video|audio|mute|message|ignore|later|call|close)$/i
            .test(s)) || '';
  }
  return JSON.stringify({answer: true, decline: true, name: name,
                        accept: own(accept).slice(0, 40)});
})()
"""

# Incoming Messenger messages. Best-effort over React soup: two sources.
#   1) unread rows in the conversation list (aria/status marker + preview);
#   2) incoming bubbles in the open thread, separated from Adam's own
#      messages by geometry (the other person is on the left half).
# Returns {ready: bool, messages: [{from, text, url}]}; ready=false means
# the page is the login screen, so the caller must not take a baseline.
MESSAGES_JS = r"""
(() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const vis = (e) => !!e && ((e.offsetParent !== null) || e.getClientRects().length > 0);
  const login = !!document.querySelector(
      'input[type="password"], input[name="pass"], input[name="email"], #email, #pass')
      || /^\/(login|checkpoint|recover|reg)/.test(location.pathname || '');
  if (login) return JSON.stringify({ready: false, messages: []});
  const out = [], seen = new Set();
  const add = (from, text, url) => {
    from = clean(from).slice(0, 80);
    text = clean(text).slice(0, 2000);
    url = String(url || '').split('?')[0];
    if (!from || !text) return;
    if (/^(you|adam|adam legion)$/i.test(from)) return;
    if (/^(active now|seen|sent|delivered|sending|failed to send|message sent|enter to send)$/i
        .test(text)) return;
    const key = url + '|' + from + '|' + text;
    if (seen.has(key)) return;
    seen.add(key);
    out.push({from: from, text: text, url: url});
  };
  const isSurface = (s) =>
      /^(chats|archive|inbox|messenger|marketplace|requests)$/i.test(s)
      || s.includes('\u00b7');
  const cleanName = (s) => clean(s)
      .replace(/^(open )?(chat|conversation) with\s*/i, '').slice(0, 80);
  const threadLinks = [...document.querySelectorAll('a[href]')].filter((a) => {
    const h = a.getAttribute('href') || '';
    return /\/(e2ee\/)?t\/\d+/.test(h)
        && !/\/(marketplace|requests|archived)\/t\//.test(h) && vis(a);
  });
  const ariaOf = (e) => clean(
      (e.getAttribute('aria-label') || '') + ' '
      + (e.getAttribute('title') || ''));

  // 1. Unread conversation rows in the chat list.
  for (const a of threadLinks) {
    const row = a.closest('[role="listitem"], [role="row"], li') || a;
    let unread = /unread|new message/i.test(ariaOf(a) + ' ' + ariaOf(row));
    if (!unread) {
      for (const n of row.querySelectorAll(
          '[aria-label], [title], [role="status"]')) {
        if (/unread|new message/i.test(
            ariaOf(n) + ' ' + clean(n.textContent))) { unread = true; break; }
      }
    }
    if (!unread) continue;
    let from = '';
    for (const el of a.querySelectorAll('[dir=auto]')) {
      const t = cleanName(el.textContent);
      if (t && !isSurface(t)) { from = t; break; }
    }
    if (!from) {
      const m = (ariaOf(a) + ' ' + ariaOf(row)).match(
          /(?:unread(?:\s+message)?\s+from|new message from|message from)\s+([^:,.]{1,80})/i);
      if (m) from = clean(m[1]);
    }
    if (!from) from = cleanName(ariaOf(a));
    const texts = [...a.querySelectorAll('[dir=auto]')]
        .map((el) => clean(el.textContent)).filter(Boolean);
    let text = texts.length > 1 ? texts[texts.length - 1] : '';
    if (!text) {
      let body = clean(a.innerText || a.textContent || '');
      if (from && body.toLowerCase().startsWith(from.toLowerCase()))
        body = body.slice(from.length);
      body = body.replace(/\u00b7/g, ' ').replace(
          /\b(\d+\s*[mhdw]|just now|yesterday|mon|tue|wed|thu|fri|sat|sun|\d{1,2}:\d{2}\s*(?:am|pm)?)\b/gi,
          ' ');
      text = clean(body);
    }
    const href = a.getAttribute('href') || '';
    const url = location.origin + href.split('?')[0];
    if (from && text) add(from, text, url);
  }

  // 2. Incoming bubbles in the open conversation (left side only).
  const main = document.querySelector('[role="main"]')
      || document.querySelector(
          '[aria-label*="Conversation" i], [aria-label*="Chat" i]');
  if (main) {
    const box = main.getBoundingClientRect();
    const mid = box.left + box.width / 2;
    const title = clean((document.title || '')
        .replace(/^\(\d+\)\s*/, '')
        .replace(/\s*[\u00b7|-]\s*Messenger.*$/i, ''));
    let from = title && !/^(messenger|chats?)$/i.test(title) ? title : '';
    if (!from) {
      const hdr = main.querySelector('h1, h2, [role="heading"]');
      if (hdr) from = cleanName(hdr.textContent);
    }
    let rows = [...main.querySelectorAll(
        '[role="row"], [role="listitem"], [data-scope="messages_table"] [dir="auto"]')];
    if (!rows.length) rows = [...main.querySelectorAll('[dir="auto"]')];
    const seenRows = new Set();
    for (const e of rows) {
      if (seenRows.has(e) || !vis(e)) continue;
      seenRows.add(e);
      const r = e.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      if (r.left + r.width / 2 > mid) continue;  // own message (right)
      if (r.top < box.top + 40) continue;        // header/title, not a bubble
      let bubbles = [...e.querySelectorAll('[dir="auto"]')];
      if (!bubbles.length) bubbles = [e];
      for (const b of bubbles) {
        if (!vis(b)) continue;
        const br = b.getBoundingClientRect();
        if (br.width <= 0 || br.height <= 0) continue;
        if (br.left + br.width / 2 > mid) continue;
        if (br.top < box.top + 40) continue;
        const t = clean(b.innerText || b.textContent || '');
        if (!t || t.length > 2000) continue;
        if (/^(seen|sent|delivered|active now|today|yesterday)$/i.test(t))
          continue;
        add(from || 'Messenger', t, location.origin + (location.pathname || ''));
      }
    }
  }
  return JSON.stringify({ready: true, messages: out});
})()
"""


def parse_messages_payload(raw: Any) -> Tuple[bool, List[Dict[str, str]]]:
    """CDP value of MESSAGES_JS -> (ready, messages).

    Accepts the object payload and a bare list (older shape/tests). A
    missing, malformed or logged-out answer yields ready=False or an empty
    list, never an exception.
    """
    if raw is None:
        return False, []
    if isinstance(raw, (dict, list)):
        data = raw
    else:
        s = str(raw).strip()
        if not s or s in ("null", "undefined", "None"):
            return False, []
        try:
            data = json.loads(s)
        except Exception:
            return False, []
    if isinstance(data, list):
        ready, items = True, data
    elif isinstance(data, dict):
        ready = bool(data.get("ready", True))
        items = data.get("messages") if isinstance(
            data.get("messages"), list) else []
    else:
        return False, []
    out: List[Dict[str, str]] = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        frm = " ".join(str(item.get("from") or "").split())[:80]
        text = " ".join(str(item.get("text") or "").split())[:2000]
        if not frm or not text:
            continue
        url_raw = str(item.get("url") or "").strip()
        url = ""
        if url_raw:
            canon, err = normalize_thread_url(url_raw)
            if not err:
                url = canon or ""
        key = f"{url}|{frm}|{text}"
        if key in seen:
            continue
        seen.add(key)
        out.append({"key": key, "from": frm, "text": text, "url": url})
    return ready, out


def parse_messages(raw: Any) -> List[Dict[str, str]]:
    """CDP value of MESSAGES_JS -> list of incoming messages."""
    return parse_messages_payload(raw)[1]


# Click the accept / decline control of a ringing call. The accept
# control has no "answer" wording (icon-only), so it is found the same
# structural way INCOMING_JS finds it — never by clicking a container.
# Click (or locate) the accept / decline control of a ringing call.
# __TARGET__ = 'answer' | 'decline';  __MODE__ = 'click' | 'point'.
#
# The accept control has no "answer" wording ("Accept", "Join video
# chat", or icon-only), so it is located structurally, and it must share
# a widget with the Decline: a page-level container trivially pairs a
# real Decline with the chat header's unrelated "Join video chat", and
# clicking that opened a profile instead of answering.
#
# 'point' mode returns the control's centre so the caller can dispatch a
# TRUSTED input event (Input.dispatchMouseEvent). Messenger's call
# buttons are pointer-driven, and a synthetic el.click() can be ignored
# by them - which is why the log showed a successful "clicked accept"
# while no call ever connected.
_CLICK_TMPL = """
(() => {
  const which = "__TARGET__";
  const mode = "__MODE__";
  const vis = (e) => (e.offsetParent !== null) || e.getClientRects().length > 0;
  const own = (e) => ((e.getAttribute('aria-label') || e.textContent || '') + '')
      .replace(/\\s+/g, ' ').trim();
  const CTL = 'button,[role=button],[role=menuitem]';
  const ACCEPT = /^(accept|answer|join|join video chat|join voice call|connect)\\b/i;
  const DECLINE = /^(decline|reject|ignore)\\b/i;
  const RING = /incoming\\s+(video\\s+|voice\\s+)?call|ringing|calling you|is calling/i;
  const widgets = [];
  const add = (e) => {
    if (!e || e === document.body || e === document.documentElement) return;
    if (widgets.includes(e)) return;
    let n = 0;
    try { n = e.querySelectorAll(CTL).length; } catch (x) { return; }
    if (n === 0 || n > 8) return;
    widgets.push(e);
  };
  for (const d of document.querySelectorAll('[role=dialog]')) add(d);
  for (const e of document.querySelectorAll(CTL)) {
    if (vis(e) && DECLINE.test(own(e))) {
      add(e.parentElement);
      add(e.parentElement && e.parentElement.parentElement);
    }
  }
  widgets.sort((a, b) => a.querySelectorAll(CTL).length
                       - b.querySelectorAll(CTL).length);
  for (const w of widgets) {
    const ctl = [...w.querySelectorAll(CTL)].filter((e) => vis(e)
        && own(e).length <= 60);
    if (!ctl.length) continue;
    const dec = ctl.find((e) => DECLINE.test(own(e)));
    if (!dec) continue;
    let target = null;
    if (which === 'decline') {
      target = dec;
    } else {
      const good = ctl.filter((e) => e !== dec && !DECLINE.test(own(e))
                               && !RING.test(own(e)));
      target = good.find((e) => ACCEPT.test(own(e)))
           || (good.length === 1 ? good[0] : null);
    }
    if (!target) continue;
    if (mode === 'point') {
      const r = target.getBoundingClientRect();
      return JSON.stringify({x: Math.round(r.left + r.width / 2),
                             y: Math.round(r.top + r.height / 2),
                             label: own(target).slice(0, 40)});
    }
    target.click();
    return (which === 'decline' ? 'clicked decline: ' : 'clicked accept: ')
           + (own(target) || '(icon-only)');
  }
  return 'no ' + which + ' control in a ringing widget';
})()
"""
def _click_js(target: str, mode: str) -> str:
    return (_CLICK_TMPL.replace("__TARGET__", target)
                    .replace("__MODE__", mode))


ANSWER_CLICK_JS = _click_js("answer", "click")
DECLINE_CLICK_JS = _click_js("decline", "click")
ANSWER_POINT_JS = _click_js("answer", "point")
DECLINE_POINT_JS = _click_js("decline", "point")


# --------------------------------------------------------------------- #
# getUserMedia routing (the caller must never see the real webcam)
# --------------------------------------------------------------------- #
# Chrome picks the FIRST camera it enumerates for getUserMedia and on
# this machine that is David's C920 — proven live on the messenger
# page: enumerateDevices returned ["HD Pro Webcam C920", "Adam Virtual
# Camera"] and getUserMedia({video:true}) grabbed the C920. Chrome
# reads V4L2 directly, so PipeWire/wpctl defaults don't influence it
# (device 95 doesn't even own a PipeWire Source node). Re-route at the
# JS level instead: prefer the Adam devices when they exist, keep the
# page's original choice otherwise (real cam only reachable when the
# virtual stack is down, which answer_decision already refuses to
# auto-answer).
MEDIA_PATCH_JS = r"""
(() => {
  if (window.__adamGumPatch) return 'already';
  const md = navigator.mediaDevices;
  if (!md || !md.getUserMedia) return 'no mediaDevices';
  const orig = md.getUserMedia.bind(md);
  const find = (kind, re) => md.enumerateDevices().then((ds) => {
    const d = ds.find((x) => x.kind === kind && re.test(x.label || ''));
    return d ? d.deviceId : null;
  }).catch(() => null);
  // VIDEO is re-pointed at Adam's virtual camera (Chrome grabs the
  // first camera otherwise, which is the real webcam).
  //
  // AUDIO is deliberately left alone: the caller picks up David's
  // regular microphone, which hears Adam's TTS acoustically from the TV
  // (adam_tts is looped to the default sink = the TV). That is how it
  // worked from the start and it is what David wants. Chrome cannot be
  // given a virtual mic at all: it hides Pulse monitor sources and
  // binds its capture device at startup, so adam_mic.monitor is
  // unreachable and moving the system default would deafen Adam's own
  // voice pipeline (see sepianDNA.md § caller audio).
  md.getUserMedia = function (constraints) {
    const c = Object.assign({}, constraints || {});
    return Promise.all([
      c.video ? find('videoinput', /adam virtual/i) : null,
    ]).then(([vid]) => {
      if (vid) {
        c.video = Object.assign({}, (c.video === true ? {} : c.video),
                                 {deviceId: {exact: vid}});
      }
      return orig(c);
    });
  };
  window.__adamGumPatch = true;
  return 'patched';
})()
"""


def cdp_command(ws_url: str, method: str,
                params: Optional[Dict[str, Any]] = None,
                timeout: float = 6.0) -> Optional[Dict[str, Any]]:
    """Send one CDP command -> its result dict (or None on error)."""
    try:
        import websocket
    except Exception:
        return None
    ws = None
    try:
        ws = websocket.create_connection(ws_url, timeout=timeout,
                                         suppress_origin=True)
        ws.send(json.dumps({"id": 1, "method": method,
                            "params": params or {}}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                if "error" in msg:
                    return None
                return msg.get("result") or {}
    except Exception:
        return None
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def install_gum_patch(port: Optional[Any]) -> Optional[str]:
    """Route getUserMedia to Adam's virtual camera/mic.

    `port` may be a CDP port (the messenger page is chosen) or an
    already-resolved page ws URL (the ring's own page). Runs
    MEDIA_PATCH_JS on the live document AND registers it with
    Page.addScriptToEvaluateOnNewDocument so every future navigation
    (messenger reloads, chat switches) is patched before its own JS
    runs. Returns the live evaluation ('patched'/'already'/...)."""
    ws = port if isinstance(port, str) else cdp_page_ws(port) if port else None
    if not ws:
        return None
    cdp_command(ws, "Page.enable")
    cdp_command(ws, "Page.addScriptToEvaluateOnNewDocument",
                {"source": MEDIA_PATCH_JS, "runImmediately": True})
    return cdp_eval(ws, MEDIA_PATCH_JS, 4.0)


# --------------------------------------------------------------------- #
# Incoming-call policy (pure)
# --------------------------------------------------------------------- #

def parse_incoming(raw: Any) -> Optional[Dict[str, Any]]:
    """CDP result of INCOMING_JS -> ringing-call dict, or None.

    None means "nothing is ringing" (also covers CDP errors, the JS
    literal null, and malformed payloads).
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s in ("null", "undefined", "None"):
        return None
    try:
        data = json.loads(s)
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get("answer"):
        return None
    return {"answer": True, "decline": bool(data.get("decline")),
            "name": str(data.get("name") or "").strip()[:80]}


def answer_decision(detect: Optional[Dict[str, Any]], auto: bool,
                    ready: bool) -> str:
    """Watcher policy for one ring: 'ignore' | 'answer' | 'notify' | 'blocked'.

    auto-answer NEVER fires unless the virtual camera + mic are ready —
    otherwise the caller would silently see David's real webcam.
    """
    if not detect or not detect.get("answer"):
        return "ignore"
    if not auto:
        return "notify"
    return "answer" if ready else "blocked"


# What Messenger shows once a call is over. Observed live (2026-10-28)
# on the groupcall page after a real call with 'Alexander':
#   "Alexander F Sall | Call ended | Redial | Redial | Close | Close | ..."
CALL_ENDED_JS = r"""
(() => {
  const b = (document.body && document.body.innerText) || '';
  return JSON.stringify({ended: /\bcall ended\b|\bredial\b/i.test(b)});
})()
"""


def parse_call_ended(raw: Any) -> bool:
    """True when the page reports the call is over.

    A malformed or missing answer counts as NOT ended: the caller is
    still on the line, and guessing wrong would drop Adam out of
    conversation mode mid-sentence.
    """
    try:
        d = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:
        return False
    return bool(isinstance(d, dict) and d.get("ended"))


# ---- greeting on connect ---------------------------------------------- #
DEFAULT_CALL_GREETING = "Hey {caller}, I'm here."
# Right after the Accept click Messenger still shows 'Loading...':
# Facebook's audio pipeline is not up yet, and words spoken into that
# window are simply lost. Give the call a moment to connect first.
GREET_DELAY = 2.5


def format_greeting(template: str, caller: str = "") -> str:
    """Fill the call-greeting template with the caller's name.

    `{caller}` may be an empty string (the ring never named anyone), so
    it fills with 'there' — 'Hey , I'm here.' would be nonsense. Whitespace
    is collapsed, and an empty/missing template falls back to the default
    rather than speaking nothing.
    """
    text = (template or "").strip() or DEFAULT_CALL_GREETING
    name = (caller or "").strip()
    if "{caller}" in text:
        text = text.replace("{caller}", name or "there")
    return " ".join(text.split())


# --------------------------------------------------------------------- #
# Sending Messenger messages (pure helpers + CDP)
# --------------------------------------------------------------------- #

MAX_MESSAGE_CHARS = 4000

# Messenger's DOM is React soup, so the composer and Send button are found
# by role/label and position, never by generated class names.
_COMPOSER_PICK_JS = r"""
  const vis = (e) => (e.offsetParent !== null) || (e.getClientRects().length > 0);
  const label = (e) => ((e.getAttribute('aria-label') || e.getAttribute('placeholder')
      || e.getAttribute('data-placeholder') || '') + '')
      .replace(/\s+/g, ' ').trim();
  const pick = () => {
    const cands = [...document.querySelectorAll(
        '[contenteditable]:not([contenteditable="false"]), [role="textbox"], textarea')]
        .filter(vis);
    let best = null, bestScore = -1;
    for (const e of cands) {
      const l = label(e);
      const role = (e.getAttribute('role') || '').toLowerCase();
      const ce = (e.getAttribute('contenteditable') || '').toLowerCase();
      if (!(role === 'textbox' || ce === 'true' || ce === 'plaintext-only'
            || e.tagName === 'TEXTAREA')) continue;
      if (/search/i.test(l)) continue;
      let s = 0;
      if (/message|write a message|type a message|send a message/i.test(l)) s += 4;
      if (ce === 'true' || ce === 'plaintext-only' || e.tagName === 'TEXTAREA') s += 1;
      if (role === 'textbox') s += 1;
      const r = e.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) s += 1;
      if (r.top > window.innerHeight * 0.4) s += 1;
      if (s > bestScore) { best = e; bestScore = s; }
    }
    return best;
  };
  const isLogin = () => {
    const pw = !!document.querySelector(
        'input[type="password"], input[name="pass"], input[name="email"], #email, #pass');
    const p = (location.pathname || '').toLowerCase();
    return pw || /^\/(login|checkpoint|recover|reg)/.test(p);
  };
"""

THREAD_STATE_JS = "(() => {\n" + _COMPOSER_PICK_JS + r"""
  const e = pick();
  if (e) {
    const r = e.getBoundingClientRect();
    return JSON.stringify({state: 'ready', label: label(e),
        x: Math.round(r.left + r.width / 2),
        y: Math.round(r.top + r.height / 2)});
  }
  if (isLogin()) return JSON.stringify({state: 'login'});
  return JSON.stringify({state: 'loading', title: document.title || '',
                         url: location.href});
})()
"""

FOCUS_COMPOSER_JS = "(() => {\n" + _COMPOSER_PICK_JS + r"""
  const e = pick();
  if (!e) return JSON.stringify({state: isLogin() ? 'login' : 'loading'});
  window.__sepianComposer = e;
  try { e.focus(); } catch (x) {}
  try {
    if (e.tagName === 'TEXTAREA' || e.tagName === 'INPUT') {
      const n = (e.value || '').length;
      e.setSelectionRange(n, n);
    } else {
      const range = document.createRange();
      range.selectNodeContents(e);
      range.collapse(false);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    }
  } catch (x) {}
  return JSON.stringify({state: 'ready', label: label(e)});
})()
"""

COMPOSER_TEXT_JS = "(() => {\n" + _COMPOSER_PICK_JS + r"""
  let e = window.__sepianComposer;
  if (!e || !e.isConnected) { e = pick(); window.__sepianComposer = e; }
  if (!e) return JSON.stringify({state: 'missing', text: ''});
  const text = (e.value !== undefined && e.value !== null) ? e.value
      : (e.innerText || e.textContent || '');
  return JSON.stringify({state: 'ready', text: String(text)});
})()
"""

SEND_BUTTON_JS = r"""
(() => {
  const vis = (e) => (e.offsetParent !== null) || (e.getClientRects().length > 0);
  const own = (e) => ((e.getAttribute('aria-label') || e.getAttribute('title')
      || e.textContent || '') + '').replace(/\s+/g, ' ').trim();
  const want = /^(send|send now|press enter to send)$/i;
  const skip = /(voice|mic|emoji|attach|photo|sticker|gif|search|edit|delete|remove)/i;
  for (const e of document.querySelectorAll('button,[role="button"],[aria-label]')) {
    if (!vis(e)) continue;
    const t = own(e);
    if (!t || t.length > 40 || !want.test(t) || skip.test(t)) continue;
    const r = e.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    return JSON.stringify({x: Math.round(r.left + r.width / 2),
                           y: Math.round(r.top + r.height / 2), label: t});
  }
  return null;
})()
"""


def normalize_thread_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (canonical thread URL, error) for a Messenger conversation."""
    raw = str(url or "").strip()
    if not raw:
        return None, "missing Messenger conversation url"
    if raw.startswith("/"):
        raw = "https://www.messenger.com" + raw
    try:
        parsed = urlparse(raw)
    except Exception as e:
        return None, f"invalid Messenger url: {e}"
    if parsed.scheme.lower() != "https":
        return None, "the Messenger url must start with https://"
    host = (parsed.hostname or "").lower()
    if host not in ("messenger.com", "www.messenger.com"):
        return None, "the url is not a messenger.com conversation"
    path = parsed.path or ""
    if not re.fullmatch(r"/(?:e2ee/)?t/\d+/?", path):
        return None, "the url is not a Messenger conversation link"
    canonical = "https://www.messenger.com" + path
    if not canonical.endswith("/"):
        canonical += "/"
    return canonical, None


def normalize_message_text(text: Any) -> Tuple[Optional[str], Optional[str]]:
    """Return (clean message text, error) for a message to send."""
    raw = str(text if text is not None else "")
    if "\x00" in raw:
        return None, "the message contains a NUL character"
    body = raw.replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]", "", body).strip()
    if not body:
        return None, "the message is empty"
    if len(body) > MAX_MESSAGE_CHARS:
        return None, (f"the message is too long ({len(body)} characters; "
                      f"the limit is {MAX_MESSAGE_CHARS})")
    return body, None


def parse_thread_state(raw: Any) -> Optional[Dict[str, Any]]:
    if raw is None:
        return None
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    state = str(data.get("state") or "")
    if state not in ("ready", "login", "loading"):
        return None
    return {"state": state, "label": str(data.get("label") or ""),
            "title": str(data.get("title") or ""),
            "url": str(data.get("url") or "")}


def parse_composer_text(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("state") != "ready":
        return None
    return str(data.get("text") or "")


def composer_is_empty(text: Any) -> bool:
    cleaned = (str(text or "").replace("\u200b", "")
               .replace("\ufeff", "").strip())
    return not cleaned


def _insert_js(text: str) -> str:
    return ("(() => { const e = window.__sepianComposer; if (!e) return false; "
            "e.focus(); try { return document.execCommand('insertText', false, "
            + json.dumps(text) + "); } catch (x) { return false; } })()")


def _parse_point(raw: Any) -> Optional[Tuple[int, int]]:
    if not raw:
        return None
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    try:
        return int(data["x"]), int(data["y"])
    except Exception:
        return None


class _CdpSession:
    """One DevTools websocket for several commands (typing is many events)."""

    def __init__(self, ws_url: str, timeout: float = 6.0):
        import websocket
        self._ws = websocket.create_connection(
            ws_url, timeout=timeout, suppress_origin=True)
        self._next_id = 0

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass

    def command(self, method: str,
                params: Optional[Dict[str, Any]] = None
                ) -> Optional[Dict[str, Any]]:
        self._next_id += 1
        mid = self._next_id
        try:
            self._ws.send(json.dumps({"id": mid, "method": method,
                                      "params": params or {}}))
            while True:
                msg = json.loads(self._ws.recv())
                if msg.get("id") == mid:
                    if "error" in msg:
                        return None
                    return msg.get("result") or {}
        except Exception:
            return None

    def evaluate(self, expression: str) -> Any:
        result = self.command("Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
            "awaitPromise": True})
        if not isinstance(result, dict):
            return None
        return (result.get("result") or {}).get("value")

    def insert_text(self, text: str) -> bool:
        return self.command("Input.insertText", {"text": text}) is not None

    def click(self, x: int, y: int) -> bool:
        base = {"x": x, "y": y, "button": "left", "clickCount": 1,
                "buttons": 1}
        self.command("Input.dispatchMouseEvent",
                     dict(base, type="mouseMoved", buttons=0))
        pressed = self.command("Input.dispatchMouseEvent",
                               dict(base, type="mousePressed"))
        self.command("Input.dispatchMouseEvent",
                     {"x": x, "y": y, "button": "left", "clickCount": 1,
                      "buttons": 0, "type": "mouseReleased"})
        return pressed is not None

    def press_enter(self, modifiers: int = 0) -> bool:
        key = {"key": "Enter", "code": "Enter",
               "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
               "modifiers": modifiers}
        down = self.command("Input.dispatchKeyEvent",
                            dict(key, type="keyDown", text="\r",
                                 unmodifiedText="\r"))
        self.command("Input.dispatchKeyEvent", dict(key, type="keyUp"))
        return down is not None

    def type_char(self, ch: str) -> None:
        self.command("Input.dispatchKeyEvent", {
            "type": "keyDown", "key": ch, "text": ch,
            "unmodifiedText": ch})
        self.command("Input.dispatchKeyEvent", {
            "type": "keyUp", "key": ch})


def _wait_composer_empty(session: _CdpSession, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = parse_composer_text(session.evaluate(COMPOSER_TEXT_JS))
        if text is not None and composer_is_empty(text):
            return True
        time.sleep(0.25)
    return False


def type_and_send(ws_url: Optional[str], body: str) -> Dict[str, Any]:
    """Type body into the thread's message box and send it.

    Returns ok=True only after the message box empties, which is how
    Messenger shows that the message was accepted. Enter is tried first;
    when Messenger is set to keep Enter as a newline, the Send button is
    clicked instead.
    """
    if not ws_url:
        return {"ok": False, "error": "no Messenger page open in the browser"}
    try:
        session = _CdpSession(ws_url)
    except Exception as e:
        return {"ok": False, "error": f"could not connect to the browser: {e}"}
    try:
        focus = parse_thread_state(session.evaluate(FOCUS_COMPOSER_JS))
        if not focus or focus.get("state") != "ready":
            return {"ok": False, "error": "could not find the Messenger message box"}

        def has_text() -> bool:
            text = parse_composer_text(session.evaluate(COMPOSER_TEXT_JS))
            return text is not None and not composer_is_empty(text)

        session.insert_text(body)
        time.sleep(0.3)
        typed = has_text()
        if not typed:
            # Fallback 1: execCommand fires input/beforeinput for React.
            session.evaluate(_insert_js(body))
            time.sleep(0.3)
            typed = has_text()
        if not typed:
            # Fallback 2: real key events, character by character.
            session.evaluate(FOCUS_COMPOSER_JS)
            for ch in body:
                if ch == "\n":
                    session.press_enter(modifiers=8)  # Shift+Enter
                else:
                    session.type_char(ch)
                time.sleep(0.005)
            time.sleep(0.3)
            typed = has_text()
        if not typed:
            return {"ok": False,
                    "error": "could not type the message into the Messenger "
                             "message box"}

        time.sleep(0.2)
        session.press_enter()
        if _wait_composer_empty(session, 4.0):
            return {"ok": True, "method": "enter"}
        point = _parse_point(session.evaluate(SEND_BUTTON_JS))
        if point:
            session.click(point[0], point[1])
            if _wait_composer_empty(session, 4.0):
                return {"ok": True, "method": "button"}
        return {"ok": False,
                "error": "the message stayed in the message box, so it was "
                         "not sent"}
    finally:
        session.close()


def wait_for_thread(port: Optional[int], timeout: float = 20.0
                    ) -> Dict[str, Any]:
    """Poll the Messenger page until its composer appears or login is needed."""
    last: Dict[str, Any] = {"state": "loading"}
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = parse_thread_state(cdp_eval_port(port, THREAD_STATE_JS, 2.5))
        if data:
            last = data
            if data["state"] in ("ready", "login"):
                return data
        time.sleep(0.4)
    return last


def launch_headless(url: str, profile: Optional[Path] = None,
                    timeout: float = 20.0
                    ) -> Tuple[subprocess.Popen, int]:
    """Start a short hidden Chrome on the Messenger profile."""
    port = free_port()
    argv = chrome_argv(url, 80, 60, 1100, 820, port, profile=profile,
                       headless=True)
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"chrome exited immediately (code {proc.returncode})")
        if port_alive(port):
            return proc, port
        time.sleep(0.3)
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        pass
    raise RuntimeError("chrome did not open DevTools in time")


def close_browser_proc(proc: Optional[subprocess.Popen],
                       port: Optional[int]) -> bool:
    """Close the short browser used for sending a message."""
    if port and browser_close(port) and proc is not None:
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    return True


# --------------------------------------------------------------------- #
# Plugin
# --------------------------------------------------------------------- #

class VideoCallPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Video calls in a Chrome window over the chat panel (Messenger)."""

    def __init__(self):
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = {}
        self.status_callback = None
        self._app = None
        self._proc: Optional[subprocess.Popen] = None
        self._port: Optional[int] = None
        self._raiser: Optional[threading.Thread] = None
        self._raiser_stop = threading.Event()
        self._watcher: Optional[threading.Thread] = None
        self._watch_stop = threading.Event()
        self._auto_answer = False
        self._call_window_grown = False
        self._last_reopen = 0.0
        self._in_call = False
        self._call_watch: Optional[threading.Thread] = None
        self._call_watch_stop = threading.Event()
        self._greet_timer: Optional[threading.Timer] = None
        # Incoming Messenger messages: seen keys, silent first-scan
        # baseline, and messages waiting for a free turn.
        self._seen_messages: set = set()
        self._messages_ready = False
        self._pending_messages: List[Dict[str, str]] = []
        self._message_lock = threading.Lock()

    # ---- SepianPlugin surface ------------------------------------------ #

    def get_description(self) -> str:
        return ("Facebook Messenger in the chat window: sends messages as "
                "David to contacts in the logged-in Messenger page, receives "
                "incoming messages and hands them to Adam, opens "
                "Messenger over the full-size chat panel with a clickable "
                "contacts list, watches for and can answer incoming calls "
                "(auto-answer optional; the virtual camera must be running "
                "for the caller to see Adam).")

    def get_commands(self) -> List[str]:
        return ["open_video_contacts", "start_video_call",
                "end_video_call", "sync_video_contacts",
                "listen_for_calls", "answer_incoming_call",
                "decline_incoming_call", "send_message"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"browser": "", "auto_answer": False,
                "greeting": DEFAULT_CALL_GREETING,
                "watch_messages": True}

    def on_config_update(self):
        b = (self.config or {}).get("browser")
        if isinstance(b, str) and b:
            global CHROME_BIN
            CHROME_BIN = b

    def set_app(self, app) -> None:
        self._app = app
        self._maybe_auto_arm()

    def _maybe_auto_arm(self) -> None:
        """Arm the incoming-call listener on our own once the UI is up.

        Auto-answer being enabled in the config is a standing decision
        ("arm it permanently"), but the watcher used to live only inside
        a `listen_for_calls` command — so after every app restart Adam
        was deaf until David happened to say the words again (this is
        exactly how the first live call went unanswered). With
        auto_answer configured, arm a few seconds after boot: bring the
        virtual camera + mic up, then start watching.

        Runs in a worker thread because _cmd_listen needs Tk geometry
        via _after_result (blocking the Tk thread would deadlock), and
        is best-effort: any failure is announced in chat, never fatal.
        """
        if not self._auto_enabled():
            # Silent skip = 'Adam never hears the ring' with nothing in
            # any log to explain it. Log the reason.
            print("[video] auto-arm SKIPPED: auto-answer is off "
                  "(say 'answer the call' manually or enable it in "
                  "Messenger settings)", flush=True)
            return
        if not (self.config or {}).get("auto_arm", True):
            print("[video] auto-arm SKIPPED: auto_arm config is off",
                  flush=True)
            return
        app = self._app
        if app is None:
            return
        print("[video] auto-arm scheduled (+5s): bring up camera/mic, "
              "then watch for rings", flush=True)

        def arm() -> None:
            # Boot is busy: the Tk thread is still laying out widgets and
            # running the emotion classifier's first load, so
            # _cmd_listen's _after_result(video_pane) can time out (it
            # waits only 3s) and answer "no video geometry". That used to
            # be swallowed whole — arm() only caught exceptions, and
            # _cmd_listen reports geometry failure as a normal dict — so
            # Adam came up deaf to calls with nothing in the log. Retry
            # with a backoff, and announce a soft failure too.
            last = None
            for attempt in range(6):
                try:
                    self._auto_prepare_devices()
                    last = self._cmd_listen({})
                except Exception as e:
                    last = {"ok": False, "error": str(e)}
                if isinstance(last, dict) and last.get("ok"):
                    print("[video] auto-armed: watching for incoming "
                          "calls (devices_ready="
                          f"{self._devices_ready()})", flush=True)
                    return
                # Nothing ringing is a race worth retrying; a hard error
                # (no DevTools, browser refused) is not.
                err = str((last or {}).get("error") or "")
                if "geometry" not in err.lower():
                    break
                time.sleep(4.0)
            if last:
                msg = ("[video] auto-arm did not start: "
                       + str((last or {}).get("error") or last))
                print(msg, flush=True)
                self._notify(msg)

        try:
            app._after(5000, lambda: threading.Thread(target=arm,
                                                      daemon=True).start())
        except Exception:
            pass

    def _auto_prepare_devices(self) -> None:
        """Start the avatar camera + virtual mic if they are not up.

        Only ever called on our own initiative when auto-answer is
        armed (standing consent to answer), and never touches the real
        webcam: the feeder writes Adam's avatar into the loopback.
        """
        if self._devices_ready():
            return
        app = self._app
        try:
            vc = app.plugin_manager.get_plugin("VirtualCamPlugin")
            if vc is None:
                return
            st = vc.execute("virtual_cam_status", {}) or {}
            vid = st.get("video") or {}
            aud = st.get("audio") or {}
            if vid.get("module_loaded") and not vid.get("feeder_running"):
                vc.execute("start_avatar_camera", {})
            # Gate on the MOVER, not just on the sinks. The sinks
            # (adam_tts / adam_mic) are PulseAudio modules that PERSIST
            # across app restarts, but the mover is a `pactl subscribe`
            # thread that lives inside VirtualCamPlugin's process and
            # dies with it. Testing only for the sinks therefore
            # reported "audio is up" on every restart after the first,
            # start_virtual_audio was skipped, no mover existed to move
            # TTS onto adam_tts — and the readiness gate went False,
            # silently blocking auto-answer forever. (Live evidence: a
            # ring was detected and logged, then
            # "decision=blocked auto=True ready=False".)
            # start_virtual_audio is idempotent — it only loads modules
            # it does not already have and restarts the mover if dead —
            # so calling it here when the mover is missing is safe.
            if not (aud.get("tts_sink") and aud.get("mic_sink")) \
                    or not aud.get("mover"):
                vc.execute("start_virtual_audio", {})
        except Exception:
            pass

    def _pactl(self, *args: str) -> str:
        try:
            return subprocess.run(["pactl", *args], timeout=5,
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,
                                  text=True).stdout.strip()
        except Exception:
            return ""

    # ---- caller-audio routing ------------------------------------------ #
    # Where the caller hears Adam: Chrome hides Pulse *monitor* sources
    # from enumerateDevices and binds its capture device at browser
    # startup, so the virtual mic has to reach it as a REAL capture
    # device — which is what VirtualCamPlugin builds with snd-aloop
    # ("Adam Voice"). MEDIA_PATCH_JS then picks it by label. Nothing
    # here touches the system default source, so David's microphone and
    # every other app are unaffected.
    # (Rejected after live testing: pactl set-default-source — even a
    # long-running arecord follows it, which would deafen Adam's own
    # voice pipeline; and PULSE_SOURCE env — Chrome drops it before it
    # reaches Pulse.)

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = (command or "").strip().lower()
        if cmd in ("send_message", "message", "send_facebook_message"):
            return self._cmd_send_message(args or {})
        if cmd == "open_video_contacts":
            return self._cmd_open(args or {})
        if cmd == "start_video_call":
            return self._cmd_start(args or {})
        if cmd == "end_video_call":
            return self._cmd_end(args or {})
        if cmd == "sync_video_contacts":
            return self._cmd_sync(args or {})
        if cmd == "listen_for_calls":
            return self._cmd_listen(args or {})
        if cmd == "answer_incoming_call":
            return self._cmd_pickup(args or {})
        if cmd == "decline_incoming_call":
            return self._cmd_decline(args or {})
        return {"ok": False, "error": f"unknown command: {command!r}"}

    # ---- commands ------------------------------------------------------ #

    def _cmd_open(self, args: Dict[str, Any]) -> Dict[str, Any]:
        app = self._app
        if app is None:
            return {"ok": False, "error": "plugin not bound to the app yet"}
        contacts = load_contacts()

        def pick(contact: Dict[str, str]) -> None:
            # Picking IS the consent for this path.
            threading.Thread(target=self._start, args=(contact, True),
                             daemon=True).start()

        try:
            app._after(0, app._video_contacts_dialog, contacts, pick)
        except Exception as e:
            return {"ok": False, "error": f"could not open picker: {e}"}
        return {"ok": True, "shown": True, "count": len(contacts),
                "contacts": [(c.get("name") or c.get("url") or "?")
                             for c in contacts],
                "note": "Contacts picker opened; the user chooses who "
                        "to call."}

    def _cmd_start(self, args: Dict[str, Any]) -> Dict[str, Any]:
        app = self._app
        if app is None:
            return {"ok": False, "error": "plugin not bound to the app yet"}
        name = str(args.get("name") or "").strip()
        url = str(args.get("url") or "").strip()
        if url:
            contact = {"name": name or url, "url": url}
        elif name:
            contact, err = find_contact(load_contacts(), name)
            if not contact:
                return {"ok": False, "error": err or f"no contact {name!r}"}
        else:
            return {"ok": False,
                    "error": "pass a contact name (or call "
                             "open_video_contacts for the picker)"}

        # Camera + mic consent for a direct, named call.
        def go() -> None:
            threading.Thread(target=self._start, args=(contact, True),
                             daemon=True).start()

        try:
            app._after(0, app._video_confirm_call,
                       contact.get("name") or "contact", go)
        except Exception as e:
            return {"ok": False, "error": f"could not ask for consent: {e}"}
        return {"ok": True, "confirm_shown": True,
                "contact": contact.get("name") or "",
                "note": "A confirm dialog is open asking the user to "
                        "start the video call (camera + mic). The "
                        "browser opens over the chat panel once "
                        "confirmed."}

    def _cmd_end(self, args: Dict[str, Any]) -> Dict[str, Any]:
        self._exit_call("hung up by David")
        self._restore_call_window(self._live_port())
        self.shutdown()
        app = self._app
        if app is not None:
            try:
                app._after(0, app._video_pane_hide)
                app._after(0, app._display, "System",
                           "[video] video window closed.", True)
            except Exception:
                pass
        return {"ok": True, "note": "video window closed; full chat "
                                    "restored."}

    def _cmd_sync(self, args: Dict[str, Any]) -> Dict[str, Any]:
        port = self._port or read_devtools_port()
        if not port_alive(port):
            return {"ok": False,
                    "error": "no open messenger page — open a "
                             "conversation first (start_video_call with "
                             "a url), log in once, then run sync again"}
        raw = cdp_eval_port(port, SYNC_JS, timeout=8)
        try:
            data = json.loads(raw or "{}")
        except Exception:
            data = {}
        if not isinstance(data, dict) or not data:
            return {"ok": False,
                    "error": "no conversations found on the current "
                             "page (logged in? on messenger.com?)"}
        contacts = load_contacts()
        known = {(c.get("url") or "") for c in contacts}
        added = 0
        for nm, u in data.items():
            u = str(u).strip()
            if u and u not in known:
                contacts.append({"name": str(nm).strip(), "url": u})
                known.add(u)
                added += 1
        save_contacts(contacts)
        return {"ok": True, "added": added, "total": len(contacts),
                "contacts": [c.get("name") or "" for c in contacts]}

    # ---- sending messages ---------------------------------------------- #

    @staticmethod
    def _pane_geometry(app) -> Tuple[int, int, int, int]:
        """Chat panel rect, or a normal window when the view has no pane.

        The web view has no video pane (_video_pane_show returns None), so
        the browser still opens in a normal window instead of failing.
        """
        geo = None
        try:
            geo = app._after_result(app._video_pane_show)
        except Exception:
            geo = None
        if geo:
            return tuple(int(v) for v in geo)
        try:
            from Xlib import display as xdisplay
            d = xdisplay.Display()
            g = d.screen().root.get_geometry()
            w, h = int(g.width), int(g.height)
            if w > 0 and h > 0:
                bw = min(1100, max(600, int(w * 0.7)))
                bh = min(820, max(500, int(h * 0.8)))
                return max(0, (w - bw) // 2), max(0, (h - bh) // 2), bw, bh
        except Exception:
            pass
        return (80, 60, 1100, 820)

    def _messenger_login_error(self) -> Dict[str, Any]:
        return {
            "ok": False,
            "login_required": True,
            "error": ("Messenger is not signed in in the browser profile. "
                      "Open the Messenger window (Menu -> Messenger -> "
                      "Listen for calls) and log in once, then try again."),
        }

    @staticmethod
    def _navigate(port: Optional[int], url: str) -> bool:
        ws = cdp_page_ws(port) if port else None
        if not ws:
            return False
        res = cdp_command(ws, "Page.navigate", {"url": url})
        return isinstance(res, dict) and not res.get("errorText")

    def _sync_contacts_from_port(self, port: Optional[int]) -> int:
        """Read the conversation list off the page and save new contacts."""
        raw = cdp_eval_port(port, SYNC_JS, timeout=8)
        try:
            data = json.loads(raw or "{}")
        except Exception:
            data = {}
        if not isinstance(data, dict) or not data:
            return 0
        contacts = load_contacts()
        known = {(c.get("url") or "") for c in contacts}
        added = 0
        for nm, u in data.items():
            u = str(u).strip()
            if u and u not in known:
                contacts.append({"name": str(nm).strip(), "url": u})
                known.add(u)
                added += 1
        if added:
            save_contacts(contacts)
        return added

    def _cmd_send_message(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Send a Facebook Messenger message from David's signed-in page."""
        args = args or {}
        name = str(args.get("name") or args.get("contact")
                   or args.get("to") or "").strip()
        url = str(args.get("url") or "").strip()
        if self._in_call:
            return {"ok": False,
                    "error": "a Messenger call is active; cannot send a "
                             "message now"}
        contact = None
        if url:
            url, error = normalize_thread_url(url)
            if error:
                return {"ok": False, "error": error}
            contact = {"name": name or url, "url": url}
        elif not name:
            return {"ok": False,
                    "error": "send_message needs a contact name (args.name) "
                             "or a Messenger thread url"}
        else:
            contact, _err = find_contact(load_contacts(), name)
        body, error = normalize_message_text(
            args.get("message") if args.get("message") is not None
            else args.get("body") if args.get("body") is not None
            else args.get("text"))
        if error:
            return {"ok": False, "error": error}

        live = self._live_port()
        proc = None
        if live is not None:
            try:
                if find_ring(live) is not None:
                    return {"ok": False,
                            "error": "a Messenger call is ringing; answer "
                                     "or decline it before sending a message"}
            except Exception:
                pass
            port = live
            launched = False
        else:
            start_url = (contact.get("url") if isinstance(contact, dict)
                         else None) or "https://www.messenger.com/"
            try:
                proc, port = launch_headless(start_url)
            except Exception as e:
                return {"ok": False,
                        "error": f"could not start the Messenger browser: {e}"}
            launched = True

        try:
            state = wait_for_thread(port, 2.0 if live else 25.0)
            if state.get("state") == "login":
                return self._messenger_login_error()
            if contact is None:
                # A new name: load the conversation list and try again.
                if live or state.get("state") != "ready":
                    self._navigate(port, "https://www.messenger.com/")
                    state = wait_for_thread(port, 25.0)
                    if state.get("state") == "login":
                        return self._messenger_login_error()
                self._sync_contacts_from_port(port)
                contact, err = find_contact(load_contacts(), name)
                if contact is None:
                    return {"ok": False,
                            "error": err or f"no contact matching {name!r}"}
                self._navigate(port, contact.get("url") or "")
                state = wait_for_thread(port, 25.0)
                if state.get("state") == "login":
                    return self._messenger_login_error()
            elif live or state.get("state") != "ready":
                self._navigate(port, contact.get("url") or "")
                state = wait_for_thread(port, 25.0)
                if state.get("state") == "login":
                    return self._messenger_login_error()
            if state.get("state") != "ready":
                return {"ok": False,
                        "error": "could not open the Messenger conversation "
                                 "(the message box did not appear)"}

            result = type_and_send(cdp_page_ws(port), body)
            if not result.get("ok"):
                return result
            who = (contact.get("name") or name or url or "contact").strip()
            try:
                self._notify(f"[messenger] sent a message to {who}.")
            except Exception:
                pass
            return {"ok": True, "sent": True, "contact": who,
                    "message": body,
                    "note": f"Sent a Facebook Messenger message to {who}."}
        finally:
            if launched and proc is not None:
                close_browser_proc(proc, port)

    # ---- incoming calls ------------------------------------------------ #

    def _notify(self, msg: str) -> None:
        app = self._app
        if app is None:
            return
        try:
            app._after(0, app._display, "System", msg, True)
        except Exception:
            pass

    # ---- incoming messages --------------------------------------------- #

    def _messages_enabled(self) -> bool:
        return bool((self.config or {}).get("watch_messages", True))

    def _poll_incoming_messages(self, port: Optional[int]) -> None:
        """Read incoming Messenger messages off the page and queue new ones.

        The first logged-in scan only takes a baseline: old unread
        conversations and existing bubbles are remembered silently, so a
        restart or reload never replays them as if they just arrived.
        """
        if not self._messages_enabled():
            return
        raw = cdp_eval_port(port, MESSAGES_JS, 2.5)
        ready, messages = parse_messages_payload(raw)
        if not ready:
            return
        current = {m["key"] for m in messages}
        if not self._messages_ready:
            self._messages_ready = True
            self._seen_messages.update(current)
            print(f"[video] watch: message baseline set "
                  f"({len(current)} existing message(s) ignored)", flush=True)
            return
        new = [m for m in messages if m["key"] not in self._seen_messages]
        self._seen_messages.update(current)
        if len(self._seen_messages) > 1000:
            self._seen_messages = set(list(self._seen_messages)[-500:])
        for msg in new:
            print(f"[video] watch: message from {msg['from']!r}: "
                  f"{msg['text'][:80]!r}", flush=True)
            with self._message_lock:
                self._pending_messages.append(msg)

    def _flush_pending_messages(self) -> None:
        """Hand queued incoming messages to Adam when a turn is free."""
        app = self._app
        if app is None or self._in_call:
            return
        if getattr(app, "_turn_active", False):
            return
        with self._message_lock:
            if not self._pending_messages:
                return
            msg = self._pending_messages.pop(0)
        who = msg.get("from") or "someone"
        text = msg.get("text") or ""
        url = msg.get("url") or ""
        # Show the sender's name in the chat panel (not a system note).
        try:
            app._after(0, app._display, who, text, False, True)
        except Exception:
            pass
        content = (
            f"[Facebook Messenger message from {who}"
            + (f" \u2014 thread {url}" if url else "") + "]\n"
            + text + "\n"
            "(A real message arrived in your Facebook Messenger. Decide "
            "how to answer. To reply on Messenger use VideoCallPlugin "
            f"send_message with name {who!r} or the thread url"
            + (f" {url!r}" if url else "")
            + ", and message. Do not claim a reply was sent unless the "
            "tool result says ok=true.)"
        )
        try:
            app._begin_user_turn()
        except Exception:
            pass
        # Route the injected turn to the conversation David is looking at
        # (the web app keeps one message list per chat).
        claim = getattr(app, "_claim_background_chat", None)
        if callable(claim):
            try:
                claim()
            except Exception:
                pass
        try:
            app.messages.append({"role": "user", "content": content})
        except Exception as e:
            print(f"[video] could not add the message to the "
                  f"conversation: {e}", flush=True)
            with self._message_lock:
                self._pending_messages.insert(0, msg)
            return
        print(f"[video] handed a Messenger message from {who} to Adam",
              flush=True)
        try:
            app._query_llm()
        except Exception as e:
            print(f"[video] message turn failed: {e}", flush=True)

    def _auto_enabled(self) -> bool:
        return bool(self._auto_answer
                    or (self.config or {}).get("auto_answer"))

    def _live_port(self) -> Optional[int]:
        port = self._port if port_alive(self._port) else None
        if port is None:
            existing = read_devtools_port()
            if port_alive(existing):
                port = existing
                self._port = existing
        if port is None:
            recovered = find_profile_port()
            if port_alive(recovered):
                port = recovered
                self._port = recovered
        return port

    def _devices_ready(self) -> bool:
        """Are Adam's virtual camera + virtual mic up? (Caller would see
        the real webcam otherwise — auto-answer stays off until yes.)"""
        app = self._app
        if app is None:
            return False
        try:
            vc = app.plugin_manager.get_plugin("VirtualCamPlugin")
            if vc is None:
                return False
            st = vc.execute("virtual_cam_status", {}) or {}
            return bool(st.get("ready"))
        except Exception:
            return False

    def _incoming_now(self) -> Tuple[Optional[int],
                                     Optional[Dict[str, Any]],
                                     Optional[str]]:
        """(cdp_port, ring_dict, page_ws_of_the_ring).

        page_ws is where the Answer/Decline click must go: the ring can
        mount on the facebook.com tab while cdp_page_ws() resolves
        messenger.com, so clicking 'the messenger page' would no-op."""
        port = self._live_port()
        if port is None:
            return None, None, None
        ring = find_ring(port)
        if ring is None:
            return port, None, None
        ws, inc = ring
        return port, inc, ws

    def _cmd_listen(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Open messenger if needed and watch for incoming calls."""
        app = self._app
        if app is None:
            return {"ok": False, "error": "plugin not bound to the app yet"}
        if "auto_answer" in args:
            self._auto_answer = bool(args.get("auto_answer"))
        auto = self._auto_enabled()

        port = self._live_port()
        if port is None:
            geo = self._pane_geometry(app)
            if not geo:
                return {"ok": False, "error": "no video geometry"}
            x, y, w, h = geo
            try:
                port, _launched = self._ensure_browser(
                    "https://www.messenger.com/", x, y, w, h)
            except Exception as e:
                return {"ok": False, "error": f"browser failed to start: {e}"}
            if port is None:
                return {"ok": False,
                        "error": "browser opened without DevTools control "
                                 "— close the messenger window and run "
                                 "listen_for_calls again"}
        self._port = port
        self._start_watcher()

        ready = self._devices_ready()
        behavior = ("auto-answer ON: calls are picked up automatically"
                    if auto else
                    "auto-answer OFF: each ring is reported in chat "
                    "(say \"answer the call\" / \"decline the call\")")
        if auto and not ready:
            behavior = ("auto-answer requested but virtual camera/mic "
                        "NOT running — calls will not be auto-answered "
                        "(run start_avatar_camera + start_virtual_audio)")
        devices = ("virtual camera + mic READY" if ready else
                   "virtual camera/mic not running — a caller would see "
                   "your real webcam (start_avatar_camera + "
                   "start_virtual_audio to fix)")
        note = behavior + "; " + devices
        self._notify(f"[video] listening for calls. {note}")
        return {"ok": True, "watching": True, "auto_answer": auto,
                "devices_ready": ready, "note": note}

    def _cmd_pickup(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Manually answer the ringing call — this IS the consent."""
        port, inc, ws = self._incoming_now()
        if port is None:
            return {"ok": False,
                    "error": "no messenger page open — run "
                             "listen_for_calls first"}
        if not inc:
            return {"ok": False,
                    "error": "no incoming call ringing right now"}
        ready = self._devices_ready()
        install_gum_patch(ws or port)  # caller must see the avatar
        self._open_call_window(port)   # tiny frame hides video
        res = trusted_click(ws, "answer")
        self._announce_video(ws)
        clicked = bool(res) and "clicked" in str(res)
        if clicked:
            self._enter_call(caller=inc.get("name") or "")
            self._watch_call_end(port)
        note = ("answered — the caller sees Adam's virtual camera and "
                "hears his voice" if ready else
                "answered, but the virtual camera/mic are NOT running: "
                "the caller sees your REAL webcam and hears your real "
                "mic")
        self._notify(f"[video] answering {inc.get('name') or 'caller'}"
                     f" — {note}")
        return {"ok": clicked, "caller": inc.get("name") or "",
                "devices_ready": ready, "result": res, "note": note}

    def _cmd_decline(self, args: Dict[str, Any]) -> Dict[str, Any]:
        port, inc, ws = self._incoming_now()
        if port is None:
            return {"ok": False,
                    "error": "no messenger page open — run "
                             "listen_for_calls first"}
        if not inc:
            return {"ok": False,
                    "error": "no incoming call ringing right now"}
        res = trusted_click(ws, "decline")
        clicked = bool(res) and "clicked" in str(res)
        self._notify(f"[video] declined the call from "
                     f"{inc.get('name') or 'caller'}.")
        return {"ok": clicked, "caller": inc.get("name") or "",
                "result": res, "note": "call declined."}

    # ---- watcher thread ------------------------------------------------ #

    def _start_watcher(self) -> None:
        """Poll the open messenger page for an incoming-call UI (one
        announcement per ring; dies with the browser)."""
        if self._watcher is not None and self._watcher.is_alive():
            return
        self._watch_stop = threading.Event()
        self._watcher = threading.Thread(target=self._watch_loop,
                                         daemon=True)
        self._watcher.start()

    def _reopen_browser(self) -> None:
        """Bring the Messenger window back after it closed itself.

        Messenger closes its own window when a call ends (observed
        2026-10-02). The watcher used to `break` on a missing browser,
        which silently deafened Adam to every LATER call - he answered
        the first one and nothing after it. Staying armed means
        re-opening instead of exiting the thread.
        """
        now = time.time()
        if getattr(self, "_last_reopen", 0.0) > now - 10.0:
            return
        self._last_reopen = now
        app = self._app
        try:
            geo = self._pane_geometry(app) if app else None
            if not geo:
                return
            x, y, w, h = geo
            self._ensure_browser("https://www.messenger.com/", x, y, w, h)
            self._notify("[video] messenger window closed itself - "
                         "reopened; still listening for calls")
        except Exception:
            pass

    def _watch_loop(self) -> None:
        ringing = False
        ring_since = 0.0
        while not self._watch_stop.wait(1.5):
            port = self._live_port()
            if port is None:
                # Do NOT exit: recover and stay armed.
                if ringing:
                    print("[video] watch: browser gone mid-ring; "
                          "recovering", flush=True)
                ringing = False
                self._reopen_browser()
                continue
            try:
                self._poll_incoming_messages(port)
            except Exception as e:
                print(f"[video] message poll failed: {e}", flush=True)
            try:
                ring = find_ring(port)  # all pages, messenger first
                inc = ring[1] if ring else None
                ws = ring[0] if ring else None
            except Exception:
                continue
            if inc is None:
                ringing = False
                try:
                    self._flush_pending_messages()
                except Exception as e:
                    print(f"[video] message dispatch failed: {e}",
                          flush=True)
                continue
            print(f"[video] watch: ring detected name="
                  f"{inc.get('name')!r} ringing_latch={ringing}",
                  flush=True)
            if ringing:
                # A ring UI that never clears (stuck modal) must not
                # silence every later call either.
                if time.time() - ring_since > 45.0:
                    ringing = False
                else:
                    continue
            ringing = True
            ring_since = time.time()
            who = inc.get("name") or "someone"
            decision = answer_decision(inc, self._auto_enabled(),
                                       self._devices_ready())
            if decision == "blocked":
                # Devices may have died (feeder killed, audio torn down).
                # Try to bring them back once before refusing, so a ring
                # is still answered instead of announcing a failure.
                self._auto_prepare_devices()
                decision = answer_decision(inc, self._auto_enabled(),
                                           self._devices_ready())
            print(f"[video] watch: decision={decision} auto="
                  f"{self._auto_enabled()} ready={self._devices_ready()}",
                  flush=True)
            if decision == "answer":
                self._notify(f"[video] Incoming call from {who} — "
                             "answering automatically (virtual camera + "
                             "mic ready).")
                install_gum_patch(ws or port)  # caller must see the avatar
                self._open_call_window(port)   # tiny frame hides video
                clicked = trusted_click(ws, "answer")
                print(f"[video] watch: accept click -> {clicked!r}", flush=True)
                self._announce_video(ws)
                # The caller is on the line now: conversation mode, so a
                # reply never needs the wake word mid-call.
                self._enter_call(caller=who if who != "someone" else "")
                self._watch_call_end(port)
            elif decision == "blocked":
                self._notify(f"[video] Incoming call from {who} — NOT "
                             "auto-answered: virtual camera/mic not "
                             "running. Say \"answer the call\" to pick "
                             "up (real webcam), or start the virtual "
                             "camera first.")
            else:
                self._notify(f"[video] Incoming call from {who} — say "
                             "\"answer the call\" to pick up, or "
                             "\"decline the call\".")

    # ---- call window sizing + video self-check ------------------------- #

    def _call_bounds(self) -> Dict[str, Any]:
        """Full-screen bounds for the call window.

        Messenger hides the video in the little chat frame (626x574),
        so while the video pane is open the browser covers the display
        (David's choice). The size comes from the real X screen, not a
        hardcoded number.
        """
        w, h = 1920, 1080
        try:
            from Xlib import display as xdisplay
            d = xdisplay.Display()
            g = d.screen().root.get_geometry()
            w, h = int(g.width), int(g.height)
        except Exception:
            pass
        return {"left": 0, "top": 0, "width": w, "height": h,
                "windowState": "normal"}

    def _open_call_window(self, port: Optional[int]) -> None:
        """Grow the browser to a usable call size (the chat frame is too
        small for Messenger's call UI to render video).

        Retries: right after launch Chrome has no page target yet, so
        there is no window id to resize on the first attempt."""
        if not port:
            return
        for attempt in range(8):
            try:
                if set_window_bounds(port, self._call_bounds()):
                    self._call_window_grown = True
                    return
            except Exception:
                pass
            time.sleep(1.0)
        try:
            self._notify("[video] could not enlarge the call window — "
                         "video may stay hidden; close the messenger "
                         "window and say \"listen for calls\" again")
        except Exception:
            pass

    def _restore_call_window(self, port: Optional[int]) -> None:
        """Put the window back over the chat panel."""
        if not port or not getattr(self, "_call_window_grown", False):
            return
        self._call_window_grown = False
        app = self._app
        try:
            geo = app._after_result(app._video_pane_geometry) if app else None
            if not geo:
                return
            x, y, w, h = geo
            set_window_bounds(port, {"left": int(x), "top": int(y),
                                     "width": int(w), "height": int(h),
                                     "windowState": "normal"})
        except Exception:
            pass

    VIDEO_REPORT_JS = r"""
(() => {
  const vids = [...document.querySelectorAll('video')];
  const info = vids.map((v) => ({
    w: v.videoWidth, h: v.videoHeight, ready: v.readyState,
    tracks: v.srcObject ? v.srcObject.getVideoTracks()
              .map((t) => t.label || '(unlabelled)') : [],
    rect: [Math.round(v.getBoundingClientRect().width),
           Math.round(v.getBoundingClientRect().height)],
    vis: (v.offsetParent !== null) || v.getClientRects().length > 0,
    playing: !v.paused && v.readyState >= 2,
  }));
  return JSON.stringify({n: vids.length, vids: info});
})()
"""

    def _video_report(self, ws: str) -> str:
        """One-line verdict on what the call is actually carrying."""
        raw = cdp_eval(ws, self.VIDEO_REPORT_JS, 6.0)
        try:
            d = json.loads(raw) if isinstance(raw, str) else {}
        except Exception:
            return "video: (could not inspect)"
        vids = d.get("vids") or []
        if not vids:
            return "video: no <video> elements in the page"
        live = [v for v in vids if v.get("playing") and v.get("w")]
        sent = [t for v in vids for t in (v.get("tracks") or [])]
        parts = []
        for v in live:
            parts.append(f"{v['w']}x{v['h']} {'/'.join(v['tracks']) or 'no label'}"
                         f" shown={v['rect'][0]}x{v['rect'][1]}")
        return ("video: " + "; ".join(parts) if parts
                else f"video: {len(vids)} elements but none playing "
                     f"(tracks: {', '.join(sent) or 'none'})")

    def _announce_video(self, ws: str) -> None:
        """Report the video state ~8s after answering, once."""
        def run() -> None:
            time.sleep(8.0)
            try:
                rep = self._video_report(ws)
                print("[video] " + rep, flush=True)
                self._notify(f"[video] {rep}")
            except Exception as e:
                print(f"[video] report failed: {e}", flush=True)
        threading.Thread(target=run, daemon=True).start()

    # ---- call-scoped conversation mode --------------------------------- #
    def _voice(self):
        """The app's VoiceManager, or None."""
        app = self._app
        return getattr(app, "voice", None) if app is not None else None

    def _enter_call(self, caller: str = "") -> None:
        """A call is live: stop demanding the wake word.

        Without this Adam stays in WAKE_LOOP for the whole call, so the
        caller has to say 'adam' before every single reply — which reads
        as 'he isn't responding'. Conversation mode also holds off the
        300s idle timeout that would otherwise drop him mid-call.

        Also the single choke point for the on-connect greeting: both
        answer paths (auto-answer and a manual 'answer the call') come
        through here, and the `self._in_call` guard above makes it fire
        exactly once per call.
        """
        if self._in_call:
            return
        self._in_call = True
        print(f"[video] conversation mode ON (caller="
              f"{caller or 'unnamed'})", flush=True)
        v = self._voice()
        try:
            if v is not None and hasattr(v, "set_in_call"):
                v.set_in_call(True)
        except Exception as e:
            print(f"[video] could not enter call mode: {e}", flush=True)
        self._schedule_greeting(caller)

    def _schedule_greeting(self, caller: str = "") -> None:
        """Say hello to the person who just picked up — after the call
        has actually connected (see GREET_DELAY).

        The timer is re-gated on `self._in_call` when it fires, so a call
        that dropped (or was declined) inside the delay window doesn't
        leave Adam greeting an empty room; `_exit_call` cancels it too.
        """
        text = format_greeting((self.config or {}).get("greeting"),
                               caller)

        def fire() -> None:
            if not self._in_call:
                return
            app = self._app
            tts = getattr(app, "tts", None) if app is not None else None
            if tts is None:
                return
            try:
                print(f"[video] greeting the caller: {text!r}", flush=True)
                tts.speak(text)   # queued, non-blocking; the mover routes
                                  # it onto adam_tts so the caller hears it
            except Exception as e:
                print(f"[video] greeting failed: {e}", flush=True)

        t = threading.Timer(GREET_DELAY, fire)
        t.daemon = True
        self._greet_timer = t
        t.start()

    def _cancel_greeting(self) -> None:
        """Silence a scheduled hello (call over / shutdown)."""
        t, self._greet_timer = self._greet_timer, None
        if t is not None:
            t.cancel()

    def _exit_call(self, why: str = "ended") -> None:
        """The call is over: hand the mic back to the wake word."""
        if not self._in_call:
            return
        self._in_call = False
        self._cancel_greeting()
        self._call_watch_stop.set()
        v = self._voice()
        try:
            if v is not None and hasattr(v, "set_in_call"):
                v.set_in_call(False)
        except Exception as e:
            print(f"[video] could not leave call mode: {e}", flush=True)
        print(f"[video] call {why}; voice back to wake word", flush=True)

    def _watch_call_end(self, port: Optional[int]) -> None:
        """Poll until Messenger reports the call is over, then exit call
        mode. Started once per answered call."""
        if self._call_watch is not None and self._call_watch.is_alive():
            return
        self._call_watch_stop = threading.Event()
        stop = self._call_watch_stop

        def run() -> None:
            # Give the call UI time to render before trusting the text:
            # right after Accept the page still says 'Loading...'.
            if stop.wait(6.0):
                return
            while not stop.is_set():
                p = port or self._live_port()
                ended = False
                if not p:
                    # Messenger closes its own window when a call ends
                    # (observed 2026-10-02), so a vanished browser is a
                    # call end, not a reason to stay in call mode forever.
                    self._exit_call("ended (call window closed)")
                    return
                try:
                    ws = cdp_page_ws(p, 2.0)
                    if ws:
                        ended = parse_call_ended(
                            cdp_eval(ws, CALL_ENDED_JS, 4.0))
                except Exception:
                    ended = False
                if ended:
                    self._exit_call("ended (caller hung up)")
                    return
                if stop.wait(2.5):
                    return
                if not self._in_call:
                    return

        self._call_watch = threading.Thread(target=run, daemon=True)
        self._call_watch.start()

    # ---- browser lifecycle -------------------------------------------- #

    def _start(self, contact: Dict[str, str], auto: bool = True) -> Dict[str, Any]:
        """Open Messenger over the unchanged chat panel and start a call."""
        app = self._app
        if app is None:
            return {"ok": False, "error": "plugin not bound to the app yet"}
        name = str(contact.get("name") or "call").strip()
        url = str(contact.get("url") or "https://www.messenger.com/").strip()

        geo = self._pane_geometry(app)
        if not geo:
            return {"ok": False, "error": "no video geometry"}
        x, y, w, h = geo

        launched = False
        try:
            port, launched = self._ensure_browser(url, x, y, w, h)
        except Exception as e:
            try:
                app._after(0, app._video_pane_hide)
            except Exception:
                pass
            return {"ok": False, "error": f"browser failed to start: {e}"}

        note = ""
        if auto:
            time.sleep(3.5 if launched else 2.0)
            install_gum_patch(port)  # page finished loading by now
            self._open_call_window(port)
            note = (cdp_eval_port(port, VIDEO_CLICK_JS)
                    or "window opened — press the video icon manually")

        try:
            app._after(0, app._display, "System",
                       f"[video] {name}: open over the chat panel — {note}",
                       True)
        except Exception:
            pass
        return {"ok": True, "contact": name, "url": url,
                "cdp": bool(port), "auto_click": note or "(not requested)",
                "note": "Video window is open over the chat panel; "
                        "the Sepian chat layout remains unchanged."}

    def _ensure_browser(self, url: str, x: int, y: int, w: int,
                        h: int) -> Tuple[Optional[int], bool]:
        """Open (or reuse) the browser at the video rect, navigate to
        url. Returns (cdp_port_or_None, launched_now)."""
        # Reuse a live browser on our dedicated profile.
        port = self._port if port_alive(self._port) else None
        if port is None:
            existing = read_devtools_port()
            if port_alive(existing):
                port = existing
        if port is None:
            recovered = find_profile_port()
            if port_alive(recovered):
                port = recovered
        if port is not None:
            self._port = port
            cdp_eval_port(port, f"location.href = {json.dumps(url)}", 3)
            install_gum_patch(port)
            self._open_call_window(port)  # manual calls need it too
            self._start_raiser()
            self._start_watcher()
            return port, False

        port = free_port()
        argv = chrome_argv(url, x, y, w, h, port)
        self._proc = subprocess.Popen(
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL)
        launched = True
        deadline = time.time() + 12
        while time.time() < deadline:
            if self._proc.poll() is not None:
                code = self._proc.returncode
                self._proc = None
                raise RuntimeError(
                    f"chrome exited immediately (code {code}) — a "
                    "messenger window may already be open from another "
                    "session; close it and retry")
            # Chrome 154 writes no DevToolsActivePort file, so waiting
            # for it always timed out and fell through to the degraded
            # "no DevTools control" path (the watcher only worked
            # because _live_port() recovers the port separately).
            # We asked for this port ourselves, so just probe it.
            p = port if port_alive(port) else read_devtools_port()
            if port_alive(p):
                self._port = p
                install_gum_patch(p)
                self._open_call_window(p)  # manual calls need it too
                self._start_raiser()
                self._start_watcher()
                return p, True
            time.sleep(0.3)
        # Window is very likely open even without CDP — degrade to
        # manual clicking rather than failing the call.
        self._port = None
        self._start_raiser()
        self._start_watcher()
        return None, launched

    def _start_raiser(self) -> None:
        """Keep the browser stacked over the chat panel — clicking the
        app titlebar raises the app above it, and X has no stay-on-top
        for a foreign window we don't own."""
        if self._raiser is not None and self._raiser.is_alive():
            return
        self._raiser_stop = threading.Event()
        self._raiser = threading.Thread(target=self._raise_loop,
                                        daemon=True)
        self._raiser.start()

    def _raise_loop(self) -> None:
        try:
            from Xlib import display as xdisplay, X
        except Exception:
            return
        d = None
        atom = None
        while not self._raiser_stop.wait(2.0):
            try:
                if d is None:
                    d = xdisplay.Display()
                    atom = d.intern_atom("_NET_CLIENT_LIST")
                root = d.screen().root
                prop = root.get_full_property(atom, X.AnyPropertyType)
                if not prop:
                    continue
                for wid in prop.value:
                    w = d.create_resource_object("window", wid)
                    try:
                        cls = w.get_wm_class()
                    except Exception:
                        continue
                    if cls and any("chrome" in (c or "").lower()
                                   for c in cls):
                        w.configure(stack_mode=X.Above)
                        d.sync()
                        break
            except Exception:
                d = None  # display died; reopen next tick

    def shutdown(self) -> bool:
        """Close the browser for good (end call / app close)."""
        self._exit_call(" shutting down")
        self._raiser_stop.set()
        self._watch_stop.set()
        proc, self._proc = self._proc, None
        port, self._port = self._port, None
        closed = False
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        proc.kill()
                closed = True
            except Exception:
                pass
        if not closed and port:
            closed = browser_close(port)
        return True


if __name__ == "__main__":  # smoke test
    p = VideoCallPlugin()
    print("Description:", p.get_description())
    print("Commands:   ", p.get_commands())
    print("empty start:", p.execute("start_video_call", {}))
