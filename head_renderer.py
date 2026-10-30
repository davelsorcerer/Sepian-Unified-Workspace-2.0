#!/usr/bin/env python
"""Adam's head on a private X server, for the virtual camera.

Why this exists
---------------
On this GNOME/Wayland box `x11grab` reads an EMPTY root window: mutter
composites through Wayland surfaces and never presents anything back
into X's framebuffer. Measured on the real screen, the whole 1280x720
desktop came back at mean luminance 0.02 — wallpaper included. So the
feeder that grabbed the real display has been writing pure black into
/dev/video10 all along, and every video caller saw a black rectangle
where Adam should be.

Xvfb owns a framebuffer that no compositor touches, so x11grab has real
pixels to read. This process is that framebuffer's only occupant.

Why a separate process
----------------------
Tk binds exactly one X Display per process, so the head cannot live in
both places at once. The app's own head stays on :0 where David watches
it; this one runs on the private display purely for the camera and is
driven by the same state, so gaze, mood, expressions, tool waits and lip
sync all behave exactly as they do on screen.

Protocol
--------
One JSON object per line over a unix stream socket. Keys are optional
and only the ones present are applied:

    {"state": "IDLE"}                       # head.set_state
    {"mood": "happy", "duration": 2.0}      # head.set_mood
    {"mood": null}                          # head.clear_mood
    {"gaze": "left"}                        # head.set_gaze
    {"expression": "smile", "duration": 6}  # head.set_expression
    {"tts": "hello there"}                  # head.set_tts_text
    {"tts": ""}                             # head.clear_tts_text
    {"anim": "wave", "duration": 1.5}       # head.set_anim
    {"anim": null}                          # head.clear_anim
    {"toolwait": true}                      # begin/end_tool_wait
    {"lipsync": {"duration": 2.0, "start": 1712345.5}}
    {"lipsync": false}                      # head.stop_lip_sync
    {"ping": true}                          # replies {"pong": true}
"""
import argparse
import json
import os
import socket
import sys
import threading
import time

# Tk must see the private display BEFORE it is imported.
def _parse_args():
    ap = argparse.ArgumentParser(description="Adam head renderer (camera)")
    ap.add_argument("--display", default=":77")
    ap.add_argument("--socket", default="/tmp/sepian_head.sock")
    ap.add_argument("--width", type=int, default=440)
    ap.add_argument("--height", type=int, default=450)
    ap.add_argument("--bg", default="#101014")
    return ap.parse_args()


ARGS = _parse_args()
os.environ["DISPLAY"] = ARGS.display

# sepian_head pulls in the app's env (PIL, asset paths); import after
# DISPLAY is set so any Tk use inside it also lands on the private server.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tkinter as tk  # noqa: E402
from sepian_head import VisualHead  # noqa: E402


class HeadRenderer:
    """Owns the Tk head plus the socket that drives it."""

    def __init__(self, width: int, height: int, bg: str, sock_path: str):
        self.root = tk.Tk()
        self.root.title("Sepian head (camera)")
        self.root.configure(bg=bg)
        self.root.overrideredirect(True)
        self.root.geometry(f"{width}x{height}+0+0")
        self.root.wm_attributes("-topmost", True)

        self.canvas = tk.Canvas(self.root, width=width, height=height,
                                bg=bg, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.head = VisualHead(self.canvas, cfg=None)
        self.sock_path = sock_path
        self._stop = threading.Event()
        self._applied = 0
        # The app animates on a 40ms Tk timer; match it exactly so the
        # camera head blinks and turns at the same rate as the real one.
        self._tick_ms = 40

    # ---- animation ------------------------------------------------- #
    def _animate(self):
        if self._stop.is_set():
            return
        try:
            self.head.update_animation()
        except Exception as e:  # never let one bad frame kill the feed
            print(f"[head] animation error: {e}", flush=True)
        try:
            self.root.after(self._tick_ms, self._animate)
        except Exception:
            self._stop.set()

    # ---- command application (always on the Tk thread) ------------- #
    def _apply(self, cmd: dict) -> None:
        """Apply one command. Called only from the Tk thread."""
        h = self.head
        try:
            if "state" in cmd and cmd["state"] is not None:
                h.set_state(str(cmd["state"]))

            if "mood" in cmd:
                m = cmd["mood"]
                if m:
                    h.set_mood(str(m), float(cmd.get("duration") or 0))
                else:
                    h.clear_mood()

            if "gaze" in cmd and cmd["gaze"] is not None:
                h.set_gaze(str(cmd["gaze"]))

            if "expression" in cmd and cmd["expression"] is not None:
                h.set_expression(str(cmd["expression"]),
                                 float(cmd.get("duration") or 0))

            if "tts" in cmd:
                t = cmd["tts"]
                if t:
                    h.set_tts_text(str(t))
                else:
                    h.clear_tts_text()

            if "anim" in cmd:
                a = cmd["anim"]
                if a:
                    h.set_anim(str(a), float(cmd.get("duration") or 0))
                else:
                    h.clear_anim()

            if "toolwait" in cmd:
                if cmd["toolwait"]:
                    h.begin_tool_wait()
                else:
                    h.end_tool_wait()

            if "lipsync" in cmd:
                ls = cmd["lipsync"]
                if ls:
                    h.start_lip_sync(float(ls.get("duration") or 0),
                                     float(ls.get("start") or time.time()))
                else:
                    h.stop_lip_sync()

            self._applied += 1
        except Exception as e:
            print(f"[head] apply failed: {e} cmd={cmd}", flush=True)

    def _on_line(self, line: str) -> str:
        """Parse one protocol line. Returns a reply, or "" for none."""
        try:
            cmd = json.loads(line)
        except Exception:
            return json.dumps({"ok": False, "error": "bad json"})
        if not isinstance(cmd, dict):
            return json.dumps({"ok": False, "error": "not an object"})
        if cmd.get("ping"):
            return json.dumps({"pong": True, "applied": self._applied})
        # Marshal onto the Tk thread; Tk is not thread-safe.
        self.root.after(0, self._apply, cmd)
        return ""

    # ---- socket ---------------------------------------------------- #
    def _serve(self) -> None:
        try:
            os.unlink(self.sock_path)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.sock_path)
        os.chmod(self.sock_path, 0o600)  # only this user drives Adam's face
        srv.listen(4)
        srv.settimeout(0.5)
        print(f"[head] renderer on {os.environ.get('DISPLAY')} "
              f"socket={self.sock_path}", flush=True)
        while not self._stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except Exception:
                break
            threading.Thread(target=self._client, args=(conn,),
                             daemon=True).start()

    def _client(self, conn: socket.socket) -> None:
        buf = b""
        conn.settimeout(1.0)
        try:
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except Exception:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("utf8", "replace").strip()
                    if not text:
                        continue
                    reply = self._on_line(text)
                    if reply:
                        try:
                            conn.sendall((reply + "\n").encode("utf8"))
                        except Exception:
                            return
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def run(self) -> int:
        threading.Thread(target=self._serve, daemon=True).start()
        self.root.after(200, self._animate)
        try:
            self.root.mainloop()
        finally:
            self._stop.set()
        return 0


def main() -> int:
    r = HeadRenderer(ARGS.width, ARGS.height, ARGS.bg, ARGS.socket)
    return r.run()


if __name__ == "__main__":
    sys.exit(main())
