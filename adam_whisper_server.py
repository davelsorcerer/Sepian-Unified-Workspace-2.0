#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Whisper on the GPU node, over HTTP.

The box that runs the Sepian UI is often a shared 4-core laptop; Whisper
there costs several seconds per utterance and competes with the browser.
This service moves the transcription to the machine that already has a
GPU (the one serving images), so a spoken turn is decoded in well under a
second.

    ./venv/bin/python adam_whisper_server.py --port 8078
    ./venv/bin/python adam_whisper_server.py --model small.en --unload-after 300

Endpoints
    GET  /health      what model is loaded, on which device, and free VRAM
    POST /transcribe  body: 16 kHz mono PCM WAV; reply: {"ok":true,"text":...}

Design notes
  * faster-whisper (CTranslate2) is used when it is installed: on an 8 GB
    Pascal card (compute 6.1) float16 is unsupported, so int8 is the right
    quantisation -- it is both faster and smaller than the torch build.
  * One lock around the model: the GPU is shared with image generation, so
    two transcribes must never run at once.
  * --unload-after frees VRAM when idle, which is what lets a diffusion
    pipeline take the whole card between utterances (0 keeps it resident).
  * A missing model, an out-of-memory load, or a decode error answers with
    ok:false and an error string; the caller falls back to its local model
    rather than losing the turn.
  * The GPU is preferred for every clip. The card is shared with Ollama
    and the image server, so a load first checks free VRAM. A clip that
    cannot run on the GPU falls back to the CPU, but the server does not
    stay there: it retries the GPU on a later clip. A CUDA out-of-memory
    leaves CTranslate2's context unusable (later calls fail with "invalid
    device ordinal"), so after one the server exits under systemd to get a
    fresh context instead of serving the CPU for the rest of its life.
