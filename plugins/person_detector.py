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
import numpy as np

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
    os.path.join(ROOT_DIR, "sepian_person_signal"),
)
FACE_DIR = os.environ.get("SEPIAN_FACE_DIR", DEFAULT_FACE_DIR)

# The detector owns the camera, so it publishes what it sees here: the HoMo
# preview screen shows this file instead of trying to open the camera itself.
try:
    from plugins import hand_session
except ImportError:                                   # run from plugins/
    import hand_session

PREVIEW_FILE = os.environ.get(
    "SEPIAN_PREVIEW_FILE",
    os.path.join(ROOT_DIR, "sepian_camera_preview.png"),
)
PREVIEW_MIN_INTERVAL = 0.3   # seconds between preview writes
PREVIEW_WIDTH = 480          # downscaled so the file stays small and quick

# The hand mouse hand-off is for a desktop node with a pointer. A headless
# node has no hand mouse, so it can set SEPIAN_PERSON_HANDOFF=0 and keep the
# camera itself instead of handing it over and taking it back forever.
HANDOFF_ENABLED = (
    os.environ.get("SEPIAN_PERSON_HANDOFF", "1").strip().lower()
    not in ("0", "false", "no", "off")
)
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

# This camera's own nodes only (3 is the C920's second node), then spare
# cameras. Nodes 0/1 belong to the other webcam, which camera vision uses:
# a fallback that grabbed it would leave vision permanently blind.
CAM_INDEX_FALLBACKS = [
    int(part) for part in os.environ.get("SEPIAN_CAM_FALLBACKS", "3,4,5").split(",")
    if part.strip().isdigit()
]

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


def write_signal(face_center_x, frame_width, name=None, confidence=None,
                 hand=None):
    """Publish presence, gaze, recognized identity and the hand point."""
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
        # Where the hand is, normalised, so the hand pointer can follow it
        # without opening the camera a second time.
        "hand": hand,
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


# ----------------------------------------------------------------------
# Neural face detector (YuNet) on the GPU
# ----------------------------------------------------------------------
# YuNet is a small face detector: a 230 KB ONNX model, a few milliseconds a
# frame on the GTX 1070 Ti. The old Haar cascade took about half a second a
# frame on the CPU, which kept one core busy all the time.
YUNET_MODEL_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "face_detection_yunet_2023mar.onnx")
YUNET_INPUT_SIZE = 640
YUNET_NMS_THRESHOLD = 0.3
YUNET_MIN_FACE = 20          # pixels; ignore tiny false detections
# "" picks CUDA first and falls back to the CPU. "cpu" skips the GPU,
# "haar" uses the old cascade. Override with SEPIAN_FACE_DEVICE.
FACE_DEVICE = os.environ.get("SEPIAN_FACE_DEVICE", "").strip().lower()
try:
    YUNET_SCORE_THRESHOLD = float(
        os.environ.get("SEPIAN_FACE_SCORE", "0.6"))
except ValueError:
    YUNET_SCORE_THRESHOLD = 0.6


def _preload_cuda_libraries():
    """Expose the CUDA/cuDNN libraries that live inside the venv to ORT.

    onnxruntime-gpu opens its CUDA provider with dlopen. The nvidia-*-cu12
    wheels that PyTorch installed keep their libraries under
    site-packages/nvidia/<name>/lib, which is not on the loader search
    path. Loading them here with RTLD_GLOBAL lets ORT find them without
    touching the system library paths.
    """
    import ctypes
    import glob
    import site
    import sysconfig

    roots = []
    for key in ("purelib", "platlib"):
        try:
            value = sysconfig.get_paths().get(key)
        except Exception:
            value = None
        if value:
            roots.append(value)
    try:
        roots.extend(site.getsitepackages())
    except Exception:
        pass

    pending = []
    for root in dict.fromkeys(roots):
        pending.extend(sorted(glob.glob(os.path.join(
            root, "nvidia", "*", "lib", "*.so*"))))
    # cuDNN and cuBLAS pieces depend on each other, so retry the ones that
    # fail until no more of them load.
    for _ in range(6):
        if not pending:
            break
        failed = []
        for path in pending:
            try:
                ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                failed.append(path)
        if len(failed) == len(pending):
            break
        pending = failed


