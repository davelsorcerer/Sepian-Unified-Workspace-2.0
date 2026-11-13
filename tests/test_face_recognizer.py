#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for local face profiles, the detector signal, and boundary lookup."""

import json
import os
import sys
import tempfile
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins"))

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(("PASS  " if ok else "FAIL  ") + name)
    if not ok and detail:
        print(f"      {detail}")


from face_recognizer import (  # noqa: E402
    FaceRegistry,
    profile_people,
    slugify_person,
)
from face_identity import LocalFaceSignalProvider  # noqa: E402
import person_detector as pd  # noqa: E402


check("names are safe directory slugs",
      slugify_person("David Smith") == "david-smith",
      slugify_person("David Smith"))
check("empty name is rejected", slugify_person("  ") == "")

missing = os.path.join(tempfile.gettempdir(), "sepian-no-such-face-dir")
check("missing profile root is an empty, valid state",
      profile_people(missing) == [])

root = tempfile.mkdtemp(prefix="sepian-faces-")
number_root = tempfile.mkdtemp(prefix="sepian-numbering-")
number_dir = os.path.join(number_root, "profile")
os.makedirs(number_dir)
for filename in ("face_0002.jpg", "face_0010.jpg", "notes.txt"):
    with open(os.path.join(number_dir, filename), "w") as fh:
        fh.write("")
check("new enrollment samples skip existing numbers",
      pd._next_face_number(number_dir) == 11,
      pd._next_face_number(number_dir))

enroll_cascade = cv2.CascadeClassifier(os.path.join(
    ROOT, "plugins", "haarcascade_frontalface_default(1).xml"))
check("blank enrollment crops are rejected",
      not enroll_cascade.empty()
      and not pd._is_usable_enrollment_crop(
          np.zeros((120, 120, 3), dtype=np.uint8), enroll_cascade))
for person, shade in (("alice", 40), ("bob", 180)):
    folder = os.path.join(root, person)
    os.makedirs(folder)
    for i in range(4):
        image = np.full((200, 200, 3), shade, dtype=np.uint8)
        cv2.circle(image, (70 + i, 90), 38, (shade // 2, shade, 90), -1)
        cv2.rectangle(image, (40, 140), (160, 190),
                      (20, 20 + i, shade), -1)
        cv2.imwrite(os.path.join(folder, f"{i}.jpg"), image)

people = profile_people(root)
check("profiles are discovered with image counts",
      [p["name"] for p in people] == ["alice", "bob"]
      and all(p["images"] == 4 for p in people), people)

registry = FaceRegistry(root, threshold=100)
check("registry trains from enrolled profiles",
      registry.enabled and registry.people == ["alice", "bob"]
      and registry.sample_count == 8, registry.status())


class FakeModel:
    def __init__(self, label, distance):
        self.label = label
        self.distance = distance

    def predict(self, face):
        return self.label, self.distance


registry._model = FakeModel(0, 10)
name, confidence = registry.recognize(np.zeros((100, 100), dtype=np.uint8))
check("a close prediction returns the enrolled name and confidence",
      name == "alice" and confidence is not None and confidence > 0.8,
      (name, confidence))

registry._model = FakeModel(0, 999)
name, confidence = registry.recognize(np.zeros((100, 100), dtype=np.uint8))
check("a far prediction is refused as unknown",
      name is None and confidence == 0.0, (name, confidence))

signal_path = os.path.join(root, "sepian_person_signal")
with open(signal_path, "w", encoding="utf-8") as fh:
    json.dump({"state": "PERSON_DETECTED", "known": True,
               "name": "david", "confidence": 0.91,
               "gaze": "center"}, fh)

provider = LocalFaceSignalProvider(signal_path, max_age=2.0, cache_seconds=0)
check("fresh known signal -> boundary name", provider() == "david")
recent = provider.recent(max_age_s=10)
check("fresh known signal -> recent face witness",
      recent and recent["name"] == "david"
      and recent["confidence"] == 0.91 and recent["age_s"] < 2,
      recent)

with open(signal_path, "w", encoding="utf-8") as fh:
    json.dump({"known": False, "name": "david"}, fh)
check("unknown signal -> no identity", provider() is None)
check("unknown face clears the recent witness",
      provider.recent(max_age_s=10) is None)

# A known face survives a short detector gap, but is still too old to be
# the live speaker identity. The witness window is deliberately wider.
with open(signal_path, "w", encoding="utf-8") as fh:
    json.dump({"known": True, "name": "david", "confidence": 0.8}, fh)
five = time.time() - 5
os.utime(signal_path, (five, five))
recent = provider.recent(max_age_s=10)
check("recent face survives a brief detector gap",
      recent and recent["name"] == "david", recent)
check("a five-second-old face is not the live identity",
      provider() is None)

with open(signal_path, "w", encoding="utf-8") as fh:
    json.dump({"known": True, "name": "david"}, fh)
old = time.time() - 12
os.utime(signal_path, (old, old))
check("stale signal -> no identity", provider() is None)
stale_provider = LocalFaceSignalProvider(signal_path, max_age=2.0,
                                         cache_seconds=0)
check("stale signal -> no recent witness",
      stale_provider.recent(max_age_s=10) is None)

os.remove(signal_path)
check("missing signal -> no identity", provider() is None)

orig_signal = pd.SIGNAL_FILE
pd.SIGNAL_FILE = os.path.join(root, "written_signal")
try:
    pd.write_signal(320, 640, name="david", confidence=0.91)
    with open(pd.SIGNAL_FILE, encoding="utf-8") as fh:
        payload = json.load(fh)
    check("detector publishes name and confidence",
          payload["known"] is True and payload["name"] == "david"
          and payload["confidence"] == 0.91 and payload["gaze"] == "center",
          payload)
    pd.write_signal(100, 640)
    with open(pd.SIGNAL_FILE, encoding="utf-8") as fh:
        payload = json.load(fh)
    check("detector publishes unknown without inventing a name",
          payload["known"] is False and payload["name"] is None, payload)
finally:
    pd.SIGNAL_FILE = orig_signal

manager_src = open(os.path.join(ROOT, "plugins", "manager_plugin.py")).read()
check("manager exposes the recognized face",
      "manager:who_is_here" in manager_src
      and "def who_is_here" in manager_src
      and "self._update_face(self._read_signal())" in manager_src)

failed = [name for name, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ALL PASS")
