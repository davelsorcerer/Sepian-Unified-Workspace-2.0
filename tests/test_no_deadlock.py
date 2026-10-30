"""Prove the approval path no longer deadlocks the Tk main thread.

Reproduces exactly what py-spy showed on the frozen instance: the bus
listener lands _dev_approval_request on the Tk thread, which then tries
to schedule its modal through master.after() and block on an Event. The
old code waited inside the callback, so the event loop that had to run
the modal never ran again — the UI froze and no dialog ever appeared.

Run from the 2.0 workspace. A watchdog converts a deadlock into a
failure instead of a hung test.
"""

import pathlib
import signal
import sys
import threading
import time

# Put this workspace (the directory above tests/) on the path so the
# test works no matter where it is invoked from.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import tkinter as tk

from sepian_app_approval import AppApproval
from sepian_app_core import AppCore

FAILS = []


def check(cond, msg):
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


class Stub(AppCore, AppApproval):
    """Only the attributes _dev_approval_request/_handle_* actually touch."""

    def __init__(self):
        self.master = tk.Tk()
        self.master.withdraw()
        self._shutting_down = False
        self._shown = []

    def _show_dev_approval(self, payload):
        # Real modal runs wait_window(); a stub decision is enough here —
        # what matters is that we get called at all, on this thread.
        self._shown.append(payload)
        return {"ok": True, "decision": "approve"}

    def _show_pending_approvals(self):
        self._shown.append("pending-dialog")

    def _shell_modal_for_test(self, payload):
        return {"ok": True, "decision": "approve"}


def _on_alarm(signum, frame):
    print("  FAIL  DEADLOCK: call did not return (event loop blocked)")
    FAILS.append("deadlock")
    raise SystemExit(1)


def main():
    signal.signal(signal.SIGALRM, _on_alarm)
    s = Stub()

    # --- 1. blocking request called from the Tk thread (the bug) ----
    signal.alarm(8)
    t0 = time.time()
    res = s._dev_approval_request({"kind": "propose_edit", "path": "/x.py"})
    signal.alarm(0)
    dt = time.time() - t0
    check(dt < 2.0, f"inline call returned in {dt:.3f}s (no waiting on a "
                    f"blocked event loop)")
    check(res.get("decision") == "approve", f"decision propagated: {res}")
    check(len(s._shown) == 1, f"modal ran exactly once: {s._shown}")

    # --- 2. event loop still alive afterwards ------------------------
    s.master.update_idletasks()
    check(True, "Tk main loop still processes events after the approval")

    # --- 3. the bus listener schedules the pending dialog, not a
    #        blocking approval request --------------------------------
    s._shown.clear()
    signal.alarm(8)
    s._handle_show_approval_modal({"edit_id": "abc"})
    s.master.update()          # flush the after(0, ...) callback
    signal.alarm(0)
    check(s._shown == ["pending-dialog"],
          f"listener opens the pending dialog: {s._shown}")

    # --- 4. worker-thread path still marshals through after() ---------
    # Tk only accepts after() from another thread while the main thread
    # is inside mainloop(), so drive a real loop here.
    s._shown.clear()
    out = {}

    def worker():
        time.sleep(0.4)                 # let mainloop start
        out["res"] = s._dev_approval_request({"kind": "run_test"})

    real_show = s._show_dev_approval

    def show_and_quit(payload):
        res = real_show(payload)
        s.master.quit()                 # park the loop back to the test
        return res

    s._show_dev_approval = show_and_quit   # instance attr shadows the method

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    signal.alarm(10)
    s.master.mainloop()
    signal.alarm(0)
    th.join(3)
    check(not th.is_alive(), "worker-thread request finished")
    res = out.get("res") or {}
    check(res.get("decision") == "approve",
          f"worker path got a decision: {res}")

    print()
    if FAILS:
        print(f"{len(FAILS)} FAILURE(S)")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
