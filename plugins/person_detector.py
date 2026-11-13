#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sepian camera presence detector with local face recognition.

The Haar cascade still answers "is there a face in front of the camera?".
The profile registry answers the follow-up question: "whose face is it?".

Known faces are enrolled from the camera:

    python plugins/person_detector.py --enroll David

Profiles live in ``face_profiles/<name>/``. Recognition is deliberately
conservative: a distance above ``SEPIAN_FACE_THRESHOLD`` is reported as
unknown instead of being assigned to the closest enrolled person.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter, deque

import cv2

# The detector is normally launched as plugins/person_detector.py, so the
# project root is one level up. Add it before importing the local registry.
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from face_recognizer import (  # noqa: E402
    DEFAULT_FACE_DIR,
    DEFAULT_THRESHOLD,
    FaceRegistry,
    profile_people,
    slugify_person,
)


# The manager reads this exact path. Keep the env override so a packaged
# install or a test can relocate it without editing code.
SIGNAL_FILE = os.environ.get(
    "SEPIAN_PERSON_SIGNAL",
    "/home/davel/Sepian-Unified-Workspace/sepian_person_signal",
)
FACE_DIR = os.environ.get("SEPIAN_FACE_DIR", DEFAULT_FACE_DIR)
try:
    FACE_THRESHOLD = float(
        os.environ.get("SEPIAN_FACE_THRESHOLD", DEFAULT_THRESHOLD)
    )
except ValueError:
    FACE_THRESHOLD = DEFAULT_THRESHOLD

# Camera index that works on this machine.
# 2 = Logitech QuickCam Pro 9000 USB UVC stream (046d:0990, /dev/video2)
# 0 = dummy video device, not a camera
# 3 = the same USB camera's second UVC node, not its stream node
# The old default (1) opens the dummy/default backend at 176x144, where the
# Haar classifier can barely see a face. Prefer /dev/video2 explicitly.
# Override per-run with: SEPIAN_CAM_INDEX=2 python3 person_detector.py
CAM_INDEX = (int(os.environ["SEPIAN_CAM_INDEX"])
             if os.environ.get("SEPIAN_CAM_INDEX") else 2)

# Try the real UVC stream first, then other nodes as fallbacks.
CAM_INDEX_FALLBACKS = [2, 0, 3, 1]

# Detection parameters. The first pass is conservative; if it misses, the
# relaxed pass runs on contrast-enhanced copies of the same frame. On this
# camera the strict pass alone missed a normal face at 640x480, while the
# relaxed pass found it consistently.
HAAR_SCALE_FACTOR = 1.1      # How much the image size is reduced per scale
HAAR_MIN_NEIGHBORS = 4       # How many neighbors a candidate rectangle needs
HAAR_MIN_SIZE = (40, 40)     # Minimum possible face size
HAAR_RELAXED_SCALE = 1.05
HAAR_RELAXED_NEIGHBORS = 3
HAAR_RELAXED_MIN_SIZE = (30, 30)

# Debounce / hysteresis settings
DEBOUNCE_FRAMES = 5          # Consecutive frames with a face -> present
ABSENT_THRESHOLD = 10        # Consecutive frames without a face -> absent
IDENTITY_WINDOW = 5          # Frames used to smooth the recognized name
IDENTITY_MIN_VOTES = 3       # Same name needed before publishing it

# Video settings
FRAME_WIDTH = 640
FRAME_HEIGHT = 480
TARGET_FPS = 15
BUFFER_SIZE = 1

# Divide the frame into five gaze zones so the avatar can follow gradually.
GAZE_LEFT_THRESHOLD = 0.2
GAZE_MIDDLELEFT_THRESHOLD = 0.4
GAZE_MIDDLERIGHT_THRESHOLD = 0.6
GAZE_RIGHT_THRESHOLD = 0.8


