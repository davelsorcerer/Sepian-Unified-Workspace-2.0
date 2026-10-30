"""Static configuration: DEFAULT_CONFIG and the command/category
lists the terminal and prompt code classify input against.
"""

# --- T> interactive commands --------------------------------------------
# Batch subprocess hands a program pipes, never a TTY, so ncurses/TUI
# programs die instantly ("Standard input is not a terminal"). T> lines
# naming these open an embedded xterm pane and run under a real PTY
# instead (see SepianApp._run_interactive_terminal). Module-level so
# tests can import the sets directly.
TERM_WRAPPERS = {"sudo", "doas", "env"}          # skipped before real name

SHELL_CMDS = {"bash", "sh", "zsh", "dash", "fish", "ksh"}

PYTHON_CMDS = {"python", "python3", "ipython"}

INTERACTIVE_CMDS = {
    "nano", "pico", "vi", "vim", "nvim", "emacs", "micro", "hx", "helix",
    "htop", "btop", "top", "less", "more", "man", "tmux", "screen",
    "ssh", "telnet", "fzf", "ranger", "mc", "w3m", "lynx", "watch",
    "visudo", "passwd",
}

# Visible chat text lines while a video-call browser covers the chat
# area (the rest of the chat region becomes the video pane).
VIDEO_CHAT_LINES = 4

