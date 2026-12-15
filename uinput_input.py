# -*- coding: utf-8 -*-
"""A virtual mouse and keyboard through /dev/uinput.

GNOME on Wayland ignores X11 test input: a click sent through XTEST never
reaches a Firefox window. The kernel's uinput device sits below the display
server, so every compositor sees it as a real mouse and keyboard. This
module builds TWO devices -- one absolute pointer, one keyboard -- and sends
moves, clicks, scrolls, keys and text to them.

The devices are separate on purpose: a compositor treats a device that has
both axes and letters as a tablet, and then drops the letter keys. Two
plain devices are read as a mouse and a keyboard, which is what we need.

The pointer is absolute: the move lands on the pixel asked for, at any
screen size, and it works inside Wayland apps as well as X11 ones.
"""

import fcntl
import os
import struct
import time

UINPUT = "/dev/uinput"

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
SYN_REPORT = 0
ABS_X, ABS_Y = 0, 1
REL_WHEEL = 8
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112

UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_RELBIT = 0x40045566
UI_SET_ABSBIT = 0x40045567
UI_ABS_SETUP = 0x401C5504
UI_DEV_SETUP = 0x405C5503

# input_event: timeval (two longs) + type + code + value.
EVENT = struct.Struct("llHHi")

KEY_ESC, KEY_1, KEY_0 = 1, 2, 11
KEY_BACKSPACE, KEY_TAB, KEY_ENTER = 14, 15, 28
KEY_LEFTSHIFT, KEY_LEFTCTRL, KEY_LEFTALT = 42, 29, 56
KEY_LEFTMETA, KEY_SPACE = 125, 57
KEY_PRINT = 99
KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT = 103, 108, 105, 106
KEY_HOME, KEY_END, KEY_PAGEUP, KEY_PAGEDOWN = 102, 107, 104, 109
KEY_DELETE, KEY_INSERT = 111, 110
KEY_F1 = 59

# Named keys for hotkeys such as "ctrl+c" or "alt+F4".
NAMED_KEYS = {
    "esc": KEY_ESC, "escape": KEY_ESC, "enter": KEY_ENTER,
    "return": KEY_ENTER, "tab": KEY_TAB, "space": KEY_SPACE,
    "backspace": KEY_BACKSPACE, "delete": KEY_DELETE, "del": KEY_DELETE,
    "insert": KEY_INSERT, "home": KEY_HOME, "end": KEY_END,
    "pageup": KEY_PAGEUP, "pagedown": KEY_PAGEDOWN,
    "up": KEY_UP, "down": KEY_DOWN, "left": KEY_LEFT, "right": KEY_RIGHT,
    "ctrl": KEY_LEFTCTRL, "control": KEY_LEFTCTRL, "alt": KEY_LEFTALT,
    "shift": KEY_LEFTSHIFT, "super": KEY_LEFTMETA, "meta": KEY_LEFTMETA,
    "win": KEY_LEFTMETA, "print": KEY_PRINT, "printscreen": KEY_PRINT,
}
for _i in range(1, 13):
    NAMED_KEYS[f"f{_i}"] = KEY_F1 + _i - 1

# US layout: every printable character to its key and shift state.
CHARS = {}
_ROWS = [
    ("1234567890", "!@#$%^&*()", [2, 3, 4, 5, 6, 7, 8, 9, 10, 11]),
    ("qwertyuiop", "QWERTYUIOP", [16, 17, 18, 19, 20, 21, 22, 23, 24, 25]),
    ("asdfghjkl", "ASDFGHJKL", [30, 31, 32, 33, 34, 35, 36, 37, 38]),
    ("zxcvbnm", "ZXCVBNM", [44, 45, 46, 47, 48, 49, 50]),
]
for _plain, _shift, _codes in _ROWS:
    for _i, _code in enumerate(_codes):
        CHARS[_plain[_i]] = (_code, False)
        CHARS[_shift[_i]] = (_code, True)
CHARS.update({
    " ": (KEY_SPACE, False), "-": (12, False), "_": (12, True),
    "=": (13, False), "+": (13, True), "[": (26, False), "{": (26, True),
    "]": (27, False), "}": (27, True), "\\": (43, False), "|": (43, True),
    ";": (39, False), ":": (39, True), "'": (40, False), '"': (40, True),
    "`": (41, False), "~": (41, True), ",": (51, False), "<": (51, True),
    ".": (52, False), ">": (52, True), "/": (53, False), "?": (53, True),
    "\n": (KEY_ENTER, False), "\t": (KEY_TAB, False),
})


def available():
    """True when this process may write to the kernel's uinput device."""
    try:
        return os.access(UINPUT, os.W_OK)
    except OSError:
        return False


def _emit(fd, event_type, code, value):
    now = time.time()
    sec = int(now)
    usec = int((now - sec) * 1_000_000)
    os.write(fd, EVENT.pack(sec, usec, event_type, code, value))