class YunetFaceDetector:
    """YuNet face boxes through ONNX Runtime, on the GPU when possible."""

    def __init__(self, model_path=YUNET_MODEL_FILE, prefer_gpu=True):
        if not os.path.isfile(model_path):
            raise FileNotFoundError(model_path)
        if prefer_gpu and FACE_DEVICE != "cpu":
            _preload_cuda_libraries()
        import onnxruntime as ort

        providers = []
        if prefer_gpu and FACE_DEVICE != "cpu":
            providers.append(("CUDAExecutionProvider", {
                "device_id": 0,
                "arena_extend_strategy": "kSameAsRequested",
                "gpu_mem_limit": 256 * 1024 * 1024,
                "do_copy_in_default_stream": True,
            }))
        providers.append("CPUExecutionProvider")
        self.session = ort.InferenceSession(model_path, providers=providers)
        active = self.session.get_providers()
        self.device = ("cuda" if "CUDAExecutionProvider" in active
                       else "cpu")
        self.score_threshold = YUNET_SCORE_THRESHOLD
        self.nms_threshold = YUNET_NMS_THRESHOLD
        self._input_name = self.session.get_inputs()[0].name
        self._output_names = [o.name for o in self.session.get_outputs()]

    def detect(self, image, score_threshold=None):
        """Return an (N, 4) int array of face boxes (x, y, w, h)."""
        if image is None or getattr(image, "size", 0) == 0:
            return np.empty((0, 4), dtype=int)
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        height, width = image.shape[:2]
        if not height or not width:
            return np.empty((0, 4), dtype=int)

        # The model takes a fixed 640x640 input. A camera frame (640x480)
        # goes into the top-left with zero padding below it; larger images
        # are scaled down to fit first.
        scale = min(1.0, YUNET_INPUT_SIZE / float(max(height, width)))
        if scale < 1.0:
            resized = cv2.resize(
                image,
                (max(1, int(round(width * scale))),
                 max(1, int(round(height * scale)))),
                interpolation=cv2.INTER_AREA)
        else:
            resized = image
        canvas = np.zeros((YUNET_INPUT_SIZE, YUNET_INPUT_SIZE, 3),
                          dtype=np.uint8)
        shown_h, shown_w = resized.shape[:2]
        shown_h = min(shown_h, YUNET_INPUT_SIZE)
        shown_w = min(shown_w, YUNET_INPUT_SIZE)
        canvas[:shown_h, :shown_w] = resized[:shown_h, :shown_w]
        blob = np.ascontiguousarray(
            canvas.transpose(2, 0, 1)[None]).astype(np.float32)

        outputs = self.session.run(
            self._output_names, {self._input_name: blob})
        data = dict(zip(self._output_names, outputs))
        threshold = (self.score_threshold if score_threshold is None
                     else float(score_threshold))

        boxes = []
        scores = []
        for stride in (8, 16, 32):
            cells = YUNET_INPUT_SIZE // stride
            cls = np.clip(
                data[f"cls_{stride}"].reshape(cells, cells), 0.0, 1.0)
            obj = np.clip(
                data[f"obj_{stride}"].reshape(cells, cells), 0.0, 1.0)
            bbox = data[f"bbox_{stride}"].reshape(cells, cells, 4)
            score_map = np.sqrt(cls * obj)
            rows, cols = np.where(score_map >= threshold)
            for row, col in zip(rows, cols):
                cx = (col + float(bbox[row, col, 0])) * stride
                cy = (row + float(bbox[row, col, 1])) * stride
                box_w = float(np.exp(bbox[row, col, 2])) * stride
                box_h = float(np.exp(bbox[row, col, 3])) * stride
                x1 = max(0.0, (cx - box_w / 2.0) / scale)
                y1 = max(0.0, (cy - box_h / 2.0) / scale)
                x2 = min(float(width), (cx + box_w / 2.0) / scale)
                y2 = min(float(height), (cy + box_h / 2.0) / scale)
                if x2 - x1 < YUNET_MIN_FACE or y2 - y1 < YUNET_MIN_FACE:
                    continue
                boxes.append([int(round(x1)), int(round(y1)),
                              int(round(x2 - x1)), int(round(y2 - y1))])
                scores.append(float(score_map[row, col]))

        if not boxes:
            return np.empty((0, 4), dtype=int)
        keep = cv2.dnn.NMSBoxes(
            boxes, scores, threshold, self.nms_threshold)
        if keep is None or len(keep) == 0:
            return np.empty((0, 4), dtype=int)
        indices = np.asarray(keep).reshape(-1)
        return np.asarray([boxes[int(i)] for i in indices], dtype=int)


