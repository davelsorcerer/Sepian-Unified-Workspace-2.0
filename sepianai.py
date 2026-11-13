#!/usr/bin/env python3
# -*- coding: utf-8 -*-


"""
sepianai.py -- entry point for the Sepian AI assistant.

This used to be a single 7,616-line file. It is now a thin shell:

    sepian_env.py        import-time side effects, optional deps, paths
    sepian_defaults.py   DEFAULT_CONFIG + terminal command lists
    sepian_text.py       tool-call parsing, internal-note splitting, truncation,
                         wire format
    sepian_llm.py        streaming/non-streaming requests, discovery
    sepian_audio.py      microphone / audio-device probing
    sepian_tts.py        visemes, TTSManager, VoiceManager
    sepian_head.py       VisualHead (face, gaze, moods, animations)
    sepian_cli.py        --reindex / --recall
    sepian_app_*.py      SepianApp split into mixins:
        _core construction, bridges, config, persistence, display
        _ui    Tk panes, wizard, settings, attachments
        _llm   send path, tool execution, system prompt
        _voice wake word, push-to-talk, barge-in, speaking
        _console terminal pane, video call pane
        _approval shell/dev approval modals, pending list, dev mode

Everything the old module exposed is re-exported below, so
`from sepianai import SepianApp, PIL_AVAILABLE, VIDEO_CHAT_LINES`
and friends keep working for plugins and tests.
"""


# --- original import block (kept verbatim so the module namespace
#     matches what plugins/tests already reach for) ---


import os
from mood_controller import MoodController
import faulthandler
import warnings
import time
import threading
import re
import tempfile
import queue
import io
import contextlib
import asyncio
import random
import struct
import math
import subprocess
import shutil
import base64
import socket
import sys
import json
from urllib.parse import urlparse
from sepian_bus import SepianBus
from sepian_sul import SepianSUL
from pathlib import Path
import websocket
import tkinter as tk
from tkinter import ttk, scrolledtext, font, messagebox, filedialog
import urllib.request
import urllib.error
from difflib import SequenceMatcher
import sepian_config
import sepian_utils
from xenon_sender_audio import SepianXenonSender
from sepian_link_client import SepianLinkClient
from emotion_classifier import EmotionClassifier
from emotion_engine import EmotionEngine
from llm_utils import (
    _trim_leading_non_user,
    _truncate_messages_for_persistence,
    convert_messages_for_server,
    parse_tool_calls,
)


# --- import-time side effects and optional dependencies ---


from sepian_env import (    BASE_DIR, CHAT_HISTORY_FILE, CONFIG_DIR, CONFIG_FILE,
    EDGE_TTS_AVAILABLE, Image, ImageGrab, ImageTk, MEMORY_AVAILABLE,
    MemoryPlugin, NEURAL_VAD_AVAILABLE, NeuralVAD, PIL_AVAILABLE,
    PLUGIN_MANAGER_AVAILABLE, PROMPTS_AVAILABLE, PYGAME_AVAILABLE,
    PluginManager, REQUESTS_AVAILABLE, SR_AVAILABLE, WHISPER_AVAILABLE,
    XENON_URL, _RealPluginManager, _alsa_silenced, _prompts,
    _silence_stderr, _whisper_check, append_chat_log, build_prompt_extras,
    edge_tts, migrate_legacy_history, pygame, requests, sr,
    startup_prune_logs, whisper,
)
from sepian_audio import (    _audio_tools, _safe_enumerate_microphones, detect_audio_tools,
    get_audio_duration, list_input_devices,
)
from sepian_cli import _cli_load_config, _cli_recall, _cli_reindex
from sepian_defaults import (    DEFAULT_CONFIG, INTERACTIVE_CMDS, PYTHON_CMDS, SHELL_CMDS,
    TERM_WRAPPERS, VIDEO_CHAT_LINES,
)
from sepian_head import VisualHead, _anim_key, _natural_key, _picture_names
from sepian_llm import (    _scan_for_ollama, list_models, non_streaming_request,
    stream_llm_response, test_server_connection,
)
from sepian_text import (    TOOL_CALL_RE, TOOL_CALL_RE_FENCED, VISION_MODEL_PATTERNS,
    _CLAIM_PHRASES, _READ_FILE_HEAD_LINES, _READ_FILE_TAIL_LINES,
    _REASONING_WRAPPER_RES, _TOOL_CALL_STRIP_RE, _TOOL_RESULT_HARD_LIMIT,
    _TOOL_RESULT_SOFT_LIMIT, _find_balanced_json_objects, _head_tail,
    _reply_claims_action_without_call, _strip_reasoning_wrappers,
    _strip_tool_calls_from_message, _strip_tool_calls_from_messages,
    _summarise_read_file, _truncate_tool_result_content,
    _truncate_tool_results_in_messages, convert_messages_for_server,
    image_to_base64, is_vision_model,
)
from sepian_tts import (    LETTER_TO_VISEME, TTSManager, VoiceManager, text_to_viseme_sequence,
)


