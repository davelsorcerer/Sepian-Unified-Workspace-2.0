# -*- coding: utf-8 -*-
"""Safe, user-space memory optimization for HoMo Memory Optimizer.

Sepian can only reclaim memory it owns.  The biggest win is the lazily loaded
Stable Diffusion pipeline: once an image job is finished it stays resident in
the web process, holding both system RAM and GPU memory.  This module releases
that pipeline only while it is idle, runs a Python garbage collection, returns
free heap pages to the OS with ``malloc_trim`` when available, and reports the
machine's real memory pressure.

It deliberately does not drop kernel caches, delete files, or kill another
application.  Those either require root or would be unsafe and surprising.
"""

from __future__ import annotations

import ctypes
import gc
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # psutil is already a Sepian dependency for diagnostics.
    import psutil
except Exception:  # pragma: no cover - fallback is exercised on minimal hosts
    psutil = None


MB = 1024.0 * 1024.0
GB = 1024.0 * MB
TOP_PROCESS_LIMIT = 7


# ---------------------------------------------------------------------------
# Machine readings
# ---------------------------------------------------------------------------

def _read_meminfo() -> Dict[str, int]:
    """Read /proc/meminfo values in kB, or return an empty mapping."""
    values: Dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r", encoding="ascii",
                  errors="replace") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if not rest:
                    continue
                parts = rest.strip().split()
                if not parts:
                    continue
                try:
                    values[key.strip()] = int(parts[0])
                except ValueError:
                    continue
    except OSError:
        return {}
    return values


def _round_gb(value_mb: float) -> float:
    return round(max(0.0, float(value_mb)) / 1024.0, 2)


def _memory_snapshot() -> Dict[str, Any]:
    raw = _read_meminfo()
    if raw:
        total_mb = float(raw.get("MemTotal", 0)) / 1024.0
        free_mb = float(raw.get("MemFree", 0)) / 1024.0
        cached_mb = (
            float(raw.get("Cached", 0))
            + float(raw.get("SReclaimable", 0))
        ) / 1024.0
        buffers_mb = float(raw.get("Buffers", 0)) / 1024.0
        available_mb = raw.get("MemAvailable")
        if available_mb is None:
            available_mb = int(
                raw.get("MemFree", 0)
                + raw.get("Buffers", 0)
                + raw.get("Cached", 0)
            )
        available_mb = float(available_mb) / 1024.0
        swap_total_mb = float(raw.get("SwapTotal", 0)) / 1024.0
        swap_used_mb = max(
            0.0, swap_total_mb - float(raw.get("SwapFree", 0)) / 1024.0)
    elif psutil is not None:
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()
        total_mb = float(mem.total) / MB
        available_mb = float(mem.available) / MB
        free_mb = float(getattr(mem, "free", 0)) / MB
        cached_mb = float(getattr(mem, "cached", 0)) / MB
        buffers_mb = float(getattr(mem, "buffers", 0)) / MB
        swap_total_mb = float(swap.total) / MB
        swap_used_mb = float(swap.used) / MB
    else:  # pragma: no cover - only reached on a host without psutil/procfs
        return {
            "available": False,
            "total_gb": 0.0, "available_gb": 0.0, "used_gb": 0.0,
            "free_gb": 0.0, "percent_used": 0.0, "cached_gb": 0.0,
            "buffers_gb": 0.0, "swap_total_gb": 0.0, "swap_used_gb": 0.0,
            "available_mb": 0.0, "total_mb": 0.0,
        }

    used_mb = max(0.0, total_mb - available_mb)
    percent = (used_mb / total_mb * 100.0) if total_mb > 0 else 0.0
    return {
        "available": True,
        "total_gb": _round_gb(total_mb),
        "available_gb": _round_gb(available_mb),
        "used_gb": _round_gb(used_mb),
        "free_gb": _round_gb(free_mb),
        "cached_gb": _round_gb(cached_mb),
        "buffers_gb": _round_gb(buffers_mb),
        "percent_used": round(percent, 1),
        "swap_total_gb": _round_gb(swap_total_mb),
        "swap_used_gb": _round_gb(swap_used_mb),
        "total_mb": round(total_mb, 1),
        "available_mb": round(available_mb, 1),
    }


