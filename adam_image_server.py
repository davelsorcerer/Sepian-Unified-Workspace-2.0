#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""adam_image_server.py - DreamShaper image API for Sepian running on Eva2.

The app on Eva2 has no diffusers install and no image weights; this box does.
This script turns that install into a small HTTP service so the app can still
use it, without copying several gigabytes of weights across the LAN.

Run it on the machine that has diffusers (10.0.0.63):

    python3 adam_image_server.py --host 0.0.0.0 --port 8077

Endpoints (JSON in, base64 JPEG out):

    GET  /health
    GET  /memory    GPU + RAM snapshot: VRAM free/used, the pipelines held
                    resident and whether a job currently owns the card
    POST /memory    {"action": "optimize", "unload_models": true} -- drops
                    idle pipelines, hands cached VRAM back to the driver and
                    trims this process; a running job is never disturbed
    POST /generate  {"prompt": ..., "width": 512, "height": 512,
                     "steps": 20, "guidance": 7.5, "seed": 123,
                     "negative_prompt": "", "model": "..."}
    POST /edit      same, plus {"image": "<base64 jpeg/png>",
                                "strength": 0.55}
    POST /inpaint   {"image": ..., "mask": "<base64 png, white = repaint>",
                     "prompt": ..., "strength": 0.9} -- only the masked area
                    is repainted; every other pixel stays as it was
    POST /diffedit  {"image": ..., "prompt": "<what should be there>",
                     "source_prompt": "<what is there now>"} -- no mask:
                    DiffEdit finds the region by comparing the two
    POST /video     {"image": "<base64 jpeg/png>", "prompt": ...,
                     "frames": 16, "fps": 8, "segments": 2,
                     "crossfade": 4, "strength": 0.6, ...}

/generate, /edit and /pose return {"ok": true, "image": "<base64>", ...}.
/video animates the picture with AnimateDiff, continues it from the last
frame for a second segment, crossfades the seam and returns one stitched
MP4: {"ok": true, "video": "<base64 mp4>", "frames": ..., "fps": ...}.
A wrong or missing token (set with --token or ADAM_IMAGE_TOKEN) gets 401.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import gc
import inspect
import io
import json
import os
import threading
import time
import traceback
import urllib.request

# Fragmented free blocks were enough to fail an allocation while several GB
# were technically free on this 8 GB card.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from adam_gpu_lease import GpuLease, DEFAULT_PATH as LEASE_PATH
except Exception:          # older layout: run exactly as before
    GpuLease = None
    LEASE_PATH = (os.environ.get("SEPIAN_GPU_LOCK")
                  or os.path.expanduser("~/gpu_image.lock"))

try:
    import adam_pose
except Exception:          # pose editing simply stays unavailable
    adam_pose = None

DEFAULT_MODEL = "Lykon/dreamshaper-8"
DEFAULT_EDIT_MODEL = "Lykon/dreamshaper-xl-1-0"
# A checkpoint trained for inpainting has a nine-channel UNet (picture plus
# mask). A plain SD 1.5 checkpoint has four and can only be latent-blended.
DEFAULT_INPAINT_MODEL = "runwayml/stable-diffusion-inpainting"
# DiffEdit needs no extra weights: it masks a picture from two descriptions.
DEFAULT_REDRAW_MODEL = DEFAULT_MODEL
DEFAULT_POSE_MODEL = "Lykon/dreamshaper-8"
DEFAULT_POSE_CONTROL = "lllyasviel/control_v11p_sd15_openpose"
DEFAULT_MOTION_ADAPTER = "guoyww/animatediff-motion-adapter-v1-5-2"
# The video UNet plus motion adapter is ~5 GB in fp32, and the 16-frame
# activations peak above 1 GB even with sliced VAE encode and max attention
# slicing. Whole-component offload measured 7.3+ GB in use on this 8 GB
# card, so require 8.5 GB free before choosing it; below that stream blocks
# from system RAM with sequential offload.
VIDEO_MODEL_OFFLOAD_MIN_FREE_GB = 8.5

# Reentrant: _img2img / _img2img cache handling calls _pipeline while already
# holding it, and a plain Lock deadlocked the whole server on the first edit.
_LOCK = threading.RLock()
# Held while a job runs, so the idle unloader cannot drop the pipeline out
# from under a request that is still generating.
_INFLIGHT = threading.Lock()
# Empty while pipelines fit on the card; "model" or "sequential" once a
# retry has proved they do not, so the next request starts where it ended.
OFFLOAD_MODE = ""
# Same idea for AnimateDiff, kept apart because its fp32 UNet plus motion
# adapter has its own placement rules and must not pin image jobs.
VIDEO_OFFLOAD_MODE = ""
# "auto" (half the heads per pass) is faster than "max"; an OOM retry drops
# to "max" when even sequential offload ran short.
VIDEO_ATTENTION_SLICE = "auto"
_CACHE = {}            # family -> pipeline
_ACTIVE = {"family": None, "model": None}
TOKEN = ""
UNLOAD_AFTER = 0.0     # seconds; 0 keeps the pipeline resident
EVICT_OLLAMA = ""      # Ollama base URL to unload before allocating
LEASE = None           # GpuLease: the image job owns the card
_LAST_USE = {"at": 0.0}


