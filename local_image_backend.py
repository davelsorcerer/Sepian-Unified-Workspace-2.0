"""Lazy local Stable Diffusion backend for Adam.

Generation stays on DreamShaper 8 (SD 1.5): it is small and fast. Image
editing uses DreamShaper XL (SDXL) at 768px, which is a substantial quality
upgrade over SD 1.5 img2img on this 8 GB GPU.

Only one pipeline is resident at a time. Switching between generate and edit
unloads the other model first, so the 8 GB card is never asked to hold two
checkpoints. Everything is imported lazily; a missing optional dependency
produces a normal plugin error rather than a crash at app startup.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from PIL import Image

DEFAULT_LOCAL_MODEL = "Lykon/dreamshaper-8"
DEFAULT_LOCAL_MODEL_FAMILY = "sd15"
# Instruction editing, not plain img2img: InstructPix2Pix takes the source
# picture in as extra UNet channels, so "raise his arm" is an operation it can
# actually perform. SD 1.5 sized, which is also what a small card can run.
DEFAULT_LOCAL_EDIT_MODEL = "timbrooks/instruct-pix2pix"
DEFAULT_LOCAL_EDIT_FAMILY = "sd15-instruct"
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
DEFAULT_LOCAL_EDIT_CPU_OFFLOAD = True
MIN_LOCAL_DIMENSION = 256
MAX_LOCAL_DIMENSION = 768


class LocalBackendError(RuntimeError):
    """A local inference failure with a user-readable message."""


class LocalStableDiffusionBackend:
    """One lazily loaded local model at a time, for generation or editing."""

    def __init__(self, config_provider: Optional[Callable[[], Dict[str, Any]]] = None):
        self._config_provider = config_provider or (lambda: {})
        self._pipe = None
        self._img2img = None
        self._edit_pipe = None
        self._lock = threading.RLock()
        self._model_id = ""
        self._edit_model_id = ""
        self._loaded_family = ""
        self._edit_family = ""
        self._loaded_mode = ""
        self._device = ""
        self._load_seconds: Optional[float] = None
        self._edit_load_seconds: Optional[float] = None
        self._load_error = ""
        self._edit_load_error = ""

    # ---- introspection -------------------------------------------------

    def status(self) -> Dict[str, Any]:
        active_model = self._active_model() or self._configured_model()
        return {
            "loaded": bool(self._pipe is not None or self._edit_pipe is not None),
            "model": active_model,
            "mode": self._loaded_mode,
            "device": self._device,
            "load_seconds": self._load_seconds,
            "edit_model": self._configured_edit_model(),
            "edit_loaded": self._edit_pipe is not None,
            "edit_load_seconds": self._edit_load_seconds,
            "busy": self.is_busy(),
            "error": self._load_error or self._edit_load_error,
        }

    def _configured_model(self) -> str:
        cfg = self._config_provider() or {}
        return str(cfg.get("local_model") or DEFAULT_LOCAL_MODEL).strip()

    def _configured_model_family(self) -> str:
        cfg = self._config_provider() or {}
        family = str(cfg.get("local_model_family") or "").strip().lower()
        if family:
            return family
        model = self._configured_model().lower()
        return "sdxl" if "xl" in model or "sdxl" in model else DEFAULT_LOCAL_MODEL_FAMILY

    def _configured_edit_model(self) -> str:
        cfg = self._config_provider() or {}
        return str(cfg.get("local_edit_model") or DEFAULT_LOCAL_EDIT_MODEL).strip()

    def _configured_edit_family(self) -> str:
        cfg = self._config_provider() or {}
        family = str(cfg.get("local_edit_family") or "").strip().lower()
        if family:
            return family
        model = self._configured_edit_model().lower()
        if "instruct" in model:
            return ("sdxl-instruct" if "xl" in model or "sdxl" in model
                    else "sd15-instruct")
        if "xl" in model or "sdxl" in model:
            return "sdxl"
        return "sd15"

    def _active_model(self) -> str:
        if self._loaded_mode == "edit":
            return self._edit_model_id
        return self._model_id

    def is_busy(self) -> bool:
        """True while an inference (or a model load) holds the backend."""
        acquired = self._lock.acquire(blocking=False)
        if not acquired:
            return True
        try:
            return False
        finally:
            self._lock.release()

    def unload(self) -> None:
        """Release the active pipeline; the next command reloads it."""
        with self._lock:
            self._unload_loaded()
            self._device = ""
            self._load_seconds = None
            self._edit_load_seconds = None
            self._load_error = ""
            self._edit_load_error = ""
            self._empty_cuda_cache()

    def unload_if_idle(self) -> Dict[str, Any]:
        """Release the pipeline without waiting for a running image job.

        HoMo Memory Optimizer calls this.  Unlike the public ``unload`` it
        refuses to block behind inference, so a cleanup request can never
        disturb an edit that is already in progress.
        """
        if not self._lock.acquire(blocking=False):
            return {
                "ok": True,
                "busy": True,
                "unloaded": False,
                "model": self._active_model(),
            }
        try:
            model = self._active_model()
            loaded = bool(self._pipe is not None or self._edit_pipe is not None)
            if loaded:
                self.unload()          # RLock: already owned by this thread
            return {
                "ok": True,
                "busy": False,
                "unloaded": loaded,
                "model": model,
            }
        finally:
            self._lock.release()

    def _unload_loaded(self) -> None:
        self._pipe = None
        self._img2img = None
        self._edit_pipe = None
        self._loaded_mode = ""
        self._loaded_family = ""
        self._edit_family = ""

    # ---- public commands ----------------------------------------------

    def generate(
        self,
        prompt: str,
        width: int = DEFAULT_LOCAL_WIDTH,
        height: int = DEFAULT_LOCAL_HEIGHT,
        steps: int = DEFAULT_LOCAL_STEPS,
        guidance: float = DEFAULT_LOCAL_GUIDANCE,
        seed: int = 0,
        negative_prompt: str = "",
    ) -> Tuple[Image.Image, Dict[str, Any]]:
        with self._lock:
            pipe = self._ensure_generation_pipeline()
            torch, _ = self._torch_modules()
            started = time.time()
            generator = self._generator(seed)
            try:
                with torch.inference_mode():
                    result = pipe(
                        prompt=prompt,
                        negative_prompt=negative_prompt or None,
                        num_inference_steps=steps,
                        guidance_scale=guidance,
                        width=width,
                        height=height,
                        generator=generator,
                    )
            except torch.cuda.OutOfMemoryError as exc:
                self._oom_cleanup()
                raise LocalBackendError(
                    "the local model ran out of GPU memory; try 512x512 or "
                    "close other GPU applications"
                ) from exc
            image = result.images[0]
            return image, {
                "backend": "local",
                "model": self._model_id,
                "pipeline": self._loaded_family,
                "device": self._device,
                "seconds": round(time.time() - started, 1),
                "steps": steps,
                "seed": seed,
            }

    def edit(
        self,
        image: Image.Image,
        prompt: str,
        width: int = DEFAULT_LOCAL_EDIT_WIDTH,
        height: int = DEFAULT_LOCAL_EDIT_HEIGHT,
        strength: float = DEFAULT_LOCAL_EDIT_STRENGTH,
        steps: int = DEFAULT_LOCAL_EDIT_STEPS,
        guidance: float = DEFAULT_LOCAL_EDIT_GUIDANCE,
        image_guidance: float = DEFAULT_LOCAL_EDIT_IMAGE_GUIDANCE,
        seed: int = 0,
        negative_prompt: str = "",
    ) -> Tuple[Image.Image, Dict[str, Any]]:
        with self._lock:
            pipe, family = self._ensure_edit_pipeline()
            torch, _ = self._torch_modules()
            prepared = _prepare_rgb(image, max_side=MAX_LOCAL_DIMENSION)
            # Instruct pipelines work from their own image size, so resizing
            # to a requested box would only distort what the model reads.
            instruct = family in ("sdxl-instruct", "sd15-instruct")
            if not instruct and prepared.size != (width, height):
                prepared = prepared.resize((width, height), Image.LANCZOS)
            started = time.time()
            generator = self._generator(seed)
            try:
                with torch.inference_mode():
                    if family in ("sdxl-instruct", "sd15-instruct"):
                        result = pipe(
                            prompt=prompt,
                            image=prepared,
                            num_inference_steps=steps,
                            guidance_scale=guidance,
                            image_guidance_scale=image_guidance,
                            negative_prompt=negative_prompt or None,
                            generator=generator,
                        )
                    else:
                        result = pipe(
                            prompt=prompt,
                            negative_prompt=negative_prompt or None,
                            image=prepared,
                            strength=strength,
                            num_inference_steps=steps,
                            guidance_scale=guidance,
                            generator=generator,
                        )
            except torch.cuda.OutOfMemoryError as exc:
                self._oom_cleanup()
                raise LocalBackendError(
                    "the upgraded local image edit ran out of GPU memory; "
                    "try 512x512 or close other GPU applications"
                ) from exc
            return result.images[0], {
                "backend": "local",
                "model": self._edit_model_id or self._model_id,
                "pipeline": family,
                "device": self._device,
                "seconds": round(time.time() - started, 1),
                "steps": steps,
                "strength": strength,
                "image_guidance": image_guidance,
                "seed": seed,
            }

    # ---- pipeline lifecycle -------------------------------------------

    def _ensure_generation_pipeline(self):
        if self._loaded_mode == "generate" and self._pipe is not None:
            return self._pipe
        if self._load_error and self._loaded_mode == "generate":
            raise LocalBackendError(self._load_error)

        self._unload_loaded()
        self._empty_cuda_cache()
        model = self._configured_model()
        if not model:
            raise LocalBackendError("local_model is empty")
        family = self._configured_model_family()
        try:
            torch, diffusers = self._torch_modules()
        except Exception as exc:
            raise LocalBackendError(
                "local Stable Diffusion needs diffusers, accelerate, torch "
                "and Pillow installed in the app's venv"
            ) from exc

        started = time.time()
        cuda = bool(torch.cuda.is_available())
        device = "cuda" if cuda else "cpu"
        dtype = torch.float16 if cuda else torch.float32
        print(f"[LocalImage] loading {model} on {device} ({dtype})...",
              flush=True)

        api = (diffusers.StableDiffusionXLPipeline
               if family == "sdxl" else diffusers.StableDiffusionPipeline)
        pipe = self._load_pipeline(api, model, dtype, cuda)
        if pipe is None:
            self._load_error = (
                f"could not load the local model '{model}': "
                f"{self._load_error or 'unknown error'}"
            )
            raise LocalBackendError(self._load_error)

        try:
            pipe = pipe.to(device)
            pipe.enable_attention_slicing()
            _enable_vae_slicing(pipe)
            _enable_vae_tiling(pipe)
            pipe.set_progress_bar_config(disable=True)
            # Keep the img2img fallback sharing the already-loaded components.
            img2img_api = (diffusers.StableDiffusionXLImg2ImgPipeline
                           if family == "sdxl"
                           else diffusers.StableDiffusionImg2ImgPipeline)
            img2img = img2img_api(**pipe.components).to(device)
            img2img.enable_attention_slicing()
            _enable_vae_slicing(img2img)
            _enable_vae_tiling(img2img)
            img2img.set_progress_bar_config(disable=True)
        except Exception as exc:
            self._load_error = f"could not prepare the local model: {exc}"
            raise LocalBackendError(self._load_error) from exc

        self._pipe = pipe
        self._img2img = img2img
        self._model_id = model
        self._loaded_family = family
        self._loaded_mode = "generate"
        self._device = device
        self._load_seconds = round(time.time() - started, 1)
        self._load_error = ""
        print(f"[LocalImage] ready in {self._load_seconds}s "
              f"(vram={round(torch.cuda.memory_allocated() / 1024 ** 3, 2)} GB)"
              if cuda else
              f"[LocalImage] ready in {self._load_seconds}s (CPU)",
              flush=True)
        return pipe

    def _ensure_edit_pipeline(self):
        if self._loaded_mode == "edit" and self._edit_pipe is not None:
            return self._edit_pipe, self._edit_family

        model = self._configured_edit_model()
        family = self._configured_edit_family()
        if not model:
            # No separate edit checkpoint: use the generation model's img2img
            # pipeline, preserving the old behaviour.
            self._ensure_generation_pipeline()
            return self._img2img, "img2img"

        if self._edit_load_error and self._loaded_mode == "edit":
            raise LocalBackendError(self._edit_load_error)

        self._unload_loaded()
        self._empty_cuda_cache()
        try:
            torch, diffusers = self._torch_modules()
        except Exception as exc:
            raise LocalBackendError(
                "local Stable Diffusion needs diffusers, accelerate, torch "
                "and Pillow installed in the app's venv"
            ) from exc

        started = time.time()
        cuda = bool(torch.cuda.is_available())
        device = "cuda" if cuda else "cpu"
        dtype = torch.float16 if cuda else torch.float32
        cfg = self._config_provider() or {}
        offload = _as_bool(cfg.get("local_edit_cpu_offload",
                                 DEFAULT_LOCAL_EDIT_CPU_OFFLOAD))
        print(f"[LocalImage] loading edit model {model} on {device} "
              f"({dtype}, cpu_offload={offload})...", flush=True)

        if family == "sdxl-instruct":
            api = diffusers.StableDiffusionXLInstructPix2PixPipeline
        elif family == "sd15-instruct":
            api = diffusers.StableDiffusionInstructPix2PixPipeline
        elif family == "sdxl":
            api = diffusers.StableDiffusionXLImg2ImgPipeline
        else:
            api = diffusers.StableDiffusionImg2ImgPipeline

        pipe = self._load_pipeline(api, model, dtype, cuda)
        if pipe is None:
            self._edit_load_error = (
                f"could not load the local edit model '{model}': "
                f"{self._edit_load_error or 'unknown error'}"
            )
            raise LocalBackendError(self._edit_load_error)

        try:
            if cuda and offload:
                pipe.enable_model_cpu_offload()
            else:
                pipe = pipe.to(device)
            pipe.enable_attention_slicing()
            _enable_vae_slicing(pipe)
            _enable_vae_tiling(pipe)
            pipe.set_progress_bar_config(disable=True)
        except Exception as exc:
            self._edit_load_error = f"could not prepare the local edit model: {exc}"
            raise LocalBackendError(self._edit_load_error) from exc

        self._edit_pipe = pipe
        self._edit_model_id = model
        self._edit_family = family
        self._loaded_mode = "edit"
        self._device = device
        self._edit_load_seconds = round(time.time() - started, 1)
        self._edit_load_error = ""
        print(f"[LocalImage] edit model ready in {self._edit_load_seconds}s",
              flush=True)
        return pipe, family

    def _load_pipeline(self, api, model: str, dtype, cuda: bool):
        """Load a pipeline, trying the fp16 variant before the full weights."""
        kwargs = {
            "torch_dtype": dtype,
            "use_safetensors": True,
        }
        # SD 1.5 generation repos have a safety-checker component; the
        # dedicated img2img classes and SDXL repos do not.
        if getattr(api, "__name__", "") == "StableDiffusionPipeline":
            kwargs.update(safety_checker=None, requires_safety_checker=False)
        last_error: Optional[Exception] = None
        for variant in (("fp16", None) if cuda else (None,)):
            load_kwargs = dict(kwargs)
            if variant:
                load_kwargs["variant"] = variant
            try:
                pipe = api.from_pretrained(model, **load_kwargs)
                if variant == "fp16":
                    print(f"[LocalImage] loaded fp16 weights for {model}",
                          flush=True)
                return pipe
            except Exception as exc:
                last_error = exc
                if variant == "fp16":
                    print(f"[LocalImage] fp16 variant unavailable for {model}, "
                          f"retrying without it: {exc}", flush=True)
                    continue
        self._load_error = str(last_error or "unknown load error")
        self._edit_load_error = self._load_error
        return None

    def _torch_modules(self):
        import torch
        import diffusers
        return torch, diffusers

    def _generator(self, seed: int):
        torch, _ = self._torch_modules()
        try:
            return torch.Generator(device=self._device).manual_seed(int(seed))
        except Exception:
            return torch.Generator().manual_seed(int(seed))

    def _oom_cleanup(self) -> None:
        self._empty_cuda_cache()

    @staticmethod
    def _empty_cuda_cache() -> None:
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _enable_vae_slicing(pipe) -> None:
    """Enable VAE slicing across diffusers versions.

    diffusers 0.42 removed the pipeline-level `enable_vae_slicing()` helper;
    the equivalent API lives on the VAE. Keep the old fallback so an older
    installed diffusers still works.
    """
    vae = getattr(pipe, "vae", None)
    if vae is not None and hasattr(vae, "enable_slicing"):
        vae.enable_slicing()
        return
    legacy = getattr(pipe, "enable_vae_slicing", None)
    if callable(legacy):
        legacy()


def _enable_vae_tiling(pipe) -> None:
    vae = getattr(pipe, "vae", None)
    if vae is not None and hasattr(vae, "enable_tiling"):
        try:
            vae.enable_tiling()
        except Exception:
            pass


def _prepare_rgb(image: Image.Image, max_side: int) -> Image.Image:
    """Flatten transparency onto white and bound the source dimensions."""
    img = image
    if img.mode in ("RGBA", "LA") or "transparency" in getattr(img, "info", {}):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        img = background
    else:
        img = img.convert("RGB")
    if max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    return img
