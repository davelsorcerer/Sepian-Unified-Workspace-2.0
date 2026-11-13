"""Discover and close running Layer Cam and Sepian instances.

The browser's Instances menu is deliberately limited to a known set of
programs. It never trusts an arbitrary PID from the client: the PID and its
start time are revalidated against the process command line before SIGTERM.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import psutil
except ImportError:  # pragma: no cover - the web server's venv has psutil
    psutil = None

PROGRAM_ORDER: Tuple[str, ...] = (
    "Layer Cam",
    "Sepian Web",
    "Sepian Desktop",
)

_SCRIPT_LABELS: Tuple[Tuple[str, str], ...] = (
    ("Sepian Web", "sepian_web.py"),
    ("Sepian Desktop", "sepianai.py"),
)


def _looks_like_python(argv: Sequence[str]) -> bool:
    """Reject shell helpers whose arguments merely mention a script name."""
    if not argv:
        return False
    name = Path(str(argv[0])).name.casefold()
    return name == "python" or bool(re.fullmatch(r"python\d+(?:\.\d+)?", name))


def _is_layer_cam_arg(value: str) -> bool:
    normalized = str(value or "").replace("\\", "/").rstrip("/")
    return normalized == "layer_cam/app.py" or normalized.endswith("/layer_cam/app.py")


def detect_program(argv: Optional[Sequence[str]]) -> Optional[str]:
    """Return the monitored program name for a process command line."""
    args = [str(arg) for arg in (argv or []) if str(arg)]
    if not _looks_like_python(args):
        return None
    script_args = args[1:]
    if any(_is_layer_cam_arg(arg) for arg in script_args):
        return "Layer Cam"
    for label, script in _SCRIPT_LABELS:
        if any(Path(arg).name == script for arg in script_args):
            return label
    return None


def _proc_info(proc: Any, current_pid: int) -> Optional[Dict[str, Any]]:
    """Convert one psutil process into a safe, minimal instance record."""
    try:
        info = getattr(proc, "info", {}) or {}
        pid = int(info.get("pid", proc.pid))
        status = info.get("status")
        if status == getattr(psutil, "STATUS_ZOMBIE", "zombie"):
            return None
        argv = info.get("cmdline")
        if argv is None:
            argv = proc.cmdline()
        program = detect_program(argv)
        if program is None:
            return None
        created = info.get("create_time")
        if created is None:
            created = proc.create_time()
        if created is None:
            return None
        return {
            "program": program,
            "pid": pid,
            "start_time": round(float(created), 6),
            "current": pid == current_pid,
            "can_close": pid != current_pid,
        }
    except Exception:
        # Permissions, races and processes exiting mid-scan are all noise.
        return None


def list_instances() -> Dict[str, Any]:
    """List the running Layer Cam and Sepian instances for the browser."""
    if psutil is None:
        return {"ok": False, "error": "psutil is not available"}

    current_pid = os.getpid()
    instances: List[Dict[str, Any]] = []
    try:
        iterator = psutil.process_iter(
            attrs=["pid", "cmdline", "create_time", "status"])
        for proc in iterator:
            item = _proc_info(proc, current_pid)
            if item is not None:
                instances.append(item)
    except Exception as exc:
        return {"ok": False, "error": f"Could not inspect processes: {exc}"}

    order = {name: index for index, name in enumerate(PROGRAM_ORDER)}
    instances.sort(key=lambda item: (order.get(item["program"], 99), item["pid"]))
    return {"ok": True, "instances": instances, "count": len(instances)}


def close_instance(pid: Any, start_time: Any = None) -> Dict[str, Any]:
    """Terminate one monitored instance after revalidating its identity."""
    if psutil is None:
        return {"ok": False, "error": "psutil is not available"}
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return {"ok": False, "error": "A valid instance PID is required"}
    if pid_int <= 0:
        return {"ok": False, "error": "A valid instance PID is required"}
    if pid_int == os.getpid():
        return {"ok": False, "error": "This Sepian session cannot close itself"}
    if start_time is None:
        return {"ok": False, "error": "A start time is required"}

    try:
        expected_start = float(start_time)
    except (TypeError, ValueError):
        return {"ok": False, "error": "A valid start time is required"}

    try:
        proc = psutil.Process(pid_int)
        argv = proc.cmdline()
        program = detect_program(argv)
        if program is None:
            return {"ok": False, "error": "That process is not a Layer Cam or Sepian instance"}
        actual_start = float(proc.create_time())
        if abs(actual_start - expected_start) > 0.1:
            return {"ok": False, "error": "That instance changed; refresh the list"}
        proc.terminate()
    except psutil.NoSuchProcess:
        return {"ok": False, "error": "That instance is no longer running"}
    except psutil.AccessDenied:
        return {"ok": False, "error": "Permission denied while closing that instance"}
    except Exception as exc:
        return {"ok": False, "error": f"Could not close that instance: {exc}"}

    return {
        "ok": True,
        "program": program,
        "pid": pid_int,
        "message": f"Closing {program} (PID {pid_int})…",
    }


__all__ = ["PROGRAM_ORDER", "detect_program", "list_instances", "close_instance"]