def _evict_ollama():
    """Unload whatever Ollama has resident so the card is ours.

    The Supervisor's model lives on this same node. When it is loaded the
    card has ~3 GB less, and an SDXL job then either offloads everything to
    RAM or fails outright, so an image request first asks Ollama to drop
    its models (keep_alive 0). Ollama reloads them on its next call.
    """
    if not EVICT_OLLAMA:
        return
    base = EVICT_OLLAMA.rstrip("/")
    try:
        with urllib.request.urlopen(base + "/api/ps", timeout=3) as response:
            models = json.loads(response.read() or b"{}").get("models") or []
    except Exception:
        return
    for item in models:
        name = item.get("name") or item.get("model")
        if not name:
            continue
        try:
            body = json.dumps({"model": name, "keep_alive": 0}).encode()
            request = urllib.request.Request(
                base + "/api/generate", data=body, method="POST",
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(request, timeout=5).read()
            print(f"[image] evicted Ollama model {name} for the image job",
                  flush=True)
        except Exception as exc:
            print(f"[image] could not evict {name}: {exc}", flush=True)


def _torch():
    import torch
    return torch


def _device():
    """Pick the fastest precision this card can actually do.

    float16 was the default here, and on Pascal it is a trap: GP104 (GTX
    1070/1080, compute capability 6.x) runs fp16 at 1/64 of its fp32 rate,
    so the driver emulates it. Measured on the 1070 Ti with dreamshaper-8,
    512x512 at 6 steps: fp16 116.9 s, fp32 3.1 s -- a 38x difference for
    memory the 8 GB card has to spare at this size. Turing and newer
    (capability >= 7.0) genuinely accelerate fp16, so they keep it.
    """
    torch = _torch()
    if not torch.cuda.is_available():
        return "cpu", torch.float32
    try:
        major = torch.cuda.get_device_capability()[0]
    except Exception:
        major = 7
    if major < 7:
        return "cuda", torch.float32
    return "cuda", torch.float16


def _hf_roots():
    """Directories where a HuggingFace repo may already be downloaded."""
    home = os.path.expanduser("~")
    roots = []
    for base in (os.environ.get("HF_HOME"),
                 os.environ.get("HUGGINGFACE_HUB_CACHE"),
                 os.path.join(home, "hf-cache"),
                 os.path.join(home, ".cache", "huggingface")):
        if not base:
            continue
        roots.append(base)
        roots.append(os.path.join(base, "hub"))
    return roots


def _cached_repo(repo):
    """True when a complete snapshot of the repo is on disk.

    A download in progress creates the repo folder, its blobs and most of the
    snapshot at once, so a folder alone proves nothing. huggingface_hub writes
    refs/main only after the fetch finishes, and model_index.json says the
    snapshot is loadable, so those two together are the marker.
    """
    folder = "models--" + str(repo).replace("/", "--")
    for root in _hf_roots():
        try:
            path = os.path.join(root, folder)
            if not os.path.isfile(os.path.join(path, "refs", "main")):
                continue
            snapshots = os.path.join(path, "snapshots")
            for sha in os.listdir(snapshots):
                if os.path.isfile(os.path.join(snapshots, sha,
                                               "model_index.json")):
                    return True
        except OSError:
            continue
    return False


def _accepts(pipe, name):
    """Whether this pipeline class takes the keyword `name`.

    The legacy inpaint pipeline has no width/height at all, while the current
    one needs them or it silently renders at 512.
    """
    try:
        return name in inspect.signature(type(pipe).__call__).parameters
    except (TypeError, ValueError):
        return False


def _default_inpaint_model():
    """Real inpaint weights when they are already here, else what we have.

    A request must never start a four-gigabyte download, so the nine-channel
    checkpoint is only used when it is on disk; otherwise the same call is
    answered by latent blending on the ordinary SD 1.5 checkpoint.
    """
    return (DEFAULT_INPAINT_MODEL if _cached_repo(DEFAULT_INPAINT_MODEL)
            else DEFAULT_REDRAW_MODEL)


def _family(model):
    lowered = str(model or "").lower()
    if "instruct" in lowered:
        return "instruct"
    if "xl" in lowered or "sdxl" in lowered:
        return "sdxl"
    return "sd15"


def _drop_other_families(keep):
    """Only one family stays resident; two pipelines do not fit in RAM."""
    for family in list(_CACHE):
        if family != keep:
            try:
                del _CACHE[family]
            except KeyError:
                pass
    try:
        _torch().cuda.empty_cache()
    except Exception:
        pass


# Whole-pipeline residency is fastest, but SD 1.5 in fp32 is ~4.2 GB and SDXL
# ~14 GB, on a card that also serves Whisper, Ollama and the desktop. HEADROOM
# is what a family needs for weights plus activations; UNET is the largest
# single component, and the most `model_cpu_offload` ever places at once.
HEADROOM_GB = {"sd15": 6.0, "instruct": 5.0, "sdxl": 13.0}
UNET_GB = {"sd15": 3.6, "instruct": 3.6, "sdxl": 10.5}
OFFLOAD_LABEL = {"": "fully on the GPU",
                 "model": "CPU offload, one component at a time",
                 "sequential": "sequential CPU offload, one block at a time"}


def _apply(pipe, mode):
    """Carry out a placement that `_place` decided on."""
    if mode == "model":
        pipe.enable_model_cpu_offload()
    elif mode == "sequential":
        pipe.enable_sequential_cpu_offload()
    else:
        pipe.to(_device()[0])


def _place(pipe, family):
    """Put a pipeline on the card only as far as it actually fits.

    Three placements, cheapest first:

    * fully resident -- fastest, needs the family's whole headroom;
    * `enable_model_cpu_offload` -- the weights stay in system RAM and one
      whole component (the UNet for nearly the entire run) is on the card
      at a time;
    * `enable_sequential_cpu_offload` -- one block at a time, which fits in
      a few hundred megabytes, so a 768px edit still runs when Ollama or
      Whisper has taken most of the card.

    Both offload modes still do the maths on the GPU, so an edit on a busy
    card finishes in minutes instead of dying on an allocation. A retry
    after an out-of-memory error pins `OFFLOAD_MODE` so the next request
    starts where the last one ended.
    """
    device, _dtype = _device()
    if device != "cuda":
        pipe.to("cpu")
        return "cpu"
    free = _free_vram_gb() or 0.0
    mode = OFFLOAD_MODE
    if not mode:
        if free >= HEADROOM_GB.get(family, 6.0):
            mode = ""
        elif free >= UNET_GB.get(family, 3.6) + 0.8:
            mode = "model"
        else:
            mode = "sequential"
    print(f"[image] {OFFLOAD_LABEL[mode]} ({free:.1f} GB VRAM free)",
          flush=True)
    pipe._adam_placement = mode
    _apply(pipe, mode)
    return mode


def _pipeline(model):
    """Load (or reuse) the txt2img pipeline for `model`."""
    import diffusers
    family = _family(model)
    with _LOCK:
        _drop_other_families(family)
        cached = _CACHE.get(family)
        if cached is not None:
            return cached, family
        device, dtype = _device()
        print(f"[image] loading {model} ({family}) on {device}", flush=True)
        api = (diffusers.StableDiffusionXLPipeline if family == "sdxl"
               else diffusers.StableDiffusionPipeline)
        pipe = api.from_pretrained(model, torch_dtype=dtype,
                                   safety_checker=None,
                                   use_safetensors=True)
        try:
            pipe.enable_vae_slicing()
        except Exception:
            pass
        _place(pipe, family)
        pipe.set_progress_bar_config(disable=True)
        _CACHE[family] = pipe
        _ACTIVE["family"] = family
        _ACTIVE["model"] = model
        return pipe, family


def _instruct(model):
    """Load (or reuse) an InstructPix2Pix pipeline.

    Instruction editing is a different network from img2img: the UNet takes
    the source picture in through extra input channels, so it cannot be built
    from the txt2img components and has to be loaded from its own repo. It
    also has no `strength`; `image_guidance_scale` is the knob that decides
    how much of the original survives (low = the edit wins).
    """
    import diffusers
    with _LOCK:
        _drop_other_families("instruct")
        cached = _CACHE.get("instruct")
        if cached is not None:
            return cached
        device, dtype = _device()
        print(f"[image] loading instruct edit model {model} on {device}",
              flush=True)
        pipe = None
        last_error = None
        # Not every instruct repo ships safetensors; fall back to the full
        # weights rather than failing the edit outright.
        for extra in ({"use_safetensors": True}, {}):
            try:
                pipe = diffusers.StableDiffusionInstructPix2PixPipeline \
                    .from_pretrained(model, torch_dtype=dtype,
                                     safety_checker=None, **extra)
                break
            except Exception as exc:
                last_error = exc
                pipe = None
        if pipe is None:
            raise RuntimeError(
                f"could not load instruct edit model {model}: {last_error}")
        _place(pipe, "instruct")
        try:
            pipe.enable_vae_slicing()
        except Exception:
            pass
        pipe.set_progress_bar_config(disable=True)
        _CACHE["instruct"] = pipe
        _ACTIVE["family"] = "instruct"
        _ACTIVE["model"] = model
        return pipe


def _inpaint_pipeline(model):
    """Load (or reuse) a masked-inpainting pipeline for `model`.

    Two different networks answer to "inpaint": one trained for it takes
    nine input channels (picture plus mask), while an ordinary SD 1.5
    checkpoint has four and can only be driven by latent blending
    (StableDiffusionInpaintPipelineLegacy). Loading the wrong class for the
    weights fails outright, so the UNet config decides.
    """
    import diffusers
    key = ("inpaint", model)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _ACTIVE["family"] = "inpaint"
            return cached
        _drop_other_families(key)
        family = _family(model)
        try:
            unet_config = diffusers.UNet2DConditionModel.load_config(
                model, subfolder="unet")
            in_channels = int(unet_config.get("in_channels") or 4)
        except Exception:
            in_channels = 4
        if in_channels < 9:
            if family == "sdxl":
                raise ValueError(
                    f"{model} is not an inpaint checkpoint; SDXL inpainting "
                    "needs a nine-channel UNet "
                    "(diffusers/stable-diffusion-xl-1.0-inpainting-0.1)")
            api = diffusers.StableDiffusionInpaintPipelineLegacy
        elif family == "sdxl":
            api = diffusers.StableDiffusionXLInpaintPipeline
        else:
            api = diffusers.StableDiffusionInpaintPipeline
        device, dtype = _device()
        print(f"[image] loading inpaint {model} as {api.__name__} on {device}",
              flush=True)
        kwargs = {"torch_dtype": dtype}
        if family != "sdxl":
            kwargs["safety_checker"] = None
        pipe = None
        last_error = None
        # The runwayml inpainting repo publishes fp32 weights as .bin and its
        # safetensors copy only as the fp16 variant, so the variant has to be
        # asked for by name; torch_dtype above still upcasts it on Pascal.
        for extra in ({"use_safetensors": True, "variant": "fp16"},
                      {"use_safetensors": True}, {}):
            try:
                pipe = api.from_pretrained(model, **dict(kwargs, **extra))
                break
            except Exception as exc:
                last_error = exc
                pipe = None
        if pipe is None:
            raise RuntimeError(
                f"could not load inpaint model {model}: {last_error}")
        # SD 1.5 inpaint in fp32 is ~4 GB resident on a card that also serves
        # Whisper, Ollama and the desktop.
        _place(pipe, family)
        try:
            pipe.enable_attention_slicing()
            pipe.enable_vae_slicing()
        except Exception:
            pass
        pipe.set_progress_bar_config(disable=True)
        _CACHE[key] = pipe
        _ACTIVE["family"] = "inpaint"
        _ACTIVE["model"] = model
        return pipe


def _diffedit_pipeline(model):
    """Load (or reuse) DiffEdit: edit a photograph without drawing a mask.

    DiffEdit encodes the picture against two descriptions and keeps the
    pixels the two agree on, so "remove the dog" only repaints where the dog
    actually is. It is latent-blend inpainting internally, which is why an
    ordinary SD 1.5 checkpoint is enough -- no extra weights to download.
    """
    import diffusers
    key = ("diffedit", model)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _ACTIVE["family"] = "diffedit"
            return cached
        _drop_other_families(key)
        device, dtype = _device()
        print(f"[image] loading DiffEdit on {model} ({device})", flush=True)
        pipe = diffusers.StableDiffusionDiffEditPipeline.from_pretrained(
            model, torch_dtype=dtype, safety_checker=None,
            use_safetensors=True)
        # DreamShaper 8 ships a DEIS scheduler, and DiffEdit's mask pass gives
        # the scheduler a single scalar timestep; DEIS then tries to iterate
        # it and dies with "iteration over a 0-d tensor". DDIM takes scalars
        # and is the scheduler the paper's inversion is defined on, so both
        # passes run on DDIM built from the checkpoint's own betas.
        pipe.scheduler = diffusers.DDIMScheduler.from_config(
            pipe.scheduler.config)
        # This checkpoint ships no inverse_scheduler at all, so invert()
        # otherwise died on None.set_timesteps. Build one from the same betas.
        inverse = getattr(pipe, "inverse_scheduler", None)
        inverse_config = (inverse.config if inverse is not None
                          else pipe.scheduler.config)
        pipe.inverse_scheduler = diffusers.DDIMScheduler.from_config(
            inverse_config)
        print(f"[image] DiffEdit scheduler {type(pipe.scheduler).__name__}",
              flush=True)
        _place(pipe, _family(model))
        try:
            pipe.enable_attention_slicing()
            pipe.enable_vae_slicing()
        except Exception:
            pass
        pipe.set_progress_bar_config(disable=True)
        _CACHE[key] = pipe
        _ACTIVE["family"] = "diffedit"
        _ACTIVE["model"] = model
        return pipe


def _img2img(model, image):
    """Load (or reuse) an img2img pipeline built from the txt2img one."""
    import diffusers
    family = _family(model)
    with _LOCK:
        _drop_other_families(family)
        cached = _CACHE.get(("img2img", family))
        if cached is not None:
            return cached, family
        base, _ = _pipeline(model)
        api = (diffusers.StableDiffusionXLImg2ImgPipeline
               if family == "sdxl" else diffusers.StableDiffusionImg2ImgPipeline)
        pipe = api(**base.components)
        # The new pipeline shares the UNet and text encoders with the
        # txt2img one, so it inherits that pipeline's placement. Deciding
        # again from free VRAM would be wrong here: a fully resident base
        # has already taken the card, which looks exactly like a shortage.
        # When it is offloading, the edit pipeline has to own the hooks
        # itself, and only one pipeline may own them: re-hooking shared
        # modules leaves the other one pointing at hooks that no longer
        # exist, so the txt2img entry is dropped.
        mode = getattr(base, "_adam_placement", "")
        if mode:
            _apply(pipe, mode)
            pipe._adam_placement = mode
            _CACHE.pop(family, None)
        _CACHE[("img2img", family)] = pipe
        return pipe, family


def _pose_pipeline(model, control_model):
    """Load (or reuse) SD 1.5 plus the OpenPose control net.

    Pose editing is the only route that can actually articulate a limb: the
    skeleton decides where the knee is, so the result is reproducible frame
    to frame instead of the model guessing at "walking". The control net is
    its own weights, so it loads alongside a plain SD 1.5 checkpoint rather
    than replacing it.
    """
    key = ("pose", model, control_model)
    import diffusers
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _ACTIVE["family"] = "pose"
            return cached
        _drop_other_families(key)
        device, dtype = _device()
        print(f"[image] loading pose control {control_model} on {device}",
              flush=True)
        control = diffusers.ControlNetModel.from_pretrained(
            control_model, torch_dtype=dtype)
        # Text-to-image, not img2img: with an init image the model reproduces
        # the source pose and ignores the skeleton (measured at strength 0.85,
        # 0.95 and control scale 1.35). Generated from the skeleton alone, the
        # same skeleton really does move the leg.
        pipe = diffusers.StableDiffusionControlNetPipeline \
            .from_pretrained(model, controlnet=control, torch_dtype=dtype,
                             safety_checker=None, use_safetensors=True)
        # SD 1.5 plus a control net in fp32 (this card is Pascal, so fp16 is
        # 64x slower) is roughly 6 GB before activations; Whisper and the
        # desktop already hold ~0.5 GB of the 8 GB.
        _place(pipe, "sd15")
        try:
            pipe.enable_attention_slicing()
            pipe.enable_vae_slicing()
        except Exception:
            pass
        pipe.set_progress_bar_config(disable=True)
        _CACHE[key] = pipe
        _ACTIVE["family"] = "pose"
        _ACTIVE["model"] = model
        return pipe


def _video_pipeline(model, adapter):
    """Load (or reuse) AnimateDiff as a video-to-video pipeline.

    Video-to-video is the right shape for "animate this picture": the first
    segment is the still repeated across the context window, and the second
    segment is the last generated frame repeated, so the motion continues
    from where the first one stopped instead of restarting from noise.
    """
    global VIDEO_OFFLOAD_MODE, VIDEO_ATTENTION_SLICE
    import diffusers
    key = ("video", model, adapter)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _ACTIVE["family"] = "video"
            return cached
        _drop_other_families(key)
        device, dtype = _device()
        print(f"[image] loading AnimateDiff {adapter} on {model} "
              f"({device})", flush=True)
        motion = diffusers.MotionAdapter.from_pretrained(
            adapter, torch_dtype=dtype)
        pipe = diffusers.AnimateDiffVideoToVideoPipeline.from_pretrained(
            model, motion_adapter=motion, torch_dtype=dtype,
            safety_checker=None, use_safetensors=True)
        # Loading from disk can take minutes on a cold cache, long enough
        # for a stray Ollama call to reload a model into VRAM. Evict again
        # right before measuring free memory so placement sees the card.
        _evict_ollama()
        try:
            free_vram = _torch().cuda.mem_get_info()[0]
        except Exception:
            free_vram = 0
        # AnimateDiff's fp32 UNet plus motion adapter is already ~5 GB, and
        # keeping a component resident for its whole forward pass peaked at
        # 7.4 GB on an 8 GB card before activations. Cards under 11 GB
        # cannot hold the whole pipeline. Prefer whole-component offload
        # (one component on the GPU at a time, much faster than streaming
        # every block) when the card has enough free memory; otherwise fall
        # back to sequential offload. A previous OOM retry pins OFFLOAD_MODE
        # so the retry starts at the placement that fit.
        try:
            total_vram = _torch().cuda.mem_get_info()[1]
        except Exception:
            total_vram = 0
        if device != "cuda":
            mode = "cpu"
            pipe.to(device)
        elif VIDEO_OFFLOAD_MODE in ("model", "sequential"):
            mode = VIDEO_OFFLOAD_MODE
            _apply(pipe, mode)
        elif total_vram and total_vram >= 11 * 1024 ** 3:
            mode = ""
            pipe.to(device)
        elif (free_vram / 1024 ** 3) >= VIDEO_MODEL_OFFLOAD_MIN_FREE_GB:
            mode = "model"
            _apply(pipe, mode)
        else:
            mode = "sequential"
            _apply(pipe, mode)
        print(f"[image] AnimateDiff placement: {OFFLOAD_LABEL.get(mode, mode)} "
              f"({free_vram / 1024 ** 3:.1f} GB free of "
              f"{total_vram / 1024 ** 3:.1f} GB)", flush=True)
        pipe._adam_placement = mode
        # AnimateDiffVideoToVideoPipeline has no enable_vae_slicing() /
        # enable_vae_tiling() helpers (calling them raised AttributeError,
        # which the old try block hid, so neither ran). Without VAE encode
        # slicing, 16 frames at 384 px need ~6.3 GB of activations just to
        # encode the starting still and OOM on an 8 GB card. Set the flags
        # the shared AutoencoderKL actually checks, and use max attention
        # slicing because fp32 SDPA on Pascal has no flash kernel.
        vae = getattr(pipe, "vae", None)
        if vae is not None:
            try:
                vae.use_slicing = True
                vae.use_tiling = True
            except Exception:
                pass
        try:
            pipe.enable_attention_slicing(VIDEO_ATTENTION_SLICE)
        except Exception:
            pass
        pipe.set_progress_bar_config(disable=True)
        _CACHE[key] = pipe
        _ACTIVE["family"] = "video"
        _ACTIVE["model"] = model
        return pipe


def _drop_cached_pipelines():
    """Forget cached pipelines and return their memory to the driver.

    A run that dies mid-forward leaves modules parked on the GPU and the
    pipeline object holding them; the next request would then start life
    already out of memory. Dropping the cache makes the retry reload.
    """
    with _LOCK:
        _CACHE.clear()
        _ACTIVE["family"] = None
    # The dropped objects can sit in reference cycles (an exception's
    # traceback points at the frame that holds the pipeline), and the
    # allocator cannot hand their blocks back until they are really gone.
    gc.collect()
    try:
        _torch().cuda.empty_cache()
    except Exception:
        pass


def _crossfade_frames(first, second, count):
    """Join two frame lists, blending the seam instead of cutting it.

    Drops `count` frames from the front of the second clip and blends them
    with the last `count` of the first, so the result is
    len(first) + len(second) - count frames with no duplicated pose.
    """
    from PIL import Image
    count = max(0, int(count or 0))
    first = list(first or [])
    second = list(second or [])
    if not first:
        return second
    if not second or count == 0:
        return first + second
    overlap = min(count, len(first), len(second))
    blended = []
    for i in range(overlap):
        alpha = (i + 1) / (overlap + 1)
        blended.append(Image.blend(
            first[-overlap + i].convert("RGB"),
            second[i].convert("RGB"), alpha))
    return first[:-overlap] + blended + second[overlap:]


def _encode_mp4(frames, fps, interpolate=1):
    """Encode PIL frames to an H.264 MP4 with ffmpeg.

    `interpolate` > 1 adds motion-compensated in-between frames with
    ffmpeg's minterpolate filter, smoothing an 8 fps clip to 16 or 24 fps
    without running the diffusion model again. It costs only CPU time.
    """
    import shutil
    import subprocess
    import tempfile
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to write the video")
    if not frames:
        raise RuntimeError("no frames were generated")
    fps = max(4, min(30, int(fps or 8)))
    try:
        interpolate = max(1, min(4, int(interpolate or 1)))
    except (TypeError, ValueError):
        interpolate = 1
    out_fps = fps * interpolate
    with tempfile.TemporaryDirectory(prefix="adam_video_") as tmp:
        for index, frame in enumerate(frames):
            frame.convert("RGB").save(
                os.path.join(tmp, f"frame_{index:05d}.png"))
        out_path = os.path.join(tmp, "out.mp4")
        command = [
            ffmpeg, "-y", "-loglevel", "error",
            "-framerate", str(fps),
            "-i", os.path.join(tmp, "frame_%05d.png"),
        ]
        if interpolate > 1:
            command += [
                "-vf", (f"minterpolate=fps={out_fps}:mi_mode=mci:"
                        "mc_mode=aobmc:vsbmc=1"),
            ]
        command += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            out_path,
        ]
        result = subprocess.run(command, capture_output=True, timeout=300)
        if result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", "replace")[-400:]
            raise RuntimeError(f"ffmpeg failed: {detail.strip()}")
        with open(out_path, "rb") as handle:
            return handle.read()