DEFAULT_CONFIG = {
    # Default to localhost:11434 — that's Ollama's standard default and works
    # out of the box on any machine where Ollama is running. Users on a
    # different network or running Ollama on another box can override via
    # the Settings dialog or the first-run setup wizard. We do NOT bake a
    # specific LAN IP here so a fresh install works on any network.
    "server_url": "http://localhost:11434",
    "model": "llama3.1:8b",
    "server_type": "ollama",
    "request_timeout": 90,
    "stream_chunk_timeout": 60,
    # The system_prompt is built dynamically by prompts.build_system_prompt()
    # at startup (and on Dev Mode toggle). The cfg["system_prompt"] key is
    # reserved for users who want to inject a *custom suffix* after the
    # built-in content -- leave empty unless you know you want that.
    "system_prompt": "",
    "wake_word": "adam",
    "wake_sensitivity": 0.5,
    # PortAudio default device. Override in Settings to pick a specific mic.
    "mic_device": "default",
    # Capture gain (%) enforced on the Pulse default source at startup.
    # The desktop mixer drifts, and when it drifts DOWN the failure is
    # silent: the wake loop gates on RMS and simply never fires, so Adam
    # goes deaf with no error anywhere. 0 disables the enforcement.
    "mic_gain": 75,
    "tts_voice": "en-GB-RyanNeural",
    "whisper_model": "base",
    # Device used for Whisper inference. "cpu" is the safe default — the
    # +cu130 torch wheel in this venv has a kernel mismatch on the host
    # GPU (cudaErrorNoKernelImageForDevice). Set to "cuda" once torch and
    # the driver are aligned, or to a specific device like "cuda:0".
    "whisper_device": "cpu",
    "energy_threshold": 300,
    "pause_threshold": 2.0,
    "phrase_time_limit_wake": 2,
    "phrase_time_limit_cmd": 20,
    "sample_rate": 16000,
    "channels": 1,
    "tts_backend": "auto",
    "tts_debug": True,
    "tts_audio_latency_offset": 0.0,
    "echo_suppression": True,
    "echo_buffer_seconds": 2.5,
    "barge_in_enabled": False,
    "barge_mode": True,
    "wake_check_interval": 1.0,
    "num_ctx": 8192,
    "temperature": 0.2,
    "keep_alive": "30m",
    "stream_fallback": True,
    "suppress_thinking": True,
    "show_thinking_to_user": False,
    "max_tool_calls_per_turn": 3,
    # ----- Tool-call animation ("readyfire" chair sequence) -----
    # The first time a tool is called in a turn the head plays chair1..chair7
    # from tool_anim_dir, one frame every tool_anim_frame_seconds, then holds
    # the last frame until the model's reply is about to land. Directory is
    # tried first, then <project>/readyfire as a fallback. Disable with
    # tool_anim_enabled = False (the old head-turn overlay then still runs).
    "tool_anim_enabled": True,
    "tool_anim_dir": "/home/davel/Downloads/readyfire",
    "tool_anim_frame_seconds": 0.75,
    # ----- Face-mood overlays (cosmetic "expression" tools) -----
    # Every picture in this folder becomes a tool whose name is the filename
    # minus extension (smile.png -> command "smile"). Blank = <project>/
    # sepianfacemood. These calls never start the tool-wait chair animation.
    # A SUBFOLDER of it becomes an animation tool instead: its pictures play
    # one per face_anim_frame_seconds, looping, for face_anim_duration
    # seconds (subfolder turn/ holding turn1.png, turn2.png, turn3.png ->
    # command "turn"). "clear" stops both.
    "face_mood_dir": "",
    "face_anim_frame_seconds": 0.75,
    "face_anim_duration": 30.0,
    # ----- Person detector mode -----
    # "wake"   -> a detected person greets, wakes the voice into active
    #             listen and triggers a camera description.
    # "follow" -> he only tracks the person with his eyes/head; nothing is
    #             spoken and the voice is never touched.
    # Eyes/head follow in both modes. Also switchable from the Detector
    # menu; the menu writes the chosen value back here.
    "person_mode": "wake",
    # Master switch for the OpenCV person detector process, written by
    # the Detector menu checkbutton. Off frees ~1.5 CPU cores (the
    # detector is the heaviest thing on this box) but stops gaze/wake
    # — read at boot by ManagerPlugin, not just at toggle time.
    "person_detector_enabled": True,
    # Rolling context window: keep at most the last N messages / chars
    # when sending to the LLM. The full history stays in memory and on
    # disk so the user can scroll back; only the slice sent over the
    # wire is bounded, which prevents context-window overflow on long
    # sessions.
    "enable_context_capping": True,
    "max_history_messages": 24,
    "max_history_chars": 50_000,
    "preload_on_start": True,
    "preload_prompt": "hi",
    "force_non_streaming": False,
    "max_retries": 2,
    "retry_backoff": 2.0,
    "image_max_size": 1024,
    "image_jpeg_quality": 85,
    "save_images_in_history": True,
    # ----- Boundary Layer (mychoice.md): the right to refuse -----
    "boundary_enabled": True,
    # REQUIRED: who is speaking. Sepian will not answer an unidentified
    # speaker when boundary_require_identity is True. Face recognition
    # will fill this automatically once the Xeon server is back; until
    # then it is set in Settings or with "/whoami <name>".
    "boundary_user": "",
    "boundary_require_identity": True,
    # Face recognition (the Xeon server). "" = off, which is the current
    # state: Sepian asks "/whoami <name>" instead. Point this at the
    # recognizer when the server is back, e.g. "http://10.0.0.131:8080".
    "boundary_face_url": "",
    "boundary_face_camera": 0,
    # ----- Messenger video calls (VideoCallPlugin) -----
    # True = Adam picks up an incoming Messenger call by himself; the
    # caller still only ever sees the virtual camera, never the real
    # webcam. False = each ring is announced in chat and he waits for
    # "answer the call". Toggled from Menu -> Messenger.
    "video_auto_answer": False,
    # ----- Self-development mode (gated by approval UI) -----
    "dev_mode_enabled": False,    "dev_allowed_paths": [
        "/home/davel/Sepian-Unified-Workspace",
    ],
    "dev_chat_fallback_enabled": True,  # /approve <id> / /reject <id>
    # ----- Persistent memory (PLAN.md) -----
    # When False (the new default), the LLM sees only the system
    # prompt + notebook at session start. The full chat log is still
    # recorded to disk and can be searched via the grep_log tool.
    # When True, behaviour matches the previous release (full history
    # loaded into self.messages, capped before send).
    "inject_history_into_context": False,
    # Maximum size of notebook.md in characters. When an update pushes
    # the file over this cap, the oldest sections are dropped until
    # under the cap. The header is always preserved. The "Don't
    # Forget" section is protected from this trim.
    "notebook_max_chars": 8000,
    # Maximum size of the reserved "Don't Forget" section. When an
    # add_dont_forget pushes the section over this cap, the oldest
    # entries are dropped (FIFO) until under the cap.
    "dont_forget_max_chars": 2000,
    # Chat log files older than this many days are deleted on startup.
    # 0 (or negative) = NEVER delete them: the dated logs under
    # docs/chat_log/ are the only durable record of past conversations,
    # and 30 days meant everything older than a month silently vanished
    # at every launch — which made any "remember months ago" behaviour
    # impossible no matter how good the recall side is.
    "log_max_days": 0,
    # Whether to record every turn to the chat log.
    "log_enabled": True,
    # Override locations (blank = use defaults under the workspace).
    "notebook_path": "",
    "log_path": "",
    # One-shot migration marker. Set to True automatically the first
    # time the legacy chat_history.json is appended to the dated log.
    "migrated_history_v1": False,
    # ----- Recent context injection (PLAN.md option A3) -----
    # At session start (and after long idle gaps), inject the most
    # recent user/assistant exchanges from docs/chat_log/ as a system
    # message so the model can see the trailing conversation without
    # the full history being in self.messages. Not persisted anywhere.
    "recent_context_max_messages": 10,
    "recent_context_max_chars": 3000,
    # Rebuild the cached recent-context block only after this many
    # seconds of idle time, so a long-running session doesn't re-read
    # the log on every LLM call.
    "recent_context_refresh_seconds": 1800,
    # ----- Auto-recall (always-on associative retrieval) -----
    # Calls recall() against the current user message on every LLM
    # call and injects the top results as a system message between
    # the recent-context block and the user message. Gives the model
    # associative lookup without making it remember to call a tool.
    # On by default per the 2026-08-23 design decision ("always
    # fire"); flip to False for installations where the per-turn
    # recall overhead is undesirable.
    "auto_recall_enabled": True,
    "auto_recall_k": 3,
    "auto_recall_max_chars": 600,
    # When True, the always-on auto_recall uses tag-only scoring
    # (skip body-keyword matching). Off by default: the always-on
    # path is meant to be associative (partial matches welcome).
    # Flip to True when you want cleaner top-k results for short,
    # ambiguous queries and don't mind losing partial keyword hits.
    "auto_recall_tag_only": False,
    # Scoring mode for the always-on recall above:
    #   "tag"    -- tag overlap + keyword bonus over notebook sections
    #               (pure text match; what this ran until 2026-10-25)
    #   "hybrid" -- blend that with semantic cosine similarity against
    #               the embedding index (memory.hybrid_recall, weighted
    #               by embed_weight, default 0.6). Falls back to "tag"
    #               on its own when the npz is missing or the embedding
    #               endpoint is unreachable, so it is safe to leave on.
    "auto_recall_mode": "hybrid",
    # Where the embedding model is served. This Ollama host has
    # nomic-embed-text pulled.
    "embeddings_url": "http://10.0.0.131:11434",
    # Indexing budget for --reindex / the reindex_embeddings tool.
    # Slow is acceptable here: it is a one-shot rebuild, not a turn.
    "embeddings_timeout_s": 45,
    "embeddings_retries": 2,
    # Per-turn recall budget (hybrid_recall embedding the query). Keep
    # this SMALL: it is spent on every LLM call. On timeout hybrid
    # silently falls back to tag/keyword scoring, so a slow or dead
    # endpoint costs a moment rather than freezing the chat (~91s was
    # the inherited indexing budget: 30s x 3 attempts).
    "embeddings_recall_timeout_s": 6,
    "embeddings_recall_retries": 0,
    # Optional overrides, both defaulting inside memory.py:
    # "embeddings_model": "nomic-embed-text",   # 768-d
    # "embed_weight": 0.6,                      # semantic share of hybrid
}
