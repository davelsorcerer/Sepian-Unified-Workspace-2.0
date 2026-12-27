# -*- coding: utf-8 -*-
"""One GPU, several services: whoever holds the lease owns the card.

The image server and the Whisper service run on the same 8 GB node, and an
image job needs nearly all of it (SDXL is ~7 GB). While an image is being
generated nothing else may allocate VRAM, so Whisper waits for the lease
and, if the image takes longer than its patience, answers 503 and lets the
caller transcribe locally instead of fighting it for memory.

The lease is an advisory ``flock`` on a file both processes can see, plus a
sidecar JSON so "who holds the GPU" is answerable without guessing. The
kernel drops the lock if the holder dies, so a crashed image job can never
wedge the card permanently.
"""

import contextlib
import fcntl
import json
import os
import time

DEFAULT_PATH = (os.environ.get("SEPIAN_GPU_LOCK")
                or os.path.expanduser("~/gpu_image.lock"))


class GpuLease:
    def __init__(self, path=DEFAULT_PATH):
        self.path = path or DEFAULT_PATH
        self.info_path = self.path + ".json"

    # ---- state -------------------------------------------------------
    def _write(self, payload):
        try:
            tmp = self.info_path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(payload, fh)
            os.replace(tmp, self.info_path)
        except Exception:
            pass

    def holder(self):
        """Who holds the card right now ({} when idle)."""
        try:
            with open(self.info_path) as fh:
                return json.load(fh) or {}
        except Exception:
            return {}

    def busy(self):
        return bool(self.holder().get("owner"))

    # ---- the two ways to use it --------------------------------------
    @contextlib.contextmanager
    def hold(self, owner="image"):
        """Take the card exclusively for the whole block. Image jobs."""
        handle = open(self.path, "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            self._write({"owner": owner, "pid": os.getpid(),
                         "since": time.time()})
            yield
        finally:
            self._write({})
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()

    def acquire(self, timeout=None, owner="whisper"):
        """Wait for the card; returns a handle, or None on timeout."""
        handle = open(self.path, "a+")
        deadline = None if timeout is None else time.time() + max(0.0, timeout)
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._write({"owner": owner, "pid": os.getpid(),
                             "since": time.time()})
                return handle
            except OSError:
                if deadline is not None and time.time() >= deadline:
                    handle.close()
                    return None
                time.sleep(0.2)

    def release(self, handle):
        if handle is None:
            return
        self._write({})
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            handle.close()
        except Exception:
            pass