def _create_device(name, event_bits, key_codes, abs_axes=None, wheel=False):
    fd = os.open(UINPUT, os.O_WRONLY | os.O_NONBLOCK)
    try:
        for event_type in event_bits:
            fcntl.ioctl(fd, UI_SET_EVBIT, event_type)
        for code in sorted(set(key_codes)):
            fcntl.ioctl(fd, UI_SET_KEYBIT, code)
        if wheel:
            fcntl.ioctl(fd, UI_SET_RELBIT, REL_WHEEL)
        for axis, high in (abs_axes or []):
            fcntl.ioctl(fd, UI_SET_ABSBIT, axis)
            info = struct.pack("iiiiii", 0, 0, high, 0, 0, 0)
            fcntl.ioctl(fd, UI_ABS_SETUP,
                        struct.pack("HH", axis, 0) + info)
        setup = (struct.pack("HHHH", 3, 0x1234, 0x5678, 1)
                 + name.encode("utf-8")[:79].ljust(80, b"\0")
                 + struct.pack("I", 0))
        fcntl.ioctl(fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(fd, UI_DEV_CREATE)
        return fd
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


class VirtualInput:
    """One virtual pointer and one virtual keyboard. Keep it open while used."""

    def __init__(self, name="Sepian"):
        self.width, self.height = 0, 0
        pointer_keys = [BTN_LEFT, BTN_RIGHT, BTN_MIDDLE]
        # One absolute mouse: GNOME moves the pointer to the exact pixel
        # and still delivers its button presses (a plain tablet device
        # moves but drops the clicks, and a relative mouse drifts with the
        # pointer acceleration setting).
        self.pointer_fd = _create_device(
            f"{name} Mouse", (EV_KEY, EV_REL, EV_ABS), pointer_keys,
            abs_axes=[(ABS_X, 32767), (ABS_Y, 32767)], wheel=True)
        try:
            keyboard_keys = set(NAMED_KEYS.values())
            keyboard_keys.update(code for code, _shift in CHARS.values())
            self.keyboard_fd = _create_device(
                f"{name} Keyboard", (EV_KEY,), keyboard_keys)
        except Exception:
            try:
                fcntl.ioctl(self.pointer_fd, UI_DEV_DESTROY)
                os.close(self.pointer_fd)
            except OSError:
                pass
            self.pointer_fd = None
            raise
        self._created = True
        # The compositor needs a moment to add the new devices.
        time.sleep(0.35)

    # ---- pointer ------------------------------------------------------ #
    def set_screen(self, width, height):
        self.width, self.height = max(1, int(width)), max(1, int(height))

    def move(self, x, y):
        width = self.width or 1
        height = self.height or 1
        tx = int(max(0, min(width - 1, float(x))))
        ty = int(max(0, min(height - 1, float(y))))
        ax = int(round(tx / max(1, width - 1) * 32767))
        ay = int(round(ty / max(1, height - 1) * 32767))
        _emit(self.pointer_fd, EV_ABS, ABS_X, ax)
        _emit(self.pointer_fd, EV_ABS, ABS_Y, ay)
        _emit(self.pointer_fd, EV_SYN, SYN_REPORT, 0)

    def click(self, button="left", clicks=1):
        code = {"left": BTN_LEFT, "middle": BTN_MIDDLE,
                "right": BTN_RIGHT}.get(str(button).lower(), BTN_LEFT)
        for _ in range(max(1, int(clicks))):
            _emit(self.pointer_fd, EV_KEY, code, 1)
            _emit(self.pointer_fd, EV_SYN, SYN_REPORT, 0)
            time.sleep(0.03)
            _emit(self.pointer_fd, EV_KEY, code, 0)
            _emit(self.pointer_fd, EV_SYN, SYN_REPORT, 0)
            time.sleep(0.05)

    def scroll(self, amount):
        step = -1 if amount > 0 else 1
        for _ in range(abs(int(amount))):
            _emit(self.pointer_fd, EV_REL, REL_WHEEL, step)
            _emit(self.pointer_fd, EV_SYN, SYN_REPORT, 0)
            time.sleep(0.02)

    # ---- keyboard ----------------------------------------------------- #
    def _tap(self, code, shift=False):
        if shift:
            _emit(self.keyboard_fd, EV_KEY, KEY_LEFTSHIFT, 1)
        _emit(self.keyboard_fd, EV_KEY, code, 1)
        _emit(self.keyboard_fd, EV_SYN, SYN_REPORT, 0)
        time.sleep(0.012)
        _emit(self.keyboard_fd, EV_KEY, code, 0)
        if shift:
            _emit(self.keyboard_fd, EV_KEY, KEY_LEFTSHIFT, 0)
        _emit(self.keyboard_fd, EV_SYN, SYN_REPORT, 0)

    def type_text(self, text, delay=0.012):
        for char in str(text):
            found = CHARS.get(char)
            if found is None:
                continue
            code, shift = found
            self._tap(code, shift)
            time.sleep(delay)

    def press(self, spec):
        """Press a key or a chord, for example "ctrl+c" or "alt+F4"."""
        parts = [p.strip().lower() for p in str(spec).split("+") if p.strip()]
        if not parts:
            raise ValueError("key specification is empty")
        codes = []
        for part in parts:
            code = NAMED_KEYS.get(part)
            if code is None and len(part) == 1 and part in CHARS:
                code = CHARS[part][0]
            if code is None:
                raise ValueError(f"key {part!r} is not mapped")
            codes.append(code)
        for code in codes:
            _emit(self.keyboard_fd, EV_KEY, code, 1)
        _emit(self.keyboard_fd, EV_SYN, SYN_REPORT, 0)
        time.sleep(0.03)
        for code in reversed(codes):
            _emit(self.keyboard_fd, EV_KEY, code, 0)
        _emit(self.keyboard_fd, EV_SYN, SYN_REPORT, 0)

    # ---- teardown ----------------------------------------------------- #
    def close(self):
        for attr in ("keyboard_fd", "pointer_fd"):
            fd = getattr(self, attr, None)
            if fd is None:
                continue
            try:
                if self._created:
                    fcntl.ioctl(fd, UI_DEV_DESTROY)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
            setattr(self, attr, None)
        self._created = False