def _animate(request):
    """Animate a picture, continue it once, crossfade and return one MP4."""
    from PIL import Image
    torch = _torch()
    # Also called on OOM retries, so clear Ollama again before loading.
    _evict_ollama()
    prompt = str(request.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("a prompt is required")
    raw = request.get("image")
    if not raw:
        raise ValueError("/video needs a base64 image")

    width = max(256, min(768, int(request.get("width") or 512)))
    height = max(256, min(768, int(request.get("height") or 512)))
    width -= width % 8
    height -= height % 8
    if torch.cuda.is_available():
        try:
            free_vram = torch.cuda.mem_get_info()[0] / 1024 ** 3
        except Exception:
            free_vram = 0
        # 512 px with 16 frames needs over 6.5 GB of activations on top of
        # the fp32 UNet. On a card that reports less than 9 GB free, keep
        # the clip at 384 so the run finishes instead of dying on the last
        # step; the reply reports the size actually used.
        if free_vram < 9 and max(width, height) > 384:
            width = height = 384
    frames = max(8, min(16, int(request.get("frames") or 16)))
    fps = max(4, min(16, int(request.get("fps") or 8)))
    steps = max(2, min(20, int(request.get("steps") or 8)))
    guidance = max(1.0, min(5.0, float(request.get("guidance") or 1.8)))
    strength_one = max(0.5, min(1.0, float(
        request.get("strength") or 0.8)))
    strength_two = max(0.3, min(0.95, float(
        request.get("continue_strength") or 0.6)))
    try:
        segments = int(request.get("segments") or 2)
    except (TypeError, ValueError):
        segments = 2
    segments = max(1, min(4, segments))
    try:
        interpolate = max(1, min(4, int(
            request.get("interpolate") or 1)))
    except (TypeError, ValueError):
        interpolate = 1
    crossfade = max(0, min(frames // 2, int(
        request.get("crossfade") if request.get("crossfade") is not None else 4)))
    seed = request.get("seed")
    seed = int(seed) if seed not in (None, "") else int(time.time() * 1000) % (2**31)
    negative = str(request.get("negative_prompt") or "").strip()
    model = str(request.get("model") or "").strip() or DEFAULT_MODEL
    adapter = str(request.get("motion_adapter") or "").strip() \
        or DEFAULT_MOTION_ADAPTER

    source = _decode_image(raw)
    target = _fit_box(source.size, (width, height))
    if source.size != target:
        source = source.resize(target, Image.LANCZOS)

    device, _dtype = _device()
    pipe = _video_pipeline(model, adapter)
    started = time.time()

    _evict_ollama()

    def segment(init_frames, strength):
        # A CPU generator is valid for CUDA pipelines and still works when
        # the model is CPU-offloaded, which is the likely path on 8 GB.
        generator = torch.Generator(device="cpu").manual_seed(seed)
        result = pipe(
            video=[frame.convert("RGB") for frame in init_frames],
            # Without these the pipeline falls back to its own 512 default
            # and quietly ignores the size this request asked for.
            height=height,
            width=width,
            prompt=prompt,
            negative_prompt=negative or None,
            strength=strength,
            num_inference_steps=steps,
            guidance_scale=guidance,
            generator=generator,
        )
        return [frame.convert("RGB") for frame in result.frames[0]]

    all_frames = []
    for index in range(segments):
        init = ([source] * frames if index == 0
                else [all_frames[-1]] * frames)
        strength = strength_one if index == 0 else strength_two
        part = segment(init, strength)
        if not all_frames:
            all_frames = part
        elif part:
            all_frames = _crossfade_frames(all_frames, part, crossfade)

    video = _encode_mp4(all_frames, fps, interpolate=interpolate)
    out_fps = fps * interpolate
    seconds = round(time.time() - started, 2)
    _LAST_USE["at"] = time.time()
    print(f"[image] video {len(all_frames)} frames at {out_fps} fps "
          f"({segments} segment(s), {target[0]}x{target[1]}, "
          f"steps={steps}, interpolate={interpolate}) in {seconds}s",
          flush=True)
    return {
        "ok": True,
        "video": base64.b64encode(video).decode("ascii"),
        "format": "mp4",
        "width": target[0],
        "height": target[1],
        "frames": len(all_frames),
        "fps": out_fps,
        "source_fps": fps,
        "interpolate": interpolate,
        "segments": segments,
        "crossfade": crossfade,
        "model": model,
        "motion_adapter": adapter,
        "device": device,
        "seed": seed,
        "seconds": seconds,
    }


