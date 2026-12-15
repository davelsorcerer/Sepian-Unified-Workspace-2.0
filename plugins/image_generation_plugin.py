#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""image_generation_plugin.py - let Adam create and edit pictures.

Commands:
    generate        -> free Pollinations text-to-image (no account needed)
    local_generate  -> local Stable Diffusion 1.5 text-to-image
    local_edit      -> local instruction edit (InstructPix2Pix), applying a
                       requested change to an attached image or a local/URL
                       source image
    local_inpaint   -> masked inpaint: repaint only the area a mask covers
                       and leave every other pixel of the picture alone
    local_redraw    -> text-driven edit (DiffEdit): two descriptions of the
                       picture mark the region, so no mask has to be drawn
    local_pose      -> one frame of a pose cycle (walk/wave/jump) generated
                       with ControlNet OpenPose, so limbs really move

The hosted path uses Pollinations' free public endpoint. If that endpoint
fails, `generate` falls back to local DreamShaper 8 instead of returning an
error. Local generation uses DreamShaper 8 (an SD 1.5 fine-tune); local editing uses
InstructPix2Pix, an instruction-following model that takes the source picture
in as extra UNet channels, so "raise his arm" or "add a hat" is an operation
it can actually perform rather than a style hint on top of img2img. Both are
loaded lazily, and only one model is resident at a time. There is deliberately
no paid image-editing provider here.

Photographs get two stronger editors. `local_inpaint` repaints inside a mask
that the caller supplies, so only those pixels move; `local_redraw` uses
DiffEdit, which derives the mask from what the picture shows now versus what
it should show, so "remove the dog" repaints the dog's pixels instead of the
whole frame. Both run on the model box like the other local commands.

The plugin never writes an API token to plugin_config.json. The optional
Pollinations token is read only from the environment variable named by
`api_key_env`; it is not needed for the free endpoint.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

try:
    import requests
except Exception:                                    # pragma: no cover
    requests = None

try:
    from PIL import Image
except Exception:                                    # pragma: no cover
    Image = None

try:
    from sepian_plugin import SepianPlugin
except Exception:                                    # pragma: no cover
    SepianPlugin = object

try:
    from local_image_backend import (
        DEFAULT_LOCAL_EDIT_GUIDANCE,
        DEFAULT_LOCAL_EDIT_HEIGHT,
        DEFAULT_LOCAL_EDIT_IMAGE_GUIDANCE,
        DEFAULT_LOCAL_EDIT_MODEL,
        DEFAULT_LOCAL_EDIT_STEPS,
        DEFAULT_LOCAL_EDIT_STRENGTH,
        DEFAULT_LOCAL_EDIT_WIDTH,
        DEFAULT_LOCAL_GUIDANCE,
        DEFAULT_LOCAL_HEIGHT,
        DEFAULT_LOCAL_MODEL,
        DEFAULT_LOCAL_STEPS,
        DEFAULT_LOCAL_STRENGTH,
        DEFAULT_LOCAL_WIDTH,
        MAX_LOCAL_DIMENSION,
        MIN_LOCAL_DIMENSION,
        LocalStableDiffusionBackend,
    )
except Exception:                                    # pragma: no cover
    DEFAULT_LOCAL_MODEL = "Lykon/dreamshaper-8"
    DEFAULT_LOCAL_EDIT_MODEL = "timbrooks/instruct-pix2pix"
    DEFAULT_LOCAL_WIDTH = 384
    DEFAULT_LOCAL_HEIGHT = 384
    DEFAULT_LOCAL_STEPS = 20
    DEFAULT_LOCAL_GUIDANCE = 7.5
    DEFAULT_LOCAL_STRENGTH = 0.62
    DEFAULT_LOCAL_EDIT_WIDTH = 512
    DEFAULT_LOCAL_EDIT_HEIGHT = 512
    DEFAULT_LOCAL_EDIT_STEPS = 30
    DEFAULT_LOCAL_EDIT_GUIDANCE = 7.0
    DEFAULT_LOCAL_EDIT_STRENGTH = 0.55
    DEFAULT_LOCAL_EDIT_IMAGE_GUIDANCE = 1.5
    MIN_LOCAL_DIMENSION = 256
    MAX_LOCAL_DIMENSION = 768
    LocalStableDiffusionBackend = None


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_NAME = "ImageGenerationPlugin"
DEFAULT_BASE_URL = "https://image.pollinations.ai/prompt"
DEFAULT_OUTPUT_DIR = "generated_images"
MAX_PROMPT_CHARS = 1000
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_SOURCE_BYTES = 12 * 1024 * 1024
MAX_SOURCE_DIMENSION = 1536
MIN_DIMENSION = 256
MAX_DIMENSION = 1536


