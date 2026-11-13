"""Bootstrap: import-time side effects, optional dependency
detection, and the paths the app resolves everything else from.

Importing this module runs the same side effects the old monolithic
sepianai.py ran (faulthandler, ALSA silencing, config dir creation),
exactly once, because sepianai.py imports it first.
"""

import contextlib
import faulthandler
import io
import os
import sepian_config
import sepian_utils
import sys
import warnings

from pathlib import Path

faulthandler.enable(all_threads=True)

warnings.filterwarnings("ignore")

# Initialize System Utilities
_alsa_silenced = sepian_utils.install_alsa_silencer()

if _alsa_silenced:
    print("[Sepian] ALSA error handler installed")

sepian_utils.ensure_local_xenon()

# Alias config for backward compatibility if needed
XENON_URL = sepian_config.XENON_URL

try:
    from neural_vad import NeuralVAD
    NEURAL_VAD_AVAILABLE = True
except Exception as _vad_err:
    NeuralVAD = None
    NEURAL_VAD_AVAILABLE = False
    print(f"[Sepian] neural_vad module not loaded: {_vad_err}")

try:
    from memory import MemoryPlugin, append_chat_log, build_prompt_extras
    from memory import startup_prune_logs, migrate_legacy_history
    MEMORY_AVAILABLE = True
except Exception as _mem_err:
    MemoryPlugin = None
    append_chat_log = None
    build_prompt_extras = None
    startup_prune_logs = None
    migrate_legacy_history = None
    MEMORY_AVAILABLE = False
    print(f"[Sepian] memory module not loaded: {_mem_err}")

try:
    import prompts as _prompts
    PROMPTS_AVAILABLE = True
except Exception as _prompts_err:
    _prompts = None
    PROMPTS_AVAILABLE = False
    print(f"[Sepian] prompts module not loaded: {_prompts_err}")

# Resolve paths relative to this script's location so the app works regardless
# of the current working directory (e.g. when launched from a .desktop file).
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

PIL_AVAILABLE = False

SR_AVAILABLE = False

WHISPER_AVAILABLE = False

PYGAME_AVAILABLE = False

EDGE_TTS_AVAILABLE = False

REQUESTS_AVAILABLE = False

try:
    from PIL import Image, ImageTk, ImageGrab
    PIL_AVAILABLE = True
except ImportError:
    pass

try:
    import speech_recognition as sr
    SR_AVAILABLE = True
except ImportError:
    pass

try:
    import whisper as _whisper_check
    if not hasattr(_whisper_check, "load_model"):
        # A different package named `whisper` (commonly CMU's time-series DB,
        # file: site-packages/whisper.py) is shadowing openai-whisper.
        # Surface a clear error so the user knows what to fix.
        print(
            "[Sepian] WARNING: a 'whisper' module was found at "
            f"{getattr(_whisper_check, '__file__', '?')}, but it has no "
            "'load_model' attribute. This is NOT openai-whisper. "
            "Install the real package with:\n"
            "    pip install -U openai-whisper\n"
            "or, if the conflict persists, rename/remove the conflicting "
            "site-packages/whisper.py and reinstall openai-whisper.",
            flush=True,
        )
        whisper = None  # type: ignore
        WHISPER_AVAILABLE = False
    else:
        whisper = _whisper_check
        WHISPER_AVAILABLE = True
except ImportError:
    whisper = None  # type: ignore
    WHISPER_AVAILABLE = False


def _cuda_available():
    """Can the installed PyTorch build actually reach a GPU?"""
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def resolve_whisper_device(device="auto"):
    """Turn a config value into a concrete Whisper device.

    "auto" chooses CUDA when PyTorch can see one, so a machine with a
    usable GPU does not have to be configured by hand. Any explicit value
    is returned unchanged for load_whisper_model to try.
    """
    value = str(device or "auto").strip().lower()
    if value in ("", "auto"):
        return "cuda" if _cuda_available() else "cpu"
    return value


def load_whisper_model(name, device="auto"):
    """Load Whisper, falling back to CPU if the requested GPU cannot load.

    Returns (model, actual_device). A CUDA load can fail for reasons that
    have nothing to do with the model (a driver/kernel mismatch, a GPU
    already full, or an unavailable device); losing wake-word detection
    entirely is a worse outcome than running the same model on CPU.
    """
    if whisper is None:
        raise RuntimeError("openai-whisper is not available")
    requested = resolve_whisper_device(device)
    attempts = [requested]
    if requested.startswith("cuda"):
        attempts.append("cpu")
    last_error = None
    for attempt in attempts:
        if attempt.startswith("cuda") and not _cuda_available():
            last_error = RuntimeError("CUDA is not available to PyTorch")
            continue
        try:
            model = whisper.load_model(str(name), device=attempt)
        except Exception as exc:
            last_error = exc
            print(f"[Whisper] load on {attempt} failed: {exc}", flush=True)
            continue
        if attempt != requested:
            print(f"[Whisper] using CPU fallback after {requested} failed",
                  flush=True)
        return model, attempt
    raise last_error or RuntimeError("Whisper could not be loaded")


def whisper_fp16(model):
    """FP16 only on CUDA; CPU Whisper requires FP32."""
    return getattr(getattr(model, "device", None), "type", "") == "cuda"


try:
    import pygame
    PYGAME_AVAILABLE = True
except ImportError:
    pass

try:
    import edge_tts
    # 7.2.8's WebSocket handshake was rejected by Microsoft (403 on the
    # Sec-MS-GEC token); 7.3.1 signs it correctly, so this now reports
    # what actually imports. espeak-ng stays the fallback in
    # sepian_tts._generate_mp3 if a future handshake breaks again.
    EDGE_TTS_AVAILABLE = True
except ImportError:
    edge_tts = None  # type: ignore
    EDGE_TTS_AVAILABLE = False

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    pass

@contextlib.contextmanager
def _silence_stderr():
    old = sys.stderr
    try:
        sys.stderr = io.StringIO()
        yield
    finally:
        sys.stderr = old

CONFIG_DIR = Path.home() / "sepian_server_mount"

CONFIG_FILE = CONFIG_DIR / "config.json"

CHAT_HISTORY_FILE = CONFIG_DIR / "chat_history.json"

CONFIG_DIR.mkdir(parents=True, exist_ok=True)

try:
    from plugin_manager import PluginManager as _RealPluginManager
    PLUGIN_MANAGER_AVAILABLE = True
except ImportError:
    PLUGIN_MANAGER_AVAILABLE = False
    class _RealPluginManager:
        def __init__(self, *a, **k): self.commands = []
        def register(self, p): pass
        def load_from_directory(self): pass
        def get_all_commands(self): return []
        def get_all_plugins(self): return []
        def try_voice_command(self, text): return None
        def execute_command(self, *a, **k): return {"error": "plugins not installed"}

PluginManager = _RealPluginManager
