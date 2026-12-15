# -*- coding: utf-8 -*-
"""Who asked for the turn that is running right now.

Chat is open to anyone, but SelfDev and ApprovedShell belong to whoever
entered the password. A tool call runs in the model's thread, long after the
HTTP request that carried the unlock cookie, so the requester's identity is
parked in a thread-local for the length of the turn and read back by the
plugin gate.

The recorded value is one of:

    None      in-process: the microphone or the console on this machine
    ""        a web visitor who has not entered the password
    "<id>"    a web visitor holding that unlock session

Each turn runs on a fresh thread, so a value cannot leak from one turn into
the next; a thread with nothing recorded is the local owner.
"""

import threading

#: Marker for "nothing has been recorded for this turn yet".
NO_ORIGIN = object()

_local = threading.local()


def begin_turn(origin):
    """Record the requester for the turn running on this thread."""
    _local.origin = origin


def current_turn_origin():
    """The requester recorded on this thread, or None for a local turn."""
    return getattr(_local, "origin", None)