def _encode(image):
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=92, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _diffuse(request):
    """Shared body for /generate and /edit."""
    torch = _torch()
    prompt = str(request.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("a prompt is required")
    model = str(request.get("model") or "").strip() or DEFAULT_MODEL
    width = max(256, min(1536, int(request.get("width") or 512)))
    height = max(256, min(1536, int(request.get("height") or 512)))
    width -= width % 8
    height -= height % 8
    steps = max(1, min(80, int(request.get("steps") or 20)))
    guidance = float(request.get("guidance") or 7.5)
    seed = request.get("seed")
    seed = int(seed) if seed not in (None, "") else int(time.time() * 1000) % (2**31)
    negative = str(request.get("negative_prompt") or "").strip()

    device, _dtype = _device()
    generator = torch.Generator(device=device).manual_seed(seed)
    started = time.time()

    raw = request.get("image")
    used_model = model
    pose_name = str(request.get("pose") or "").strip().lower()
    if pose_name:
        if adam_pose is None:
            raise ValueError("pose editing needs adam_pose.py next to the "
                             "server")
        frame = int(request.get("frame") or 0)
        skeleton = adam_pose.render_pose(pose_name, frame, size=512)
        pose_model = str(request.get("pose_model") or DEFAULT_POSE_MODEL)
        control_model = str(request.get("control_model")
                            or DEFAULT_POSE_CONTROL)
        pipe = _pose_pipeline(pose_model, control_model)
        control_scale = max(0.3, min(2.0, float(
            request.get("control_scale") or 1.0)))
        used_model = f"{pose_model} + openpose"
        result = pipe(prompt=prompt, negative_prompt=negative or None,
                      image=skeleton, width=512, height=512,
                      num_inference_steps=steps, guidance_scale=guidance,
                      controlnet_conditioning_scale=control_scale,
                      generator=generator)
        _LAST_USE["at"] = time.time()
        picture = result.images[0]
        return {
            "ok": True,
            "image": _encode(picture),
            "format": "jpeg",
            "width": picture.size[0],
            "height": picture.size[1],
            "model": used_model,
            "device": device,
            "seed": seed,
            "pose": pose_name,
            "frame": frame,
            "seconds": round(time.time() - started, 2),
        }
    if raw:
        edit_model = str(request.get("edit_model") or "").strip()
        if not edit_model:
            edit_model = (DEFAULT_EDIT_MODEL
                          if _family(model) == "sd15" else model)
        family = _family(edit_model)
        # The reply should name the model that actually made the picture, not
        # the txt2img checkpoint the caller happened to leave in "model".
        used_model = edit_model
        source = _decode_image(raw)
        # InstructPix2Pix was trained at 512; plain img2img keeps the app's
        # larger edit size. Either way the source is fitted into the box
        # instead of being handed over at whatever resolution it arrived in.
        default_box = 512 if family == "instruct" else 768
        box = (max(256, min(1024, int(request.get("width") or default_box))),
               max(256, min(1024, int(request.get("height") or default_box))))
        target = _fit_box(source.size, box)
        if source.size != target:
            from PIL import Image as _Image
            print(f"[image] edit source {source.size} -> {target}", flush=True)
            source = source.resize(target, _Image.LANCZOS)
        if family == "instruct":
            pipe = _instruct(edit_model)
            image_guidance = max(0.5, min(4.0, float(
                request.get("image_guidance") or 1.5)))
            result = pipe(prompt=prompt, negative_prompt=negative or None,
                          image=source, num_inference_steps=steps,
                          guidance_scale=guidance,
                          image_guidance_scale=image_guidance,
                          generator=generator)
        else:
            pipe, _family_used = _img2img(edit_model, source)
            strength = max(0.05, min(0.95, float(
                request.get("strength") or 0.55)))
            result = pipe(prompt=prompt, negative_prompt=negative or None,
                          image=source, strength=strength,
                          num_inference_steps=steps, guidance_scale=guidance,
                          generator=generator)
    else:
        pipe, _family_used = _pipeline(model)
        result = pipe(prompt=prompt, negative_prompt=negative or None,
                      width=width, height=height,
                      num_inference_steps=steps, guidance_scale=guidance,
                      generator=generator)

    image = result.images[0]
    _LAST_USE["at"] = time.time()
    return {
        "ok": True,
        "image": _encode(image),
        "format": "jpeg",
        "width": image.size[0],
        "height": image.size[1],
        "model": used_model,
        "device": device,
        "seed": seed,
        "seconds": round(time.time() - started, 2),
    }


def _inpaint(request):
    """Repaint only what the mask covers, keeping the rest of the picture.

    This is the precise editor. An instruction model or a plain img2img pass
    re-renders the whole frame, which is why a face or a logo drifts along
    with the change; a mask says exactly which pixels are allowed to move.
    """
    torch = _torch()
    from PIL import Image
    prompt = str(request.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("a prompt is required")
    raw = request.get("image")
    mask_raw = request.get("mask")
    if not raw:
        raise ValueError("/inpaint needs a base64 image")
    if not mask_raw:
        raise ValueError("/inpaint needs a base64 mask (white = repaint)")
    model = str(request.get("inpaint_model") or request.get("model")
                or "").strip() or _default_inpaint_model()
    family = _family(model)
    box_default = 768 if family == "sdxl" else 512
    box = (max(256, min(1024, int(request.get("width") or box_default))),
           max(256, min(1024, int(request.get("height") or box_default))))
    steps = max(4, min(80, int(request.get("steps") or 30)))
    guidance = max(1.0, min(15.0, float(request.get("guidance") or 7.5)))
    # 1.0 means the masked pixels are rebuilt from noise; lower values keep
    # more of what was underneath, which is what "small fix" wants.
    strength = max(0.05, min(1.0, float(request.get("strength") or 0.9)))
    seed = request.get("seed")
    seed = int(seed) if seed not in (None, "") else int(time.time() * 1000) % (2**31)
    negative = str(request.get("negative_prompt") or "").strip()

    source = _decode_image(raw)
    mask = _decode_mask(mask_raw)
    target = _fit_box(source.size, box)
    if source.size != target:
        mask = mask.resize(target, Image.NEAREST)
        source = source.resize(target, Image.LANCZOS)
    elif mask.size != source.size:
        mask = mask.resize(source.size, Image.NEAREST)
    width_px, height_px = mask.size
    covered = mask.histogram()[255] / float(max(1, width_px * height_px))
    if covered <= 0:
        raise ValueError("the mask is empty: nothing would be repainted")

    device, _dtype = _device()
    generator = torch.Generator(device=device).manual_seed(seed)
    started = time.time()
    pipe = _inpaint_pipeline(model)
    call = {"prompt": prompt, "negative_prompt": negative or None,
            "image": source, "mask_image": mask, "strength": strength,
            "num_inference_steps": steps, "guidance_scale": guidance,
            "generator": generator}
    # height/width have to be spelled out: without them diffusers resizes the
    # picture to the UNet's own 512 and the caller's size is thrown away. The
    # legacy pipeline rejects both, so only pass them when they are taken.
    if _accepts(pipe, "width"):
        call.update(width=width_px, height=height_px)
    result = pipe(**call)
    picture = result.images[0]
    _LAST_USE["at"] = time.time()
    return {
        "ok": True,
        "image": _encode(picture),
        "format": "jpeg",
        "width": picture.size[0],
        "height": picture.size[1],
        "model": model,
        "pipeline": type(pipe).__name__,
        "device": device,
        "seed": seed,
        "strength": strength,
        "mask_ratio": round(covered, 3),
        "seconds": round(time.time() - started, 2),
    }


def _redraw(request):
    """DiffEdit: change the part of a picture one description names.

    No mask is drawn by hand. The picture is encoded against source_prompt
    (what is there now) and prompt (what should be there), and the pixels
    where the two disagree form the mask. mask_ratio in the reply says how
    much of the frame that turned out to be, so an edit that would repaint
    half the photograph is visible instead of silent.
    """
    torch = _torch()
    import numpy as np
    from PIL import Image
    prompt = str(request.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("a prompt is required")
    raw = request.get("image")
    if not raw:
        raise ValueError("/diffedit needs a base64 image")
    source_prompt = str(request.get("source_prompt") or "").strip()
    model = str(request.get("model") or "").strip() or DEFAULT_REDRAW_MODEL
    box = (max(256, min(1024, int(request.get("width") or 512))),
           max(256, min(1024, int(request.get("height") or 512))))
    steps = max(4, min(50, int(request.get("steps") or 20)))
    guidance = max(1.0, min(15.0, float(request.get("guidance") or 7.5)))
    inpaint_strength = max(0.3, min(1.0, float(
        request.get("strength") or 0.85)))
    # Each extra map is another full denoising pass, so on this card the
    # mask is built from a handful rather than the default ten.
    mask_maps = max(1, min(10, int(request.get("mask_maps") or 4)))
    mask_strength = max(0.2, min(1.0, float(
        request.get("mask_strength") or 0.5)))
    seed = request.get("seed")
    seed = int(seed) if seed not in (None, "") else int(time.time() * 1000) % (2**31)
    negative = str(request.get("negative_prompt") or "").strip()

    source = _decode_image(raw)
    target = _fit_box(source.size, box)
    if source.size != target:
        source = source.resize(target, Image.LANCZOS)

    device, _dtype = _device()
    generator = torch.Generator(device=device).manual_seed(seed)
    started = time.time()
    pipe = _diffedit_pipeline(model)
    mask = pipe.generate_mask(
        image=source, source_prompt=source_prompt, target_prompt=prompt,
        num_maps_per_mask=mask_maps, mask_encode_strength=mask_strength,
        num_inference_steps=steps, guidance_scale=guidance,
        generator=generator)
    mask_array = np.asarray(mask)
    mask_image = Image.fromarray(
        (np.clip(np.squeeze(mask_array), 0, 1) * 255).astype("uint8"))
    # generate_mask answers at latent resolution (one value per 8x8 block),
    # and the inpaint pipeline blends at pixel resolution.
    if mask_image.size != source.size:
        mask_image = mask_image.resize(source.size, Image.NEAREST)
    histogram = mask_image.histogram()
    covered = sum(histogram[128:]) / float(
        max(1, mask_image.size[0] * mask_image.size[1]))
    # DiffEdit's own painting pass blends against the source inverted into
    # one latent frame per step. That inversion needs a scheduler pairing
    # this checkpoint does not ship (its inverse_scheduler is missing entirely
    # and the DEIS one it does ship cannot take a scalar timestep), and with
    # DDIM bolted on the decoded latents came out saturated -- the masked area
    # went white. So DiffEdit keeps the job it is genuinely good at, deciding
    # where to edit, and the inpaint pipeline does the painting.
    mask_pipeline = type(pipe).__name__
    del pipe
    _drop_cached_pipelines()
    paint = _inpaint_pipeline(model)
    call = {"prompt": prompt, "negative_prompt": negative or None,
            "image": source, "mask_image": mask_image,
            "strength": inpaint_strength, "num_inference_steps": steps,
            "guidance_scale": guidance, "generator": generator}
    if _accepts(paint, "width"):
        call.update(width=source.size[0], height=source.size[1])
    result = paint(**call)
    picture = result.images[0]
    _LAST_USE["at"] = time.time()
    return {
        "ok": True,
        "image": _encode(picture),
        "format": "jpeg",
        "width": picture.size[0],
        "height": picture.size[1],
        "model": model,
        "pipeline": f"{mask_pipeline}+{type(paint).__name__}",
        "device": device,
        "seed": seed,
        "source_prompt": source_prompt,
        "inpaint_strength": inpaint_strength,
        "mask_maps": mask_maps,
        "mask_ratio": round(covered, 3),
        "seconds": round(time.time() - started, 2),
    }


def _fit_box(size, box):
    """Scale `size` to sit inside `box` without distorting the picture.

    An edit used to hand the img2img pipeline whatever resolution the source
    happened to be, because width/height were only applied to txt2img. At
    1024px and up SD 1.5 spends its attention on local texture, so the prompt
    barely steers the result; the caller's edit size (768 by default) is the
    range where it still does. Keeping the aspect ratio avoids the alternative
    of squashing a portrait into a square.
    """
    width, height = size
    box_w = max(64, int(box[0]))
    box_h = max(64, int(box[1]))
    scale = min(box_w / max(1, width), box_h / max(1, height))
    scaled_w = max(8, int(round(width * scale / 8)) * 8)
    scaled_h = max(8, int(round(height * scale / 8)) * 8)
    return scaled_w, scaled_h


def _decode_image(raw):
    from PIL import Image
    if isinstance(raw, str):
        data = base64.b64decode(raw.split(",")[-1])
    else:
        raise ValueError("image must be base64 text")
    return Image.open(io.BytesIO(data)).convert("RGB")


def _decode_mask(raw):
    """Mask as an L image, binarised: white (or opaque) means repaint."""
    from PIL import Image
    if not isinstance(raw, str):
        raise ValueError("mask must be base64 text")
    data = base64.b64decode(raw.split(",")[-1])
    with Image.open(io.BytesIO(data)) as mask:
        mask.load()
        if mask.mode in ("RGBA", "LA"):
            mask = mask.getchannel("A")
        else:
            mask = mask.convert("L")
        mask = mask.copy()
    return mask.point(lambda value: 255 if value > 127 else 0)


def _unload_idle():
    while UNLOAD_AFTER > 0:
        time.sleep(5)
        if not _CACHE:
            # A request that died mid-forward can leave the caching
            # allocator holding blocks that no pipeline uses any more.
            # Handing them back keeps a dead run from shrinking the card
            # for every edit that follows it.
            try:
                if _torch().cuda.memory_reserved() > 512 * 1024 ** 2:
                    gc.collect()
                    _torch().cuda.empty_cache()
            except Exception:
                pass
            continue
        if time.time() - _LAST_USE["at"] <= UNLOAD_AFTER:
            continue
        # A job in progress is not idleness, and clearing its pipeline used
        # to break the request that was still running.
        if not _INFLIGHT.acquire(blocking=False):
            continue
        try:
            with _LOCK:
                _CACHE.clear()
        finally:
            _INFLIGHT.release()
        try:
            _torch().cuda.empty_cache()
        except Exception:
            pass
        print("[image] idle, pipelines unloaded", flush=True)


# ---------------------------------------------------------------------------
# Memory optimizer (HoMo Memory, GPU edition)
# ---------------------------------------------------------------------------

def _meminfo_gb():
    """System RAM as (total, available, used) in gigabytes."""
    try:
        fields = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                fields[name] = int(rest.split()[0]) * 1024.0
        total = fields.get("MemTotal", 0.0)
        available = fields.get("MemAvailable") or fields.get("MemFree") or 0.0
        return (total / 1024 ** 3, available / 1024 ** 3,
                (total - available) / 1024 ** 3)
    except Exception:
        return (0.0, 0.0, 0.0)


def _gpu_memory():
    """VRAM as torch sees it, plus what its caching allocator is holding."""
    try:
        torch = _torch()
    except Exception as exc:
        return {"available": False, "reason": str(exc)}
    if not torch.cuda.is_available():
        return {"available": False, "reason": "no CUDA device"}
    try:
        free, total = torch.cuda.mem_get_info()
        name = torch.cuda.get_device_name(0)
        allocated = torch.cuda.memory_allocated()
        reserved = torch.cuda.memory_reserved()
    except Exception as exc:
        return {"available": False, "reason": str(exc)}
    return {
        "available": True,
        "name": name,
        "total_gb": round(total / 1024 ** 3, 2),
        "used_gb": round((total - free) / 1024 ** 3, 2),
        "free_gb": round(free / 1024 ** 3, 2),
        "torch_allocated_gb": round(allocated / 1024 ** 3, 2),
        "torch_reserved_gb": round(reserved / 1024 ** 3, 2),
    }


def _free_vram_gb():
    try:
        free, _total = _torch().cuda.mem_get_info()
        return free / 1024 ** 3
    except Exception:
        return None


def _job_running():
    """True while an image job holds the card (an OOM retry included)."""
    if _INFLIGHT.acquire(blocking=False):
        _INFLIGHT.release()
        return False
    return True


def _rss_mb():
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    return 0.0


def _empty_cuda_cache():
    try:
        torch = _torch()
        torch.cuda.empty_cache()
        try:
            torch.cuda.ipc_collect()
        except Exception:
            pass
    except Exception:
        pass


def _top_processes(limit=7):
    """The heaviest processes by resident memory, for the page's table."""
    rows = []
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            name = ""
            rss = 0.0
            try:
                with open(f"/proc/{pid}/status", "r", encoding="utf-8",
                          errors="replace") as handle:
                    for line in handle:
                        if line.startswith("Name:"):
                            name = line.split(":", 1)[1].strip()
                        elif line.startswith("VmRSS:"):
                            rss = int(line.split()[1]) * 1024.0
            except Exception:
                continue
            if rss <= 0:
                continue
            rows.append({"pid": pid, "name": name or "unknown",
                         "rss_mb": round(rss / 1024 ** 2, 1),
                         "self": pid == os.getpid()})
    except Exception:
        return []
    rows.sort(key=lambda row: row["rss_mb"], reverse=True)
    return rows[:max(1, int(limit))]


def memory_snapshot():
    """Everything the memory page needs to draw the card and this process."""
    total, available, used = _meminfo_gb()
    return {
        "ok": True,
        "at": time.time(),
        "host": os.uname().nodename,
        "memory": {
            "total_gb": round(total, 2),
            "used_gb": round(used, 2),
            "available_gb": round(available, 2),
            "percent_used": round(used / total * 100, 1) if total else 0.0,
        },
        "gpu": _gpu_memory(),
        "process": {"pid": os.getpid(), "rss_mb": _rss_mb()},
        "pipelines": sorted(str(key) for key in _CACHE),
        "active": _ACTIVE.get("model"),
        "busy": _job_running(),
        "top_processes": _top_processes(),
    }


def memory_optimize(unload_models=True):
    """Release idle GPU pipelines, cached VRAM and dead heap pages.

    A job in progress is never disturbed: `_INFLIGHT` is only taken when it
    is free, exactly like the idle unloader, so a cleanup request can never
    pull a pipeline out from under a render that is still running.
    """
    global OFFLOAD_MODE, VIDEO_OFFLOAD_MODE, VIDEO_ATTENTION_SLICE
    before = memory_snapshot()
    resident = sorted(str(key) for key in _CACHE)
    actions = []
    released = []
    vram_returned = None
    busy = bool(before["busy"])
    if not busy and (OFFLOAD_MODE or VIDEO_OFFLOAD_MODE
                     or VIDEO_ATTENTION_SLICE != "auto"):
        # The last job streamed from system RAM because the card was full;
        # with the pipelines released the next one can use the card fully.
        OFFLOAD_MODE = ""
        VIDEO_OFFLOAD_MODE = ""
        VIDEO_ATTENTION_SLICE = "auto"
        actions.append({"id": "offload", "ok": True, "changed": True,
                        "label": "CPU offload",
                        "detail": "Cleared the offload escalation, so the "
                                  "next image request uses the GPU fully."})

    if not resident:
        actions.append({"id": "gpu_model", "ok": True, "changed": False,
                        "label": "GPU pipelines",
                        "detail": "No GPU pipeline was resident."})
    elif busy:
        actions.append({"id": "gpu_model", "ok": True, "changed": False,
                        "label": "GPU pipelines",
                        "detail": "An image job is running, so the pipelines "
                                  "were left alone. Try again when it "
                                  "finishes."})
    elif not unload_models:
        actions.append({"id": "gpu_model", "ok": True, "changed": False,
                        "label": "GPU pipelines",
                        "detail": "Keeping the resident pipelines."})
    elif not _INFLIGHT.acquire(blocking=False):
        # A job started between the snapshot and here.
        busy = True
        actions.append({"id": "gpu_model", "ok": True, "changed": False,
                        "label": "GPU pipelines",
                        "detail": "An image job started just now, so the "
                                  "pipelines were left alone."})
    else:
        free_before = _free_vram_gb()
        try:
            with _LOCK:
                released = sorted(str(key) for key in _CACHE)
                _CACHE.clear()
                _ACTIVE["family"] = None
                _ACTIVE["model"] = None
            _empty_cuda_cache()
        finally:
            _INFLIGHT.release()
        free_after = _free_vram_gb()
        if free_before is not None and free_after is not None:
            vram_returned = max(0.0, free_after - free_before)
        freed = (f" and handed {vram_returned:.2f} GB of VRAM back to the "
                 f"driver" if vram_returned and vram_returned > 0.01 else "")
        actions.append({"id": "gpu_model", "ok": True, "changed": True,
                        "label": "GPU pipelines",
                        "released": released,
                        "detail": "Released the idle pipeline(s) "
                                  f"({', '.join(released)}){freed}. The next "
                                  "image request reloads them."})

    # Whatever happened to the pipelines, the caching allocator may still be
    # holding blocks the driver could reuse for another process. Emptying it
    # mid-job only makes the running render slower, so that is skipped.
    cache_before = None if busy else _free_vram_gb()
    if not busy:
        _empty_cuda_cache()
    cache_after = _free_vram_gb()
    if busy:
        cache_changed = False
        cache_note = "Left alone while an image job is running."
    elif cache_before is None or cache_after is None:
        cache_note = "VRAM could not be measured on this box."
        cache_changed = False
    else:
        extra = max(0.0, cache_after - cache_before)
        cache_changed = extra > 0.01
        cache_note = (f"Returned {extra:.2f} GB of cached VRAM to the driver."
                      if cache_changed
                      else "The CUDA cache had nothing left to hand back.")
    actions.append({"id": "gpu_cache", "ok": True, "changed": cache_changed,
                    "label": "CUDA cache", "detail": cache_note})

    collected = 0
    try:
        import gc
        collected = gc.collect()
    except Exception:
        pass
    trimmed = False
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        trimmed = True
    except Exception:
        pass
    actions.append({"id": "ram", "ok": True, "changed": False,
                    "label": "Python heap",
                    "detail": f"Collected {collected} unused objects"
                              + (" and returned freed heap pages to the OS."
                                 if trimmed else ".")})

    after = memory_snapshot()
    gpu = after.get("gpu") or {}
    free_now = gpu.get("free_gb")
    if released:
        summary = ("Released the idle GPU pipeline(s) "
                   f"({', '.join(released)})"
                   + (f" and reclaimed {vram_returned:.2f} GB of VRAM"
                      if vram_returned and vram_returned > 0.01 else "")
                   + ". The next image request reloads them.")
    elif busy and gpu.get("available"):
        summary = ("An image job is running, so nothing was released; the "
                   "pipelines are still loaded. "
                   f"{free_now} GB of VRAM is free while it works.")
    elif cache_changed and free_now is not None:
        summary = ("The CUDA cache was returned to the driver. "
                   f"{free_now} GB of VRAM is free now.")
    elif gpu.get("available"):
        summary = ("Nothing was holding the card: no pipeline was resident, "
                   f"so {free_now} GB of VRAM stays free.")
    else:
        summary = "Nothing was holding the GPU."
    print(f"[image] memory optimize: {summary}", flush=True)
    return {"ok": True, "at": after["at"], "summary": summary,
            "before": before, "after": after, "actions": actions}


class Handler(BaseHTTPRequestHandler):
    server_version = "AdamImage/1.0"

    def log_message(self, fmt, *args):        # keep the console readable
        print("[image] %s" % (fmt % args), flush=True)

    def _retry_oom(self, work, request):
        """Run the job; if the card runs short, stream from RAM and retry.

        A pipeline left resident by an earlier edit, or Ollama not yet done
        releasing its model, can leave the 8 GB card a few megabytes short,
        and the run then dies on the last allocation instead of finishing
        slower. The retry is identical work with CPU offload forced on.
        """
        global OFFLOAD_MODE, VIDEO_OFFLOAD_MODE, VIDEO_ATTENTION_SLICE
        is_video = work is _animate
        video_previous = ""
        try:
            return work(request)
        except Exception as exc:
            if "out of memory" not in str(exc).lower():
                raise
            # Remember where the failed video pipeline was placed before
            # the cache is dropped; the image and video modes are separate
            # so a video retry never forces every later image job to stream.
            if is_video:
                with _LOCK:
                    for key, cached in _CACHE.items():
                        if isinstance(key, tuple) and key[:1] == ("video",):
                            video_previous = getattr(
                                cached, "_adam_placement", "")
                            break
        # The except block has ended, so Python dropped the exception and
        # its traceback. Only now can the failed pipeline's tensors really
        # be collected; clearing frames while still inside except kept the
        # pipeline on the card and made the retry load into 2 GB of VRAM.
        print("[image] out of memory; retrying with more CPU offload",
              flush=True)
        _drop_cached_pipelines()
        try:
            free_after_drop = _free_vram_gb()
            if free_after_drop is not None:
                print(f"[image] after OOM cleanup: {free_after_drop:.1f} GB "
                      "VRAM free", flush=True)
        except Exception:
            pass
        # Escalate one rung: a fully resident pipeline that OOMed gets
        # model offload, one that still does not fit streams block by
        # block. Sequential is the bottom rung; below it the card has no
        # room for even a single block.
        if is_video:
            if video_previous in ("model", "sequential"):
                VIDEO_OFFLOAD_MODE = "sequential"
                VIDEO_ATTENTION_SLICE = "max"
            else:
                VIDEO_OFFLOAD_MODE = "model"
            retry_mode = (f"{VIDEO_OFFLOAD_MODE} "
                          f"(attention slice {VIDEO_ATTENTION_SLICE})")
        else:
            OFFLOAD_MODE = ("sequential"
                            if OFFLOAD_MODE in ("model", "sequential")
                            else "model")
            retry_mode = OFFLOAD_MODE
        print(f"[image] retrying with {retry_mode} CPU offload", flush=True)
        time.sleep(1.5)
        return work(request)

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
        return self.headers.get("X-Image-Token", "") == TOKEN

    def do_GET(self):
        path = self.path.split("?")[0]
        if path not in ("/health", "/memory"):
            return self._reply(404, {"ok": False, "error": "not found"})
        if not self._allowed():
            return self._reply(401, {"ok": False, "error": "bad token"})
        if path == "/memory":
            return self._reply(200, memory_snapshot())
        return self._reply(200, {
            "ok": True,
            "models": sorted(str(k) for k in _CACHE),
            "active": _ACTIVE.get("model"),
            "inpaint_model": _default_inpaint_model(),
            "token_required": bool(TOKEN),
        })

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in ("/generate", "/edit", "/pose", "/video",
                        "/inpaint", "/diffedit", "/memory"):
            return self._reply(404, {"ok": False, "error": "not found"})
        if not self._allowed():
            return self._reply(401, {"ok": False, "error": "bad token"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            request = json.loads(self.rfile.read(length) or b"{}")
            if path == "/edit" and not request.get("image"):
                raise ValueError("/edit needs a base64 image")
            if path == "/pose" and not request.get("pose"):
                raise ValueError("/pose needs a pose name")
            if path == "/video" and not request.get("image"):
                raise ValueError("/video needs a base64 image")
            if path == "/inpaint" and not request.get("mask"):
                raise ValueError("/inpaint needs a base64 mask (white = "
                                 "repaint)")
            if path == "/diffedit" and not request.get("image"):
                raise ValueError("/diffedit needs a base64 image")
            if path == "/memory":
                return self._reply(200, memory_optimize(
                    bool(request.get("unload_models", True))))
            # Image work has priority over everything else on this card:
            # hold the lease for the whole load-and-generate, and clear
            # Ollama out of VRAM before the pipeline allocates.
            work = {"/video": _animate, "/inpaint": _inpaint,
                    "/diffedit": _redraw}.get(path, _diffuse)
            with _INFLIGHT:
                if LEASE is not None:
                    with LEASE.hold("image"):
                        _evict_ollama()
                        return self._reply(200, self._retry_oom(work, request))
                return self._reply(200, self._retry_oom(work, request))
        except Exception as exc:                      # keep serving after errors
            print(f"[image] {path} failed: {exc}", flush=True)
            traceback.print_exc()
            # Same as the OOM retry: the traceback would otherwise pin the
            # pipeline's weights on the card after the request is over.
            traceback.clear_frames(exc.__traceback__)
            if path in ("/video", "/inpaint", "/diffedit"):
                _drop_cached_pipelines()
            else:
                try:
                    _torch().cuda.empty_cache()
                except Exception:
                    pass
            return self._reply(500, {"ok": False, "error": str(exc)})


def main():
    global TOKEN, UNLOAD_AFTER, EVICT_OLLAMA, LEASE
    parser = argparse.ArgumentParser(description="DreamShaper image API")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8077)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--edit-model", default=DEFAULT_EDIT_MODEL)
    parser.add_argument("--token", default=os.environ.get("ADAM_IMAGE_TOKEN", ""))
    parser.add_argument("--unload-after", type=float, default=0.0,
                        help="seconds of idleness before dropping the model")
    parser.add_argument("--evict-ollama", default="",
                        help="Ollama base URL whose models are unloaded before "
                             "each image job (e.g. http://127.0.0.1:11434)")
    parser.add_argument("--gpu-lock", default=LEASE_PATH,
                        help="lease file shared with the Whisper service; the "
                             "image job holds it exclusively while it runs")
    args = parser.parse_args()
    TOKEN = str(args.token or "")
    UNLOAD_AFTER = max(0.0, args.unload_after)
    EVICT_OLLAMA = str(args.evict_ollama or "")
    if GpuLease is not None:
        LEASE = GpuLease(args.gpu_lock)
    if args.unload_after > 0:
        threading.Thread(target=_unload_idle, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[image] serving on {args.host}:{args.port} "
          f"(token {'on' if TOKEN else 'off'})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("[image] stopping", flush=True)


if __name__ == "__main__":
    main()