"""

import argparse
import io
import json
import os
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from adam_gpu_lease import GpuLease, DEFAULT_PATH as LEASE_PATH
except Exception:          # older layout: behave exactly as before
    GpuLease = None
    LEASE_PATH = (os.environ.get("SEPIAN_GPU_LOCK")
                  or os.path.expanduser("~/gpu_image.lock"))

MODEL = None
MODEL_NAME = ""
DEVICE = ""
COMPUTE = ""
LAST_USE = {"at": 0.0}
LOCK = threading.Lock()
TOKEN = ""
UNLOAD_AFTER = 0.0
LEASE = None            # image jobs own the card; transcribe waits
WAIT_FOR_IMAGE = 20.0   # then answers 503 so the caller can use its own CPU
CUDA_BROKEN = False     # a CUDA error leaves the CT2 context unusable
RESTART_PENDING = False # systemd restarts us after the current reply
GPU_RETRY_AT = 0.0      # do not retry the GPU before this time
GPU_MIN_FREE_MIB = 600  # small.en int8 takes ~360 MiB; leave headroom
GPU_RETRY_DELAY = 20.0  # seconds between GPU attempts after a CPU fallback
WAIT_FOR_VRAM = 5.0     # seconds to wait for free VRAM before using the CPU


def _free_vram():
    """(used MiB, total MiB) or (None, None) when there is no NVIDIA card."""
    try:
        import subprocess
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4).stdout.strip()
        used, total = [int(x) for x in out.splitlines()[0].split(",")]
        return used, total
    except Exception:
        return None, None


def _free_mib():
    """Free VRAM in MiB, or None when there is no NVIDIA card to ask."""
    used, total = _free_vram()
    if used is None or total is None:
        return None
    return total - used


def _gpu_room(wait=0.0):
    """True when CUDA is healthy and the card has room for Whisper.

    Whisper only needs a few hundred MiB, but Ollama and the image server
    share this card and can briefly take the last free block. Waiting a
    little lets a model swap or a cleanup finish instead of dropping the
    clip to the slow CPU.
    """
    deadline = time.time() + max(0.0, wait)
    while True:
        if CUDA_BROKEN:
            return False
        free = _free_mib()
        if free is None or free >= GPU_MIN_FREE_MIB:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def _is_cuda_poisoned(exc):
    """Errors that leave CTranslate2's CUDA context unusable in this process.

    After an out-of-memory or an invalid-device error every later CUDA call
    in the same process fails with "invalid device ordinal". Only a fresh
    process gets a healthy context back.
    """
    detail = str(exc).lower()
    return any(word in detail for word in
               ("out of memory", "invalid device", "invalid resource handle"))


def _mark_cuda_broken_locked():
    """Stop using the GPU in this process; restart via systemd if we can.

    LOCK is held. A manual run (no systemd) keeps serving on the CPU
    instead of exiting.
    """
    global CUDA_BROKEN, RESTART_PENDING
    CUDA_BROKEN = True
    if os.environ.get("INVOCATION_ID"):
        RESTART_PENDING = True


def _load_model(name, force_cpu=False):
    """Load faster-whisper, preferring the GPU and never failing hard."""
    global MODEL, MODEL_NAME, DEVICE, COMPUTE, GPU_RETRY_AT
    if MODEL is not None:
        return MODEL
    # Importing torch first puts its bundled CUDA 12 libraries (libcublas,
    # libcudnn) on the loader path. Without it CTranslate2 fails with
    # "Library libcublas.so.12 is not found" even though the card is fine.
    try:
        import torch  # noqa: F401
    except Exception:
        pass
    from faster_whisper import WhisperModel
    use_gpu = not force_cpu and _gpu_room(WAIT_FOR_VRAM)
    if not force_cpu and not use_gpu and not CUDA_BROKEN:
        GPU_RETRY_AT = time.time() + GPU_RETRY_DELAY
        print("[whisper] only {} MiB VRAM free; loading on CPU for now".format(
            _free_mib()), flush=True)
    attempts = [("cuda", "int8"), ("cpu", "int8")] if use_gpu else [
        ("cpu", "int8")]
    last = None
    for device, compute in attempts:
        try:
            model = WhisperModel(name, device=device, compute_type=compute)
            MODEL, MODEL_NAME, DEVICE, COMPUTE = model, name, device, compute
            print(f"[whisper] loaded {name} on {device}/{compute}", flush=True)
            return model
        except Exception as exc:
            last = exc
            print(f"[whisper] load {name} on {device} failed: {exc}", flush=True)
            if device != "cpu" and _is_cuda_poisoned(exc):
                _mark_cuda_broken_locked()
    raise last or RuntimeError("whisper could not be loaded")


def _drop_model_locked():
    """Unload the model and release its GPU memory (LOCK is held)."""
    global MODEL, DEVICE, COMPUTE
    MODEL = None
    DEVICE = ""
    COMPUTE = ""
    try:
        import gc
        gc.collect()
    except Exception:
        pass
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass


def _fallback_model():
    """small.en is the accuracy sweet spot, tiny.en the safe default."""
    wanted = MODEL_NAME or "small.en"
    try:
        return _load_model(wanted)
    except Exception:
        if wanted == "tiny.en":
            raise
        print(f"[whisper] falling back to tiny.en", flush=True)
        return _load_model("tiny.en")


def _unload_idle():
    while UNLOAD_AFTER > 0:
        time.sleep(10)
        if MODEL is not None and time.time() - LAST_USE["at"] > UNLOAD_AFTER:
            with LOCK:
                if MODEL is not None and time.time() - LAST_USE["at"] > UNLOAD_AFTER:
                    _drop_model_locked()
                    print("[whisper] idle, model unloaded", flush=True)


def _read_wav(raw):
    """16 kHz mono PCM WAV -> (float32 samples, seconds).

    faster-whisper's file-path path decodes through PyAV, and the newest
    PyAV builds no longer accept the ``metadata_errors`` keyword that
    faster-whisper passes, so every clip failed with a TypeError. Handing
    it a float32 array skips PyAV entirely: the client only ever sends
    16 kHz mono, which is exactly what the model wants.
    """
    import numpy as np
    with wave.open(io.BytesIO(raw)) as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.getnframes()
        data = wf.readframes(frames)
    if width != 2:
        raise ValueError(f"expected 16-bit PCM, got {width * 8}-bit")
    if rate != 16000:
        raise ValueError(f"expected 16 kHz audio, got {rate} Hz")
    samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return np.ascontiguousarray(samples), frames / float(rate or 16000)


def _run_transcribe(model, samples):
    segments, info = model.transcribe(
        samples,
        language="en",
        beam_size=5,
        condition_on_previous_text=False,
        # Skip noise-only clips (a fan, a chair, a door) so Whisper does not
        # invent text such as "Thanks for watching!" for them.
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 350, "speech_pad_ms": 150},
    )
    return " ".join(seg.text.strip() for seg in segments).strip()


def _transcribe(raw):
    samples, seconds = _read_wav(raw)
    with LOCK:
        model = _fallback_model()
        # A previous clip fell back to the CPU. Move back to the GPU as soon
        # as the card has room again and the CUDA context is still healthy.
        if (DEVICE == "cpu" and not CUDA_BROKEN
                and time.time() >= GPU_RETRY_AT
                and _gpu_room(WAIT_FOR_VRAM)):
            name = MODEL_NAME or "small.en"
            _drop_model_locked()
            model = _load_model(name)
        LAST_USE["at"] = time.time()
        try:
            text = _run_transcribe(model, samples)
        except Exception as exc:
            detail = str(exc).lower()
            # The card is shared with Ollama and image generation. When
            # another process takes the VRAM, CUDA answers "out of memory"
            # and every clip on this context fails. Do this clip on the CPU
            # instead, so the phone still gets its transcript, and let
            # systemd restart us so the next clip gets a fresh CUDA context.
            gpu_problem = DEVICE != "cpu" and any(
                word in detail for word in
                ("cuda", "out of memory", "device", "cudnn", "cublas"))
            if not gpu_problem:
                raise
            print(f"[whisper] transcribe on {DEVICE or 'cuda'} failed: "
                  f"{exc}; retrying on CPU", flush=True)
            name = MODEL_NAME or "small.en"
            _drop_model_locked()
            if _is_cuda_poisoned(exc):
                _mark_cuda_broken_locked()
            model = _load_model(name, force_cpu=True)
            LAST_USE["at"] = time.time()
            text = _run_transcribe(model, samples)
    return {
        "ok": True,
        "text": text,
        "model": MODEL_NAME,
        "device": DEVICE,
        "seconds": round(seconds, 2) if seconds else None,
    }


def _restart_soon(delay=0.5):
    """Exit after the reply is flushed so systemd starts a fresh process."""
    def _exit():
        print("[whisper] restarting to get a fresh CUDA context", flush=True)
        os._exit(1)
    threading.Timer(delay, _exit).start()


class Handler(BaseHTTPRequestHandler):
    server_version = "AdamWhisper/1.0"

    def log_message(self, fmt, *args):
        print("[whisper] %s" % (fmt % args), flush=True)

    def _reply(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):
        if not TOKEN:
            return True
        return self.headers.get("X-Whisper-Token", "") == TOKEN

    def do_GET(self):
        if self.path.split("?")[0] != "/health":
            return self._reply(404, {"ok": False, "error": "not found"})
        used, total = _free_vram()
        return self._reply(200, {
            "ok": True,
            "model": MODEL_NAME or None,
            "device": DEVICE or None,
            "compute": COMPUTE or None,
            "loaded": MODEL is not None,
            "vram_used_mib": used,
            "vram_total_mib": total,
            "token_required": bool(TOKEN),
        })

    def do_POST(self):
        if self.path.split("?")[0] != "/transcribe":
            return self._reply(404, {"ok": False, "error": "not found"})
        if not self._allowed():
            return self._reply(401, {"ok": False, "error": "bad token"})
        if RESTART_PENDING:
            return self._reply(503, {"ok": False,
                                     "error": "restarting for GPU recovery"})
        handle = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            if len(raw) < 512:
                raise ValueError("no audio in the request body")
            # An image job owns the card while it runs. Wait for it, but
            # not forever: a 60 s SDXL render must not hold a spoken turn
            # hostage, so after WAIT_FOR_IMAGE we hand the clip back and
            # the caller transcribes locally.
            if LEASE is not None:
                handle = LEASE.acquire(timeout=WAIT_FOR_IMAGE, owner="whisper")
                if handle is None:
                    holder = LEASE.holder()
                    print(f"[whisper] image job still running after "
                          f"{WAIT_FOR_IMAGE:.0f}s ({holder}); answering 503",
                          flush=True)
                    return self._reply(503, {
                        "ok": False,
                        "error": "image generation in progress",
                        "holder": holder,
                    })
            started = time.time()
            payload = _transcribe(raw)
            payload["elapsed_s"] = round(time.time() - started, 2)
            print(f"[whisper] {payload.get('seconds')}s audio -> "
                  f"{payload['elapsed_s']}s | {payload['text'][:80]!r}",
                  flush=True)
            return self._reply(200, payload)
        except Exception as exc:
            print(f"[whisper] /transcribe failed: {exc}", flush=True)
            return self._reply(500, {"ok": False, "error": str(exc)})
        finally:
            if LEASE is not None:
                LEASE.release(handle)
            if RESTART_PENDING:
                _restart_soon()


def main():
    global TOKEN, UNLOAD_AFTER, MODEL_NAME, LEASE, WAIT_FOR_IMAGE
    parser = argparse.ArgumentParser(description="Whisper STT over HTTP")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8078)
    parser.add_argument("--model", default="small.en")
    parser.add_argument("--token", default=os.environ.get("ADAM_WHISPER_TOKEN", ""))
    parser.add_argument("--unload-after", type=float, default=0.0,
                        help="seconds of idleness before dropping the model "
                             "(0 keeps it resident)")
    parser.add_argument("--gpu-lock", default=LEASE_PATH,
                        help="lease file shared with the image server; image "
                             "jobs hold it exclusively")
    parser.add_argument("--wait-for-image", type=float, default=20.0,
                        help="seconds to wait for an image job before "
                             "answering 503 so the caller runs locally")
    args = parser.parse_args()
    TOKEN = str(args.token or "")
    UNLOAD_AFTER = max(0.0, args.unload_after)
    MODEL_NAME = args.model
    WAIT_FOR_IMAGE = max(0.0, args.wait_for_image)
    if GpuLease is not None:
        LEASE = GpuLease(args.gpu_lock)
    if args.unload_after > 0:
        threading.Thread(target=_unload_idle, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    used, total = _free_vram()
    print(f"[whisper] serving on {args.host}:{args.port} "
          f"(model {args.model}, token {'on' if TOKEN else 'off'}, "
          f"vram {used}/{total} MiB)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("[whisper] stopping", flush=True)


if __name__ == "__main__":
    main()