def _align_dimension(value: Any, default: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        number = default
    number = max(MIN_DIMENSION, min(MAX_DIMENSION, number))
    # Pollinations works best with multiples of 16; keep the request inside
    # the documented range even if a model emits an odd number.
    return max(MIN_DIMENSION, (number // 16) * 16)


def _align_local_dimension(value: Any, default: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        number = default
    number = max(MIN_LOCAL_DIMENSION, min(MAX_LOCAL_DIMENSION, number))
    return max(MIN_LOCAL_DIMENSION, (number // 8) * 8)


def _int_clamped(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _float_clamped(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _seed(value: Any = None) -> int:
    if value is not None and value != "":
        try:
            return max(0, min(2**31 - 1, int(value)))
        except (TypeError, ValueError):
            pass
    return secrets.randbelow(2**31)


def _slug(prompt: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-",
                     prompt.lower().encode("ascii", "ignore").decode("ascii"))
    cleaned = cleaned.strip("-")[:48]
    return cleaned or "image"


class ImageGenerationPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Free hosted text-to-image plus local SD 1.5 generate and SDXL edit."""

    def __init__(self):
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config: Dict[str, Any] = {}
        self.status_callback = None
        # Bound by the host app so a render can park the Supervisor and the
        # responsibilities timer for its duration (see _pause_background).
        self._app = None
        # Last failure from the remote diffusers box, so a fallback error can
        # say why the service did not answer instead of only naming diffusers.
        self._last_remote_error = ""
        # Kept as an instance attribute so tests can point output elsewhere.
        self.base_dir = BASE_DIR
        self.local_backend = (
            LocalStableDiffusionBackend(lambda: self.config)
            if LocalStableDiffusionBackend is not None else None
        )

    def get_description(self) -> str:
        return ("Generate a picture from text using the free Pollinations "
                "endpoint, or run local Stable Diffusion: DreamShaper 8 for "
                "text-to-image, and an InstructPix2Pix model for edits, which "
                "applies an instruction such as 'raise his arm' to the "
                "picture. For photographs there is masked inpainting "
                "(local_inpaint, only the masked area changes) and DiffEdit "
                "(local_redraw, the region is found from two descriptions of "
                "the picture). 'animate' sends a picture to the model box, where "
                "AnimateDiff turns it into a clip, continues it once from the "
                "last frame and returns one stitched MP4. Saves under "
                "generated_images/ and shows images in chat.")

    def get_commands(self) -> List[str]:
        return ["generate", "local_generate", "local_edit", "local_inpaint",
                "local_redraw", "local_pose", "animate"]

    def set_app(self, app) -> None:
        self._app = app

    def _pause_background(self) -> None:
        """Park background model work while the model box renders.

        The image service shares its card with Ollama. A Supervisor whisper
        or an hourly reminder that reloads a model mid-render is what made
        earlier clips fail with CUDA out-of-memory, so the app is asked to
        hold both until its Generation over button is pressed.
        """
        app = self._app
        begin = getattr(app, "begin_generation", None) if app is not None else None
        if callable(begin):
            try:
                begin("image")
            except Exception as exc:
                print(f"[ImageGeneration] could not pause background work: "
                      f"{exc}", flush=True)

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "base_url": DEFAULT_BASE_URL,
            "model": "flux",
            "width": 1024,
            "height": 1024,
            "timeout_seconds": 120,
            "output_dir": DEFAULT_OUTPUT_DIR,
            "api_key_env": "POLLINATIONS_API_KEY",
            "local_model": DEFAULT_LOCAL_MODEL,
            "local_width": DEFAULT_LOCAL_WIDTH,
            "local_height": DEFAULT_LOCAL_HEIGHT,
            "local_steps": DEFAULT_LOCAL_STEPS,
            "local_guidance": DEFAULT_LOCAL_GUIDANCE,
            "local_strength": DEFAULT_LOCAL_STRENGTH,
            "local_edit_model": DEFAULT_LOCAL_EDIT_MODEL,
            "local_edit_family": "sd15-instruct",
            "local_edit_width": DEFAULT_LOCAL_EDIT_WIDTH,
            "local_edit_height": DEFAULT_LOCAL_EDIT_HEIGHT,
            "local_edit_steps": DEFAULT_LOCAL_EDIT_STEPS,
            "local_edit_guidance": DEFAULT_LOCAL_EDIT_GUIDANCE,
            "local_edit_strength": DEFAULT_LOCAL_EDIT_STRENGTH,
            "local_edit_image_guidance": DEFAULT_LOCAL_EDIT_IMAGE_GUIDANCE,
            "local_edit_cpu_offload": True,
            # Masked inpainting. An empty model lets the model box pick: its
            # nine-channel inpaint checkpoint when that is already downloaded,
            # otherwise latent blending on the ordinary SD 1.5 one.
            "local_inpaint_model": "",
            "local_inpaint_width": 512,
            "local_inpaint_height": 512,
            "local_inpaint_steps": 30,
            "local_inpaint_guidance": 7.5,
            "local_inpaint_strength": 0.9,
            # DiffEdit finds the region from two descriptions; mask_maps is
            # how many denoising passes build that mask (fewer = faster).
            "local_redraw_model": "",
            "local_redraw_width": 512,
            "local_redraw_height": 512,
            "local_redraw_steps": 20,
            "local_redraw_guidance": 7.5,
            "local_redraw_strength": 0.85,
            "local_redraw_mask_maps": 4,
            "local_pose_steps": DEFAULT_LOCAL_EDIT_STEPS,
            "local_pose_control_scale": 1.0,
            # Address of adam_image_server.py on the model box. When set, the
            # local commands use that machine's diffusers instead of loading
            # weights here (this app has none).
            "remote_url": "",
            "remote_timeout_seconds": 900,
            "video_timeout_seconds": 2400,
            "remote_token_env": "ADAM_IMAGE_TOKEN",
        }

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = (command or "").strip().lower()
        if cmd in ("generate", "draw", "create", "generate_image"):
            mode = "hosted_generate"
        elif cmd in ("local_generate", "local_draw", "local_create"):
            mode = "local_generate"
        elif cmd in ("local_edit", "local_img2img", "local_image_edit"):
            mode = "local_edit"
        elif cmd in ("local_inpaint", "inpaint", "masked_edit"):
            mode = "local_inpaint"
        elif cmd in ("local_redraw", "local_diffedit", "local_text_edit",
                     "text_edit", "redraw"):
            mode = "local_redraw"
        elif cmd in ("local_pose", "pose_frame", "local_pose_frame"):
            mode = "local_pose"
        elif cmd in ("animate", "animate_image", "video", "animate_picture"):
            mode = "video"
        else:
            return {
                "ok": False,
                "error": f"unknown command: {command!r}",
                "commands": self.get_commands(),
            }

        args = args if isinstance(args, dict) else {}
        prompt = str(args.get("prompt") or args.get("text")
                     or args.get("description") or "").strip()
        if not prompt:
            return {
                "ok": False,
                "error": "a prompt is required, e.g. "
                         '{"prompt": "a red fox in a snowy forest"}',
            }
        if len(prompt) > MAX_PROMPT_CHARS:
            prompt = prompt[:MAX_PROMPT_CHARS].rstrip()

        cfg = self.config or {}
        if mode == "hosted_generate":
            result = self._hosted_generate(prompt, args, cfg)
            if result.get("ok") or self.local_backend is None:
                return result
            hosted_error = str(
                result.get("error") or "hosted image request failed")
            print(
                "[ImageGeneration] hosted generation failed; falling back "
                f"to local DreamShaper: {hosted_error}",
                flush=True,
            )
            fallback = self._local_generate(prompt, args, cfg)
            fallback["hosted_error"] = hosted_error
            if fallback.get("ok"):
                fallback["provider"] = "local-sd15-fallback"
                fallback["caption"] = (
                    "Generated image (local SD 1.5; hosted Pollinations "
                    f"unavailable): {prompt}"
                )
                fallback["note"] = (
                    "Pollinations was unavailable; generated locally with "
                    "DreamShaper 8 instead."
                )
            return fallback
        if mode == "local_generate":
            return self._local_generate(prompt, args, cfg)
        if mode == "local_inpaint":
            return self._local_inpaint(prompt, args, cfg)
        if mode == "local_redraw":
            return self._local_redraw(prompt, args, cfg)
        if mode == "local_pose":
            return self._local_pose(prompt, args, cfg)
        if mode == "video":
            return self._remote_video(prompt, args, cfg)
        return self._local_edit(prompt, args, cfg)

    # ---- pose-driven frames (ControlNet OpenPose) ---------------------

    def _local_pose(self, prompt: str, args: Dict[str, Any],
                    cfg: Dict[str, Any]) -> Dict[str, Any]:
        """One frame of a pose cycle, generated from a skeleton.

        Instruction editing cannot move a limb reliably; a ControlNet pose
        can, because the knee goes where the skeleton puts it. Frames are
        generated (not edited), so keep the prompt describing the character
        and let ``pose``/``frame`` carry the movement.
        """
        self._pause_background()
        remote = self._remote_url(cfg)
        if not remote:
            return {"ok": False,
                    "error": "pose frames need the model box: set remote_url "
                             "to http://<model-box>:8077"}
        pose = str(args.get("pose") or "walk").strip().lower()
        known = self._known_poses()
        if known and pose not in known:
            return {"ok": False,
                    "error": f"unknown pose {pose!r}; choose one of "
                             f"{', '.join(known)}"}
        try:
            frame = int(args.get("frame") or 0)
        except (TypeError, ValueError):
            frame = 0
        steps = _int_clamped(args.get("steps") or cfg.get("local_pose_steps"),
                             DEFAULT_LOCAL_EDIT_STEPS, 4, 50)
        guidance = _float_clamped(
            args.get("guidance") or cfg.get("local_edit_guidance"),
            DEFAULT_LOCAL_EDIT_GUIDANCE, 1.0, 15.0)
        control_scale = _float_clamped(
            args.get("control_scale") or cfg.get("local_pose_control_scale"),
            1.0, 0.3, 2.0)
        seed = _seed(args.get("seed"))
        negative = str(args.get("negative_prompt") or "").strip()[:500]

        payload = {"prompt": prompt, "negative_prompt": negative,
                   "pose": pose, "frame": frame, "steps": steps,
                   "guidance": guidance, "control_scale": control_scale,
                   "seed": seed}
        if known:
            payload["pose_count"] = len(known)
        try:
            reply = self._remote_post("/pose", payload, cfg)
        except Exception as e:
            return {"ok": False,
                    "error": f"pose frame failed: {e}"}
        return self._remote_result(
            reply, prompt, seed, remote, "remote-openpose",
            f"Pose frame ({pose} {frame}): {prompt}", edited=False)

    @staticmethod
    def _known_poses() -> List[str]:
        """Pose names the server knows, when adam_pose is importable here."""
        try:
            import adam_pose
            return list(adam_pose.pose_names())
        except Exception:
            return []

    # ---- free hosted generation ---------------------------------------

    def _hosted_generate(self, prompt: str, args: Dict[str, Any],
                         cfg: Dict[str, Any]) -> Dict[str, Any]:
        width = _align_dimension(args.get("width"), int(cfg.get("width", 1024)))
        height = _align_dimension(args.get("height"), int(cfg.get("height", 1024)))
        seed = _seed(args.get("seed"))
        model = str(args.get("model") or cfg.get("model") or "flux").strip()
        timeout = cfg.get("timeout_seconds", 120)
        try:
            timeout = max(15, min(300, int(timeout)))
        except (TypeError, ValueError):
            timeout = 120

        url = self._build_url(prompt)
        headers = {
            "User-Agent": "Sepian-ImageGeneration/1.0 (local assistant)",
            "Accept": "image/*",
        }
        key = self._api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"

        params = {
            "width": width,
            "height": height,
            "seed": seed,
            "nologo": "true",
            "model": model,
        }

        try:
            data, content_type, model_used = self._download(
                url, params, headers, timeout)
        except Exception as e:
            return {"ok": False, "error": f"image request failed: {e}"}

        try:
            fmt, actual_w, actual_h = self._validate_image(data, content_type)
        except Exception as e:
            return {"ok": False, "error": f"image response was not valid: {e}"}

        try:
            image_path, relative_path = self._save_image(
                data, fmt, prompt, seed)
        except Exception as e:
            return {"ok": False, "error": f"could not save image: {e}"}

        return {
            "ok": True,
            "prompt": prompt,
            "path": relative_path,
            "image_path": image_path,
            "width": actual_w or width,
            "height": actual_h or height,
            "model": model,
            "model_used": model_used or model,
            "seed": seed,
            "provider": "pollinations",
            "edited": False,
            "show_to_model": True,
            "image_kind": "generated_image",
            "caption": f"Generated image: {prompt}",
        }

    # ---- local SD 1.5 generation --------------------------------------

    def _local_generate(self, prompt: str, args: Dict[str, Any],
                        cfg: Dict[str, Any]) -> Dict[str, Any]:
        self._pause_background()
        width = _align_local_dimension(
            args.get("width"), int(cfg.get("local_width", DEFAULT_LOCAL_WIDTH)))
        height = _align_local_dimension(
            args.get("height"), int(cfg.get("local_height", DEFAULT_LOCAL_HEIGHT)))
        steps = _int_clamped(
            args.get("steps") or cfg.get("local_steps"),
            DEFAULT_LOCAL_STEPS, 4, 50)
        guidance = _float_clamped(
            args.get("guidance") or cfg.get("local_guidance"),
            DEFAULT_LOCAL_GUIDANCE, 1.0, 15.0)
        seed = _seed(args.get("seed"))
        negative = str(args.get("negative_prompt") or "").strip()[:500]

        remote = self._remote_url(cfg)
        self._last_remote_error = ""
        if remote:
            result = self._remote_generate(prompt, cfg, remote, width=width,
                                           height=height, steps=steps,
                                           guidance=guidance, seed=seed,
                                           negative=negative)
            if result is not None:
                return result
        if self.local_backend is None:
            return {
                "ok": False,
                "error": "the local image backend is unavailable: set "
                         "remote_url to http://<model-box>:8077 or install "
                         "diffusers, accelerate and torch in the app venv"
                         + self._remote_detail(),
            }
        try:
            image, meta = self.local_backend.generate(
                prompt, width=width, height=height, steps=steps,
                guidance=guidance, seed=seed, negative_prompt=negative)
            image_path, relative_path = self._save_pil(image, prompt, seed)
        except Exception as e:
            return {"ok": False,
                    "error": f"local generation failed: {e}"
                             + self._remote_detail()}

        return {
            "ok": True,
            "prompt": prompt,
            "path": relative_path,
            "image_path": image_path,
            "width": image.size[0],
            "height": image.size[1],
            "model": meta.get("model") or cfg.get("local_model") or
                     DEFAULT_LOCAL_MODEL,
            "model_used": meta.get("model") or "local-dreamshaper-8",
            "device": meta.get("device"),
            "seconds": meta.get("seconds"),
            "seed": seed,
            "provider": "local-sd15",
            "edited": False,
            "show_to_model": True,
            "image_kind": "generated_image",
            "caption": f"Generated image (local SD 1.5): {prompt}",
        }

    # ---- local SDXL image-to-image ------------------------------------

    def _local_edit(self, prompt: str, args: Dict[str, Any],
                    cfg: Dict[str, Any]) -> Dict[str, Any]:
        self._pause_background()
        remote = self._remote_url(cfg)
        self._last_remote_error = ""
        if remote:
            try:
                source, source_label = self._source_image(args)
            except Exception as e:
                return {"ok": False,
                        "error": f"could not read source image: {e}"}
            width = _align_local_dimension(
                args.get("width"), int(cfg.get("local_edit_width",
                                              DEFAULT_LOCAL_EDIT_WIDTH)))
            height = _align_local_dimension(
                args.get("height"), int(cfg.get("local_edit_height",
                                               DEFAULT_LOCAL_EDIT_HEIGHT)))
            steps = _int_clamped(
                args.get("steps") or cfg.get("local_edit_steps"),
                DEFAULT_LOCAL_EDIT_STEPS, 4, 50)
            strength = _float_clamped(
                args.get("strength") or cfg.get("local_edit_strength"),
                DEFAULT_LOCAL_EDIT_STRENGTH, 0.05, 0.95)
            guidance = _float_clamped(
                args.get("guidance") or cfg.get("local_edit_guidance"),
                DEFAULT_LOCAL_EDIT_GUIDANCE, 1.0, 15.0)
            image_guidance = _float_clamped(
                args.get("image_guidance")
                or cfg.get("local_edit_image_guidance"),
                DEFAULT_LOCAL_EDIT_IMAGE_GUIDANCE, 0.5, 4.0)
            seed = _seed(args.get("seed"))
            negative = str(args.get("negative_prompt") or "").strip()[:500]
            result = self._remote_edit(prompt, source, source_label, cfg,
                                       remote, width=width, height=height,
                                       steps=steps, strength=strength,
                                       guidance=guidance, seed=seed,
                                       negative=negative,
                                       image_guidance=image_guidance)
            if result is not None:
                return result
        if self.local_backend is None:
            return {
                "ok": False,
                "error": "the local image backend is unavailable: set "
                         "remote_url to http://<model-box>:8077 or install "
                         "diffusers, accelerate and torch in the app venv"
                         + self._remote_detail(),
            }
        try:
            source, source_label = self._source_image(args)
        except Exception as e:
            return {"ok": False, "error": f"could not read source image: {e}"}

        width = _align_local_dimension(
            args.get("width"), int(cfg.get("local_edit_width",
                                         DEFAULT_LOCAL_EDIT_WIDTH)))
        height = _align_local_dimension(
            args.get("height"), int(cfg.get("local_edit_height",
                                          DEFAULT_LOCAL_EDIT_HEIGHT)))
        steps = _int_clamped(
            args.get("steps") or cfg.get("local_edit_steps"),
            DEFAULT_LOCAL_EDIT_STEPS, 4, 50)
        strength = _float_clamped(
            args.get("strength") or cfg.get("local_edit_strength"),
            DEFAULT_LOCAL_EDIT_STRENGTH, 0.05, 0.95)
        guidance = _float_clamped(
            args.get("guidance") or cfg.get("local_edit_guidance"),
            DEFAULT_LOCAL_EDIT_GUIDANCE, 1.0, 15.0)
        image_guidance = _float_clamped(
            args.get("image_guidance") or cfg.get("local_edit_image_guidance"),
            DEFAULT_LOCAL_EDIT_IMAGE_GUIDANCE, 0.5, 4.0)
        seed = _seed(args.get("seed"))
        negative = str(args.get("negative_prompt") or "").strip()[:500]

        try:
            image, meta = self.local_backend.edit(
                source, prompt, width=width, height=height, strength=strength,
                steps=steps, guidance=guidance, image_guidance=image_guidance,
                seed=seed, negative_prompt=negative)
            image_path, relative_path = self._save_pil(image, prompt, seed)
        except Exception as e:
            return {"ok": False,
                    "error": f"local image edit failed: {e}"
                             + self._remote_detail()}

        pipeline = str(meta.get("pipeline") or "img2img")
        provider = ("local-sdxl-edit" if pipeline == "sdxl"
                    else "local-instruct" if "instruct" in pipeline
                    else "local-sd15")
        label = ("instruct" if "instruct" in pipeline
                 else "SDXL" if pipeline == "sdxl" else "SD 1.5")
        return {
            "ok": True,
            "prompt": prompt,
            "path": relative_path,
            "image_path": image_path,
            "width": image.size[0],
            "height": image.size[1],
            "model": meta.get("model") or cfg.get("local_edit_model") or
                     DEFAULT_LOCAL_EDIT_MODEL,
            "model_used": meta.get("model") or "local-dreamshaper-xl",
            "device": meta.get("device"),
            "seconds": meta.get("seconds"),
            "strength": strength,
            "image_guidance": image_guidance,
            "seed": seed,
            "source": source_label,
            "provider": provider,
            "edited": True,
            "show_to_model": True,
            "image_kind": "edited_image",
            "caption": f"Edited image (local {label}): {prompt}",
        }

    # ---- masked inpainting (only the mask is repainted) ---------------

    def _local_inpaint(self, prompt: str, args: Dict[str, Any],
                       cfg: Dict[str, Any]) -> Dict[str, Any]:
        """Repaint inside a mask; every pixel outside it stays untouched.

        This is the precise editor. An instruction edit re-renders the whole
        frame, so a face or a logo drifts along with the change; a mask says
        exactly which pixels are allowed to move. The mask is supplied as
        base64 PNG (white or opaque = repaint) or as a local path.
        """
        self._pause_background()
        remote = self._remote_url(cfg)
        if not remote:
            return {"ok": False,
                    "error": "inpainting needs the model box: set remote_url "
                             "to http://<model-box>:8077"}
        try:
            source, source_label = self._source_image(args)
            mask, mask_label = self._mask_image(args)
        except Exception as e:
            return {"ok": False, "error": f"inpaint input: {e}"}
        if mask.size != source.size:
            # The model box fits both to the same box, but sending them at the
            # same size here keeps "mask_ratio" in the reply meaningful.
            mask = mask.resize(source.size, Image.NEAREST)
        width = _align_local_dimension(
            args.get("width"), int(cfg.get("local_inpaint_width", 512)))
        height = _align_local_dimension(
            args.get("height"), int(cfg.get("local_inpaint_height", 512)))
        steps = _int_clamped(
            args.get("steps") or cfg.get("local_inpaint_steps"), 30, 4, 50)
        guidance = _float_clamped(
            args.get("guidance") or cfg.get("local_inpaint_guidance"),
            7.5, 1.0, 15.0)
        strength = _float_clamped(
            args.get("strength") or cfg.get("local_inpaint_strength"),
            0.9, 0.05, 1.0)
        seed = _seed(args.get("seed"))
        negative = str(args.get("negative_prompt") or "").strip()[:500]

        result = self._remote_inpaint(
            prompt, source, mask, source_label, cfg, remote, width=width,
            height=height, steps=steps, strength=strength,
            guidance=guidance, seed=seed, negative=negative)
        if result is None:
            return {"ok": False,
                    "error": "inpainting failed: "
                             + (self._last_remote_error
                                or "the image service did not answer")}
        result["mask_source"] = mask_label
        return result

    def _local_redraw(self, prompt: str, args: Dict[str, Any],
                      cfg: Dict[str, Any]) -> Dict[str, Any]:
        """DiffEdit: change the part of a picture one description names.

        source_prompt says what the picture shows now, prompt says what it
        should show afterwards. The model box compares the two encodings and
        repaints only where they disagree, so "remove the dog" edits the dog
        rather than regenerating the photograph around it.
        """
        self._pause_background()
        remote = self._remote_url(cfg)
        if not remote:
            return {"ok": False,
                    "error": "redraw needs the model box: set remote_url "
                             "to http://<model-box>:8077"}
        source_prompt = str(args.get("source_prompt")
                            or args.get("original_prompt") or "").strip()
        if not source_prompt:
            return {"ok": False,
                    "error": "local_redraw needs source_prompt: describe what "
                             "the picture shows now, while prompt describes "
                             "what should be there instead"}
        source_prompt = source_prompt[:500]
        try:
            source, source_label = self._source_image(args)
        except Exception as e:
            return {"ok": False, "error": f"redraw input: {e}"}
        width = _align_local_dimension(
            args.get("width"), int(cfg.get("local_redraw_width", 512)))
        height = _align_local_dimension(
            args.get("height"), int(cfg.get("local_redraw_height", 512)))
        steps = _int_clamped(
            args.get("steps") or cfg.get("local_redraw_steps"), 20, 4, 50)
        guidance = _float_clamped(
            args.get("guidance") or cfg.get("local_redraw_guidance"),
            7.5, 1.0, 15.0)
        strength = _float_clamped(
            args.get("strength") or cfg.get("local_redraw_strength"),
            0.85, 0.3, 1.0)
        mask_maps = _int_clamped(
            args.get("mask_maps") or cfg.get("local_redraw_mask_maps"),
            4, 1, 10)
        seed = _seed(args.get("seed"))
        negative = str(args.get("negative_prompt") or "").strip()[:500]

        result = self._remote_redraw(
            prompt, source, source_prompt, source_label, cfg, remote,
            width=width, height=height, steps=steps, strength=strength,
            guidance=guidance, seed=seed, negative=negative,
            mask_maps=mask_maps)
        if result is None:
            return {"ok": False,
                    "error": "redraw failed: "
                             + (self._last_remote_error
                                or "the image service did not answer")}
        return result

    # ---- remote diffusers service on the model box --------------------

    def _remote_url(self, cfg: Dict[str, Any]) -> str:
        return str(cfg.get("remote_url") or "").strip().rstrip("/")

    def _remote_detail(self) -> str:
        if not self._last_remote_error:
            return ""
        return f" (image service: {self._last_remote_error})"

    def _remote_post(self, path: str, payload: Dict[str, Any],
                     cfg: Dict[str, Any], key: str = "image",
                     timeout: Optional[int] = None) -> Dict[str, Any]:
        import urllib.request

        base = self._remote_url(cfg)
        if timeout is None:
            try:
                timeout = int(cfg.get("remote_timeout_seconds", 900))
            except (TypeError, ValueError):
                timeout = 900
        timeout = max(60, min(7200, timeout))
        headers = {"Content-Type": "application/json"}
        token_env = str(cfg.get("remote_token_env") or "").strip()
        token = os.environ.get(token_env, "") if token_env else ""
        if token:
            headers["X-Image-Token"] = token
        request = urllib.request.Request(
            base + path, data=json.dumps(payload).encode("utf-8"),
            headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            reply = json.loads(response.read().decode("utf-8"))
        if not isinstance(reply, dict) or not reply.get(key):
            raise RuntimeError(str((reply or {}).get("error")
                               or f"image service returned no {key}"))
        return reply

    def _remote_result(self, reply: Dict[str, Any], prompt: str, seed: int,
                       remote: str, provider: str, caption: str,
                       edited: bool, source_label: str = "") -> Dict[str, Any]:
        data = base64.b64decode(str(reply.get("image") or ""))
        fmt = str(reply.get("format") or "jpeg").lower()
        image_path, relative_path = self._save_image(data, fmt, prompt, seed)
        result = {
            "ok": True,
            "prompt": prompt,
            "path": relative_path,
            "image_path": image_path,
            "width": reply.get("width"),
            "height": reply.get("height"),
            "model": reply.get("model") or "",
            "model_used": reply.get("model") or "remote-diffusers",
            "device": reply.get("device"),
            "seconds": reply.get("seconds"),
            "seed": reply.get("seed", seed),
            "provider": provider,
            "edited": edited,
            "show_to_model": True,
            "image_kind": "edited_image" if edited else "generated_image",
            "caption": caption,
            "remote_url": remote,
        }
        if source_label:
            result["source"] = source_label
        return result

    def _remote_video(self, prompt: str, args: Dict[str, Any],
                      cfg: Dict[str, Any]) -> Dict[str, Any]:
        """Animate a picture on the model box: AnimateDiff, two segments."""
        self._pause_background()
        if Image is None:
            return {"ok": False, "error": "Pillow is not installed"}
        remote = self._remote_url(cfg)
        if not remote:
            return {"ok": False,
                    "error": "animation needs the model box: set remote_url "
                             "to http://<model-box>:8077"}
        try:
            source, source_label = self._source_image(args)
        except Exception as exc:
            return {"ok": False, "error": f"animation source: {exc}"}

        width = _align_local_dimension(args.get("width"), 512)
        height = _align_local_dimension(args.get("height"), 512)
        width = max(256, min(768, width))
        height = max(256, min(768, height))
        frames = _int_clamped(args.get("frames"), 16, 8, 16)
        fps = _int_clamped(args.get("fps"), 8, 4, 16)
        steps = _int_clamped(args.get("steps"), 8, 2, 20)
        guidance = _float_clamped(args.get("guidance"), 1.8, 1.0, 5.0)
        strength = _float_clamped(args.get("strength"), 0.8, 0.5, 1.0)
        continue_strength = _float_clamped(
            args.get("continue_strength"), 0.6, 0.3, 0.95)
        segments = _int_clamped(args.get("segments"), 2, 1, 2)
        crossfade = _int_clamped(args.get("crossfade"), 4, 0, frames // 2)
        seed = _seed(args.get("seed"))
        negative = str(args.get("negative_prompt") or "").strip()[:500]

        buf = io.BytesIO()
        source.convert("RGB").save(buf, format="JPEG", quality=92,
                                   optimize=True)
        payload = {
            "prompt": prompt,
            "negative_prompt": negative,
            "image": base64.b64encode(buf.getvalue()).decode("ascii"),
            "width": width,
            "height": height,
            "frames": frames,
            "fps": fps,
            "steps": steps,
            "guidance": guidance,
            "strength": strength,
            "continue_strength": continue_strength,
            "segments": segments,
            "crossfade": crossfade,
            "seed": seed,
        }
        try:
            video_timeout = int(cfg.get("video_timeout_seconds", 2400))
        except (TypeError, ValueError):
            video_timeout = 2400
        try:
            reply = self._remote_post("/video", payload, cfg, key="video",
                                      timeout=video_timeout)
        except Exception as exc:
            self._last_remote_error = f"{remote}: {exc}"
            return {"ok": False,
                    "error": f"animation failed: {exc}"}

        data = base64.b64decode(str(reply.get("video") or ""))
        path, relative = self._save_video(data, prompt, seed)
        seconds = reply.get("seconds")
        return {
            "ok": True,
            "prompt": prompt,
            "path": relative,
            "video_path": path,
            "format": "mp4",
            "width": reply.get("width"),
            "height": reply.get("height"),
            "frames": reply.get("frames"),
            "fps": reply.get("fps"),
            "segments": reply.get("segments"),
            "crossfade": reply.get("crossfade"),
            "model": reply.get("model") or "",
            "device": reply.get("device"),
            "seconds": seconds,
            "seed": reply.get("seed", seed),
            "provider": "remote-animatediff",
            "show_to_model": False,
            "source": source_label,
            "caption": f"Animated clip (model box): {prompt}",
            "note": ("Saved as an MP4; open it from the path above. "
                     "No audio, no video display in chat yet."),
        }

    def _save_video(self, data: bytes, prompt: str, seed: int):
        out_dir = self._output_dir()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = (f"{stamp}_{seed}_{_slug(prompt)}_"
                    f"{secrets.token_hex(2)}.mp4")
        path = os.path.abspath(os.path.join(out_dir, filename))
        tmp = path + ".part"
        try:
            with open(tmp, "wb") as handle:
                handle.write(data)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        relative = os.path.relpath(path, os.path.abspath(self.base_dir))
        return path, relative.replace(os.sep, "/")

    def _remote_generate(self, prompt: str, cfg: Dict[str, Any], remote: str,
                         *, width: int, height: int, steps: int,
                         guidance: float, seed: int,
                         negative: str) -> Optional[Dict[str, Any]]:
        payload = {
            "prompt": prompt,
            "negative_prompt": negative,
            "width": width,
            "height": height,
            "steps": steps,
            "guidance": guidance,
            "seed": seed,
        }
        model = str(cfg.get("local_model") or "").strip()
        if model:
            payload["model"] = model
        try:
            reply = self._remote_post("/generate", payload, cfg)
        except Exception as e:
            self._last_remote_error = f"{remote}: {e}"
            print(f"[ImageGeneration] image service {remote} failed: {e}",
                  flush=True)
            return None
        return self._remote_result(
            reply, prompt, seed, remote, "remote-diffusers",
            f"Generated image (model box): {prompt}", edited=False)

    def _remote_edit(self, prompt: str, source, source_label: str,
                     cfg: Dict[str, Any], remote: str, *, width: int,
                     height: int, steps: int, strength: float,
                     guidance: float, seed: int, negative: str,
                     image_guidance: float = 1.5) -> Optional[Dict[str, Any]]:
        if Image is None:
            return None
        buf = io.BytesIO()
        picture = source.convert("RGB") if hasattr(source, "convert") else source
        picture.save(buf, format="JPEG", quality=92, optimize=True)
        payload = {
            "prompt": prompt,
            "negative_prompt": negative,
            "image": base64.b64encode(buf.getvalue()).decode("ascii"),
            "width": width,
            "height": height,
            "steps": steps,
            "strength": strength,
            "image_guidance": image_guidance,
            "guidance": guidance,
            "seed": seed,
        }
        model = str(cfg.get("local_edit_model") or "").strip()
        if model:
            payload["edit_model"] = model
        try:
            reply = self._remote_post("/edit", payload, cfg)
        except Exception as e:
            self._last_remote_error = f"{remote}: {e}"
            print(f"[ImageGeneration] image service {remote} failed: {e}",
                  flush=True)
            return None
        return self._remote_result(
            reply, prompt, seed, remote, "remote-diffusers-edit",
            f"Edited image (model box): {prompt}", edited=True,
            source_label=source_label)

    def _remote_inpaint(self, prompt: str, source, mask, source_label: str,
                        cfg: Dict[str, Any], remote: str, *, width: int,
                        height: int, steps: int, strength: float,
                        guidance: float, seed: int,
                        negative: str) -> Optional[Dict[str, Any]]:
        if Image is None:
            return None
        buf = io.BytesIO()
        picture = source.convert("RGB") if hasattr(source, "convert") else source
        picture.save(buf, format="JPEG", quality=95, optimize=True)
        mask_buf = io.BytesIO()
        (mask if mask.mode == "L" else mask.convert("L")).save(
            mask_buf, format="PNG")
        payload = {
            "prompt": prompt,
            "negative_prompt": negative,
            "image": base64.b64encode(buf.getvalue()).decode("ascii"),
            "mask": base64.b64encode(mask_buf.getvalue()).decode("ascii"),
            "width": width,
            "height": height,
            "steps": steps,
            "strength": strength,
            "guidance": guidance,
            "seed": seed,
        }
        model = str(cfg.get("local_inpaint_model") or "").strip()
        if model:
            payload["inpaint_model"] = model
        try:
            reply = self._remote_post("/inpaint", payload, cfg)
        except Exception as e:
            self._last_remote_error = f"{remote}: {e}"
            print(f"[ImageGeneration] image service {remote} failed: {e}",
                  flush=True)
            return None
        result = self._remote_result(
            reply, prompt, seed, remote, "remote-inpaint",
            f"Inpainted image (model box): {prompt}", edited=True,
            source_label=source_label)
        for key in ("mask_ratio", "pipeline", "strength"):
            if reply.get(key) is not None:
                result[key] = reply.get(key)
        return result

    def _remote_redraw(self, prompt: str, source, source_prompt: str,
                       source_label: str, cfg: Dict[str, Any], remote: str,
                       *, width: int, height: int, steps: int,
                       strength: float, guidance: float, seed: int,
                       negative: str,
                       mask_maps: int = 4) -> Optional[Dict[str, Any]]:
        if Image is None:
            return None
        buf = io.BytesIO()
        picture = source.convert("RGB") if hasattr(source, "convert") else source
        picture.save(buf, format="JPEG", quality=95, optimize=True)
        payload = {
            "prompt": prompt,
            "source_prompt": source_prompt,
            "negative_prompt": negative,
            "image": base64.b64encode(buf.getvalue()).decode("ascii"),
            "width": width,
            "height": height,
            "steps": steps,
            "strength": strength,
            "guidance": guidance,
            "mask_maps": mask_maps,
            "seed": seed,
        }
        model = str(cfg.get("local_redraw_model") or "").strip()
        if model:
            payload["model"] = model
        try:
            reply = self._remote_post("/diffedit", payload, cfg)
        except Exception as e:
            self._last_remote_error = f"{remote}: {e}"
            print(f"[ImageGeneration] image service {remote} failed: {e}",
                  flush=True)
            return None
        result = self._remote_result(
            reply, prompt, seed, remote, "remote-diffedit",
            f"Redrew the matching area (model box): {prompt}", edited=True,
            source_label=source_label)
        result["source_prompt"] = source_prompt
        for key in ("mask_ratio", "pipeline", "inpaint_strength"):
            if reply.get(key) is not None:
                result[key] = reply.get(key)
        return result

    # ---- source image input -------------------------------------------

    def _source_image(self, args: Dict[str, Any]) -> Tuple[Any, str]:
        if Image is None:
            raise RuntimeError("Pillow is not installed")
        image_arg = (args.get("image") or args.get("image_path")
                     or args.get("source_image") or "")
        raw_b64 = args.get("image_b64")
        label = "attached" if str(image_arg).strip().lower() in (
            "attached", "current", "this", "uploaded", "attachment") else "path"
        raw: Optional[bytes] = None
        if raw_b64:
            raw = self._decode_b64(str(raw_b64))
            label = "attached" if label == "attached" else "inline"
        elif image_arg:
            value = str(image_arg).strip()
            if value.lower() in ("attached", "current", "this", "uploaded",
                                 "attachment"):
                raise ValueError(
                    "no image bytes were supplied; attach an image to the "
                    "message and try again")
            if value.lower().startswith("data:image/"):
                raw = self._decode_b64(value)
                label = "inline"
            elif value.lower().startswith(("http://", "https://")):
                raw = self._download_source(value)
                label = "url"
            else:
                path = os.path.abspath(os.path.expanduser(value))
                if os.path.getsize(path) > MAX_SOURCE_BYTES:
                    raise ValueError("source image is larger than 12 MB")
                with open(path, "rb") as fh:
                    raw = fh.read()
                label = "path"
        else:
            raise ValueError("an image is required (use image=\"attached\")")
        if raw is None or not raw:
            raise ValueError("source image is empty")
        if len(raw) > MAX_SOURCE_BYTES:
            raise ValueError("source image is larger than 12 MB")
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            source = img.copy()
        return source, label

    def _mask_image(self, args: Dict[str, Any]) -> Tuple[Any, str]:
        """Mask where white or opaque means "repaint this".

        Accepts base64 (a data URL is fine) or a local path. When the mask
        carries an alpha channel that channel wins, because that is what an
        image editor hands back when someone paints a selection.
        """
        if Image is None:
            raise RuntimeError("Pillow is not installed")
        raw_arg = (args.get("mask") or args.get("mask_b64")
                   or args.get("mask_image") or "")
        if not raw_arg:
            raise ValueError("a mask is required: base64 PNG (white = "
                             "repaint) or a local path")
        value = str(raw_arg).strip()
        path = os.path.abspath(os.path.expanduser(value))
        if value.lower().startswith("data:image/"):
            raw = self._decode_b64(value)
            label = "inline"
        elif os.path.isfile(path):
            if os.path.getsize(path) > MAX_SOURCE_BYTES:
                raise ValueError("mask is larger than 12 MB")
            with open(path, "rb") as fh:
                raw = fh.read()
            label = "path"
        else:
            raw = self._decode_b64(value)
            label = "inline"
        if not raw:
            raise ValueError("mask is empty")
        with Image.open(io.BytesIO(raw)) as mask:
            mask.load()
            if mask.mode in ("RGBA", "LA"):
                mask = mask.getchannel("A")
            else:
                mask = mask.convert("L")
            mask = mask.copy()
        return mask.point(lambda v: 255 if v > 127 else 0), label

    @staticmethod
    def _decode_b64(value: str) -> bytes:
        payload = value.split(",", 1)[-1] if value.lower().startswith(
            "data:image/") else value
        return base64.b64decode(payload, validate=False)

    def _download_source(self, url: str) -> bytes:
        if requests is None:
            raise RuntimeError("the requests package is not installed")
        headers = {
            "User-Agent": "Sepian-ImageGeneration/1.0 (local assistant)",
            "Accept": "image/*",
        }
        key = self._api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        with requests.get(url, headers=headers, timeout=(15, 60),
                          stream=True) as response:
            status = int(getattr(response, "status_code", 200))
            if status >= 400:
                raise RuntimeError(f"source image HTTP {status}")
            content_type = str(
                response.headers.get("Content-Type", "")).lower()
            if content_type and not content_type.startswith("image/"):
                raise RuntimeError("source URL did not return an image")
            chunks = []
            total = 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_SOURCE_BYTES:
                    raise RuntimeError("source image is larger than 12 MB")
                chunks.append(chunk)
            data = b"".join(chunks)
            if not data:
                raise RuntimeError("source URL returned an empty image")
            return data

    # ---- persistence helpers ------------------------------------------

    def _save_pil(self, image, prompt: str, seed: int):
        if Image is None:
            raise RuntimeError("Pillow is not installed")
        prepared = image
        if prepared.mode in ("RGBA", "LA") or "transparency" in getattr(
                prepared, "info", {}):
            rgba = prepared.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[-1])
            prepared = background
        else:
            prepared = prepared.convert("RGB")
        if max(prepared.size) > MAX_SOURCE_DIMENSION:
            prepared = prepared.copy()
            prepared.thumbnail((MAX_SOURCE_DIMENSION, MAX_SOURCE_DIMENSION),
                               Image.LANCZOS)
        buf = io.BytesIO()
        prepared.save(buf, format="JPEG", quality=92, optimize=True)
        return self._save_image(buf.getvalue(), "jpeg", prompt, seed)

    def _save_image(self, data: bytes, fmt: str, prompt: str, seed: int):
        out_dir = self._output_dir()
        ext = {"jpeg": "jpg", "png": "png", "webp": "webp",
               "gif": "gif"}.get(fmt, "jpg")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = (f"{stamp}_{seed}_{_slug(prompt)}_"
                    f"{secrets.token_hex(2)}.{ext}")
        path = os.path.abspath(os.path.join(out_dir, filename))
        tmp = path + ".part"
        try:
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        relative = os.path.relpath(path, os.path.abspath(self.base_dir))
        return path, relative.replace(os.sep, "/")

    def _output_dir(self) -> str:
        base = os.path.abspath(self.base_dir)
        raw = str(self.config.get("output_dir") or DEFAULT_OUTPUT_DIR).strip()
        if os.path.isabs(raw):
            out = os.path.abspath(raw)
        else:
            out = os.path.abspath(os.path.join(base, raw))
        if out != base and not out.startswith(base + os.sep):
            raise ValueError("output_dir must stay inside the workspace")
        os.makedirs(out, exist_ok=True)
        return out

    # ---- free hosted HTTP helpers -------------------------------------

    def _build_url(self, prompt: str) -> str:
        base = str(self.config.get("base_url") or DEFAULT_BASE_URL).strip()
        base = base.rstrip("/")
        if not base.lower().startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        if not base.lower().endswith("/prompt"):
            base += "/prompt"
        return f"{base}/{quote(prompt, safe='')}"

    def _api_key(self) -> str:
        env_name = str(self.config.get("api_key_env") or
                       "POLLINATIONS_API_KEY").strip()
        if not env_name:
            return ""
        return (os.environ.get(env_name) or
                os.environ.get("IMAGE_GEN_API_KEY") or "").strip()

    def _download(self, url: str, params: Dict[str, Any],
                  headers: Dict[str, str], timeout: int):
        if requests is None:
            raise RuntimeError("the requests package is not installed")
        last_error: Optional[Exception] = None
        for attempt in range(2):
            try:
                with requests.get(
                        url, params=params, headers=headers, timeout=(15, timeout),
                        stream=True) as response:
                    status = int(getattr(response, "status_code", 200))
                    if status in (429, 500, 502, 503, 504) and attempt == 0:
                        last_error = RuntimeError(f"HTTP {status}")
                        time.sleep(1.5)
                        continue
                    if status >= 400:
                        body = b""
                        try:
                            body = response.content[:400]
                        except Exception:
                            pass
                        detail = body.decode("utf-8", "replace").strip()
                        raise RuntimeError(
                            f"HTTP {status}" + (f": {detail}" if detail else ""))
                    content_type = str(
                        response.headers.get("Content-Type", "")).lower()
                    if content_type and not content_type.startswith("image/"):
                        body = b""
                        try:
                            body = response.content[:400]
                        except Exception:
                            pass
                        detail = body.decode("utf-8", "replace").strip()
                        raise RuntimeError(
                            "server returned non-image content"
                            + (f": {detail}" if detail else ""))
                    chunks = []
                    total = 0
                    for chunk in response.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_IMAGE_BYTES:
                            raise RuntimeError("image is larger than 12 MB")
                        chunks.append(chunk)
                    data = b"".join(chunks)
                    if not data:
                        raise RuntimeError("server returned an empty image")
                    model_used = str(
                        response.headers.get("X-Model-Used", "")).strip()
                    return data, content_type, model_used
            except Exception as e:
                last_error = e
                if attempt == 0:
                    time.sleep(1.0)
                    continue
                break
        raise last_error or RuntimeError("unknown image request failure")

    def _validate_image(self, data: bytes, content_type: str):
        if Image is None:
            ext = "jpg" if "jpeg" in content_type else "png"
            return ext, 0, 0
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").lower()
            width, height = img.size
        if fmt not in ("jpeg", "png", "webp", "gif"):
            raise ValueError(f"unsupported image format: {fmt or 'unknown'}")
        return fmt, width, height


if __name__ == "__main__":                             # pragma: no cover
    plugin = ImageGenerationPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