def load_detector():
    """YuNet on the GPU, then the Haar cascade as the fallback."""
    if FACE_DEVICE != "haar":
        try:
            detector = YunetFaceDetector()
            where = ("GPU (CUDA)" if detector.device == "cuda" else "CPU")
            print(f"Face detector: YuNet 2023mar on {where} ✓", flush=True)
            return detector
        except Exception as exc:                       # noqa: BLE001
            sys.stderr.write(
                f"WARNING: YuNet unavailable ({exc}); using Haar cascade\n")
    return load_haar_cascade()


def _show_preview(title, image) -> bool:
    """Draw the debug window only when OpenCV has a GUI backend.

    A detector launched by the manager runs as a service with no display.
    cv2.imshow there aborts the whole process (Qt cannot open the display),
    which is not a Python error, so check for a display first.
    """
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        cv2.imshow(title, image)
        return True
    except cv2.error:
        return False


def _close_previews() -> None:
    try:
        cv2.destroyAllWindows()
    except cv2.error:
        pass


def _detect_faces(face_cascade, gray):
    """Find faces with the neural detector, or the old Haar cascade.

    ``face_cascade`` is a YunetFaceDetector or a cv2.CascadeClassifier (the
    fallback). A colour frame or a gray frame is accepted; YuNet gets the
    colour frame, Haar gets gray.
    """
    if gray is None or getattr(gray, "size", 0) == 0:
        return ()
    if hasattr(face_cascade, "detect"):
        return face_cascade.detect(gray)
    if getattr(gray, "ndim", 2) == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)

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
    second face detection is required on the crop itself.
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return False
    gray = (cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            if crop.ndim == 3 else crop)
    if min(gray.shape[:2]) < 60:
        return False
    if float(cv2.Laplacian(gray, cv2.CV_64F).var()) < 40.0:
        return False
    faces = _detect_faces(face_cascade, gray)
    boxes = np.asarray(faces)
    if boxes.ndim != 2 or len(boxes) == 0:
        return False
    x, y, w, h = max(boxes, key=lambda box: box[2] * box[3])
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


def _hand_point(frame):
    """The pointing hand in this frame, for the hand pointer.

    Called from the detector's own loop: it already owns the camera, so the
    pointer never has to open it (the webcams refuse a second reader).
    """
    try:
        import numpy as _np
        try:
            from plugins.hand_mouse import hand_point as _find
        except ImportError:
            from hand_mouse import hand_point as _find
        point, gesture, _fingers = _find(frame, cv2, _np)
    except Exception:                             # never break the detector
        return None
    if point is None or gesture is None:
        return None
    return {"x": round(point[0], 4), "y": round(point[1], 4),
            "gesture": gesture}


# ----------------------------------------------------------------------
# Hand-off to the hand mouse
# ----------------------------------------------------------------------
# Which camera the detector is holding, so a session can name it.
_CURRENT_CAMERA_INDEX = [None]


