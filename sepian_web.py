#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP + WebSocket front end for Sepian.

Run it instead of `sepianai.py` when you want the same assistant in a
browser: the assistant, its plugins, tools, memory and approvals are the
ones the Tk app uses — only the interface is different.

    ./venv/bin/python sepian_web.py                 # http://127.0.0.1:8765
    ./venv/bin/python sepian_web.py --host 0.0.0.0  # reachable on the LAN
    ./venv/bin/python sepian_web.py --no-auth       # loopback only

The first load needs the token: it is printed at startup, kept in
`~/sepian_server_mount/web_token`, and accepted as `?t=<token>` once (the
page then keeps it in a cookie). Every API call and the WebSocket need it.
"""

import argparse
import asyncio
import json
import os
import secrets
import signal
import sys
import threading
import time
from pathlib import Path

from aiohttp import WSMsgType, web

import sepian_env
from sepian_web_app import SepianWebApp

WEB_DIR = Path(__file__).resolve().parent / "web"
TOKEN_FILE = Path(os.path.expanduser("~/sepian_server_mount/web_token"))


# ---------------------------------------------------------------------------
# Event fan-out
# ---------------------------------------------------------------------------

class EventHub:
    """Publishes app events to every connected browser.

    The app runs on its own scheduler thread, so publishing hops onto the
    asyncio loop with `call_soon_threadsafe`. A slow client is dropped
    rather than allowed to grow an unbounded queue.
    """

    def __init__(self):
        self.loop = None
        self.clients = set()
        self._lock = threading.Lock()
        self._stopped = False
        self._close_cb = None

    def set_close_callback(self, cb):
        self._close_cb = cb

    def attach_loop(self, loop):
        self.loop = loop

    def register(self, queue):
        with self._lock:
            self.clients.add(queue)

    def unregister(self, queue):
        with self._lock:
            self.clients.discard(queue)

    def publish(self, event):
        loop = self.loop
        if loop is None or self._stopped:
            return
        try:
            payload = json.dumps(event, default=str)
        except Exception:
            return
        with self._lock:
            clients = list(self.clients)
        for queue in clients:
            def _put(q=queue, p=payload):
                if q.qsize() > 500:
                    return
                q.put_nowait(p)
            try:
                loop.call_soon_threadsafe(_put)
            except RuntimeError:
                pass

    def close(self):
        if self._stopped:
            return
        self._stopped = True
        callback = self._close_cb
        if callback is not None:
            try:
                callback()
            except Exception as e:
                print(f"[web] close callback failed: {e}", flush=True)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

def _token():
    env = os.environ.get("SEPIAN_WEB_TOKEN", "").strip()
    if env:
        return env
    try:
        if TOKEN_FILE.exists():
            saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if len(saved) >= 16:
                return saved
    except Exception:
        pass
    token = secrets.token_urlsafe(24)
    try:
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(token, encoding="utf-8")
        os.chmod(TOKEN_FILE, 0o600)
    except Exception as e:
        print(f"[web] could not save token: {e}", flush=True)
    return token


def build_app(app: SepianWebApp, hub: EventHub, token: str, allow_no_auth: bool):
    token_required = bool(token) and not allow_no_auth
    index_path = WEB_DIR / "index.html"

    def authorized(request):
        if not token_required:
            return True
        supplied = (request.cookies.get("sepian_token")
                    or request.headers.get("X-Sepian-Token")
                    or request.query.get("t"))
        return bool(supplied) and secrets.compare_digest(supplied, token)

    def same_origin(request):
        """Refuse cross-site state changes (cookie auth needs this)."""
        origin = request.headers.get("Origin")
        if not origin:
            return True
        from urllib.parse import urlparse
        host = request.headers.get("Host", "")
        return urlparse(origin).netloc == host

    def guard(request):
        if not authorized(request):
            return web.json_response({"ok": False, "error": "unauthorized"},
                                     status=401)
        return None

    def dream_journal_plugin():
        """The loaded dream-journal plugin, or None if it failed to load."""
        manager = getattr(app, "plugin_manager", None)
        if manager is None or not hasattr(manager, "get_plugin"):
            return None
        return manager.get_plugin("DreamJournalPlugin")

    def token_page(status=401, error="", value=""):
        """Sign-in form, so a device that lost `?t=` can still get in."""
        from html import escape
        note = ("That token did not match — check for a missing or extra "
                "character." if error else "")
        return web.Response(
            status=status, content_type="text/html",
            text=f"""<!doctype html>