def _self_rss_bytes() -> int:
    if psutil is not None:
        try:
            return int(psutil.Process(os.getpid()).memory_info().rss)
        except Exception:
            pass
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        with open("/proc/self/statm", "r", encoding="ascii") as handle:
            fields = handle.read().split()
        return int(fields[1]) * int(page)
    except Exception:
        return 0


def _self_process_snapshot() -> Dict[str, Any]:
    rss = _self_rss_bytes()
    return {
        "pid": os.getpid(),
        "rss_mb": round(rss / MB, 1),
        "rss_gb": _round_gb(rss / MB),
    }


def _fallback_top_processes(limit: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    try:
        page = os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError):
        return rows
    try:
        entries = list(os.scandir("/proc"))
    except OSError:
        return rows
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/statm", "r",
                      encoding="ascii") as handle:
                rss = int(handle.read().split()[1]) * page
            with open(f"/proc/{entry.name}/comm", "r",
                      encoding="utf-8", errors="replace") as handle:
                name = handle.readline().strip() or f"pid {entry.name}"
        except (OSError, ValueError, IndexError):
            continue
        if rss <= 0:
            continue
        rows.append({"pid": int(entry.name), "name": name[:80],
                     "rss_mb": round(rss / MB, 1),
                     "self": int(entry.name) == os.getpid()})
    rows.sort(key=lambda row: row["rss_mb"], reverse=True)
    return rows[:limit]


def _top_processes(limit: int = TOP_PROCESS_LIMIT) -> List[Dict[str, Any]]:
    """The largest resident processes, for an honest view of what uses RAM.

    This is read-only.  The optimizer never terminates these processes.
    """
    if psutil is None:
        return _fallback_top_processes(limit)
    rows: List[Dict[str, Any]] = []
    try:
        iterator = psutil.process_iter(["pid", "name"])
        for proc in iterator:
            try:
                info = proc.info
                name = str(info.get("name") or "unknown").strip()[:80]
                rss = int(proc.memory_info().rss)
            except (psutil.NoSuchProcess, psutil.AccessDenied,
                    psutil.ZombieProcess, OSError, ValueError):
                continue
            if rss <= 0:
                continue
            pid = int(info.get("pid") or 0)
            rows.append({
                "pid": pid,
                "name": name or "unknown",
                "rss_mb": round(rss / MB, 1),
                "self": pid == os.getpid(),
            })
    except Exception:
        return _fallback_top_processes(limit)
    rows.sort(key=lambda row: row["rss_mb"], reverse=True)
    return rows[:max(1, int(limit))]