def _open_camera_any():
    """The detector's own camera, or the other webcam when that one is dead.

    A UVC camera can stop accepting opens after an unplug or a stuck stream;
    exiting the detector leaves the whole hand-mouse chain blind, so fall back
    to the other camera's node rather than giving up.
    """
    cap, index, backend = open_camera(CAM_INDEX)
    if cap is not None:
        _CURRENT_CAMERA_INDEX[0] = index
        return cap, index, backend
    for spare in (0, 1):
        if spare in CAM_INDEX_FALLBACKS:
            continue
        cap, index, backend = open_camera(spare)
        if cap is not None:
            _CURRENT_CAMERA_INDEX[0] = index
            print(f"[CAMERA] own camera unavailable; using index {index} "
                  f"({backend})", flush=True)
            return cap, index, backend
    return None, None, None


def _stand_down(session) -> None:
    """Wait out a hand-mouse session with the camera released.

    Ends early when the pointer is not running: standing blind for five
    minutes with nothing using the camera would be worse than useless.
    """
    until = float(session["until"])
    while time.time() < until:
        if hand_session.read_session() is None:
            return
        if hand_session.pointer_pid() is None:
            hand_session.end_session()
            print("[HANDOFF] no hand mouse running; taking the camera back",
                  flush=True)
            return
        if time.time() - float(session["started"]) > 40:
            # The pointer publishes the signal several times a second once it
            # has the camera, but opening a UVC camera can take several
            # seconds, so allow a generous grace period before calling it
            # wedged.
            try:
                fresh = time.time() - os.path.getmtime(SIGNAL_FILE) < 30
            except OSError:
                fresh = False
            if not fresh:
                hand_session.end_session()
                print("[HANDOFF] the hand mouse went silent; taking the "
                      "camera back", flush=True)
                return
        time.sleep(0.5)