# --- SepianApp: the same 112 members, filed by concern ---


from sepian_app_core import AppCore
from sepian_app_ui import AppUI
from sepian_app_llm import AppLLM
from sepian_app_voice import AppVoice
from sepian_app_console import AppConsole
from sepian_app_approval import AppApproval


class SepianApp(AppApproval, AppVoice, AppLLM, AppConsole, AppUI, AppCore):


    """Sepian's Tk application, assembled from concern-based mixins.

    The method bodies are byte-identical to the old single-class
    version; they are just filed under the module that owns the
    concern (see the class list above). MRO order is approval ->
    voice -> llm -> console -> ui -> core; no method is defined
    twice, so the ordering cannot change behaviour.
    """


if __name__ == "__main__":
    # CLI surface:
    #   * --reindex [SECTION] [--force] rebuilds the embedding npz
    #     from the current notebook and exits. (Step 3 build path.)
    #   * --recall "QUERY" [--k N] [--threshold T] [--raw] runs the
    #     Step 4 on-demand recall + synthesis and exits. (Step 4
    #     query path. See real_boy.md.)
    #   * No flags launches the GUI as before.
    import argparse
    _parser = argparse.ArgumentParser(
        prog="sepianai.py",
        description=("Sepian AI Assistant. Run with no args for the "
                     "GUI, or use --reindex / --recall for offline "
                     "embedding and recall operations."),
        add_help=True,
    )
    _parser.add_argument(
        "--reindex", nargs="?", const="", default=None,
        metavar="SECTION",
        help=("Rebuild the embeddings npz and exit. Optionally pass "
              "a SECTION name to re-embed just that section."),
    )
    _parser.add_argument(
        "--force", action="store_true",
        help=("With --reindex: re-embed every section even if its "
              "text hash matches the stored one."),
    )
    _parser.add_argument(
        "--recall", default=None, metavar="QUERY",
        help=("Step 4: run hybrid_recall on QUERY and print a "
              "deterministic or LLM-synthesized answer. See "
              "real_boy.md. Combine with --k, --threshold, --raw."),
    )
    _parser.add_argument(
        "--k", type=int, default=None,
        help=("With --recall: top-k sections to retrieve (default 3)."),
    )
    _parser.add_argument(
        "--threshold", type=float, default=None,
        help=("With --recall: confidence threshold for the "
              "deterministic vs LLM gate (default 0.6)."),
    )
    _parser.add_argument(
        "--raw", action="store_true",
        help=("With --recall: print the bundle as JSON and skip "
              "synthesis."),
    )
    _cli_args, _unknown = _parser.parse_known_args()
    if _cli_args.recall is not None:
        _cli_recall(
            query=_cli_args.recall,
            k=_cli_args.k,
            threshold=_cli_args.threshold,
            raw=_cli_args.raw,
        )
    if _cli_args.reindex is not None:
        _section = (_cli_args.reindex or "").strip() or None
        _cli_reindex(section=_section, force=_cli_args.force)

    root = tk.Tk()
    root.title("Sepian-Unified-Workspace 2.0")
    root.geometry("950x520+100+100")
    root.minsize(900, 450)
    root.maxsize(1280, 720)
    try:
        root.wm_state("normal")  # ensure not maximized by WM
    except Exception:
        pass

    # Mutter keeps re-maximizing the window after creation; force the
    # intended geometry again once the window is mapped so the chat input
    # and buttons stay visible on a 1280x720 screen.
    def _force_geometry(_event=None):
        try:
            root.geometry("950x520+100+100")
            root.wm_state("normal")
        except Exception:
            pass
    root.bind("<Map>", _force_geometry, add="+")
    root.bind("<Configure>", lambda e: _force_geometry() if e.widget is root else None, add="+")

    app = SepianApp(root)
    try: root.mainloop()
    except KeyboardInterrupt: app._on_close()