def write_signal(face_center_x, frame_width, name=None, confidence=None):
    """Publish presence, gaze, and recognized identity atomically."""
    normalized_x = face_center_x / max(frame_width, 1)
    if normalized_x < GAZE_LEFT_THRESHOLD:
        gaze = "left"
    elif normalized_x < GAZE_MIDDLELEFT_THRESHOLD:
        gaze = "middleleft"
    elif normalized_x < GAZE_MIDDLERIGHT_THRESHOLD:
        gaze = "center"
    elif normalized_x < GAZE_RIGHT_THRESHOLD:
        gaze = "middleright"
    else:
        gaze = "right"

    clean_name = str(name).strip() if name else None
    if clean_name and clean_name.lower() in {"unknown", "none", "null"}:
        clean_name = None
    try:
        clean_conf = (round(float(confidence), 3)
                      if confidence is not None else None)
    except (TypeError, ValueError):
        clean_conf = None

    payload = {
        "state": "PERSON_DETECTED",
        "gaze": gaze,
        "face_center_x": round(face_center_x, 1),
        "frame_width": frame_width,
        "known": bool(clean_name),
        "name": clean_name,
        "confidence": clean_conf,
        "recognizer": "lbph",
    }
    directory = os.path.dirname(SIGNAL_FILE) or "."
    try:
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(
            prefix=".sepian_person_signal.", dir=directory)
        try:
            with os.fdopen(fd, "w") as signal:
                json.dump(payload, signal)
            os.replace(temp_path, SIGNAL_FILE)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
    except OSError as exc:
        print(f"[FACE] could not write presence signal: {exc}", flush=True)
    return gaze


# ----------------------------------------------------------------------
# Haar cascade
# ----------------------------------------------------------------------
CASCADE_NAME = "haarcascade_frontalface_default(1).xml"


