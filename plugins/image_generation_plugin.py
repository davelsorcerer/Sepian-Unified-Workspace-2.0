#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""image_generation_plugin.py - let Adam create and edit pictures.

Commands:
    generate        -> free Pollinations text-to-image (no account needed)
    local_generate  -> local Stable Diffusion 1.5 text-to-image
    local_edit      -> local DreamShaper XL image-to-image, using an
                       attached image or a local/URL source image

The hosted path uses Pollinations' free public endpoint. If that endpoint
fails, `generate` falls back to local DreamShaper 8 instead of returning an
error. Local generation uses DreamShaper 8 (an SD 1.5 fine-tune); local editing
uses DreamShaper XL at 768px for a substantial quality upgrade. Both are loaded
lazily, and only one model is resident at a time. There is deliberately no paid
image-editing provider here.

The plugin never writes an API token to plugin_config.json. The optional
Pollinations token is read only from the environment variable named by
`api_key_env`; it is not needed for the free endpoint.
"""

from __future__ import annotations

import base64
import io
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
    DEFAULT_LOCAL_EDIT_MODEL = "Lykon/dreamshaper-xl-1-0"
    DEFAULT_LOCAL_WIDTH = 384
    DEFAULT_LOCAL_HEIGHT = 384
    DEFAULT_LOCAL_STEPS = 20
    DEFAULT_LOCAL_GUIDANCE = 7.5
    DEFAULT_LOCAL_STRENGTH = 0.62
    DEFAULT_LOCAL_EDIT_WIDTH = 768
    DEFAULT_LOCAL_EDIT_HEIGHT = 768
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
        # Kept as an instance attribute so tests can point output elsewhere.
        self.base_dir = BASE_DIR
        self.local_backend = (
            LocalStableDiffusionBackend(lambda: self.config)
            if LocalStableDiffusionBackend is not None else None
        )

    def get_description(self) -> str:
        return ("Generate a picture from text using the free Pollinations "
                "endpoint, or run local Stable Diffusion: DreamShaper 8 for "
                "text-to-image and DreamShaper XL at 768px for image-to-image "
                "editing. Saves under generated_images/ and both shows the "
                "result in chat and attaches it to Adam's next model turn.")

    def get_commands(self) -> List[str]:
        return ["generate", "local_generate", "local_edit"]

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
            "local_edit_family": "sdxl",
            "local_edit_width": DEFAULT_LOCAL_EDIT_WIDTH,
            "local_edit_height": DEFAULT_LOCAL_EDIT_HEIGHT,
            "local_edit_steps": DEFAULT_LOCAL_EDIT_STEPS,
            "local_edit_guidance": DEFAULT_LOCAL_EDIT_GUIDANCE,
            "local_edit_strength": DEFAULT_LOCAL_EDIT_STRENGTH,
            "local_edit_image_guidance": DEFAULT_LOCAL_EDIT_IMAGE_GUIDANCE,
            "local_edit_cpu_offload": True,
        }

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = (command or "").strip().lower()
        if cmd in ("generate", "draw", "create", "generate_image"):
            mode = "hosted_generate"
        elif cmd in ("local_generate", "local_draw", "local_create"):
            mode = "local_generate"
        elif cmd in ("local_edit", "local_img2img", "local_image_edit"):
            mode = "local_edit"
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
        return self._local_edit(prompt, args, cfg)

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

        if self.local_backend is None:
            return {
                "ok": False,
                "error": "local Stable Diffusion is unavailable; install "
                         "diffusers, accelerate and torch in the app venv",
            }
        try:
            image, meta = self.local_backend.generate(
                prompt, width=width, height=height, steps=steps,
                guidance=guidance, seed=seed, negative_prompt=negative)
            image_path, relative_path = self._save_pil(image, prompt, seed)
        except Exception as e:
            return {"ok": False, "error": f"local generation failed: {e}"}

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
        if self.local_backend is None:
            return {
                "ok": False,
                "error": "local Stable Diffusion is unavailable; install "
                         "diffusers, accelerate and torch in the app venv",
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
            return {"ok": False, "error": f"local image edit failed: {e}"}

        pipeline = str(meta.get("pipeline") or "img2img")
        provider = ("local-sdxl-edit" if pipeline == "sdxl"
                    else "local-sdxl-instruct" if pipeline == "sdxl-instruct"
                    else "local-sd15")
        label = ("SDXL" if pipeline in ("sdxl", "sdxl-instruct")
                 else "SD 1.5")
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