<html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Sepian — token required</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin:0; min-height:100vh; display:grid; place-items:center;
         background:#11131a; color:#e7e9f0;
         font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }}
  main {{ width:min(32rem,92vw); padding:1.5rem; }}
  h1 {{ font-size:1.35rem; margin:0 0 .5rem; }}
  p {{ margin:0 0 1rem; color:#a7abbd; }}
  label {{ display:block; font-weight:600; margin-bottom:.35rem; }}
  input {{ width:100%; box-sizing:border-box; padding:.7rem .8rem;
           font:inherit; color:inherit; background:#1b1e29;
           border:1px solid #333849; border-radius:.5rem; }}
  input:focus {{ outline:2px solid #7aa2ff; outline-offset:1px; }}
  button {{ margin-top:.9rem; width:100%; padding:.75rem 1rem; font:inherit;
            font-weight:600; color:#0b0d12; background:#7aa2ff; border:0;
            border-radius:.5rem; cursor:pointer; }}
  .err {{ color:#ff9a9a; font-weight:600; }}
  code {{ font-size:.9em; color:#c9d3f5; }}
</style>
<h1>Sepian needs the access token</h1>
<p>Paste it below — it is printed when the server starts and saved in
<code>~/sepian_server_mount/web_token</code>. You can paste the whole
<code>https://…?t=…</code> address too; the token is picked out of it.</p>
{f'<p class="err" role="alert">{escape(note)}</p>' if note else ''}
<form method=post action=/login>
  <label for=tok>Access token</label>
  <input id=tok name=token value="{escape(value)}" autocomplete=off
         autocapitalize=none autocorrect=off spellcheck=false autofocus>
  <button type=submit>Sign in</button>
</form>
</html>""")

    async def index(request):
        supplied = request.query.get("t")
        if token_required and supplied:
            if not secrets.compare_digest(supplied, token):
                return token_page(403, "bad token", supplied)
            resp = web.FileResponse(index_path)
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            return resp
        if token_required and not authorized(request):
            return token_page(401)
        return web.FileResponse(index_path)

    async def login(request):
        """Exchange a pasted token for the cookie (any device, any time)."""
        if not token_required:
            raise web.HTTPSeeOther("/")
        supplied = ""
        if request.method == "POST":
            data = await request.post()
            supplied = str(data.get("token") or "")
        else:
            supplied = str(request.query.get("t") or "")
        supplied = supplied.strip()
        if "?t=" in supplied:                      # they pasted the whole URL
            supplied = supplied.split("?t=", 1)[1]
        supplied = supplied.split("&", 1)[0].split("#", 1)[0].strip()
        if supplied and secrets.compare_digest(supplied, token):
            resp = web.HTTPSeeOther("/")
            resp.set_cookie("sepian_token", token, httponly=True,
                            samesite="Lax", path="/")
            raise resp
        return token_page(403, "bad token", supplied)

    async def ws_handler(request):
        if not authorized(request):
            return web.Response(status=401)
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        queue = asyncio.Queue()
        hub.register(queue)

        async def sender():
            while True:
                payload = await queue.get()
                if ws.closed:
                    return
                await ws.send_str(payload)

        sender_task = asyncio.ensure_future(sender())
        try:
            await ws.send_str(json.dumps(
                {"type": "state", "state": app.snapshot(),
                 "settings": app.settings_snapshot()}, default=str))
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                if data.get("type") == "action":
                    _dispatch(app, data.get("name"), data)
        except Exception as e:
            print(f"[web] ws closed: {e}", flush=True)
        finally:
            sender_task.cancel()
            hub.unregister(queue)
        return ws

    async def api_state(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(
            {"ok": True, "state": app.snapshot(),
             "settings": app.settings_snapshot()}, dumps=lambda o: json.dumps(o, default=str))

    async def api_diagnostics(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "diagnostics": app.diagnostics()})

    async def api_face_asset(request):
        bad = guard(request)
        if bad:
            return bad
        assets = getattr(app, "face_assets", None)
        if not assets:
            return web.Response(status=404)
        try:
            width = int(request.query.get("w") or 0)
        except ValueError:
            width = 0
        data, mime = assets.asset_bytes(request.query.get("k"), width)
        if data is None:
            return web.Response(status=404)
        return web.Response(body=data, content_type=mime or "application/octet-stream")

    async def api_send(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        text = str(data.get("text") or "")
        app.root.after(0, app.submit_text, text)
        return web.json_response({"ok": True})

    async def api_action(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        result = _dispatch(app, data.get("name"), data)
        return web.json_response({"ok": True, "result": result})

    async def api_settings_get(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(
            {"ok": True, "settings": app.settings_snapshot()},
            dumps=lambda o: json.dumps(o, default=str))

    async def api_settings_post(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        return web.json_response(app.apply_settings(data.get("config") or {}))

    async def api_attach(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        name = request.query.get("name") or "upload.bin"
        data = await request.read()
        if len(data) > 25 * 1024 * 1024:
            return web.json_response({"ok": False, "error": "file too large"},
                                     status=413)
        result = app.attach_upload(name, data)
        return web.json_response(result)

    async def api_paste_image(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.attach_image_b64(data.get("data") or ""))

    async def api_attach_clear(request):
        bad = guard(request)
        if bad:
            return bad
        app.root.after(0, app._clear_pending_image)
        return web.json_response({"ok": True})

    async def api_tts(request):
        """One reply's audio, so the page can play it on its own device."""
        bad = guard(request)
        if bad:
            return bad
        getter = getattr(app, "web_tts_clip", None)
        data, mime = getter(request.query.get("k")) if getter else (None, None)
        if not data:
            return web.Response(status=404)
        return web.Response(body=data, content_type=mime or "audio/wav",
                            headers={"Cache-Control": "no-store"})

    async def api_clientlog(request):
        """One-line diagnostics from the page.

        A phone that cannot reach its microphone only shows a toast on that
        phone; this puts the reason in the server log as well.
        """
        bad = guard(request)
        if bad:
            return bad
        try:
            data = await request.json()
        except Exception:
            data = {}
        msg = str(data.get("msg") or "").strip()[:300]
        if msg:
            print(f"[WEB] client: {msg}", flush=True)
        return web.json_response({"ok": True})

    async def api_voice(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.read()
        if not data:
            return web.json_response({"ok": False, "error": "empty recording"},
                                     status=400)
        if len(data) > 12 * 1024 * 1024:
            return web.json_response({"ok": False, "error": "recording too large"},
                                     status=413)
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, app.transcribe_voice, data)
        return web.json_response(result)

    async def api_approve(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        ok = app.resolve_approval(str(data.get("id") or ""),
                                  str(data.get("decision") or "deny"))
        return web.json_response({"ok": ok})

    async def api_pending(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "pending": app.pending_snapshot()},
                                 dumps=lambda o: json.dumps(o, default=str))

    async def api_pending_dev(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        res = app.decide_dev_pending(str(data.get("edit_id") or ""),
                                     str(data.get("decision") or "deny"))
        return web.json_response(res)

    async def api_pending_shell(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.clear_shell_pending())

    async def api_contacts(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(
            app.pick_contact(str(data.get("req") or ""),
                             data.get("index", 0)))

    async def api_confirm_call(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(
            app.confirm_call(str(data.get("req") or ""), bool(data.get("ok"))))

    async def api_terminal(request):
        bad = guard(request)
        if bad:
            return bad
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        data = await request.json()
        return web.json_response(app.terminal_run(str(data.get("line") or "")))

    async def api_terminal_input(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.terminal_input(str(data.get("data") or "")))

    async def api_terminal_resize(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(
            app.terminal_resize(data.get("cols", 120), data.get("rows", 40)))

    async def api_terminal_stop(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.kill_terminal())

    async def api_setup(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "setup": {
            "url": app.cfg.get("server_url", ""),
            "server_type": app.cfg.get("server_type", "ollama"),
            "mic": app.cfg.get("mic_device", "default"),
            "mic_devices": app._mic_devices(),
            "types": ["ollama", "openai"],
        }})

    async def api_setup_test(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.setup_test(
            str(data.get("url") or ""), str(data.get("type") or "ollama")))

    async def api_setup_scan(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.setup_scan())

    async def api_setup_save(request):
        bad = guard(request)
        if bad:
            return bad
        data = await request.json()
        return web.json_response(app.setup_apply(
            str(data.get("url") or ""), str(data.get("type") or "ollama"),
            str(data.get("mic") or "default")))

    async def api_setup_skip(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response(app.setup_skip())

    async def api_boundary(request):
        bad = guard(request)
        if bad:
            return bad
        return web.json_response({"ok": True, "boundary": app.boundary_snapshot()},
                                 dumps=lambda o: json.dumps(o, default=str))

    async def api_dream_journal(request):
        """Read the ignored-ambient status and save/prune its retention."""
        bad = guard(request)
        if bad:
            return bad
        plugin = dream_journal_plugin()
        if plugin is None:
            return web.json_response(
                {"ok": False, "error": "DreamJournalPlugin is not loaded"},
                status=503)
        if request.method == "GET":
            return web.json_response(plugin.web_state())
        if not same_origin(request):
            return web.json_response({"ok": False, "error": "bad origin"},
                                     status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"},
                                     status=400)
        action = str(data.get("action") or "")
        try:
            if action == "save":
                days = data.get("retention_days")
                if days is None:
                    days = data.get("days")
                result = plugin.web_save(days)
            elif action == "prune":
                result = plugin.web_prune()
            elif action == "dream":
                result = plugin.web_dream()
            else:
                return web.json_response(
                    {"ok": False, "error": f"unknown action: {action}"},
                    status=400)
        except Exception as exc:
            print(f"[web] dream_journal {action} failed: {exc}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)},
                                     status=500)
        return web.json_response(result)

    server = web.Application(client_max_size=32 * 1024 * 1024)
    async def manifest(request):
        """Web app manifest, so a phone can install this as an app."""
        return web.Response(
            body=(WEB_DIR / "manifest.webmanifest").read_bytes(),
            content_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"})

    async def service_worker(request):
        """Served from the root so its scope covers the whole app."""
        return web.Response(
            body=(WEB_DIR / "sw.js").read_bytes(),
            content_type="text/javascript",
            headers={"Cache-Control": "no-cache",
                     "Service-Worker-Allowed": "/"})

    server.router.add_get("/", index)
    server.router.add_get("/login", login)
    server.router.add_get("/manifest.webmanifest", manifest)
    server.router.add_get("/sw.js", service_worker)
    server.router.add_post("/login", login)
    server.router.add_static("/static", WEB_DIR, show_index=False)
    server.router.add_get("/ws", ws_handler)
    server.router.add_get("/api/state", api_state)
    server.router.add_get("/api/dream_journal", api_dream_journal)
    server.router.add_post("/api/dream_journal", api_dream_journal)
    server.router.add_get("/api/diagnostics", api_diagnostics)
    server.router.add_get("/api/face/asset", api_face_asset)
    server.router.add_post("/api/send", api_send)
    server.router.add_post("/api/action", api_action)
    server.router.add_get("/api/settings", api_settings_get)
    server.router.add_post("/api/settings", api_settings_post)
    server.router.add_post("/api/attach", api_attach)
    server.router.add_post("/api/voice", api_voice)
    server.router.add_post("/api/clientlog", api_clientlog)
    server.router.add_get("/api/tts", api_tts)
    server.router.add_post("/api/paste-image", api_paste_image)
    server.router.add_post("/api/attach/clear", api_attach_clear)
    server.router.add_post("/api/approvals", api_approve)
    server.router.add_get("/api/pending", api_pending)
    server.router.add_post("/api/pending/dev", api_pending_dev)
    server.router.add_post("/api/pending/shell", api_pending_shell)
    server.router.add_post("/api/contacts", api_contacts)
    server.router.add_post("/api/confirm-call", api_confirm_call)
    server.router.add_post("/api/terminal", api_terminal)
    server.router.add_post("/api/terminal/input", api_terminal_input)
    server.router.add_post("/api/terminal/resize", api_terminal_resize)
    server.router.add_post("/api/terminal/stop", api_terminal_stop)
    server.router.add_get("/api/setup", api_setup)
    server.router.add_post("/api/setup/test", api_setup_test)
    server.router.add_post("/api/setup/scan", api_setup_scan)
    server.router.add_post("/api/setup/save", api_setup_save)
    server.router.add_post("/api/setup/skip", api_setup_skip)
    server.router.add_get("/api/boundary", api_boundary)
    return server


def _dispatch(app, name, data):
    """Run one named UI action through the app.

    Everything that touches app state goes through `root.after`, i.e. the
    single scheduler thread the app's own callbacks use, so it can never
    interleave with a running turn.
    """
    if name == "reload_face":
        # Face art is scanned once at boot, so a new picture or animation
        # folder copied into sepianfacemood/ stays invisible until this
        # re-scan. It touches no turn state, so it runs inline and the
        # response can carry the counts for the toast.
        return app.reload_face_assets()
    simple = {
        "test_connection": "_test_connection",
        "test_model": "_test_model",
        "test_tts": "_test_tts_blocking",
        "test_mic": "_test_mic",
        "clear_chat": "clear_chat",
        "save_settings": "_save_settings_quick",
        "boundary": "_show_boundary",
        "pending": "_show_pending_approvals",
        "shell_quick_list": "_shell_quick_list",
        "video_listen": "_video_listen",
        "video_stop": "_video_stop_listening",
        "video_answer": "_video_answer_now",
        "video_decline": "_video_decline_now",
        "video_sync": "_video_sync_contacts",
        "video_call_contact": "_video_call_contact",
        "listen": "_start_voice",
        "interrupt": "_interrupt",
        "barge": "_toggle_barge_mode",
        "launch_eva": "_launch_eva",
        "restart": "_dev_restart",
        "quit": "_on_close",
        "pardon": "_pardon",
        "refresh_pending": "_refresh_pending_badge",
        "settings": "_show_settings",
        "ptt_down": "_ptt_down",
        "ptt_up": "_ptt_up",
        "reset_turn": "reset_turn",
        "diagnostics": "diagnostics",
    }
    if name in simple:
        app.root.after(0, getattr(app, simple[name]))
        return {"dispatched": simple[name]}
    if name == "send":
        app.root.after(0, app.submit_text, str(data.get("text") or ""))
        return {"dispatched": "send"}
    if name == "dev_mode":
        app._var_qs_dev.set(bool(data.get("on")))
        app.root.after(0, app._toggle_dev_mode_quick)
        return {"ok": True}
    if name == "terminal_chat":
        app._terminal_chat_var.set(bool(data.get("on")))
        app.root.after(0, app._toggle_terminal_chat)
        return {"ok": True}
    if name == "person_detector":
        app._person_det_var.set(bool(data.get("on")))
        app.root.after(0, app._toggle_person_detector)
        return {"ok": True}
    if name == "person_mode":
        app.root.after(0, app._set_person_mode, str(data.get("mode") or "wake"))
        return {"ok": True}
    if name == "video_auto":
        app._video_auto_var.set(bool(data.get("on")))
        app.root.after(0, app._toggle_video_auto_answer)
        return {"ok": True}
    if name == "whoami":
        return app._whoami(str(data.get("name") or ""))
    return {"ok": False, "error": f"unknown action: {name}"}


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="sepian_web.py",
        description="Sepian in a browser: HTTP + WebSocket front end for the "
                    "same assistant the Tk app runs.")
    parser.add_argument("--host", default=os.environ.get("SEPIAN_WEB_HOST", "127.0.0.1"),
                        help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("SEPIAN_WEB_PORT", "8765")),
                        help="TCP port (default 8765)")
    parser.add_argument("--no-auth", action="store_true",
                        help="skip the token check — only allowed on loopback")
    parser.add_argument("--no-voice", action="store_true",
                        help="do not start the microphone listener")
    parser.add_argument("--tls-cert", default="",
                        help="PEM certificate; enables https (needed for the "
                             "browser microphone on any host but loopback)")
    parser.add_argument("--tls-key", default="",
                        help="PEM private key for --tls-cert")
    args = parser.parse_args(argv)

    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    if args.no_auth and not loopback:
        print("[web] refusing --no-auth on a non-loopback address", flush=True)
        return 2
    if args.no_voice:
        os.environ["SEPIAN_DISABLE_VOICE"] = "1"

    ssl_context = None
    if args.tls_cert:
        import ssl
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        try:
            ssl_context.load_cert_chain(args.tls_cert, args.tls_key or None)
        except Exception as e:
            print(f"[web] could not load TLS certificate: {e}", flush=True)
            return 2

    token = "" if args.no_auth else _token()
    hub = EventHub()
    print("[web] starting Sepian…", flush=True)
    app = SepianWebApp(hub)
    print("[web] assistant ready", flush=True)

    server = build_app(app, hub, token, args.no_auth)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    hub.attach_loop(loop)
    runner = web.AppRunner(server, access_log=None)
    loop.run_until_complete(runner.setup())
    site = web.TCPSite(runner, args.host, args.port, ssl_context=ssl_context)

    # A restart relaunches this script while the old process is still
    # shutting down, so the port can be busy for a moment.
    last_error = None
    for attempt in range(60):
        try:
            loop.run_until_complete(site.start())
            last_error = None
            break
        except OSError as e:
            last_error = e
            time.sleep(0.5)
    if last_error is not None:
        print(f"[web] could not bind {args.host}:{args.port}: {last_error}",
              flush=True)
        try:
            app._on_close()
        except Exception:
            pass
        return 1

    scheme = "https" if ssl_context else "http"
    url = f"{scheme}://{args.host}:{args.port}/"
    if token:
        url += f"?t={token}"
    print("", flush=True)
    print("  Sepian web interface", flush=True)
    print(f"  {url}", flush=True)
    if token:
        print(f"  token file: {TOKEN_FILE}", flush=True)
    print("  Ctrl+C to stop", flush=True)
    print("", flush=True)

    # "Quit" in the browser, Ctrl+C and SIGTERM all end here. SIGTERM
    # matters: without it `kill` skipped `_on_close`, so the video-call
    # Chrome window, the Xvfb avatar feeder and its ffmpeg outlived the
    # server and kept writing to /dev/video10.
    stop_event = asyncio.Event()
    hub.set_close_callback(
        lambda: loop.call_soon_threadsafe(stop_event.set))

    def _stop(*_args):
        loop.call_soon_threadsafe(stop_event.set)

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except (ValueError, OSError):
        pass                                    # not the main thread
    try:
        loop.run_until_complete(stop_event.wait())
    except KeyboardInterrupt:
        pass
    finally:
        try:
            app._on_close()
        except Exception:
            pass
        try:
            loop.run_until_complete(runner.cleanup())
        except Exception:
            pass
        loop.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
