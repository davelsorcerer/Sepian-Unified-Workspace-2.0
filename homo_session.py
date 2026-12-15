#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_session.py - what a desktop session needs besides a window manager.

The pieces gnome-session and gnome-settings-daemon quietly provide, for HoMo:

    idle lock      nobody touched the machine for a while -> homo_greeter --lock
    media keys     volume up/down/mute, brightness, the lock key, on the keyboard
    autostart      the .desktop files in ~/.config/autostart

Settings live in ~/.config/homo/session.json (created with defaults on first
run):

    {"idle_seconds": 600, "lock_on_idle": true, "media_keys": true,
     "autostart": true, "brightness_step": 5}

Run it from the session script, not by hand:

    ./venv/bin/python homo_session.py

    ./venv/bin/python homo_session.py --self-test
    ./venv/bin/python homo_session.py --lock-now
"""

from __future__ import annotations

import argparse
import json
import os
import select
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import Xlib.display
import Xlib.error
import Xlib.XK
from Xlib import X

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get(
    "HOMO_SESSION_CONFIG",
    str(Path.home() / ".config" / "homo" / "session.json")))
AUTOSTART_DIR = Path(os.environ.get(
    "HOMO_AUTOSTART_DIR", str(Path.home() / ".config" / "autostart")))

DEFAULTS = {
    "idle_seconds": 600,
    "lock_on_idle": True,
    "media_keys": True,
    "autostart": True,
    "brightness_step": 5,
}

# The XF86 keysyms come from keysymdef.h. python-xlib's XK table has no names
# for them (`string_to_keysym` returns 0), so the values are spelled out.
MEDIA_KEYS = {
    0x1008FF13: "volume-up",            # XF86AudioRaiseVolume
    0x1008FF11: "volume-down",          # XF86AudioLowerVolume
    0x1008FF12: "mute",                 # XF86AudioMute
    0x1008FF02: "brightness-up",        # XF86MonBrightnessUp
    0x1008FF03: "brightness-down",      # XF86MonBrightnessDown
    0x1008FF2D: "lock",                 # XF86ScreenSaver
}


def log(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} [session] {message}", flush=True)


# --------------------------------------------------------------------- config
def load_config(path: Path = CONFIG_PATH) -> dict:
    """Defaults, overlaid with whatever the user wrote in session.json."""
    config = dict(DEFAULTS)
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return config
    if not isinstance(raw, dict):
        return config
    for key, default in DEFAULTS.items():
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(default, bool):
            config[key] = bool(value)
        elif isinstance(default, int):
            try:
                config[key] = max(1, int(value))
            except (TypeError, ValueError):
                pass
    return config


def write_default_config(path: Path = CONFIG_PATH) -> None:
    if Path(path).exists():
        return
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(DEFAULTS, indent=2) + "\n",
                              encoding="utf-8")
    except OSError:
        pass


# ------------------------------------------------------------------ autostart
def autostart_entries(directory: Path = AUTOSTART_DIR) -> list[dict]:
    """The .desktop files a session should launch, in a stable order."""
    entries = []
    try:
        files = sorted(Path(directory).glob("*.desktop"))
    except OSError:
        return entries
    for path in files:
        values: dict[str, str] = {}
        section = None
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1]
                continue
            if section != "Desktop Entry" or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
        if values.get("Hidden", "").lower() == "true":
            continue
        if values.get("X-GNOME-Autostart-enabled", "true").lower() == "false":
            continue
        command = values.get("Exec", "")
        if not command:
            continue
        entries.append({
            "name": values.get("Name", path.stem),
            "exec": command,
            "file": str(path),
        })
    return entries


def launch_autostart(entries: list[dict]) -> list[subprocess.Popen]:
    started = []
    for entry in entries:
        try:
            process = subprocess.Popen(
                shlex.split(entry["exec"]), cwd=str(Path.home()),
                start_new_session=True, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            started.append(process)
            log(f"autostart: {entry['name']} (pid {process.pid})")
        except (OSError, ValueError) as exc:
            log(f"autostart failed for {entry['name']}: {exc}")
    return started


# ------------------------------------------------------------------ media keys
def run_quiet(command: list[str]) -> bool:
    try:
        return subprocess.run(command, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class Brightness:
    """Screen brightness: the backlight device if writable, xrandr if not."""

    def __init__(self, step: int = 5):
        self.step = max(1, int(step))
        self.device = None
        self.current = 1.0         # 0..1, the xrandr fallback's notion
        backlights = sorted(Path("/sys/class/backlight").glob("*"))
        for candidate in backlights:
            if os.access(candidate / "brightness", os.W_OK):
                self.device = candidate
                break
        if self.device is None:
            self.output = self._primary_output()
        else:
            self.output = None

    @staticmethod
    def _primary_output() -> str | None:
        try:
            text = subprocess.run(["xrandr", "--query"], capture_output=True,
                                  text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        for line in text.splitlines():
            if " connected" in line and "primary" in line:
                return line.split()[0]
        for line in text.splitlines():
            if " connected" in line:
                return line.split()[0]
        return None

    def change(self, direction: int) -> None:
        if self.device is not None:
            try:
                path = self.device / "brightness"
                maximum = int((self.device / "max_brightness")
                              .read_text().strip() or 100)
                value = int(path.read_text().strip())
            except (OSError, ValueError):
                return
            step = max(1, maximum * self.step // 100)
            new = max(1, min(maximum, value + direction * step))
            try:
                path.write_text(str(new), encoding="utf-8")
                log(f"brightness {new}/{maximum}")
            except OSError as exc:
                log(f"brightness not writable ({exc}); using xrandr")
                self.device = None
                self.output = self._primary_output()
            return
        if self.output:
            self.current = max(0.15, min(1.0, self.current
                                          + direction * self.step / 100))
            if run_quiet(["xrandr", "--output", self.output, "--brightness",
                          f"{self.current:.2f}"]):
                log(f"brightness {self.current * 100:.0f}%")


class MediaKeys:
    """The XF86 keys on the keyboard, grabbed from the root window."""

    def __init__(self, display, brightness_step: int = 5):
        self.display = display
        self.root = display.screen().root
        self.brightness = Brightness(brightness_step)
        self.keycodes: dict[int, str] = {}
        for keysym, action in MEDIA_KEYS.items():
            keycode = display.keysym_to_keycode(keysym)
            if not keycode:
                continue
            try:
                self.root.grab_key(keycode, X.AnyModifier, True,
                                   X.GrabModeAsync, X.GrabModeAsync)
                self.keycodes[keycode] = action
            except Xlib.error.BadAccess:
                pass
        log(f"media keys grabbed: {len(self.keycodes)}")

    def handle(self, keycode: int) -> bool:
        action = self.keycodes.get(keycode)
        if action is None:
            return False
        if action == "volume-up":
            run_quiet(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%+"])
        elif action == "volume-down":
            run_quiet(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"])
        elif action == "mute":
            run_quiet(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
        elif action == "brightness-up":
            self.brightness.change(+1)
        elif action == "brightness-down":
            self.brightness.change(-1)
        elif action == "lock":
            lock_screen()
        log(f"key: {action}")
        return True


# --------------------------------------------------------------------- lock
_locking = {"process": None}


def lock_screen() -> None:
    process = _locking["process"]
    if process is not None and process.poll() is None:
        return                            # already asking for the password
    greeter = ROOT / "homo_greeter.py"
    if not greeter.exists():
        log("no homo_greeter.py to lock with")
        return
    try:
        process = subprocess.Popen([sys.executable, str(greeter), "--lock"],
                                   cwd=str(ROOT), start_new_session=True,
                                   stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        _locking["process"] = process
        log(f"locked (pid {process.pid})")
    except OSError as exc:
        log(f"could not lock: {exc}")


class Idle:
    """How long since the last input, from the X screen saver extension."""

    def __init__(self, display):
        self.display = display
        self.root = display.screen().root
        self.native = False
        self.last_input = time.time()
        try:
            from Xlib.ext import screensaver
            if display.has_extension("MIT-SCREEN-SAVER"):
                screensaver.query_extension(display)
                info = screensaver.query_info(display, self.root)
                if info is not None:
                    self.screensaver = screensaver
                    self.native = True
        except Exception:                 # no extension: watch root events
            self.native = False
        if not self.native:
            try:
                self.root.change_attributes(
                    event_mask=(X.KeyPressMask | X.ButtonPressMask
                                | X.PointerMotionMask | X.EnterWindowMask))
            except Xlib.error.XError:
                pass

    def idle_seconds(self) -> float:
        if self.native:
            try:
                info = self.screensaver.query_info(self.display, self.root)
                if info is not None:
                    return info.ms_idle / 1000.0
            except Exception:
                self.native = False
        return time.time() - self.last_input

    def note_input(self) -> None:
        self.last_input = time.time()


def run(display_name: str | None = None) -> int:
    config = load_config()
    write_default_config()
    display = Xlib.display.Display(display_name)
    display.set_error_handler(lambda *args: None)
    log(f"starting on {display.get_display_name()} "
        f"(idle {config['idle_seconds']}s, lock {config['lock_on_idle']}, "
        f"media keys {config['media_keys']}, autostart {config['autostart']})")

    if config["autostart"]:
        launch_autostart(autostart_entries())
    keys = MediaKeys(display, config["brightness_step"]) \
        if config["media_keys"] else None
    idle = Idle(display)
    log(f"idle source: {'screensaver extension' if idle.native else 'root events'}")

    running = {"value": True}

    def stop(_signum, _frame):
        running["value"] = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    try:
        while running["value"]:
            readable, _w, _x = select.select([display.fileno()], [], [], 1.0)
            if readable:
                while display.pending_events():
                    event = display.next_event()
                    idle.note_input()
                    if os.environ.get("HOMO_SESSION_DEBUG"):
                        log(f"event type={event.type} "
                            f"detail={getattr(event, 'detail', None)}")
                    if event.type == X.KeyPress and keys is not None:
                        keys.handle(event.detail)
            seconds = idle.idle_seconds()
            if config["lock_on_idle"] and seconds >= config["idle_seconds"]:
                lock_screen()
                # wait for the greeter, then start counting again
                deadline = time.time() + 300
                while time.time() < deadline and running["value"]:
                    process = _locking["process"]
                    if process is None or process.poll() is not None:
                        break
                    time.sleep(1.0)
                idle.note_input()
    finally:
        log("stopped")
    return 0


def self_test() -> int:
    import tempfile

    failures = []

    def check(name, condition, detail=""):
        print(f"[{'PASS' if condition else 'FAIL'}] {name}")
        if not condition:
            failures.append(name)
        if detail:
            print(f"        {detail}")

    folder = Path(tempfile.mkdtemp())
    config_path = folder / "session.json"
    config = load_config(config_path)
    check("the session has defaults without a config file",
          config["idle_seconds"] == 600 and config["lock_on_idle"] is True,
          str(config))
    config_path.write_text(json.dumps({"idle_seconds": 120,
                                       "media_keys": False}))
    config = load_config(config_path)
    check("a config file overrides the defaults",
          config["idle_seconds"] == 120 and config["media_keys"] is False,
          f"idle {config['idle_seconds']}, keys {config['media_keys']}")
    check("unknown values fall back to the defaults",
          load_config(config_path)["brightness_step"] == 5)
    config_path.write_text("{ broken")
    check("a broken config file is ignored", load_config(config_path) == DEFAULTS)

    fresh = folder / "fresh.json"
    write_default_config(fresh)
    check("the first run writes a config file", fresh.exists())
    check("the written config parses", load_config(fresh) == DEFAULTS)

    autostart = folder / "autostart"
    autostart.mkdir()
    (autostart / "one.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=One\nExec=/bin/true --flag\n")
    (autostart / "hidden.desktop").write_text(
        "[Desktop Entry]\nName=Hidden\nExec=/bin/false\nHidden=true\n")
    (autostart / "off.desktop").write_text(
        "[Desktop Entry]\nName=Off\nExec=/bin/false\n"
        "X-GNOME-Autostart-enabled=false\n")
    entries = autostart_entries(autostart)
    check("autostart reads the entries that should run",
          [entry["name"] for entry in entries] == ["One"],
          str([entry["name"] for entry in entries]))
    check("autostart keeps the command line",
          entries[0]["exec"] == "/bin/true --flag", entries[0]["exec"])

    print()
    if failures:
        print(f"{len(failures)} failure(s): {', '.join(failures)}")
        return 1
    print("all session checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HoMo session daemon")
    parser.add_argument("--display", default=None)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--lock-now", action="store_true",
                        help="lock the screen and exit")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.lock_now:
        lock_screen()
        return 0
    return run(args.display)


if __name__ == "__main__":
    raise SystemExit(main())
