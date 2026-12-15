#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_sepian_manager.py - HoMo Sepian Manager.

One window that stands in for a full desktop while Sepian runs: start and
stop the web server, see which plugins are configured and open the HoMo plugins,
a real shell, and the display / network / service controls needed to get
Sepian talking. Plain Tk from the project venv, so it needs nothing extra.

    ./venv/bin/python homo_sepian_manager.py
    ./venv/bin/python homo_sepian_manager.py --self-test

The pages avoid guessing: display reads `xrandr`, network reads `nmcli`, and
the Sepian page reads the same token file the web server writes, so what it
shows is the real state of this machine.
"""

from __future__ import annotations

import ast
import json
import os
import pty
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
import tkinter as tk

ROOT = Path(__file__).resolve().parent
TOKEN_FILE = Path(os.path.expanduser("~/sepian_server_mount/web_token"))
WEB_PORT = 8765
PERSON_SIGNAL = Path(os.environ.get(
    "SEPIAN_PERSON_SIGNAL",
    os.path.expanduser("~/Sepian-Unified-Workspace/sepian_person_signal")))
PREVIEW_FILE = Path(os.environ.get(
    "SEPIAN_PREVIEW_FILE",
    os.path.expanduser("~/Sepian-Unified-Workspace/sepian_camera_preview.png")))
IMAGE_SERVER = ("10.0.0.63", 8077)
WHISPER_SERVER = ("10.0.0.63", 8078)
OLLAMA_SERVER = ("10.0.0.63", 11434)

BG = "#12151c"
PANEL = "#1a1f2a"
PANEL_EDGE = "#2a3040"
TEXT = "#e6e8ee"
MUTED = "#8b93a7"
ACCENT = "#4f9dff"
GOOD = "#3fbf7f"
BAD = "#e05f5f"

ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
MODE_RE = re.compile(r"^\s+(\d+)x(\d+)i?\s+([\d.]+)")


# --------------------------------------------------------------- small tools
def run_cmd(cmd, timeout: float = 8.0, cwd=None):
    """Run a command and return (returncode, combined output). Never raises."""
    try:
        done = subprocess.run(
            cmd, shell=isinstance(cmd, str), capture_output=True, text=True,
            timeout=timeout, cwd=str(cwd) if cwd else None)
        return done.returncode, (done.stdout or "") + (done.stderr or "")
    except Exception as exc:                     # missing binary, timeout, ...
        return 1, str(exc)


def parse_wpctl_volume(text: str) -> tuple[int, bool]:
    """'Volume: 0.94 [MUTED]' -> (94, True)."""
    percent, muted = 0, "[MUTED]" in (text or "")
    match = re.search(r"Volume:\s*([0-9.]+)", text or "")
    if match:
        percent = int(round(float(match.group(1)) * 100))
    return max(0, min(100, percent)), muted


def parse_pactl_volume(text: str) -> tuple[int, bool]:
    """'Volume: front-left: 61604 /  94% / ...' -> (94, False)."""
    match = re.search(r"(\d+)%", text or "")
    percent = int(match.group(1)) if match else 0
    return max(0, min(100, percent)), "[MUTED]" in (text or "")


# kind -> (wpctl target, pactl target, words used in messages)
SOUND_TARGETS = {
    "sink": ("@DEFAULT_AUDIO_SINK@", "@DEFAULT_SINK@", "Output"),
    "source": ("@DEFAULT_AUDIO_SOURCE@", "@DEFAULT_SOURCE@", "Input"),
}


def audio_status(kind: str = "sink") -> dict:
    """Level and device of the default output or input."""
    wp_target, pa_target, word = SOUND_TARGETS.get(kind, SOUND_TARGETS["sink"])
    device = f"default {kind}"
    getter = "get-default-sink" if kind == "sink" else "get-default-source"
    code, out = run_cmd(["pactl", getter])
    if code == 0 and out.strip():
        device = out.strip().splitlines()[0][:60]
    code, out = run_cmd(["wpctl", "get-volume", wp_target])
    if code == 0 and out.strip():
        percent, muted = parse_wpctl_volume(out)
        return {"ok": True, "percent": percent, "muted": muted,
                "device": device, "sink": device, "tool": "wpctl",
                "kind": kind, "word": word}
    code, out = run_cmd(["pactl", "get-sink-volume" if kind == "sink"
                         else "get-source-volume", pa_target])
    if code == 0 and out.strip():
        percent, muted = parse_pactl_volume(out)
        return {"ok": True, "percent": percent, "muted": muted,
                "device": device, "sink": device, "tool": "pactl",
                "kind": kind, "word": word}
    return {"ok": False, "percent": 0, "muted": False,
            "device": "no audio server answering", "sink": "none",
            "tool": "none", "kind": kind, "word": word}


def set_volume(percent: int, muted: bool | None = None,
               kind: str = "sink") -> str:
    """Set a level (and mute state) for the default output or input."""
    wp_target, pa_target, word = SOUND_TARGETS.get(kind, SOUND_TARGETS["sink"])
    level = max(0, min(100, int(percent)))
    spelled = f"{level}%"
    if run_cmd(["wpctl", "set-volume", wp_target, spelled])[0] == 0:
        if muted is not None:
            run_cmd(["wpctl", "set-mute", wp_target, "1" if muted else "0"])
        return f"{word} at {level}%" + (" (muted)" if muted else "")
    pactl_set = "set-sink-volume" if kind == "sink" else "set-source-volume"
    pactl_mute = "set-sink-mute" if kind == "sink" else "set-source-mute"
    if run_cmd(["pactl", pactl_set, pa_target, spelled])[0] == 0:
        if muted is not None:
            run_cmd(["pactl", pactl_mute, pa_target, "1" if muted else "0"])
        return f"{word} at {level}%" + (" (muted)" if muted else "")
    return f"No audio server to change the {word.lower()}"


def audio_devices(kind: str = "sink") -> list[dict]:
    """Every output or input the audio server knows about."""
    listing = "sinks" if kind == "sink" else "sources"
    code, out = run_cmd(["pactl", "list", "short", listing])
    devices = []
    if code != 0:
        return devices
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        name = parts[1]
        state = parts[4].lower() if len(parts) > 4 else ""
        if name.endswith(".monitor"):
            continue                     # loopbacks of an output, not devices
        devices.append({"index": parts[0], "name": name, "state": state})
    return devices


def current_device(kind: str = "sink") -> str:
    getter = "get-default-sink" if kind == "sink" else "get-default-source"
    code, out = run_cmd(["pactl", getter])
    return out.strip().splitlines()[0] if code == 0 and out.strip() else ""


def set_default_device(kind: str, name: str) -> str:
    """Send the default output or input to another device."""
    if not name:
        return "No device chosen"
    setter = "set-default-sink" if kind == "sink" else "set-default-source"
    if run_cmd(["pactl", setter, name])[0] == 0:
        word = SOUND_TARGETS.get(kind, SOUND_TARGETS["sink"])[2]
        return f"{word} now goes to {name}"
    return f"Could not switch to {name}"


def port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def sepian_pids():
    """PIDs of the running Sepian web server (this manager excluded)."""
    code, out = run_cmd(["ps", "-eo", "pid,args"])
    if code != 0:
        return []
    pids = []
    for line in out.splitlines():
        if "sepian_web.py" not in line or "grep" in line:
            continue
        try:
            pids.append(int(line.split(None, 1)[0]))
        except (ValueError, IndexError):
            continue
    return pids


def web_token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def api_get(path: str, timeout: float = 3.0) -> dict:
    """GET a Sepian API path with the stored token cookie."""
    token = web_token()
    if not token:
        return {"ok": False, "error": "no web token yet (start Sepian once)"}
    request = urllib.request.Request(
        f"http://127.0.0.1:{WEB_PORT}{path}",
        headers={"Cookie": f"sepian_token={token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def tunnel_url() -> str:
    """Newest quick-tunnel address from the launch log, or an empty string."""
    log = ROOT / "logs" / "launch_web.log"
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    found = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
    return found[-1] if found else ""


# ------------------------------------------------------------------ parsers
def parse_xrandr(text: str):
    """Connected outputs and their modes from `xrandr --query`."""
    outputs = []
    current = None
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[:1].isspace():
            parts = line.split()
            current = {"name": parts[0], "connected": "connected" in parts,
                       "current": "", "modes": []}
            outputs.append(current)
            geometry = next((p for p in parts if re.match(r"\d+x\d+\+", p)), "")
            if geometry:
                current["current"] = geometry.split("+")[0]
            continue
        if current is None:
            continue
        match = MODE_RE.match(line)
        if match:
            size = f"{match.group(1)}x{match.group(2)}"
            if size not in current["modes"]:
                current["modes"].append(size)
            if "*" in line:
                current["current"] = size
    return [item for item in outputs if item["connected"]]


def parse_nmcli_devices(text: str):
    """`nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status` rows."""
    rows = []
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) >= 4:
            rows.append({"device": parts[0], "type": parts[1],
                         "state": parts[2], "connection": ":".join(parts[3:])})
    return rows


def parse_nmcli_wifi(text: str):
    """`nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY device wifi list` rows."""
    rows = []
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) >= 4 and parts[1]:
            rows.append({"in_use": "*" in parts[0],
                         "ssid": parts[1], "signal": parts[2],
                         "security": parts[3]})
    return rows


def plugin_modules(plugins_dir: Path) -> dict:
    """Plugin class name -> module path, read without importing anything.

    Importing plugins has side effects (ALSA handlers, model lookups), so the
    screen reads the class names out of the source instead.
    """
    found = {}
    for path in sorted(Path(plugins_dir).glob("*_plugin.py")):
        if path.name.startswith("_"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and any(
                    "SepianPlugin" in ast.unparse(base) for base in node.bases):
                found[node.name] = path
    return found


def plugin_entries(config_path: Path, plugins_dir: Path | None = None):
    """[{name, enabled, settings, module}] from plugin_config.json, sorted.

    With `plugins_dir`, a plugin module that has no config entry is listed
    too, flagged `enabled=None`, so a plugin that exists but was never
    configured cannot stay invisible on the Plugins screen.
    """
    try:
        blob = json.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        blob = {}
    entries = []
    for name, value in sorted(blob.items()):
        if isinstance(value, dict):
            enabled = bool(value.get("enabled", True))
            settings = value.get("config") or {}
            entries.append({"name": name, "enabled": enabled,
                            "settings": len(settings) if isinstance(settings, dict) else 0,
                            "module": ""})
    if plugins_dir is not None:
        configured = {entry["name"] for entry in entries}
        for name, path in plugin_modules(plugins_dir).items():
            if name not in configured:
                entries.append({"name": name, "enabled": None, "settings": 0,
                                "module": path.name})
        entries.sort(key=lambda entry: entry["name"])
    return entries


def launcher_scripts(root: Path):
    """The HoMo plugin launchers, as (label, path) pairs.

    Only HoMo plugins belong on this desktop: the session's own services (the web
    server, the file roller) are started from the Sepian menu instead.
    """
    found = []
    for path in sorted(Path(root).glob("launch_homo_*.sh")):
        # launch_homo_browser.sh -> "HoMo Browser": the family name keeps its
        # capitalisation, which str.title() would flatten to "Homo".
        name = path.stem.split("homo_", 1)[-1].replace("_", " ")
        found.append((f"HoMo {name.title()}", path))
    return found


# ------------------------------------------------------------------- shell
class ShellSession:
    """A persistent bash behind a pty; output goes to a callback."""

    def __init__(self, on_output, cwd=None):
        self.master, slave = pty.openpty()
        env = dict(os.environ)
        env.update({"TERM": "dumb", "PS1": r"\w $ ", "PROMPT_COMMAND": ""})
        self.process = subprocess.Popen(
            ["/bin/bash", "--norc", "--noprofile", "-i"],
            stdin=slave, stdout=slave, stderr=slave, env=env,
            cwd=str(cwd or Path.home()), preexec_fn=os.setsid)
        os.close(slave)
        self.on_output = on_output
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self):
        while True:
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                break
            if not chunk:
                break
            text = ANSI_RE.sub("", chunk.decode("utf-8", "replace"))
            self.on_output(text.replace("\r\n", "\n").replace("\r", ""))

    def send(self, text: str):
        try:
            os.write(self.master, text.encode("utf-8"))
        except OSError:
            pass

    def close(self):
        try:
            self.process.terminate()
        except Exception:
            pass
        try:
            os.close(self.master)
        except OSError:
            pass



def person_snapshot(path: Path = PERSON_SIGNAL, max_age: float = 2.5) -> dict:
    """What the person detector last published, for the Preview screen."""
    empty = {"present": False, "person": None, "hand": None, "age": None}
    try:
        age = time.time() - path.stat().st_mtime
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    present = bool(data.get("known")) and age <= max_age
    return {"present": present, "age": age,
            "person": (data.get("name") or "").strip() or None,
            "hand": (data.get("hand") or None) if present else None}


# -------------------------------------------------------------------- app
class Manager(tk.Tk):
    PAGES = (("sepian", "Sepian"), ("plugins", "Plugins"),
             ("preview", "Preview"), ("terminal", "Terminal"),
             ("display", "Display"), ("network", "Network"),
             ("sound", "Sound"), ("services", "Services"))

    def __init__(self, kiosk: bool = True):
        super().__init__()
        self.title("HoMo Sepian Manager")
        self.configure(bg=BG)
        self.geometry("1120x740")
        self.minsize(900, 620)
        self.kiosk = kiosk
        self.shell = None
        self.pages = {}
        self.nav = {}
        self.display_rows = []
        self._preview_stamp = None
        self.preview_image = None
        self._build_menubar()
        self._build_header()
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)
        self._build_sidebar(body)
        self.content = tk.Frame(body, bg=BG, padx=18, pady=14)
        self.content.pack(side="left", fill="both", expand=True)
        for key, _label in self.PAGES:
            frame = tk.Frame(self.content, bg=BG)
            frame.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.pages[key] = frame
        self._build_sepian(self.pages["sepian"])
        self._build_plugins(self.pages["plugins"])
        self._build_preview(self.pages["preview"])
        self._build_terminal(self.pages["terminal"])
        self._build_display(self.pages["display"])
        self._build_network(self.pages["network"])
        self._build_sound(self.pages["sound"])
        self._build_services(self.pages["services"])
        self.show("sepian")
        if kiosk:
            # the desktop itself: no title bar, the screen is the app
            self.attributes("-fullscreen", True)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self._tick_clock()
        self._tick_status()
        self._tick_preview()

    # ------------------------------------------------------------- menubar
    def _build_menubar(self):
        """The system menus of the desktop, along the top of the screen."""
        bar = tk.Menu(self, tearoff=0, bg=PANEL, fg=TEXT,
                      activebackground=ACCENT, activeforeground="#08111c")

        sepian = tk.Menu(bar, tearoff=0, bg=PANEL, fg=TEXT,
                         activebackground=ACCENT, activeforeground="#08111c")
        sepian.add_command(label="Start Sepian", command=self.start_sepian)
        sepian.add_command(label="Stop Sepian", command=self.stop_sepian)
        sepian.add_command(label="Restart Sepian", command=self.restart_sepian)
        sepian.add_separator()
        sepian.add_command(label="Sepian screen  (F2 returns)",
                           command=self.open_sepian_view)
        sepian.add_command(label="Open in browser", command=self.open_sepian)
        sepian.add_command(label="Status page", command=lambda: self.show("sepian"))
        sepian.add_separator()
        sepian.add_command(label="Quit", accelerator="F2", command=self.on_close)
        bar.add_cascade(label="Sepian", menu=sepian)

        plugins = tk.Menu(bar, tearoff=0, bg=PANEL, fg=TEXT,
                          activebackground=ACCENT, activeforeground="#08111c")
        self.plugins_menu = plugins
        self._fill_plugins_menu()
        bar.add_cascade(label="Plugins", menu=plugins)

        settings = tk.Menu(bar, tearoff=0, bg=PANEL, fg=TEXT,
                           activebackground=ACCENT,
                           activeforeground="#08111c")
        settings.add_command(label="Display", command=lambda: self.show("display"))
        settings.add_command(label="Network", command=lambda: self.show("network"))
        settings.add_command(label="Sound", command=lambda: self.show("sound"))
        settings.add_command(label="Services", command=lambda: self.show("services"))
        settings.add_separator()
        settings.add_command(label="Terminal", command=lambda: self.show("terminal"))
        settings.add_command(label="Plugins", command=lambda: self.show("plugins"))
        bar.add_cascade(label="Settings", menu=settings)

        session = tk.Menu(bar, tearoff=0, bg=PANEL, fg=TEXT,
                          activebackground=ACCENT,
                          activeforeground="#08111c")
        session.add_command(label="Lock screen", command=self.lock_screen)
        session.add_command(label="Windowed / full screen",
                            command=self.toggle_fullscreen)
        session.add_separator()
        session.add_command(label="Log out", command=self.on_close)
        bar.add_cascade(label="Session", menu=session)

        self.configure(menu=bar)

    def _fill_plugins_menu(self):
        self.plugins_menu.delete(0, "end")
        scripts = launcher_scripts(ROOT)
        for label, path in scripts:
            if path.name == "launch_homo_sepian_manager.sh":
                continue                     # this window
            self.plugins_menu.add_command(
                label=label, command=lambda p=path: self.launch_script(p))
        self.plugins_menu.add_separator()
        self.plugins_menu.add_command(label="Plugin settings…",
                                   command=lambda: self.show("plugins"))

    def lock_screen(self):
        greeter = ROOT / "homo_greeter.py"
        if not greeter.exists():
            messagebox.showerror("Lock", "homo_greeter.py is missing.",
                                 parent=self)
            return
        subprocess.Popen([sys.executable, str(greeter), "--lock"],
                         cwd=str(ROOT), start_new_session=True)

    def toggle_fullscreen(self):
        self.kiosk = not self.kiosk
        self.attributes("-fullscreen", self.kiosk)

    # ------------------------------------------------------------- chrome
    def _build_header(self):
        bar = tk.Frame(self, bg=PANEL, height=54)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        tk.Label(bar, text="HoMo Sepian Manager", bg=PANEL, fg=TEXT,
                 font=("TkDefaultFont", 13, "bold")).pack(side="left", padx=18)
        self.status_pill = tk.Label(bar, text="checking…", bg=PANEL, fg=MUTED)
        self.status_pill.pack(side="left", padx=8)
        self.clock = tk.Label(bar, text="", bg=PANEL, fg=MUTED)
        self.clock.pack(side="right", padx=18)
        self.host = tk.Label(bar, text=socket.gethostname(), bg=PANEL, fg=MUTED)
        self.host.pack(side="right", padx=8)

    def _build_sidebar(self, parent):
        side = tk.Frame(parent, bg=PANEL, width=178)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        for key, label in self.PAGES:
            button = tk.Button(side, text=label, bg=PANEL, fg=TEXT, bd=0,
                               relief="flat", anchor="w", padx=18, pady=11,
                               activebackground=PANEL_EDGE, activeforeground=TEXT,
                               command=lambda k=key: self.show(k))
            button.pack(fill="x")
            self.nav[key] = button
        tk.Label(side, text="F2 quit  ·  F5 refresh", bg=PANEL, fg=MUTED,
                 font=("TkDefaultFont", 8)).pack(side="bottom", pady=10)
        self.bind_all("<F2>", lambda _event: self.on_close())
        self.bind_all("<F5>", lambda _event: self.refresh_all())

    def show(self, key: str):
        self.pages[key].lift()
        self.current = key
        for name, button in self.nav.items():
            button.configure(bg=PANEL_EDGE if name == key else PANEL,
                             fg=ACCENT if name == key else TEXT)
        if key == "plugins":
            self.refresh_plugins()
            self.refresh_launchers()
        elif key == "display":
            self.refresh_display()
        elif key == "network":
            self.refresh_network()
        elif key == "sound":
            self.refresh_sound()
        elif key == "preview":
            self.refresh_preview()

    def refresh_all(self):
        self.refresh_sepian()
        self.refresh_plugins()
        self.refresh_display()
        self.refresh_network()
        self.refresh_sound()
        self.refresh_services()
        self.refresh_preview()

    # ------------------------------------------------------------ helpers
    def card(self, parent, title=None):
        frame = tk.Frame(parent, bg=PANEL, highlightthickness=1,
                         highlightbackground=PANEL_EDGE)
        frame.pack(fill="x", pady=(0, 12))
        if title:
            tk.Label(frame, text=title, bg=PANEL, fg=MUTED,
                     font=("TkDefaultFont", 9, "bold")).pack(
                anchor="w", padx=14, pady=(10, 0))
        return frame

    def action(self, parent, text, command, kind="normal"):
        colors = {"normal": (PANEL_EDGE, TEXT), "primary": (ACCENT, "#08111c"),
                  "danger": ("#4a2630", BAD)}
        bg, fg = colors.get(kind, colors["normal"])
        button = tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                           bd=0, relief="flat", padx=12, pady=6,
                           activebackground=bg, activeforeground=fg,
                           cursor="hand2")
        button.pack(side="left", padx=(0, 8), pady=10)
        return button

    def label(self, parent, text="", muted=False, size=9, bold=False):
        font = ("TkDefaultFont", size, "bold" if bold else "normal")
        widget = tk.Label(parent, text=text, bg=PANEL,
                          fg=MUTED if muted else TEXT, font=font,
                          justify="left", anchor="w", wraplength=760)
        widget.pack(anchor="w", padx=14, pady=(4, 0))
        return widget

    def run_async(self, work, done=None):
        """Run `work()` off the UI thread; hand the result back on it."""
        def runner():
            try:
                result = work()
            except Exception as exc:                 # never kill the UI
                result = exc
            if done is not None:
                self.after(0, lambda: done(result))
        threading.Thread(target=runner, daemon=True).start()

    def _tick_clock(self):
        self.clock.configure(text=time.strftime("%a %H:%M:%S"))
        self.after(1000, self._tick_clock)

    def _tick_status(self):
        self.run_async(self._server_state, self._apply_status)
        self.after(4000, self._tick_status)

    def _server_state(self):
        pids = sepian_pids()
        return {"pids": pids, "port": port_open("127.0.0.1", WEB_PORT),
                "token": bool(web_token())}

    def _apply_status(self, state):
        if isinstance(state, Exception):
            self.status_pill.configure(text="status error", fg=BAD)
            return
        running = bool(state["pids"]) and state["port"]
        if running:
            self.status_pill.configure(
                text=f"Sepian running · pid {state['pids'][0]} · :{WEB_PORT}",
                fg=GOOD)
        elif state["pids"]:
            self.status_pill.configure(text="Sepian starting…", fg=ACCENT)
        else:
            self.status_pill.configure(text="Sepian stopped", fg=BAD)
        if getattr(self, "current", "") == "sepian":
            self.refresh_sepian()

    # ------------------------------------------------------------- Sepian
    def _build_sepian(self, page):
        frame = self.card(page, "WEB SERVER")
        self.sepian_state = self.label(frame, "checking…", bold=True, size=11)
        self.sepian_url = self.label(frame, "", muted=True)
        self.sepian_api = self.label(frame, "", muted=True)
        buttons = tk.Frame(frame, bg=PANEL)
        buttons.pack(anchor="w", padx=10)
        self.action(buttons, "Start", self.start_sepian, "primary")
        self.action(buttons, "Stop", self.stop_sepian, "danger")
        self.action(buttons, "Restart", self.restart_sepian)
        self.action(buttons, "Sepian screen", self.open_sepian_view, "primary")
        self.action(buttons, "Open in browser", self.open_sepian)

        log_card = self.card(page, "RECENT LAUNCH LOG")
        self.sepian_log = tk.Text(log_card, height=9, bg="#0d1016", fg=MUTED,
                                  bd=0, relief="flat", wrap="none",
                                  font=("TkFixedFont", 9))
        self.sepian_log.pack(fill="x", padx=14, pady=(6, 12))
        self.sepian_log.configure(state="disabled")

        hint = self.card(page, "WHAT THIS PAGE DOES")
        self.label(hint, "Start or stop the Sepian web server and copy its "
                         "address for a phone or TV. The address comes from the "
                         "cloudflared quick tunnel in logs/launch_web.log; it "
                         "changes whenever the tunnel restarts.", muted=True)

    def refresh_sepian(self):
        def work():
            pids = sepian_pids()
            return {"pids": pids, "port": port_open("127.0.0.1", WEB_PORT),
                    "url": tunnel_url(), "token": bool(web_token()),
                    "state": api_get("/api/state") if pids else {}}

        def apply(data):
            if isinstance(data, Exception):
                self.sepian_state.configure(text=f"error: {data}", fg=BAD)
                return
            if data["pids"] and data["port"]:
                self.sepian_state.configure(
                    text=f"Running · pid {', '.join(map(str, data['pids']))} · "
                         f"port {WEB_PORT} open", fg=GOOD)
            elif data["pids"]:
                self.sepian_state.configure(text="Starting (process up, port "
                                                 "not listening yet)", fg=ACCENT)
            else:
                self.sepian_state.configure(text="Stopped", fg=BAD)
            self.sepian_url.configure(
                text=f"Tunnel: {data['url'] or '(none yet — start Sepian)'}")
            state = data.get("state") or {}
            if state.get("ok"):
                inner = state.get("state") or {}
                parts = []
                for key in ("mode", "enabled", "listening", "turns"):
                    if key in inner:
                        parts.append(f"{key}={inner[key]}")
                self.sepian_api.configure(
                    text="API: connected" + ("  ·  " + "  ".join(parts) if parts else ""))
            else:
                self.sepian_api.configure(
                    text=f"API: {state.get('error', 'not reachable')}"
                         + ("" if data["token"] else "  ·  no token yet"))
            self._fill_log()

        self.run_async(work, apply)

    def _fill_log(self):
        try:
            lines = (ROOT / "logs" / "launch_web.log").read_text(
                encoding="utf-8", errors="replace").splitlines()[-12:]
        except OSError:
            lines = ["(no launch log yet)"]
        self.sepian_log.configure(state="normal")
        self.sepian_log.delete("1.0", "end")
        self.sepian_log.insert("1.0", "\n".join(lines))
        self.sepian_log.configure(state="disabled")

    def start_sepian(self):
        script = ROOT / "launch_sepian_web.sh"
        if not script.exists():
            messagebox.showerror("HoMo Sepian Manager",
                                 f"{script.name} is missing.", parent=self)
            return
        subprocess.Popen([str(script)], cwd=str(ROOT),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        self.sepian_state.configure(text="Starting…", fg=ACCENT)
        self.after(2500, self.refresh_sepian)

    def stop_sepian(self):
        pids = sepian_pids()
        if not pids:
            messagebox.showinfo("HoMo Sepian Manager", "Sepian is not running.",
                                parent=self)
            return
        if not messagebox.askyesno("Stop Sepian",
                                   f"Stop the Sepian web server (pid "
                                   f"{', '.join(map(str, pids))})?", parent=self):
            return
        for pid in pids:
            run_cmd(["kill", str(pid)])
        self.after(1200, self.refresh_sepian)

    def restart_sepian(self):
        for pid in sepian_pids():
            run_cmd(["kill", str(pid)])
        self.after(1500, self.start_sepian)

    def open_sepian(self):
        url = tunnel_url() or f"http://127.0.0.1:{WEB_PORT}/"
        run_cmd(["xdg-open", url])

    def open_sepian_view(self):
        """Sepian's own web UI, full screen: the desktop's main screen.

        The page draws the animated head and everything else Sepian's UI does;
        F2 hands the screen back to these menus.
        """
        launcher = ROOT / "homo_sepian_view.sh"
        if not launcher.exists():
            messagebox.showerror("Sepian", "homo_sepian_view.sh is missing.",
                                 parent=self)
            return
        subprocess.Popen([str(launcher)], cwd=str(ROOT), start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ------------------------------------------------------------ Plugins
    def _build_plugins(self, page):
        frame = self.card(page, "CONFIGURED PLUGINS")
        self.plugin_box = tk.Listbox(frame, bg="#0d1016", fg=TEXT, bd=0,
                                     relief="flat", height=10,
                                     font=("TkFixedFont", 9),
                                     selectbackground=PANEL_EDGE)
        self.plugin_box.pack(fill="x", padx=14, pady=(6, 4))
        self.plugin_note = self.label(frame, "", muted=True)
        buttons = tk.Frame(frame, bg=PANEL)
        buttons.pack(anchor="w", padx=10)
        self.action(buttons, "Reload list", self.refresh_plugins)
        self.action(buttons, "Open plugins folder", self.open_plugins_folder)

        plugins = self.card(page, "HOMO PLUGINS")
        self.plugins_row = tk.Frame(plugins, bg=PANEL)
        self.plugins_row.pack(anchor="w", padx=10, pady=(4, 2))
        self.refresh_launchers()

    def refresh_plugins(self):
        entries = plugin_entries(ROOT / "plugins" / "plugin_config.json",
                                 ROOT / "plugins")
        files = len(list((ROOT / "plugins").glob("*.py")))
        self.plugin_box.delete(0, "end")
        unconfigured = 0
        for entry in entries:
            if entry["enabled"] is None:
                unconfigured += 1
                self.plugin_box.insert(
                    "end", f"[ -- ] {entry['name']:<26} {entry['module']} "
                           f"· not configured")
                continue
            mark = "on " if entry["enabled"] else "off"
            self.plugin_box.insert(
                "end", f"[{mark}] {entry['name']:<26} {entry['settings']:>2} settings")
        self.plugin_note.configure(
            text=f"{len(entries) - unconfigured} configured · "
                 f"{unconfigured} not configured · {files} plugin modules in "
                 f"plugins/ · config: plugins/plugin_config.json")

    def refresh_launchers(self):
        """The buttons that start each HoMo plugin."""
        for child in self.plugins_row.winfo_children():
            child.destroy()
        for label, path in launcher_scripts(ROOT):
            tk.Button(self.plugins_row, text=label, bg=PANEL_EDGE, fg=TEXT, bd=0,
                      relief="flat", padx=10, pady=5,
                      activebackground=ACCENT, activeforeground="#08111c",
                      command=lambda p=path: self.launch_script(p)).pack(
                side="left", padx=(0, 6), pady=4)

    def launch_script(self, path: Path):
        subprocess.Popen([str(path)], cwd=str(ROOT), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)

    def open_plugins_folder(self):
        run_cmd(["xdg-open", str(ROOT / "plugins")])

    # ----------------------------------------------------------- Terminal
    def _build_terminal(self, page):
        frame = self.card(page, "SHELL")
        self.term_out = tk.Text(frame, bg="#0b0e14", fg=TEXT, bd=0,
                                relief="flat", wrap="word", height=22,
                                insertbackground=TEXT, font=("TkFixedFont", 9))
        self.term_out.pack(fill="both", expand=True, padx=14, pady=(6, 4))
        self.term_out.configure(state="disabled")
        row = tk.Frame(frame, bg=PANEL)
        row.pack(fill="x", padx=14, pady=(0, 10))
        tk.Label(row, text="$", bg=PANEL, fg=ACCENT,
                 font=("TkFixedFont", 10)).pack(side="left", padx=(0, 6))
        self.term_in = tk.Entry(row, bg="#0d1016", fg=TEXT, bd=0, relief="flat",
                                insertbackground=TEXT, font=("TkFixedFont", 10))
        self.term_in.pack(side="left", fill="x", expand=True, ipady=4)
        self.term_in.bind("<Return>", lambda _event: self.send_terminal())
        self.term_out.bind("<Control-c>", lambda _event: self.send_raw("\x03"))
        tools = tk.Frame(frame, bg=PANEL)
        tools.pack(anchor="w", padx=14, pady=(0, 10))
        self.action(tools, "Send", self.send_terminal)
        self.action(tools, "Ctrl+C", lambda: self.send_raw("\x03"))
        self.action(tools, "Clear", self.clear_terminal)
        self.term_in.focus_set()

    def ensure_shell(self):
        if self.shell is not None:
            return
        self.shell = ShellSession(self.term_append, cwd=ROOT)

    def term_append(self, text: str):
        def write():
            self.term_out.configure(state="normal")
            self.term_out.insert("end", text)
            self.term_out.see("end")
            self.term_out.configure(state="disabled")
        self.after(0, write)

    def send_terminal(self):
        self.ensure_shell()
        command = self.term_in.get()
        self.term_in.delete(0, "end")
        self.shell.send(command + "\n")

    def send_raw(self, text: str):
        self.ensure_shell()
        self.shell.send(text)

    def clear_terminal(self):
        self.term_out.configure(state="normal")
        self.term_out.delete("1.0", "end")
        self.term_out.configure(state="disabled")

    # ------------------------------------------------------------ Display
    def _build_display(self, page):
        frame = self.card(page, "SCREENS")
        self.display_status = self.label(frame, "reading xrandr…", muted=True)
        self.display_body = tk.Frame(frame, bg=PANEL)
        self.display_body.pack(fill="x", padx=14, pady=(6, 12))
        buttons = tk.Frame(page, bg=BG)
        buttons.pack(fill="x")
        self.action(buttons, "Refresh", self.refresh_display)
        self.action(buttons, "Open GNOME display settings",
                    lambda: run_cmd(["gnome-control-center", "display"]))

    def refresh_display(self):
        def work():
            code, out = run_cmd(["xrandr", "--query"], timeout=6)
            return code, out

        def apply(result):
            if isinstance(result, Exception):
                self.display_status.configure(text=str(result), fg=BAD)
                return
            code, out = result
            for child in self.display_body.winfo_children():
                child.destroy()
            if code != 0:
                self.display_status.configure(
                    text="No X display to read (session is Wayland). Display "
                         "modes are changed by the compositor here — use GNOME "
                         "Settings, or install gnome-randr for a CLI.", fg=MUTED)
                return
            rows = parse_xrandr(out)
            if not rows:
                self.display_status.configure(text="No connected outputs.",
                                              fg=MUTED)
                return
            self.display_status.configure(
                text=f"{len(rows)} connected output(s)", fg=MUTED)
            for row in rows:
                line = tk.Frame(self.display_body, bg=PANEL)
                line.pack(fill="x", pady=3)
                tk.Label(line, text=row["name"], bg=PANEL, fg=TEXT, width=10,
                         anchor="w", font=("TkFixedFont", 9)).pack(side="left")
                tk.Label(line, text=row["current"] or "off", bg=PANEL,
                         fg=ACCENT, width=12, anchor="w").pack(side="left")
                for size in row["modes"][:6]:
                    tk.Button(line, text=size, bg=PANEL_EDGE, fg=TEXT, bd=0,
                              relief="flat", padx=8, pady=2,
                              activebackground=ACCENT,
                              command=lambda n=row["name"], s=size:
                              self.set_mode(n, s)).pack(side="left", padx=3)
                tk.Label(line, text="brightness", bg=PANEL, fg=MUTED,
                         font=("TkDefaultFont", 8)).pack(side="left", padx=(12, 4))
                scale = tk.Scale(line, from_=30, to=150, orient="horizontal",
                                 bg=PANEL, fg=MUTED, highlightthickness=0,
                                 length=110, showvalue=False,
                                 command=lambda value, n=row["name"]:
                                 self.set_brightness(n, float(value)))
                scale.set(100)
                scale.pack(side="left")

        self.run_async(work, apply)

    def set_mode(self, output: str, size: str):
        code, out = run_cmd(["xrandr", "--output", output, "--mode", size], timeout=10)
        if code != 0:
            messagebox.showerror("Display", out.strip() or "xrandr failed",
                                 parent=self)
        self.after(400, self.refresh_display)

    def set_brightness(self, output: str, percent: float):
        run_cmd(["xrandr", "--output", output, "--brightness", f"{percent / 100:.2f}"])

    # ------------------------------------------------------------ Network
    def _build_network(self, page):
        frame = self.card(page, "CONNECTIONS")
        self.net_status = self.label(frame, "reading nmcli…", muted=True)
        self.net_body = tk.Frame(frame, bg=PANEL)
        self.net_body.pack(fill="x", padx=14, pady=(6, 12))

        wifi = self.card(page, "WI-FI")
        self.wifi_box = tk.Listbox(wifi, bg="#0d1016", fg=TEXT, bd=0,
                                   relief="flat", height=8,
                                   font=("TkFixedFont", 9),
                                   selectbackground=PANEL_EDGE)
        self.wifi_box.pack(fill="x", padx=14, pady=(6, 4))
        self.wifi_note = self.label(wifi, "", muted=True)
        buttons = tk.Frame(page, bg=BG)
        buttons.pack(fill="x")
        self.action(buttons, "Refresh", self.refresh_network, "primary")
        self.action(buttons, "Scan Wi-Fi", self.scan_wifi)
        self.action(buttons, "Connect selected", self.connect_wifi)

    def refresh_network(self):
        def work():
            code, out = run_cmd(["nmcli", "-t", "-f",
                                 "DEVICE,TYPE,STATE,CONNECTION",
                                 "device", "status"], timeout=8)
            ip = run_cmd(["hostname", "-I"])[1].strip()
            return code, out, ip

        def apply(result):
            if isinstance(result, Exception):
                self.net_status.configure(text=str(result), fg=BAD)
                return
            code, out, ip = result
            for child in self.net_body.winfo_children():
                child.destroy()
            if code != 0:
                self.net_status.configure(text=f"nmcli unavailable: {out.strip()}",
                                          fg=BAD)
                return
            rows = parse_nmcli_devices(out)
            self.net_status.configure(
                text=f"addresses: {ip or 'none'}", fg=MUTED)
            for row in rows:
                line = tk.Frame(self.net_body, bg=PANEL)
                line.pack(fill="x", pady=2)
                active = row["state"].startswith("connected")
                tk.Label(line, text="●", bg=PANEL, fg=GOOD if active else MUTED
                         ).pack(side="left", padx=(0, 6))
                tk.Label(line, text=row["device"], bg=PANEL, fg=TEXT, width=10,
                         anchor="w", font=("TkFixedFont", 9)).pack(side="left")
                tk.Label(line, text=row["type"], bg=PANEL, fg=MUTED, width=10,
                         anchor="w").pack(side="left")
                tk.Label(line, text=row["state"], bg=PANEL, fg=TEXT, width=16,
                         anchor="w").pack(side="left")
                tk.Label(line, text=row["connection"], bg=PANEL, fg=MUTED
                         ).pack(side="left")

        self.run_async(work, apply)

    def scan_wifi(self):
        def work():
            return run_cmd(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY",
                            "device", "wifi", "list", "--rescan", "yes"],
                           timeout=25)

        def apply(result):
            if isinstance(result, Exception):
                self.wifi_note.configure(text=str(result), fg=BAD)
                return
            code, out = result
            self.wifi_box.delete(0, "end")
            if code != 0:
                self.wifi_note.configure(text=out.strip(), fg=BAD)
                return
            rows = parse_nmcli_wifi(out)
            for row in rows:
                mark = "*" if row["in_use"] else " "
                self.wifi_box.insert(
                    "end", f"{mark} {row['ssid'][:28]:<30} {row['signal']:>3}%  "
                           f"{row['security'] or 'open'}")
            self.wifi_note.configure(text=f"{len(rows)} networks", fg=MUTED)

        self.run_async(work, apply)

    def connect_wifi(self):
        selection = self.wifi_box.curselection()
        if not selection:
            messagebox.showinfo("Wi-Fi", "Pick a network in the list first.",
                                parent=self)
            return
        text = self.wifi_box.get(selection[0])
        ssid = text[2:32].strip()
        secured = "open" not in text
        password = ""
        if secured:
            password = simpledialog.askstring(
                "Wi-Fi", f"Password for {ssid}:", show="*", parent=self) or ""
            if not password:
                return
        command = ["nmcli", "device", "wifi", "connect", ssid]
        if password:
            command += ["password", password]

        def work():
            return run_cmd(command, timeout=45)

        def apply(result):
            if isinstance(result, Exception):
                messagebox.showerror("Wi-Fi", str(result), parent=self)
                return
            code, out = result
            if code != 0:
                messagebox.showerror("Wi-Fi", out.strip()[:400], parent=self)
            self.refresh_network()

        self.run_async(work, apply)

    # ----------------------------------------------------------- Services
    # -------------------------------------------------------------- Sound
    def _build_sound(self, page):
        self.sound_widgets = {}
        self._sound_card(page, "sink")
        self._sound_card(page, "source")

        hint = self.card(page, "WHAT THIS DOES")
        self.label(hint, "Chooses the speakers and the microphone the session "
                         "uses, and their levels, through PipeWire (wpctl, with "
                         "pactl as a fallback). Sepian speaks on the output "
                         "and listens on the input.", muted=True)
        self.sound_note = self.label(page, "", muted=True)
        self.sound_note.pack(anchor="w", padx=2, pady=(0, 8))

    def _sound_card(self, page, kind: str):
        titles = {"sink": "OUTPUT · speakers and headphones",
                  "source": "INPUT · microphone"}
        card = self.card(page, titles[kind])
        state = self.label(card, "reading…", bold=True, size=11)
        state.pack(anchor="w", padx=14, pady=(6, 0))

        choose = tk.Frame(card, bg=PANEL)
        choose.pack(fill="x", padx=14, pady=(8, 2))
        tk.Label(choose, text="Device", bg=PANEL, fg=MUTED,
                 font=("TkDefaultFont", 9, "bold")).pack(side="left",
                                                         padx=(0, 10))
        combo = ttk.Combobox(choose, state="readonly", width=54)
        combo.pack(side="left", fill="x", expand=True)
        combo.bind("<<ComboboxSelected>>",
                   lambda _event, k=kind: self.choose_device(k))

        row = tk.Frame(card, bg=PANEL)
        row.pack(fill="x", padx=14, pady=(6, 2))
        tk.Label(row, text="Level", bg=PANEL, fg=MUTED,
                 font=("TkDefaultFont", 9, "bold")).pack(side="left",
                                                         padx=(0, 16))
        scale = tk.Scale(
            row, from_=0, to=100, orient="horizontal", showvalue=False,
            bg=PANEL, fg=TEXT, troughcolor="#0d1016", bd=0, relief="flat",
            highlightthickness=0, sliderrelief="flat", length=380,
            activebackground=ACCENT,
            command=lambda value, k=kind: self._on_volume(k, value))
        scale.pack(side="left", fill="x", expand=True)
        value = tk.Label(row, text="—", bg=PANEL, fg=TEXT, width=5, anchor="e")
        value.pack(side="left", padx=(8, 0))

        buttons = tk.Frame(card, bg=PANEL)
        buttons.pack(anchor="w", padx=14, pady=(0, 10))
        self.action(buttons, "Mute", lambda k=kind: self.toggle_mute(k))
        for level in (30, 60, 100):
            self.action(buttons, f"{level}%",
                        lambda l=level, k=kind: self.set_level(k, l))
        self.action(buttons, "Refresh", self.refresh_sound)

        self.sound_widgets[kind] = {"state": state, "combo": combo,
                                    "scale": scale, "value": value,
                                    "names": [], "devices": [],
                                    "default": "", "applied": None}

    @staticmethod
    def _device_label(device: dict) -> str:
        short = device["name"].split(".")[-1]
        state = f" · {device['state']}" if device["state"] else ""
        return f"{short}{state}  (#{device['index']})"

    def refresh_sound(self):
        widgets_by_kind = getattr(self, "sound_widgets", None)
        if not widgets_by_kind:
            return
        for kind, widgets in widgets_by_kind.items():
            status = audio_status(kind)
            devices = audio_devices(kind)
            labels = [self._device_label(device) for device in devices]
            if labels != widgets["names"]:
                widgets["names"] = labels
                widgets["devices"] = devices
                widgets["combo"].configure(values=labels)
            default = current_device(kind)
            widgets["default"] = default
            for position, device in enumerate(devices):
                if device["name"] == default:
                    widgets["combo"].current(position)
                    break
            else:
                widgets["combo"].set("")
            if not status["ok"]:
                widgets["state"].configure(
                    text=f"No audio server for the {kind}", fg=BAD)
                continue
            state = "Muted" if status["muted"] else "On"
            widgets["state"].configure(
                text=f"{state} · {status['percent']}% · {len(devices)} "
                     f"{'output' if kind == 'sink' else 'input'} device(s)",
                fg=BAD if status["muted"] else TEXT)
            widgets["applied"] = status["percent"]
            widgets["scale"].set(status["percent"])
            widgets["value"].configure(text=f"{status['percent']}%")

    def _on_volume(self, kind: str, value):
        widgets = self.sound_widgets.get(kind)
        if not widgets:
            return
        level = int(float(value))
        widgets["value"].configure(text=f"{level}%")
        if widgets["applied"] == level:
            return
        widgets["applied"] = level
        self.after(120, lambda: self._apply_volume(kind, level))

    def _apply_volume(self, kind: str, level: int):
        self.sound_note.configure(text=set_volume(level, kind=kind))

    def set_level(self, kind: str, level: int):
        self.sound_note.configure(text=set_volume(level, muted=False, kind=kind))
        self.after(150, self.refresh_sound)

    def toggle_mute(self, kind: str = "sink"):
        status = audio_status(kind)
        if not status["ok"]:
            self.sound_note.configure(text="No audio server to change")
            return
        self.sound_note.configure(
            text=set_volume(status["percent"], muted=not status["muted"],
                            kind=kind))
        self.after(150, self.refresh_sound)

    def choose_device(self, kind: str):
        widgets = self.sound_widgets.get(kind)
        if not widgets:
            return
        position = widgets["combo"].current()
        devices = widgets.get("devices") or []
        if not (0 <= position < len(devices)):
            return
        name = devices[position]["name"]
        if name == widgets.get("default"):
            return
        self.sound_note.configure(text=set_default_device(kind, name))
        self.after(250, self.refresh_sound)

    # ------------------------------------------------------------- preview
    def _build_preview(self, page):
        tk.Label(page, text="Preview", bg=BG, fg=TEXT,
                 font=("TkDefaultFont", 18, "bold")).pack(anchor="w")
        tk.Label(page, text="What the person detector sees: the camera, the "
                           "face it recognised and the hand point the pointer "
                           "follows.", bg=BG, fg=MUTED,
                 font=("TkDefaultFont", 9)).pack(anchor="w", pady=(2, 10))

        card = self.card(page)
        self.preview_view = tk.Label(card, bg="#08111c", fg=MUTED,
                                     text="waiting for the person detector…",
                                     font=("TkDefaultFont", 10))
        self.preview_view.pack(padx=14, pady=12)

        info = self.card(page, "Detection")
        self.preview_person = self.label(info, "Person: nobody recognised")
        self.preview_hand = self.label(info, "Hand: —")
        self.preview_source = self.label(info, "Preview: no frames yet",
                                         muted=True)

    def refresh_preview(self):
        snapshot = person_snapshot()
        if snapshot["present"]:
            age = snapshot["age"] or 0.0
            who = snapshot["person"] or "recognised"
            self.preview_person.configure(
                text=f"Person: {who} · seen {age:.1f} s ago", fg=TEXT)
        else:
            self.preview_person.configure(text="Person: nobody recognised",
                                          fg=MUTED)
        hand = snapshot["hand"]
        if hand:
            self.preview_hand.configure(
                text=f"Hand: {hand.get('gesture') or 'point'} at "
                     f"({hand.get('x', 0):.2f}, {hand.get('y', 0):.2f})",
                fg=ACCENT)
        else:
            self.preview_hand.configure(
                text="Hand: not in view" if snapshot["present"] else "Hand: —",
                fg=MUTED)

        try:
            stamp = PREVIEW_FILE.stat().st_mtime
        except OSError:
            self.preview_source.configure(text="Preview: no frames yet",
                                          fg=MUTED)
            return
        if stamp == self._preview_stamp:
            return
        try:
            image = tk.PhotoImage(file=str(PREVIEW_FILE))
        except tk.TclError:
            self.preview_source.configure(text="Preview: can't read the frame",
                                          fg=BAD)
            return
        factor = max(1, (image.width() + 719) // 720)
        if factor > 1:
            image = image.subsample(factor, factor)
        self._preview_stamp = stamp
        self.preview_image = image
        self.preview_view.configure(image=image, text="")
        self.preview_source.configure(
            text=f"Preview: live · {image.width()}×{image.height()} · "
                 f"{time.strftime('%H:%M:%S', time.localtime(stamp))}",
            fg=MUTED)

    def _tick_preview(self):
        if getattr(self, "current", None) == "preview":
            self.refresh_preview()
        self.after(400, self._tick_preview)

    def _build_services(self, page):
        frame = self.card(page, "SERVICES")
        self.service_body = tk.Frame(frame, bg=PANEL)
        self.service_body.pack(fill="x", padx=14, pady=(6, 12))
        buttons = tk.Frame(page, bg=BG)
        buttons.pack(fill="x")
        self.action(buttons, "Check now", self.refresh_services, "primary")
        self.action(buttons, "Restart Sepian web", self.restart_sepian)
        self.label(page, "Image, whisper and Ollama live on the model box; "
                         "Sepian web runs here. A red dot means the port did not "
                         "answer in half a second.", muted=True).configure(
            bg=BG)

    def refresh_services(self):
        def apply(rows):
            if isinstance(rows, Exception):
                return
            for child in self.service_body.winfo_children():
                child.destroy()
            for name, host, port in rows:
                line = tk.Frame(self.service_body, bg=PANEL)
                line.pack(fill="x", pady=2)
                live = port_open(host, port)
                tk.Label(line, text="●", bg=PANEL, fg=GOOD if live else BAD
                         ).pack(side="left", padx=(0, 8))
                tk.Label(line, text=name, bg=PANEL, fg=TEXT, width=16,
                         anchor="w").pack(side="left")
                tk.Label(line, text=f"{host}:{port}", bg=PANEL, fg=MUTED,
                         font=("TkFixedFont", 9)).pack(side="left")
                tk.Label(line, text="up" if live else "down", bg=PANEL,
                         fg=GOOD if live else BAD, width=8,
                         anchor="w").pack(side="left", padx=8)

        def probe():
            return [("Sepian web", "127.0.0.1", WEB_PORT),
                    ("Image server", IMAGE_SERVER[0], IMAGE_SERVER[1]),
                    ("Whisper", WHISPER_SERVER[0], WHISPER_SERVER[1]),
                    ("Ollama", OLLAMA_SERVER[0], OLLAMA_SERVER[1])]

        self.run_async(probe, apply)

    # -------------------------------------------------------------- close
    def on_close(self):
        if self.shell is not None:
            self.shell.close()
        self.destroy()


# ------------------------------------------------------------------ tests
def self_test() -> int:
    failures = []

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    xrandr_text = (
        "Screen 0: minimum 8 x 8, current 1920 x 1080, maximum 32767 x 32767\n"
        "eDP-1 connected primary 1920x1080+0+0 (normal left inverted right x axis y axis) 344mm x 194mm\n"
        "   1920x1080     60.00*+  59.97    59.96\n"
        "   1600x900      60.00    59.95\n"
        "HDMI-1 disconnected (normal left inverted right x axis y axis)\n"
        "DP-1 connected 2560x1440+1920+0 (normal left inverted right x axis y axis) 600mm x 340mm\n"
        "   2560x1440     59.95*+\n")
    rows = parse_xrandr(xrandr_text)
    check("xrandr finds only connected outputs", len(rows) == 2,
          str([row["name"] for row in rows]))
    check("xrandr records the current mode", rows[0]["current"] == "1920x1080",
          rows[0]["current"])
    check("xrandr lists distinct modes",
          rows[0]["modes"] == ["1920x1080", "1600x900"], str(rows[0]["modes"]))
    check("xrandr keeps the second screen",
          rows[1]["name"] == "DP-1" and rows[1]["current"] == "2560x1440",
          str(rows[1]))

    devices = parse_nmcli_devices(
        "wlan0:wifi:connected:HomeNet\neth0:ethernet:unavailable:\n")
    check("nmcli device rows parse", len(devices) == 2, str(devices))
    check("nmcli marks the connected device",
          devices[0]["state"] == "connected" and devices[0]["connection"] == "HomeNet")

    wifi = parse_nmcli_wifi("*:HomeNet:88:WPA2\n :Cafe:41:WPA1 WPA2\n")
    check("nmcli wifi rows parse", len(wifi) == 2, str(wifi))
    check("nmcli marks the network in use", wifi[0]["in_use"] and not wifi[1]["in_use"])

    entries = plugin_entries(ROOT / "plugins" / "plugin_config.json")
    check("plugin config is readable", bool(entries), f"{len(entries)} plugins")
    check("plugin entries carry an enabled flag and a setting count",
          all("enabled" in item and "settings" in item for item in entries))
    scripts = launcher_scripts(ROOT)
    check("launcher scripts are discovered", bool(scripts), f"{len(scripts)} plugins")
    check("only HoMo plugins are offered on the desktop",
          all(path.name.startswith("launch_homo_") for _label, path in scripts),
          str([path.name for _label, path in scripts]))
    check("the web server is not a plugin entry",
          all(path.name != "launch_sepian_web.sh" for _label, path in scripts))
    percent, muted = parse_wpctl_volume("Volume: 0.94 [MUTED]")
    check("wpctl volume lines parse", (percent, muted) == (94, True),
          f"{percent}%, muted={muted}")
    percent, muted = parse_pactl_volume(
        "Volume: front-left: 61604 /  62% / -12.0 dB,   front-right: 61604 /  62%")
    check("pactl volume lines parse", (percent, muted) == (62, False),
          f"{percent}%")
    live = audio_status()
    check("the audio server reports an output level",
          live["ok"] and 0 <= live["percent"] <= 100,
          f"{live['percent']}% on {live['device']} via {live['tool']}")
    sinks = audio_devices("sink")
    check("output devices are listed", bool(sinks),
          str([device["name"] for device in sinks][:3]))
    sources = audio_devices("source")
    check("input devices are listed", bool(sources),
          str([device["name"] for device in sources][:3]))
    check("output loopbacks are not offered as inputs",
          all(not device["name"].endswith(".monitor") for device in sources))
    mic = audio_status("source")
    check("the microphone reports a level",
          mic["ok"] and 0 <= mic["percent"] <= 100,
          f"{mic['percent']}% on {mic['device']}")
    check("both default devices can be read",
          bool(current_device("sink")) and bool(current_device("source")),
          f"out={current_device('sink')[:28]} in={current_device('source')[:28]}")
    check("the token file path is under the home folder",
          str(TOKEN_FILE).startswith(str(Path.home())))
    check("names identify as HoMo Sepian Manager",
          "HoMo Sepian Manager" in __doc__)

    # The Preview screen reads what the detector publishes, so it can be
    # checked without a camera or a display: feed it a signal file.
    signal_path = Path("/tmp") / f"homo_preview_{os.getpid()}.json"
    signal_path.write_text(json.dumps({
        "known": True, "name": "David", "state": "PERSON_DETECTED",
        "hand": {"x": 0.5, "y": 0.25, "gesture": "point"}}))
    snap = person_snapshot(signal_path)
    check("the preview shows the recognised person",
          snap["present"] and snap["person"] == "David", str(snap))
    check("the preview shows the hand point",
          snap["hand"] and snap["hand"]["x"] == 0.5
          and snap["hand"]["gesture"] == "point", str(snap["hand"]))
    signal_path.write_text(json.dumps({"known": False, "name": None}))
    check("the preview shows nobody when no one is recognised",
          not person_snapshot(signal_path)["present"])
    signal_path.unlink(missing_ok=True)
    check("the preview copes with no detector running",
          not person_snapshot(signal_path)["present"])
    check("the sidebar has a Preview screen",
          any(key == "preview" for key, _label in Manager.PAGES))

    listed = {entry["name"]: entry for entry in
              plugin_entries(ROOT / "plugins" / "plugin_config.json",
                             ROOT / "plugins")}
    check("the plugin screen lists the hand mouse plugin, enabled",
          listed.get("HandMousePlugin", {}).get("enabled") is True,
          str(listed.get("HandMousePlugin")))
    check("the plugin screen lists modules with no config entry",
          any(entry["enabled"] is None for entry in listed.values()))

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all manager checks passed")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    app = Manager(kiosk="--windowed" not in sys.argv)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
