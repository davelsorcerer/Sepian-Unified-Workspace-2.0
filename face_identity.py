#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
face_identity.py -- the identity source for the Boundary Layer.

Two providers live here:

* ``LocalFaceSignalProvider`` reads the name published by the local
  person detector (``face_profiles/<name>/`` + OpenCV LBPH). This is the
  default and needs no network service.
* ``FaceIdentityProvider`` talks to a remote recognizer when
  ``boundary_face_url`` is set. The local detector remains the fallback
  whenever that URL is empty.

The provider hands a name to ``boundary.face_provider``. A missing,
stale, unknown, or silent face is None -- "nobody recognized" -- so the
Boundary Layer falls back to the typed name. A face source that is
offline must never lock David out of his own box, so every failure path
is a soft "unknown".

Remote protocol (any HTTP endpoint that speaks it):

    GET  {url}/identify?camera=0      ->  {"name": "david", "conf": 0.91}
                                         or {"name": null}
    GET  {url}/enroll?name=david      ->  {"ok": true}   (optional)
"""

import json
import os
import threading
import time
import urllib.parse
import urllib.request

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_FACE_SIGNAL = os.environ.get(
    "SEPIAN_PERSON_SIGNAL",
    os.path.join(_BASE_DIR, "sepian_person_signal"),
)

# A face is useful as corroboration a little longer than it is useful as
# the current speaker. The detector writes every frame; this window lets a
# voice turn use the face it saw a few seconds ago without keeping a
# departed person's identity latched on for the rest of the conversation.
DEFAULT_FACE_WITNESS_S = 10.0


class FaceIdentityProvider:
    """Ask a remote face recognizer who is in front of the camera.

    Parameters
    ----------
    url : str
        Base URL of the recognizer, e.g. "http://127.0.0.1:8080".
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

    def recent(self, max_age_s=DEFAULT_FACE_WITNESS_S):
        """Return the remote recognizer's current/recent observation.

        A remote service only reports what it sees now; unlike the local
        signal it cannot know about a face that left a few seconds ago.
        The current result is still a valid witness for this turn.
        """
        try:
            window = max(0.1, float(max_age_s))
        except (TypeError, ValueError):
            window = DEFAULT_FACE_WITNESS_S
        now = time.monotonic()
        with self._lock:
            name, at = self._cache
            if name and (now - at) <= window:
                return {"name": name, "confidence": None,
                        "age_s": round(now - at, 2)}
        name = self()
        if not name:
            return None
        return {"name": name, "confidence": None, "age_s": 0.0}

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


class LocalFaceSignalProvider:
    """Read the recognized name from the local detector's signal file.

    The detector rewrites the file every frame while a face is present and
    removes it when the person leaves. The mtime check is a second guard:
    a crashed detector that left a stale file behind must not keep claiming
    that the same person is in front of the camera forever.
    """

    def __init__(self, path=None, max_age=2.0, cache_seconds=0.75):
        self.path = os.fspath(path or DEFAULT_FACE_SIGNAL)
        self.max_age = max(0.1, float(max_age))
        self.cache_seconds = max(0.0, float(cache_seconds))
        self._lock = threading.Lock()
        self._cache = (None, 0.0)      # (name, monotonic timestamp)
        self._last_observed = None     # last known face, for a short witness

    @property
    def enabled(self):
        return True

    @property
    def source(self):
        return "local face signal"

    def __call__(self):
        """Return the current recognized name, or None. Never raises."""
        now = time.monotonic()
        with self._lock:
            name, at = self._cache
            if (now - at) < self.cache_seconds:
                return name

        observation = self._read_observation(self.max_age)
        name = observation["name"] if observation else None
        with self._lock:
            self._cache = (name, now)
        return name

    def recent(self, max_age_s=DEFAULT_FACE_WITNESS_S):
        """Return the last known face seen within ``max_age_s``.

        This is deliberately wider than ``__call__``'s freshness check. A
        voice turn may arrive a few seconds after the detector last saw the
        face. The remembered observation is only used when the current
        signal is missing or too old; an explicit unknown face clears it, so
        a stranger in frame cannot inherit the previous person's name.
        """
        try:
            window = max(0.1, float(max_age_s))
        except (TypeError, ValueError):
            window = DEFAULT_FACE_WITNESS_S

        observation = self._read_observation(window)
        if observation:
            return {k: v for k, v in observation.items()
                    if k != "observed_at"}

        now = time.monotonic()
        with self._lock:
            last = dict(self._last_observed) if self._last_observed else None
        if not last:
            return None
        age = (float(last.get("age_s") or 0.0)
               + (now - float(last.get("observed_at") or now)))
        if age > window:
            return None
        return {"name": last["name"],
                "confidence": last.get("confidence"),
                "age_s": round(age, 2)}

    @staticmethod
    def _clean_confidence(value):
        try:
            return round(float(value), 3) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _read_observation(self, max_age):
        try:
            age = time.time() - os.stat(self.path).st_mtime
        except OSError:
            return None
        if age > max_age:
            return None
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(data, dict):
            return None
        if data.get("known") is False:
            # The detector currently sees a face it cannot name. Do not
            # fall back to the last known person while that is true.
            with self._lock:
                self._last_observed = None
            return None
        name = data.get("name") or data.get("face_name")
        name = str(name).strip() if name else ""
        if name.lower() in {"", "unknown", "none", "null", "stranger"}:
            with self._lock:
                self._last_observed = None
            return None
        observed_at = time.monotonic()
        observation = {
            "name": name,
            "confidence": self._clean_confidence(data.get("confidence")),
            "age_s": round(max(0.0, age), 2),
            "observed_at": observed_at,
        }
        with self._lock:
            self._last_observed = observation
        return observation


def provider_from_config(cfg):
    """Build the best available face provider from config.

    Config keys:
        boundary_face_url             remote recognizer base URL
        boundary_face_camera          remote recognizer camera index
        boundary_local_face_enabled   read the local detector signal (default on)
        boundary_face_signal_file     local signal path
        boundary_face_max_age_s       reject a stale local signal
    """
    if not isinstance(cfg, dict):
        return None
    url = str(cfg.get("boundary_face_url", "") or "").strip()
    if url:
        try:
            camera = int(cfg.get("boundary_face_camera", 0) or 0)
        except (TypeError, ValueError):
            camera = 0
        return FaceIdentityProvider(url=url, camera=camera)
    if not bool(cfg.get("boundary_local_face_enabled", True)):
        return None
    path = str(cfg.get("boundary_face_signal_file", "") or
               DEFAULT_FACE_SIGNAL).strip()
    try:
        max_age = float(cfg.get("boundary_face_max_age_s", 2.0) or 2.0)
    except (TypeError, ValueError):
        max_age = 2.0
    return LocalFaceSignalProvider(path=path, max_age=max_age)


if __name__ == "__main__":
    import sys
    p = FaceIdentityProvider(url=sys.argv[1] if len(sys.argv) > 1 else
                             os.environ.get("BOUNDARY_FACE_URL", ""))
    print("enabled:", p.enabled)
    print("recognized:", p() if p.enabled else "(provider off)")
