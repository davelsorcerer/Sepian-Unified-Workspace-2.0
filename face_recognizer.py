#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local face recognition for Sepian's person detector.

The camera process already uses OpenCV's Haar cascade to find a face. This
module adds the missing half: it learns the faces enrolled under
``face_profiles/<name>/`` and names the largest face in each frame.

It deliberately has no cloud dependency. OpenCV's LBPH recognizer ships with
``opencv-contrib-python``, the same package the detector already uses, so face
recognition works without the Xeon recognizer service.

Enrollment is separate because recognition cannot invent identities:

    python plugins/person_detector.py --enroll David

Each enrolled person gets a folder of face crops. Delete the folder to forget
that person. A missing or empty profile directory is a valid state: the
detector still reports presence, but the name is ``None``.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Callable, List, Optional, Sequence, Tuple

import cv2
import numpy as np


PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FACE_DIR = os.path.join(PROJECT_DIR, "face_profiles")
DEFAULT_THRESHOLD = 75.0
FACE_SIZE = (200, 200)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
UNKNOWN_NAMES = {"", "unknown", "none", "null", "stranger"}


def slugify_person(name: object) -> str:
    """Turn a display name into a safe profile-folder name."""
    text = str(name or "").strip().lower()
    text = re.sub(r"[^a-z0-9_-]+", "-", text).strip("-_")
    return text[:48]


def profile_people(face_dir: str = DEFAULT_FACE_DIR) -> List[dict]:
    """List enrolled profile folders and their image counts."""
    people: List[dict] = []
    try:
        entries = sorted(os.scandir(face_dir), key=lambda e: e.name)
    except OSError:
        return people
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        try:
            files = [
                item for item in os.scandir(entry.path)
                if item.is_file(follow_symlinks=False)
                and os.path.splitext(item.name)[1].lower() in IMAGE_EXTENSIONS
            ]
        except OSError:
            continue
        if files:
            people.append({"name": entry.name, "images": len(files),
                           "path": entry.path})
    return people