def _take_camera_back(timeout: float = 15.0):
    """Reopen the camera once the pointer has let go of it."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        cap, index, backend = _open_camera_any()
        if cap is not None:
            _CURRENT_CAMERA_INDEX[0] = index
            print(f"[HANDOFF] camera back on index {index} ({backend})",
                  flush=True)
            for _ in range(5):
                cap.read()
            return cap
        time.sleep(0.5)
    print("[HANDOFF] the camera did not come back", flush=True)
    return None


def _recognise_once(cap, detector, registry, wait: float = 8.0):
    """Look for a recognised face for a few seconds; None when there is none."""
    deadline = time.time() + wait
    registry.refresh_if_changed()
    while time.time() < deadline:
        ret, frame = cap.read()
        if not ret:
            time.sleep(0.05)
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = _detect_faces(detector, frame)
        if len(faces):
            largest = max(faces, key=lambda face: face[2] * face[3])
            name, _confidence = registry.recognize(_crop_face(gray, largest))
            if name:
                return name
        time.sleep(0.05)
    return None


def _hand_off(cap, detector, registry, name):
    """Give the camera to the hand mouse, then check back to keep it going.

    Returns the camera for the normal detection loop, or None if it could not
    be reopened.
    """
    while True:
        session = hand_session.start_session(
            name, camera=_CURRENT_CAMERA_INDEX[0])
        seconds = int(session["until"] - session["started"])
        print(f"[HANDOFF] hand mouse has the camera for {seconds}s "
              f"({name})", flush=True)
        cap.release()
        _stand_down(session)
        cap = _take_camera_back()
        if cap is None:
            return None
        again = _recognise_once(cap, detector, registry)
        if again is None:
            hand_session.end_session()
            print("[HANDOFF] nobody recognised; hand mouse is off", flush=True)
            return cap
        name = again
        print(f"[HANDOFF] still {again}; keeping the hand mouse", flush=True)


def _draw_hand(display, hand):
    """Mark the hand point the mouse is following."""
    if not hand:
        return
    height, width = display.shape[:2]
    x = int(hand["x"] * width)
    y = int(hand["y"] * height)
    cv2.drawMarker(display, (x, y), (255, 0, 255), cv2.MARKER_CROSS, 18, 2)
    cv2.putText(display, hand.get("gesture") or "hand", (x + 12, max(16, y - 10)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 255), 1, cv2.LINE_AA)


_last_preview_at = 0.0


def _publish_preview(display):
    """Write a downscaled PNG of the annotated frame for the HoMo screen.

    Throttled by time rather than frame count: the detector runs at about
    one frame a second here, so every frame is worth showing.
    """
    global _last_preview_at
    now = time.time()
    if now - _last_preview_at < PREVIEW_MIN_INTERVAL:
        return
    _last_preview_at = now
    try:
        height, width = display.shape[:2]
        if width > PREVIEW_WIDTH:
            scale = PREVIEW_WIDTH / float(width)
            shown = cv2.resize(display, (PREVIEW_WIDTH, int(height * scale)))
        else:
            shown = display
        temporary = PREVIEW_FILE + ".tmp.png"
        if not cv2.imwrite(temporary, shown):
            return
        os.replace(temporary, PREVIEW_FILE)
    except Exception:                       # a preview must never stop the detector
        pass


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
    detector = load_detector()

    # A hand session may already be running (started by an earlier detector,
    # or by another Sepian). Wait for it rather than fighting over the camera.
    waiting_for = hand_session.read_session() if HANDOFF_ENABLED else None
    if waiting_for is not None:
        name = waiting_for.get("name") or "someone"
        print(f"[HANDOFF] a hand session for {name} is running; waiting",
              flush=True)
        _stand_down(waiting_for)

    cap, opened_index, opened_backend = _open_camera_any()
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
            # A session can open while we are detecting (another instance, or
            # a fresh one): the pointer owns the camera then, so step aside.
            session = hand_session.read_session() if HANDOFF_ENABLED else None
            if session is not None:
                print("[HANDOFF] hand session opened; releasing the camera",
                      flush=True)
                cap.release()
                _stand_down(session)
                cap = _take_camera_back()
                if cap is None:
                    return 0
                continue

            ret, frame = cap.read()
            if not ret:
                time.sleep(0.01)
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = _detect_faces(detector, frame)
            display = frame.copy()
            # One hand reading per frame, shared by the signal and the preview.
            hand = _hand_point(frame) if HANDOFF_ENABLED else None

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

                if name and HANDOFF_ENABLED and hand_session.read_session() is None:
                    # A session may have finished while we were looking at
                    # this frame; only start one when there is still nobody
                    # pointing.
                    cap = _hand_off(cap, detector, registry, name)
                    if cap is None:
                        return 0
                    present = False
                    pos_run = 0
                    neg_run = 0
                    face_center_history.clear()
                    identity_history.clear()
                    continue

                if present:
                    write_signal(smoothed_face_x, frame.shape[1],
                                 name=name, confidence=confidence,
                                 hand=hand)
                elif pos_run >= DEBOUNCE_FRAMES:
                    present = True
                    pos_run = 0
                    write_signal(smoothed_face_x, frame.shape[1],
                                 name=name, confidence=confidence,
                                 hand=hand)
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
            _draw_hand(display, hand)
            _publish_preview(display)
            if _show_preview("Sepian Face Recognizer (Press Q to quit)", display):
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break
            time.sleep(0.01)

    except KeyboardInterrupt:
        print("\n🛑 Detector stopped by user (Ctrl+C)")
    finally:
        print("Releasing camera and cleaning up …")
        cap.release()
        _close_previews()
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

    detector = load_detector()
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
            faces = _detect_faces(detector, frame)
            display = frame.copy()

            if len(faces) > 0:
                largest = max(faces, key=lambda face: face[2] * face[3])
                x, y, w, h = largest
                cv2.rectangle(display, (x, y), (x + w, y + h),
                              (0, 255, 0), 2)
                if frame_no % 3 == 0:
                    crop = _crop_face(frame, largest)
                    if _is_usable_enrollment_crop(crop, detector):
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
            if _show_preview("Sepian Face Enrollment (Press Q to cancel)", display):
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break
            time.sleep(0.01)
    except KeyboardInterrupt:
        print("\nEnrollment cancelled.")
    finally:
        cap.release()
        _close_previews()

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
