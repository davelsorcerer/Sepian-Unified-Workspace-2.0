# -*- coding: utf-8 -*-
"""The desktop body must follow a drag, and stay on the screen.

The window has no frame, so the body itself is the handle. These checks use a
stub window: no display is needed and nothing appears on the desktop.
"""

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import desktop_avatar


class FakeWindow:
    """The part of a Tk toplevel the drag code uses."""

    def __init__(self, x, y, screen=(720, 1280)):
        self.x = x
        self.y = y
        self.screen = screen
        self.moves = []
        self.lifted = 0
        self.destroyed = False

    def winfo_x(self):
        return self.x

    def winfo_y(self):
        return self.y

    def winfo_screenwidth(self):
        return self.screen[0]

    def winfo_screenheight(self):
        return self.screen[1]

    def geometry(self, spec):
        self.moves.append(spec)
        left, _, bottom = spec.partition("+")[2].partition("+")
        self.x, self.y = int(left), int(bottom)

    def lift(self):
        self.lifted += 1

    def destroy(self):
        self.destroyed = True


def make_body(x=483, y=936, width=213, height=320):
    body = desktop_avatar.DesktopAvatar.__new__(desktop_avatar.DesktopAvatar)
    body.width = width
    body.height = height
    body.win = FakeWindow(x, y)
    body._drag = None
    return body


def press(body, x_root, y_root):
    body._drag_start(SimpleNamespace(x_root=x_root, y_root=y_root))


def move(body, x_root, y_root):
    body._drag_move(SimpleNamespace(x_root=x_root, y_root=y_root))


def release(body):
    body._drag_end(SimpleNamespace(x_root=0, y_root=0))


def check_drag_follows_pointer():
    body = make_body()
    press(body, 500, 1000)
    # The pointer was 17 in and 64 down inside the body.
    assert body._drag == (17, 64), body._drag
    move(body, 450, 950)
    assert body.win.x == 433 and body.win.y == 886, body.win.moves
    assert body.win.moves == ["+433+886"], body.win.moves
    # Dragging raises Adam, so he does not slide behind the browser.
    assert body.win.lifted == 1, body.win.lifted
    print("ok: drag follows the pointer")


def check_release_stops_the_drag():
    body = make_body()
    press(body, 500, 1000)
    release(body)
    assert body._drag is None
    move(body, 600, 1100)
    assert body.win.moves == [], body.win.moves
    print("ok: release stops the drag")


def check_motion_without_press_does_nothing():
    body = make_body()
    move(body, 600, 1100)
    assert body.win.moves == [], body.win.moves
    print("ok: a move with no press does nothing")


def check_drag_stays_on_screen():
    body = make_body()
    press(body, 500, 1000)
    move(body, 5000, 5000)
    assert (body.win.x, body.win.y) == (507, 960), body.win.moves
    assert body.win.moves == ["+507+960"], body.win.moves
    press(body, 5000, 5000)
    move(body, -5000, -5000)
    assert (body.win.x, body.win.y) == (0, 0), body.win.moves
    assert body.win.moves[-1] == "+0+0", body.win.moves
    print("ok: drag stays on the screen")


def check_drag_at_bottom_right_corner():
    # The default corner is 24 px from the edges; the first press must not
    # jump the body when the pointer is not exactly on its corner.
    body = make_body()
    press(body, 483, 936)
    assert body._drag == (0, 0), body._drag
    move(body, 480, 930)
    assert body.win.moves == ["+480+930"], body.win.moves
    print("ok: drag starts where the pointer is")


def check_double_tap_takes_him_off_view():
    body = make_body()
    told = []
    body.on_close = lambda: told.append(True)
    press(body, 500, 1000)
    release(body)
    press(body, 502, 1003)
    release(body)
    assert body._closed is True, "a quick second tap closes the body"
    assert body.win.destroyed is True, "the window is taken off view"
    assert told == [True], "the owner is told he is off view"
    move(body, 600, 1100)
    assert body.win.moves == [], "a hidden body does not drag"
    print("ok: double tap takes Adam off view")


def check_a_drag_is_not_a_tap():
    body = make_body()
    told = []
    body.on_close = lambda: told.append(True)
    press(body, 500, 1000)
    move(body, 450, 950)
    release(body)
    press(body, 452, 953)
    release(body)
    assert not told, "a drag then one tap does not hide him"
    assert not getattr(body, "_closed", False), "a drag then one tap keeps him on view"
    print("ok: a drag is not a tap")


def main():
    check_drag_follows_pointer()
    check_release_stops_the_drag()
    check_motion_without_press_does_nothing()
    check_drag_stays_on_screen()
    check_drag_at_bottom_right_corner()
    check_double_tap_takes_him_off_view()
    check_a_drag_is_not_a_tap()
    print("all desktop body drag checks passed")


if __name__ == "__main__":
    main()
