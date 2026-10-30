#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
face_identity.py -- the identity source the Boundary Layer is waiting for.

Right now Sepian asks "who am I speaking to?" because there is nothing
to answer with. When the Xeon server is back, this is the piece that
answers: it asks the recognizer who is in front of the camera and hands
the name to ``boundary.face_provider``.

Until then it stays switched off (``boundary_face_url`` unset) and costs
nothing: no import of requests/urllib at module load, no thread, no
camera, no model.

Protocol expected of the Xeon service (any HTTP endpoint that speaks it):

    GET  {url}/identify?camera=0      ->  {"name": "david", "conf": 0.91}
                                         or {"name": null}
    GET  {url}/enroll?name=david      ->  {"ok": true}   (optional)

A recognizer that is down, slow, or silent returns None, which means
"nobody recognized" -- the Boundary Layer then falls back to the typed
name. A face server that is offline must never lock David out of his
own box, so every failure path is a soft "unknown".
"""

import json
import os
import threading
import time
import urllib.parse
import urllib.request


class FaceIdentityProvider:
    """Ask a remote face recognizer who is in front of the camera.

    Parameters
    ----------
    url : str
        Base URL of the recognizer, e.g. "http://10.0.0.131:8080".
        Empty/None disables the provider entirely.
    camera : int
        Camera index to ask about.
    timeout : float
        Seconds to wait per call. Kept short: this runs on the identity
        path, and a stalled face server must not stall the conversation.
    cache_seconds : float
        Recognitions are cached this long. Faces do not change between
        turns, so hammering the recognizer every message is pointless.
    """

    def __init__(self, url=None, camera=0, timeout=1.5, cache_seconds=5.0):
        self.url = (url or "").rstrip("/")
        self.camera = camera
        self.timeout = float(timeout)
        self.cache_seconds = float(cache_seconds)
        self._lock = threading.Lock()
        self._cache = (None, 0.0)      # (name, monotonic timestamp)
        self._fail_until = 0.0         # circuit breaker: stay quiet after errors
        self._fail_streak = 0

    @property
    def enabled(self):
        return bool(self.url)

    def __call__(self):
        """Return the recognized name, or None. Never raises."""
        if not self.enabled:
            return None

        now = time.monotonic()
        with self._lock:
            name, at = self._cache
            if name and (now - at) < self.cache_seconds:
                return name
            if now < self._fail_until:
                return None

        name = self._ask()

        with self._lock:
            if name:
                self._cache = (name, now)
                self._fail_streak = 0
            else:
                # Back off exponentially after failures (1s, 2s, 4s ...),
                # capped at 30s, so an offline Xeon costs one cheap
                # timeout instead of one per message.
                self._fail_streak += 1
                backoff = min(30.0, 2.0 ** min(self._fail_streak, 4))
                self._fail_until = time.monotonic() + backoff
        return name

    def _ask(self):
        qs = urllib.parse.urlencode({"camera": self.camera})
        endpoint = f"{self.url}/identify?{qs}"
        try:
            with urllib.request.urlopen(endpoint, timeout=self.timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            print(f"[FACE] {endpoint} -> {e}", flush=True)
            return None
        if not isinstance(data, dict):
            return None
        name = data.get("name")
        name = str(name).strip() if name else ""
        return name or None


def provider_from_config(cfg):
    """Build a provider from config; returns None when unconfigured.

    Config keys:
        boundary_face_url     base URL of the recognizer ("" = disabled)
        boundary_face_camera  camera index (default 0)
    """
    if not isinstance(cfg, dict):
        return None
    url = str(cfg.get("boundary_face_url", "") or "").strip()
    if not url:
        return None
    try:
        camera = int(cfg.get("boundary_face_camera", 0) or 0)
    except (TypeError, ValueError):
        camera = 0
    return FaceIdentityProvider(url=url, camera=camera)


if __name__ == "__main__":
    import sys
    p = FaceIdentityProvider(url=sys.argv[1] if len(sys.argv) > 1 else
                             os.environ.get("BOUNDARY_FACE_URL", ""))
    print("enabled:", p.enabled)
    print("recognized:", p() if p.enabled else "(provider off)")