def load_haar_cascade():
    """OpenCV's frontal-face classifier, with local and package fallbacks."""
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, CASCADE_NAME),
        os.path.join(here, "haarcascade_frontalface_default.xml"),
        "/home/davel/Sepian-Unified-Workspace/plugins/" + CASCADE_NAME,
        "/home/davel/Downloads/haarcascade_frontalface_default.xml",
    ]
    try:
        import cv2.data
        candidates.append(os.path.join(
            cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
    except Exception:
        pass

    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        classifier = cv2.CascadeClassifier(path)
        if not classifier.empty():
            print(f"Haar cascade: {path}")
            return classifier
        sys.stderr.write(f"WARNING: cascade unreadable at {path}\n")

    sys.stderr.write(
        "ERROR: no usable haarcascade_frontalface_default found; tried:\n  "
        + "\n  ".join(candidates) + "\n")
    sys.exit(1)


def _detect_faces(face_cascade, gray):
    """Find faces with a strict pass, then a contrast-enhanced fallback.

    A single Haar pass at the old defaults was too brittle for this webcam:
    a normally-lit face at 640x480 disappeared between frames. The fallback
    keeps false positives in check by only running when the strict pass
    returns nothing, and by requiring at least three neighbouring detections.
    """
    if gray is None or getattr(gray, "size", 0) == 0:
        return ()

    faces = face_cascade.detectMultiScale(
        gray,
        scaleFactor=HAAR_SCALE_FACTOR,
        minNeighbors=HAAR_MIN_NEIGHBORS,
        minSize=HAAR_MIN_SIZE,
        flags=cv2.CASCADE_SCALE_IMAGE,
    )
    if len(faces):
        return faces

    try:
        equalized = cv2.equalizeHist(gray)
    except cv2.error:
        equalized = gray
    try:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    except cv2.error:
        clahe = gray

    for enhanced in (gray, equalized, clahe):
        faces = face_cascade.detectMultiScale(
            enhanced,
            scaleFactor=HAAR_RELAXED_SCALE,
            minNeighbors=HAAR_RELAXED_NEIGHBORS,
            minSize=HAAR_RELAXED_MIN_SIZE,
            flags=cv2.CASCADE_SCALE_IMAGE,
        )
        if len(faces):
            return faces
    return ()


def _crop_face(gray, box):
    """Crop a detected box with a little context around it."""
    x, y, w, h = box
    margin_x = int(w * 0.12)
    margin_y = int(h * 0.16)
    x0 = max(0, x - margin_x)
    y0 = max(0, y - margin_y)
    x1 = min(gray.shape[1], x + w + margin_x)
    y1 = min(gray.shape[0], y + h + margin_y)
    return gray[y0:y1, x0:x1]


def _next_face_number(person_dir):
    """Return the next unused face_NNNN number in a profile folder."""
    highest = 0
    try:
        names = os.listdir(person_dir)
    except OSError:
        return 1
    for name in names:
        match = re.match(r"face_(\d+)\.(?:jpe?g|png|bmp|webp)$", name,
                         re.IGNORECASE)
        if match:
            highest = max(highest, int(match.group(1)))
    return highest + 1


def _is_usable_enrollment_crop(crop, face_cascade):
    """Reject crops that do not contain a clear, usable face.

    The presence detector can false-positive on bright walls, skin, or a
    shirt. Saving one of those crops teaches LBPH the wrong pattern, so a
    second strict face detection is required on the crop itself.
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return False
    gray = (cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            if crop.ndim == 3 else crop)
    if min(gray.shape[:2]) < 60:
        return False
    if float(cv2.Laplacian(gray, cv2.CV_64F).var()) < 40.0:
        return False
    faces = face_cascade.detectMultiScale(
        gray,
        scaleFactor=HAAR_SCALE_FACTOR,
        minNeighbors=HAAR_MIN_NEIGHBORS,
        minSize=(30, 30),
        flags=cv2.CASCADE_SCALE_IMAGE,
    )
    if len(faces) == 0:
        return False
    x, y, w, h = max(faces, key=lambda box: box[2] * box[3])
    return (w * h) / max(1, gray.shape[0] * gray.shape[1]) >= 0.20


def _stable_identity(history):
    """Smooth frame-level predictions into one name for the signal."""
    known = [(name, conf) for name, conf in history if name]
    if not known:
        return None, None
    counts = Counter(name for name, _ in known)
    name, votes = counts.most_common(1)[0]
    if votes < IDENTITY_MIN_VOTES:
        return None, None
    confs = [conf for candidate, conf in known
             if candidate == name and conf is not None]
    confidence = sum(confs) / len(confs) if confs else None
    return name, confidence


# ----------------------------------------------------------------------
# Camera opening
# ----------------------------------------------------------------------
def open_camera(cam_index=CAM_INDEX):
    """Open the first usable camera, returning (capture, index, backend)."""
    indices_to_try = []
    if cam_index is not None:
        indices_to_try.append(cam_index)
    for idx in CAM_INDEX_FALLBACKS:
        if idx not in indices_to_try:
            indices_to_try.append(idx)

    candidates = []
    for idx in indices_to_try:
        # V4L2 first: the DEFAULT backend can silently select the dummy
        # /dev/video0 node, which only offers 176x144. V4L2 also lets us
        # request the camera's MJPG high-resolution stream below.
        if hasattr(cv2, "CAP_V4L2"):
            candidates.append((idx, "V4L2", cv2.CAP_V4L2))
        candidates.append((idx, "DEFAULT", None))

    for idx, label, backend in candidates:
        try:
            print(f"Opening camera index {idx} with {label} backend …")
            cap = (cv2.VideoCapture(idx) if backend is None
                   else cv2.VideoCapture(idx, backend))
        except Exception as exc:
            print(f"  -> {label} raised exception: {exc}")
            continue
        if not cap.isOpened():
            print(f"  -> {label} could not open /dev/video{idx}")
            try:
                cap.release()
            except Exception:
                pass
            continue
        # Select the high-resolution MJPG stream before the first frame is
        # validated. Doing this after the read left the camera at 176x144.
        _configure_camera(cap)
        ret = False
        for _ in range(3):
            ret, _ = cap.read()
            if ret:
                break
        if not ret:
            print(f"  -> {label} opened /dev/video{idx} but cannot read frames")
            try:
                cap.release()
            except Exception:
                pass
            continue
        return cap, idx, label

    sys.stderr.write(
        f"ERROR: Could not open any camera. Tried indices {indices_to_try} "
        f"with V4L2 and DEFAULT backends.\n"
        f"  - Check that the USB cam is plugged in: ls /dev/video*\n"
        f"  - Check perms: you may need to be in the 'video' group\n"
        f"  - Try a different USB port or cable\n"
    )
    return None, None, None


def _configure_camera(cap):
    """Request the UVC camera's MJPG stream and a usable resolution.

    Raw YUYV on this QuickCam only advertises 160x120 and 176x144. MJPG is
    the format that offers 640x480, and asking for it before the size is
    what makes the high-resolution modes selectable.
    """
    try:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    except Exception:
        pass

    actual_w = actual_h = 0
    for width, height in ((FRAME_WIDTH, FRAME_HEIGHT),
                          (352, 288), (320, 240), (176, 144)):
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if actual_w >= 320 and actual_h >= 240:
            break

    cap.set(cv2.CAP_PROP_FPS, TARGET_FPS)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, BUFFER_SIZE)
    actual_fps = cap.get(cv2.CAP_PROP_FPS)
    fourcc = int(cap.get(cv2.CAP_PROP_FOURCC))
    fourcc_text = "".join(chr((fourcc >> (8 * i)) & 0xFF) for i in range(4))
    print(f"Resolution set to: {actual_w}×{actual_h} @ {actual_fps:.2f} FPS "
          f"({fourcc_text or 'unknown'} format)")


def _draw_face(display, box, name=None, confidence=None):
    x, y, w, h = box
    if name:
        color = (0, 255, 0)
        label = f"{name} {confidence:.0%}" if confidence is not None else name
    else:
        color = (0, 165, 255)
        label = "Unknown"
    cv2.rectangle(display, (x, y), (x + w, y + h), color, 2)
    cv2.putText(display, label, (x, max(18, y - 8)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2, cv2.LINE_AA)


# ----------------------------------------------------------------------
# Main detector
# ----------------------------------------------------------------------
def main(face_dir=FACE_DIR, threshold=FACE_THRESHOLD, cam_index=CAM_INDEX):
    face_cascade = load_haar_cascade()
    print("Haar cascade loaded ✓")

    cap, opened_index, opened_backend = open_camera(cam_index)
    if cap is None:
        return 1
    print(f"Camera opened and reads frames OK on index {opened_index} "
          f"({opened_backend} backend) ✓")

    # Flush stale buffers. open_camera() already selected MJPG and size.
    for _ in range(5):
        cap.read()

    # Profile files are already enrollment crops. Re-running Haar here
    # drops tight but valid faces from training, so use the crops directly.
    registry = FaceRegistry(face_dir=face_dir, threshold=threshold)
    print(registry.status_line(), flush=True)

    present = False
    pos_run = 0
    neg_run = 0
    face_center_history = deque(maxlen=5)
    identity_history = deque(maxlen=IDENTITY_WINDOW)

    print("\nPerson detector ACTIVE — local face recognition enabled")
    print("👀 LOOK FOR THE OPENCV WINDOW:")
    print("   - Green rectangle + name = known face")
    print("   - Orange rectangle = face not enrolled / below threshold")
    print("   - Red text = no face seen")
    print("   - Press 'q' in the video window to quit\n")

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.01)
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = _detect_faces(face_cascade, gray)
            display = frame.copy()

            if len(faces) > 0:
                pos_run += 1
                neg_run = 0
                for box in faces:
                    cv2.rectangle(display, (box[0], box[1]),
                                  (box[0] + box[2], box[1] + box[3]),
                                  (0, 255, 0), 1)

                largest_face = max(
                    faces, key=lambda face: face[2] * face[3])
                face_x = largest_face[0] + largest_face[2] / 2.0
                face_center_history.append(face_x)
                smoothed_face_x = (sum(face_center_history)
                                   / len(face_center_history))

                registry.refresh_if_changed()
                crop = _crop_face(gray, largest_face)
                raw_name, raw_confidence = registry.recognize(crop)
                identity_history.append((raw_name, raw_confidence))
                name, confidence = _stable_identity(identity_history)
                _draw_face(display, largest_face, name, confidence)

                if present:
                    write_signal(smoothed_face_x, frame.shape[1],
                                 name=name, confidence=confidence)
                elif pos_run >= DEBOUNCE_FRAMES:
                    present = True
                    pos_run = 0
                    write_signal(smoothed_face_x, frame.shape[1],
                                 name=name, confidence=confidence)
                    who = name if name else "unknown face"
                    print(f"🔔 PERSON DETECTED ({who}) → Signal sent", flush=True)
            else:
                neg_run += 1
                pos_run = 0
                face_center_history.clear()
                identity_history.clear()
                cv2.putText(display, "NO FACE", (10, 30),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                            (0, 0, 255), 2, cv2.LINE_AA)
                if present and neg_run >= ABSENT_THRESHOLD:
                    present = False
                    if os.path.exists(SIGNAL_FILE):
                        try:
                            os.remove(SIGNAL_FILE)
                        except OSError:
                            pass
                    print("👋 PERSON LEFT → Signal cleared", flush=True)

            label = _stable_identity(identity_history)[0] or "unknown"
            status_text = (
                f"Faces: {len(faces)} | Identity: {label} | "
                f"Present: {present} | +Run: {pos_run}/{DEBOUNCE_FRAMES} | "
                f"-Run: {neg_run}/{ABSENT_THRESHOLD}"
            )
            cv2.putText(display, status_text,
                        (10, display.shape[0] - 10),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow("Sepian Face Recognizer (Press Q to quit)", display)

            if cv2.waitKey(1) & 0xFF == ord('q'):
                break
            time.sleep(0.01)

    except KeyboardInterrupt:
        print("\n🛑 Detector stopped by user (Ctrl+C)")
    finally:
        print("Releasing camera and cleaning up …")
        cap.release()
        cv2.destroyAllWindows()
        if os.path.exists(SIGNAL_FILE):
            try:
                os.remove(SIGNAL_FILE)
                print("Signal file cleaned up.")
            except OSError as exc:
                print(f"Warning: Could not remove signal file: {exc}")
    return 0


# ----------------------------------------------------------------------
# Enrollment
# ----------------------------------------------------------------------
def enroll_face(name, samples=20, face_dir=FACE_DIR, cam_index=CAM_INDEX,
                timeout_s=None):
    """Capture face crops from the camera and add them to a profile.

    ``timeout_s`` bounds an unattended enrollment (the manager asks an
    unknown person to pose and then captures 20 samples).  The CLI leaves it
    unset, preserving the old wait-until-captured-or-Q behaviour.
    """
    person = slugify_person(name)
    if not person:
        sys.stderr.write("ERROR: a name is required, e.g. --enroll David\n")
        return 2
    try:
        samples = max(1, min(200, int(samples)))
    except (TypeError, ValueError):
        sys.stderr.write("ERROR: --samples must be a number\n")
        return 2

    face_cascade = load_haar_cascade()
    cap, opened_index, opened_backend = open_camera(cam_index)
    if cap is None:
        return 1
    print(f"Enrollment camera: index {opened_index} ({opened_backend})")
    for _ in range(5):
        cap.read()

    person_dir = os.path.join(face_dir, person)
    os.makedirs(person_dir, exist_ok=True)
    next_number = _next_face_number(person_dir)
    captured = 0
    frame_no = 0
    started_at = time.monotonic()
    print(f"Enrolling '{person}' — look at the camera. "
          f"Need {samples} clear samples. Press Q to cancel.")

    try:
        while captured < samples:
            if (timeout_s is not None
                    and time.monotonic() - started_at >= float(timeout_s)):
                print(f"Enrollment timed out after {captured}/{samples} "
                      f"sample(s).", flush=True)
                break
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.01)
                continue
            frame_no += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = _detect_faces(face_cascade, gray)
            display = frame.copy()

            if len(faces) > 0:
                largest = max(faces, key=lambda face: face[2] * face[3])
                x, y, w, h = largest
                cv2.rectangle(display, (x, y), (x + w, y + h),
                              (0, 255, 0), 2)
                if frame_no % 3 == 0:
                    crop = _crop_face(frame, largest)
                    if _is_usable_enrollment_crop(crop, face_cascade):
                        filename = f"face_{next_number + captured:04d}.jpg"
                        path = os.path.join(person_dir, filename)
                        if cv2.imwrite(path, crop):
                            captured += 1
                            print(f"  sample {captured}/{samples}: {filename}",
                                  flush=True)
            else:
                cv2.putText(display, "NO FACE - center your face",
                            (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                            (0, 0, 255), 2, cv2.LINE_AA)

            cv2.putText(display, f"Enroll {person}: {captured}/{samples}",
                        (10, display.shape[0] - 12),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                        (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow("Sepian Face Enrollment (Press Q to cancel)", display)
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break
            time.sleep(0.01)
    except KeyboardInterrupt:
        print("\nEnrollment cancelled.")
    finally:
        cap.release()
        cv2.destroyAllWindows()

    if captured:
        print(f"Enrolled {captured} sample(s) for '{person}' in {person_dir}")
        print("Start the person detector again to use this profile "
              "(turn it off while enrolling so the camera is free).")
        return 0
    print("No samples captured.")
    return 1


def cli(argv=None):
    parser = argparse.ArgumentParser(
        description="Sepian person detector with local face recognition")
    parser.add_argument("--enroll", metavar="NAME",
                        help="capture face samples for this person")
    parser.add_argument("--samples", type=int, default=20,
                        help="samples to capture during --enroll (default 20)")
    parser.add_argument("--face-dir", default=FACE_DIR,
                        help="profile root (default: %(default)s)")
    parser.add_argument("--threshold", type=float, default=FACE_THRESHOLD,
                        help="LBPH distance threshold (default: %(default)s)")
    parser.add_argument("--camera", type=int, default=CAM_INDEX,
                        help="camera index (default: %(default)s)")
    parser.add_argument("--list-people", action="store_true",
                        help="list enrolled face profiles and exit")
    args = parser.parse_args(argv)

    if args.list_people:
        people = profile_people(args.face_dir)
        if not people:
            print(f"No enrolled faces in {args.face_dir}")
        for person in people:
            print(f"{person['name']}: {person['images']} image(s) "
                  f"({person['path']})")
        return 0
    if args.enroll:
        return enroll_face(args.enroll, samples=args.samples,
                           face_dir=args.face_dir, cam_index=args.camera)
    return main(face_dir=args.face_dir, threshold=args.threshold,
                cam_index=args.camera)


if __name__ == "__main__":
    raise SystemExit(cli())