class FaceRegistry:
    """Train an in-memory LBPH model from ``face_profiles/<name>/*.jpg``.

    Parameters
    ----------
    face_dir:
        Root folder containing one subfolder per person.
    threshold:
        Maximum LBPH distance accepted as a match. Lower is stricter.
        LBPH distances are roughly 0 for an exact crop and grow with
        appearance changes; 75 is a practical starting point for a webcam.
    detector:
        Optional callable taking a grayscale image and returning face boxes.
        When omitted, profile images are treated as already-cropped faces.
    """

    def __init__(self, face_dir: str = DEFAULT_FACE_DIR,
                 threshold: float = DEFAULT_THRESHOLD,
                 detector: Optional[Callable] = None):
        self.face_dir = os.fspath(face_dir)
        try:
            self.threshold = max(1.0, float(threshold))
        except (TypeError, ValueError):
            self.threshold = DEFAULT_THRESHOLD
        self.detector = detector
        self._model = None
        self._names: List[str] = []
        self._sample_count = 0
        self._signature = None
        self._last_check = 0.0
        self._lock = threading.Lock()
        self.load()

    @property
    def enabled(self) -> bool:
        return self._model is not None

    @property
    def people(self) -> List[str]:
        return list(self._names)

    @property
    def sample_count(self) -> int:
        return self._sample_count

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "people": list(self._names),
            "samples": self._sample_count,
            "threshold": self.threshold,
            "face_dir": self.face_dir,
        }

    def status_line(self) -> str:
        if not self.enabled:
            return (f"Face recognition: no enrolled profiles in {self.face_dir} "
                    "(detector will report unknown faces)")
        return (f"Face recognition: {len(self._names)} known "
                f"({', '.join(self._names)}) from {self._sample_count} samples")

    def _scan_signature(self):
        """Cheap stat-only fingerprint so newly enrolled faces load live."""
        found = []
        try:
            entries = sorted(os.scandir(self.face_dir), key=lambda e: e.name)
        except OSError:
            return ()
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            try:
                files = sorted(
                    (item for item in os.scandir(entry.path)
                     if item.is_file(follow_symlinks=False)
                     and os.path.splitext(item.name)[1].lower()
                     in IMAGE_EXTENSIONS),
                    key=lambda item: item.name,
                )
            except OSError:
                continue
            for item in files:
                try:
                    stat = item.stat()
                except OSError:
                    continue
                found.append((entry.name, item.name,
                              stat.st_mtime_ns, stat.st_size))
        return tuple(found)

    def refresh_if_changed(self, min_interval: float = 3.0) -> bool:
        """Reload profiles when a folder or image is added/changed."""
        now = time.monotonic()
        if now - self._last_check < max(0.0, float(min_interval)):
            return False
        self._last_check = now
        signature = self._scan_signature()
        if signature == self._signature:
            return False
        self.load()
        return True

    def load(self) -> "FaceRegistry":
        """Read profile images and rebuild the model atomically."""
        signature = self._scan_signature()
        images = []
        labels = []
        names: List[str] = []
        sample_count = 0

        try:
            entries = sorted(os.scandir(self.face_dir), key=lambda e: e.name)
        except OSError:
            entries = []

        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            person_images = []
            try:
                files = sorted(
                    (item for item in os.scandir(entry.path)
                     if item.is_file(follow_symlinks=False)
                     and os.path.splitext(item.name)[1].lower()
                     in IMAGE_EXTENSIONS),
                    key=lambda item: item.name,
                )
            except OSError:
                continue
            for item in files:
                image = cv2.imread(item.path)
                if image is None:
                    print(f"[FACE] unreadable profile image: {item.path}",
                          flush=True)
                    continue
                gray = (cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
                        if image.ndim == 3 else image)
                face = self._extract_face(gray)
                if face is None:
                    print(f"[FACE] no usable face in: {item.path}", flush=True)
                    continue
                person_images.append(self._prepare(face))
                sample_count += 1
            if not person_images:
                continue
            label = len(names)
            names.append(entry.name)
            images.extend(person_images)
            labels.extend([label] * len(person_images))

        model = None
        if images:
            try:
                model = cv2.face.LBPHFaceRecognizer_create()
                model.train(images, np.asarray(labels, dtype=np.int32))
            except Exception as exc:
                print(f"[FACE] recognizer training failed: {exc}", flush=True)
                model = None

        with self._lock:
            if model is not None:
                self._model = model
                self._names = names
                self._sample_count = sample_count
            else:
                self._model = None
                self._names = []
                self._sample_count = 0
            self._signature = signature
            self._last_check = time.monotonic()
        return self

    def _extract_face(self, gray) -> Optional[np.ndarray]:
        """Return a face crop from a grayscale image, if one is usable."""
        if gray is None or getattr(gray, "size", 0) == 0:
            return None
        crop = gray
        if self.detector is not None:
            try:
                faces = self.detector(gray)
            except Exception:
                faces = ()
            if faces is None or len(faces) == 0:
                return None
            x, y, w, h = max(faces, key=lambda box: box[2] * box[3])
            margin_x = int(w * 0.12)
            margin_y = int(h * 0.16)
            x0 = max(0, x - margin_x)
            y0 = max(0, y - margin_y)
            x1 = min(gray.shape[1], x + w + margin_x)
            y1 = min(gray.shape[0], y + h + margin_y)
            crop = gray[y0:y1, x0:x1]
        if crop is None or crop.size == 0:
            return None
        if min(crop.shape[:2]) < 20:
            return None
        return crop

    @staticmethod
    def _prepare(gray) -> np.ndarray:
        face = cv2.resize(gray, FACE_SIZE)
        return cv2.equalizeHist(face)

    def recognize(self, gray_face) -> Tuple[Optional[str], Optional[float]]:
        """Return ``(name, confidence)``; name is None for an unknown face.

        Confidence is a display-friendly 0..1 score derived from LBPH's
        distance. It is not a probability; a match right at the threshold
        is 0.
        """
        if gray_face is None or getattr(gray_face, "size", 0) == 0:
            return None, None
        with self._lock:
            model = self._model
            names = list(self._names)
            threshold = self.threshold
        if model is None or not names:
            return None, None
        try:
            face = self._prepare(gray_face)
            label, distance = model.predict(face)
        except Exception as exc:
            print(f"[FACE] recognition failed: {exc}", flush=True)
            return None, None
        try:
            distance = float(distance)
        except (TypeError, ValueError):
            return None, None
        confidence = max(0.0, min(1.0, 1.0 - (distance / threshold)))
        if 0 <= int(label) < len(names) and distance <= threshold:
            return names[int(label)], round(confidence, 3)
        return None, round(confidence, 3)


__all__ = [
    "DEFAULT_FACE_DIR",
    "DEFAULT_THRESHOLD",
    "FACE_SIZE",
    "FaceRegistry",
    "profile_people",
    "slugify_person",
]