def _gpu_snapshot() -> List[Dict[str, Any]]:
    """NVIDIA adapter readings when nvidia-smi is installed.

    Nothing is required here; a machine without an NVIDIA driver simply gets
    an empty list.
    """
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    command = [
        exe,
        "--query-gpu=name,memory.total,memory.used,memory.free,"
        "utilization.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    gpus: List[Dict[str, Any]] = []
    for line in (result.stdout or "").splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 5:
            continue
        try:
            total = float(parts[1])
            used = float(parts[2])
            free = float(parts[3])
            util = float(parts[4])
        except ValueError:
            continue
        gpus.append({
            "name": parts[0],
            "memory_total_mb": round(total, 0),
            "memory_used_mb": round(used, 0),
            "memory_free_mb": round(free, 0),
            "memory_percent": round(
                (used / total * 100.0) if total else 0.0, 1),
            "utilization_percent": round(util, 1),
            "memory_total_gb": _round_gb(total),
            "memory_used_gb": _round_gb(used),
            "memory_free_gb": _round_gb(free),
        })
    return gpus


# ---------------------------------------------------------------------------
# Image pipeline ownership
# ---------------------------------------------------------------------------

def _plugin_manager(app: Any):
    if app is None:
        return None
    manager = getattr(app, "plugin_manager", None)
    return manager if hasattr(manager, "get_plugin") else None


def _image_plugin(app: Any):
    manager = _plugin_manager(app)
    if manager is None:
        return None
    try:
        return manager.get_plugin("ImageGenerationPlugin")
    except Exception:
        return None


def _image_backend(app: Any):
    plugin = _image_plugin(app)
    return getattr(plugin, "local_backend", None) if plugin is not None else None


def _image_model_snapshot(app: Any) -> Dict[str, Any]:
    backend = _image_backend(app)
    if backend is None:
        return {
            "available": False,
            "loaded": False,
            "reason": "Image generation is not loaded in this Sepian instance.",
        }
    try:
        status = backend.status() or {}
    except Exception as exc:
        return {
            "available": True,
            "loaded": False,
            "error": str(exc),
            "reason": "Could not read the local image backend.",
        }
    busy = bool(status.get("busy"))
    if "busy" not in status:
        check = getattr(backend, "is_busy", None)
        if callable(check):
            try:
                busy = bool(check())
            except Exception:
                busy = False
    loaded = bool(status.get("loaded") or status.get("edit_loaded"))
    model = status.get("model") or status.get("edit_model") or ""
    return {
        "available": True,
        "loaded": loaded,
        "busy": busy,
        "mode": str(status.get("mode") or ""),
        "model": str(model or ""),
        "device": str(status.get("device") or ""),
        "edit_model": str(status.get("edit_model") or ""),
        "error": str(status.get("error") or ""),
    }


def _release_image_models(app: Any) -> Dict[str, Any]:
    """Unload the local pipeline only if no image job is using it."""
    backend = _image_backend(app)
    if backend is None:
        return {
            "id": "image_model",
            "ok": True,
            "changed": False,
            "label": "Local image model",
            "detail": "Image generation is not loaded in this Sepian instance.",
        }

    before = _image_model_snapshot(app)
    if not before.get("loaded"):
        return {
            "id": "image_model",
            "ok": True,
            "changed": False,
            "label": "Local image model",
            "detail": "No local image model was resident.",
        }
    if before.get("busy"):
        return {
            "id": "image_model",
            "ok": True,
            "changed": False,
            "label": "Local image model",
            "detail": "A local image job is running, so the model was left "
                      "alone. Try again when it finishes.",
        }

    try:
        unload_if_idle = getattr(backend, "unload_if_idle", None)
        if callable(unload_if_idle):
            result = unload_if_idle() or {}
        else:  # Compatibility with an older backend
            if getattr(backend, "is_busy", lambda: False)():
                result = {"busy": True, "unloaded": False}
            else:
                backend.unload()
                result = {"unloaded": True, "busy": False}
    except Exception as exc:
        return {
            "id": "image_model",
            "ok": False,
            "changed": False,
            "label": "Local image model",
            "detail": f"Could not release the image model: {exc}",
        }

    if result.get("busy"):
        return {
            "id": "image_model",
            "ok": True,
            "changed": False,
            "label": "Local image model",
            "detail": "A local image job is running, so the model was left "
                      "alone. Try again when it finishes.",
        }
    if result.get("unloaded"):
        model = str(result.get("model") or before.get("model") or "")
        name = f" ({model})" if model else ""
        return {
            "id": "image_model",
            "ok": True,
            "changed": True,
            "label": "Local image model",
            "detail": f"Released the idle local model{name}. It will load "
                      "again on the next image request.",
        }
    return {
        "id": "image_model",
        "ok": True,
        "changed": False,
        "label": "Local image model",
        "detail": "No local image model needed releasing.",
    }


# ---------------------------------------------------------------------------
# Process cleanup
# ---------------------------------------------------------------------------

def _trim_cuda_cache() -> Dict[str, Any]:
    """Release PyTorch's unused CUDA cache without importing torch.

    The image backend already empties the CUDA cache when it unloads.  This
    catches the case where torch is resident for another feature but no image
    pipeline is loaded.
    """
    torch = sys.modules.get("torch")
    if torch is None:
        return {
            "id": "cuda",
            "ok": True,
            "changed": False,
            "label": "GPU cache",
            "detail": "PyTorch was not resident, so there was no GPU cache "
                      "held by Sepian.",
        }
    try:
        cuda = getattr(torch, "cuda", None)
        if cuda is None or not cuda.is_available():
            return {
                "id": "cuda",
                "ok": True,
                "changed": False,
                "label": "GPU cache",
                "detail": "No CUDA device is available.",
            }
        cuda.empty_cache()
        return {
            "id": "cuda",
            "ok": True,
            "changed": True,
            "label": "GPU cache",
            "detail": "Released PyTorch's unused CUDA blocks.",
        }
    except Exception as exc:
        return {
            "id": "cuda",
            "ok": False,
            "changed": False,
            "label": "GPU cache",
            "detail": f"Could not clear the GPU cache: {exc}",
        }


def _malloc_trim() -> bool:
    """Ask glibc to return free arena pages to the kernel, when supported."""
    try:
        libc = ctypes.CDLL("libc.so.6")
        trim = libc.malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
        return True
    except (OSError, AttributeError, TypeError):
        return False


def _trim_python_heap() -> Dict[str, Any]:
    collected = 0
    for _ in range(2):
        try:
            collected += int(gc.collect())
        except Exception:
            pass
    trimmed = _malloc_trim()
    if trimmed:
        detail = ("Collected Python garbage and returned free heap pages "
                  "to the system.")
    else:
        detail = "Collected Python garbage. Heap trimming is unavailable here."
    if collected:
        detail += f" Reclaimed {collected} tracked objects."
    return {
        "id": "heap",
        "ok": True,
        "changed": bool(collected or trimmed),
        "label": "Sepian's Python heap",
        "detail": detail,
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _advice(memory: Dict[str, Any], image: Dict[str, Any]) -> str:
    total = float(memory.get("total_gb") or 0)
    available = float(memory.get("available_gb") or 0)
    ratio = (available / total) if total else 1.0
    if ratio < 0.10:
        return ("System memory is tight. Release the idle image model and "
                "close a large unused application before a local edit.")
    if ratio < 0.18:
        return ("Headroom is getting thin. Optimizing now frees Sepian's "
                "idle image model before the next edit.")
    if image.get("busy"):
        return ("An image job is running. Leave it alone; optimize again "
                "when it finishes to release its model.")
    if image.get("loaded"):
        return ("There is room to work. The loaded image model can still be "
                "released when you want its RAM and VRAM back.")
    return "There is comfortable headroom for Sepian's next image edit."


def snapshot(app: Any = None) -> Dict[str, Any]:
    """A read-only view of RAM, swap, GPU, image model and top processes."""
    memory = _memory_snapshot()
    image = _image_model_snapshot(app)
    gpus = _gpu_snapshot()
    return {
        "ok": True,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "memory": memory,
        "process": _self_process_snapshot(),
        "image_model": image,
        "gpus": gpus,
        "top_processes": _top_processes(),
        "advice": _advice(memory, image),
    }


def optimize(app: Any = None, unload_models: bool = True) -> Dict[str, Any]:
    """Release idle Sepian-owned memory and report what actually changed.

    The operation is intentionally conservative: it never touches another
    process, never deletes image files and never requires elevation.
    """
    started = time.time()
    before = snapshot(app)
    actions: List[Dict[str, Any]] = []

    if unload_models:
        actions.append(_release_image_models(app))
    else:
        actions.append({
            "id": "image_model",
            "ok": True,
            "changed": False,
            "label": "Local image model",
            "detail": "The model was kept because unloading was disabled.",
        })
    actions.append(_trim_cuda_cache())
    actions.append(_trim_python_heap())

    after = snapshot(app)
    rss_before = float(before.get("process", {}).get("rss_mb") or 0)
    rss_after = float(after.get("process", {}).get("rss_mb") or 0)
    rss_freed = max(0.0, rss_before - rss_after)
    available_before = float(
        before.get("memory", {}).get("available_mb") or 0)
    available_after = float(
        after.get("memory", {}).get("available_mb") or 0)

    unloaded = any(
        action.get("id") == "image_model" and action.get("changed")
        for action in actions
    )
    if unloaded:
        summary = f"Released the idle local image model and freed " \
                  f"{rss_freed:.0f} MB of Sepian's resident memory."
    elif rss_freed >= 32:
        summary = (f"Sepian returned {rss_freed:.0f} MB of resident memory "
                   "to the system.")
    else:
        summary = ("Sepian had no large idle allocation to release. System "
                   "memory was not disturbed.")

    available_now = float(after.get("memory", {}).get("available_gb") or 0)
    if available_now:
        summary += f" {available_now:.2f} GB is available now."

    return {
        "ok": True,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "seconds": round(time.time() - started, 2),
        "summary": summary,
        "actions": actions,
        "rss_freed_mb": round(rss_freed, 1),
        "available_change_mb": round(available_after - available_before, 1),
        "before": before,
        "after": after,
    }


if __name__ == "__main__":  # pragma: no cover - manual smoke test
    import json
    print(json.dumps(snapshot(), indent=2))
