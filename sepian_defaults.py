"""Static configuration: DEFAULT_CONFIG and the command/category
lists the terminal and prompt code classify input against.
"""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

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
    # Seconds of the previous wake window carried into the next one, so a
    # name spoken across the window seam is transcribed whole at least
    # once instead of as two sub-word halves.
    "wake_overlap_s": 0.5,
    # Minimum energy a wake window must reach before Whisper is called.
    # (The loop previously gated at a hardcoded 100 while ambient in this
    # room measures ~758 RMS — i.e. it transcribed everything.)
    "wake_rms_threshold": 300,
    # Gate = max(wake_rms_threshold, rolling noise floor * this factor).
    # Raise it if noise is transcribed / hallucinated wakes appear;
    # lower it (e.g. 1.2) if a quiet call is being missed. The floor only
    # moves on windows judged to BE noise, so speech never pushes it up.
    "wake_gate_factor": 1.6,
    # What the wake word is allowed to mean: 'acknowledge' chimes and stays
    # idle, 'command' takes one command then waits for the name again,
    # 'conversation' drops straight into continuous listening.
    "wake_mode": "command",
    # Audible confirmation that the name landed. 'off' silences it.
    "wake_ack_tone": "chime",
    "wake_ack_volume": 60,
    # PortAudio default device. Override in Settings to pick a specific mic.
    "mic_device": "default",
    # Capture gain (%) enforced on the Pulse default source at startup.
    # The desktop mixer drifts, and when it drifts DOWN the failure is
    # silent: the wake loop gates on RMS and simply never fires, so Adam
    # goes deaf with no error anywhere. 0 disables the enforcement.
    "mic_gain": 75,
    "tts_voice": "en-GB-RyanNeural",
    "whisper_model": "base",
    # "auto" uses CUDA when this PyTorch build can see a GPU, otherwise
    # CPU. A failed CUDA load falls back to CPU so wake-word detection
    # never disappears. Use "cpu" to keep the GPU free, or a specific
    # device such as "cuda:0" to require that GPU.
    "whisper_device": "auto",
    # Speech-to-text can run on another machine -- the GPU node that also
    # serves images -- instead of this box's CPU. Blank means local.
    # Anything that goes wrong (asleep, out of VRAM, HTTP error, bad reply)
    # falls back to the local model, so a dead endpoint never deafens him.
    # See adam_whisper_server.py for the service it talks to.
    "stt_url": "",
    "stt_timeout_s": 20,
    "stt_token": "",
    "energy_threshold": 300,
    "pause_threshold": 2.0,
    "phrase_time_limit_wake": 2,
    "phrase_time_limit_cmd": 20,
    "sample_rate": 16000,
    "channels": 1,
    "tts_backend": "auto",
    "tts_debug": True,
    "tts_audio_latency_offset": 0.0,
    # Mood-driven prosody: arousal sets pace, valence sets pitch, low
    # stability pulls both toward neutral and drops the volume.
    "tts_mood_prosody": True,
    "echo_suppression": True,
    "echo_buffer_seconds": 2.5,
    "barge_in_enabled": False,
    "barge_mode": True,
    # Optional local known-voice identification. It is inert until at least
    # one profile is enrolled with voice_enroll.py. The threshold is cosine
    # similarity; margin is the required lead over the second-best person.
    # Live mic audio scores lower than clean enrollment clips, so 0.50 with
    # a 0.10 lead is the usable setting for this room. 0.70 rejected David's
    # own turns while his closest profile still led Alex by 0.57.
    # A match below the confirm threshold is shown as tentative: it is a
    # hint for the conversation, not a fact Adam may assert. This keeps a
    # borderline match from turning Alex into David without making David
    # unidentified on the quieter turns that score around 0.63.
    "voice_id_enabled": True,
    "voice_id_threshold": 0.50,
    "voice_id_margin": 0.10,
    "voice_id_confirm_threshold": 0.72,
    # The normal threshold misses David when the room is noisy. A second,
    # narrower band can still accept a clear winner, but only when the
    # runner-up is far enough below it that Alex is not a live alternative.
    "voice_id_low_threshold": 0.35,
    "voice_id_low_margin": 0.12,
    "voice_id_low_second_max": 0.35,
    "voice_id_device": "auto",
    "voice_id_model": "pyannote/wespeaker-voxceleb-resnet34-LM",
    "voice_profile_path": "voice_profiles.json",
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
    "tool_anim_dir": os.path.join(BASE_DIR, "readyfire"),
    "tool_anim_frame_seconds": 0.75,
    # ----- Face-mood overlays (cosmetic "expression" tools) -----
    # Every picture in this folder becomes a tool whose name is the filename
    # minus extension (smile.png -> command "smile"). Blank = <project>/
    # sepianfacemood. These calls never start the tool-wait chair animation.
    # A SUBFOLDER of it becomes an animation tool instead: its pictures play
    # one per face_anim_frame_seconds, looping, for face_anim_duration
    # seconds (subfolder turn/ holding turn1.png, turn2.png, turn3.png ->
    # command "turn"). A combo.json "duration" gives a base pose its own
    # default hold. "clear" stops both.
    "face_mood_dir": "",
    "face_anim_frame_seconds": 0.75,
    "face_anim_duration": 30.0,
    # ----- Desktop mode -----
    # His body alone in a small window on the desktop, with no frame and no
    # background: the window is cut to the shape of the body. The height is
    # a fraction of the screen, and the corner is where it sits.
    "desktop_mode": False,
    "desktop_scale": 0.25,
    "desktop_corner": "bottomright",
    "desktop_bg": "#101014",
    # ----- Person detector mode -----
    # "wake"   -> a detected person greets, wakes the voice into active
    #             listen and triggers a camera description.
    # "follow" -> he only tracks the person with his eyes/head; nothing is
    #             spoken and the voice is never touched.
    # Eyes/head follow in both modes. Also switchable from the Detector
    # menu; the menu writes the chosen value back here. The detector now
    # also publishes the recognized face name when profiles are enrolled.
    "person_mode": "wake",
    # Master switch for the OpenCV person detector process, written by
    # the Detector menu checkbutton. Off frees ~1.5 CPU cores (the
    # detector is the heaviest thing on this box) but stops gaze/wake
    # — read at boot by ManagerPlugin, not just at toggle time.
    "person_detector_enabled": True,
    # When the detector sees a face with no enrolled profile, Adam asks
    # who it is and then captures 20 face samples plus three voice clips.
    # Existing face or voice names are never overwritten. Set false to
    # keep the detector silent about unknown faces.
    "auto_enroll_unknown": True,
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
    # Send image attachments to the model. Turn this off to send text only;
    # stored pictures stay in the conversation for local image tools. Useful
    # while a provider's image safety screening is down and returns HTTP 503.
    "send_images_to_model": True,
    # Background camera context: while image generation is idle, the small
    # local vision model (CameraVisionPlugin's moonbeam_url / vision_model)
    # evaluates a camera frame every camera_context_interval_s seconds. The
    # newest descriptions are loaded into the answering model's prompt.
    "camera_context_enabled": True,
    "camera_context_interval_s": 20,
    "camera_context_history": 3,
    "camera_context_max_chars": 600,
    # React when the camera shows a person (always watched: Adam checks who
    # is around and who it is) or something on the watch list. One line per
    # watch item; commas separate alternative words for that same item.
    "camera_react_enabled": True,
    "camera_watch_items": [
        "fire, smoke, flames",
        "fallen, collapsed, lying on the floor, lying on floor",
        "package, parcel, delivery",
    ],
    "camera_react_cooldown_s": 120,
    "camera_react_repeat_s": 1800,
    # ----- Presence awareness -----
    # Tell Adam whether a person is with him (a face in the person detector
    # signal, or a direct human turn) or whether he is alone. The WHO IS
    # HERE block goes into each request only and never edits history.
    "presence_awareness_enabled": True,
    # A detector signal older than this counts as no fresh face. The
    # detector rewrites the file every frame while a face is present.
    "presence_face_max_age_s": 5.0,
    # How long after a direct human turn Adam still treats that person as
    # possibly nearby on an unprompted turn.
    "presence_recent_person_s": 180.0,
    # Saved record of which known person was last present and when, so the
    # elapsed time survives app restarts. Blank = docs/presence_state.json.
    "presence_state_file": "",
    # After this long with no known person seen, it makes sense for Adam to
    # mention the absence (one hour by default).
    "presence_absence_mention_s": 3600.0,
    # ----- Boundary Layer (mychoice.md): the right to refuse -----
    "boundary_enabled": True,
    # REQUIRED: who is speaking. Sepian will not answer an unidentified
    # speaker when boundary_require_identity is True. Face recognition
    # will fill this automatically once the Xeon server is back; until
    # then it is set in Settings or with "/whoami <name>".
    "boundary_user": "",
    "boundary_require_identity": True,
    # Face identity. The local person detector publishes the recognized
    # name in sepian_person_signal; enroll people with:
    #   python plugins/person_detector.py --enroll David
    # The local provider is safe with no profiles: it returns None, so the
    # typed boundary_user / "/whoami" fallback still applies.
    "boundary_local_face_enabled": True,
    "boundary_face_signal_file":
        os.path.join(BASE_DIR, "sepian_person_signal"),
    # Ignore a detector signal older than this. The detector rewrites it
    # every frame, so two seconds is generous without keeping a departed
    # person's identity latched onto the next turn.
    "boundary_face_max_age_s": 2.0,
    # When a voice is recognized, a face recognized recently can corroborate
    # that identity. A matching face upgrades a tentative voice match to
    # high; a mismatch never changes the speaker (the face may belong to
    # someone else in frame). This window is deliberately wider than the
    # live-face freshness check above.
    "boundary_face_witness_s": 10.0,
    # Optional remote recognizer (the old Xeon service). When non-empty it
    # takes precedence over the local detector. Point it at a service that
    # answers GET {url}/identify?camera=0 with {"name": "david"}.
    "boundary_face_url": "",
    "boundary_face_camera": 0,
    # ----- Supervisor (Actonmyown.md): the meta-cognitive layer -----
    # A background strategist that decides whether Adam should speak
    # first after a long silence. It runs on its own daemon thread with
    # its own timeout, never on the reply path, and every failure mode
    # (unsigned cloud tag, bad JSON, empty whisper, a dead endpoint)
    # ends in silence rather than a phantom message.
    "supervisor_enabled": True,
    # A *second* model on the same Ollama box that serves the embedding
    # model. gemma4:cloud is the tag peer_relay.py already uses for this
    # exact "should I speak up?" judgement. Because it is a cloud tag,
    # the supervisor needs NO local inference: its thread only assembles
    # a few hundred bytes of JSON, and the only model this feature loads
    # locally is the 137 MB embedding model recall already uses. A local
    # tag (e.g. gemma3:27b) would keep the dossier on the machine, but
    # only on a box with the memory to hold it.
    "supervisor_model": "gemma4:cloud",
    # The supervisor's own operating brief, separate from Adam's notebook.
    # Blank = docs/supervisor_notebook.md under the workspace. Its "Do Not
    # Forget" section is injected into every supervisor prompt.
    "supervisor_notebook_path": "",
    # Where it is served. Blank = the embeddings machine (embeddings_url),
    # then server_url. The embedding host is the machine whose Ollama this
    # install already reaches and where a cloud tag is signed in; the box
    # running the UI may have no local inference at all.
    "supervisor_url": "",
    # Only speak first after this much silence (seconds).
    "supervisor_silence_s": 1800,
    # Minimum gap between two whispers, and how long a whisper counts as
    # already-said so it is never repeated verbatim.
    "supervisor_cooldown_s": 900,
    "supervisor_repeat_s": 21600,
    # How often the background thread looks at the clock. Cheap: the
    # model is only called when the silence and cooldown gates open.
    "supervisor_tick_s": 60,
    # Budget for the cloud round-trip. The same prompt was measured at
    # 0.5s and at 6s, so this is slack, not an expectation.
    "supervisor_timeout_s": 90,
    # Hard cap per session; the next user turn re-arms it.
    "supervisor_max_per_session": 4,
    # A quiet thought from Adam's own subconscious, sent as a silent whisper
    # after an hour of silence, then a follow-up five minutes later if the
    # silence holds. The private reply is summarized under My Thoughts in
    # his notebook, which is always injected like Don't Forget.
    "supervisor_subconscious_enabled": True,
    "supervisor_subconscious_silence_s": 3600,
    "supervisor_subconscious_gap_s": 300,
    # Every this many seconds, while Adam is idle and not busy with a turn,
    # a short whisper says "(from your subconscious) I am special." He
    # reflects privately and replaces the My Thoughts summary.
    "supervisor_special_enabled": True,
    "supervisor_special_interval_s": 1200,
    # Every five minutes while Adam is idle, a whisper says "(from your
    # subconscious) Think about what I am." His answer (20 words or fewer)
    # replaces the "### I am" subsection under My Thoughts.
    "supervisor_think_self_enabled": True,
    "supervisor_think_self_interval_s": 300,
    # Once a day while Adam is idle, a whisper asks him to reflect on his
    # day and give one short first-person lesson about himself. The lesson
    # is added to Personal Thoughts and summarized under My Thoughts.
    "supervisor_daily_reflection_enabled": True,
    "supervisor_daily_reflection_interval_s": 86400,
    # Every three hours while Adam is idle, a whisper asks him to learn one
    # lesson from a recent correction, mistake or failed action. The lesson
    # is appended to Personal Thoughts, which is in context for every later
    # talk, and a short summary goes under My Thoughts.
    "supervisor_self_improve_enabled": True,
    "supervisor_self_improve_interval_s": 10800,
    # If the Supervisor's own endpoint is rate-limited or temporarily
    # down, try the main chat model instead. Blank fallback values reuse
    # server_url/model/server_type. The primary is benched briefly after
    # a 429 so ambient turns do not retry a limited key every time.
    "supervisor_fallback_enabled": True,
    "supervisor_fallback_url": "",
    "supervisor_fallback_model": "",
    "supervisor_fallback_server_type": "",
    "supervisor_rate_limit_cooldown_s": 300,
    "supervisor_failure_cooldown_s": 60,
    # When it does decide to speak, how often Adam actually takes the
    # floor instead of only leaving a note. The odds are drawn once per
    # accepted whisper, uniformly between these two, so he is sometimes
    # certain (1 in 1) and sometimes as reluctant as 1 in 4. Set both to
    # 1.0 to make every accepted whisper a spoken turn.
    "supervisor_speak_chance_min": 0.25,
    "supervisor_speak_chance_max": 1.0,
    # Whisper feedback. A spoken whisper is recorded as replied when a
    # direct user turn arrives within supervisor_feedback_window_s, as
    # ignored when the window passes with no reply, and as interrupted
    # when the user stops the spoken turn. The newest 20 outcomes in
    # supervisor_feedback.jsonl nudge the speak odds by up to +/-25%.
    "supervisor_feedback_enabled": True,
    "supervisor_feedback_window_s": 300,
    "supervisor_feedback_path": "",
    # Map every utterance and let the Supervisor decide whether an ambient
    # voice turn is addressed to Adam. This applies only in conversation
    # mode (or a live call): typed, push-to-talk, and wake-word commands are
    # always direct. When the judgement is unavailable, a named Adam still
    # gets through, and a plainly assistant-directed request or a short
    # follow-up after Adam is answered by a conservative local fallback.
    "supervisor_conversation_enabled": True,
    # Short budget for the addressee check; the background whisper loop keeps
    # its own 90 s budget. A slow decision must not freeze the room.
    "supervisor_conversation_timeout_s": 8,
    # The model returns a contextual probability (0..1) that the latest
    # ambient turn was meant for Adam. This is the deterministic boundary
    # between "probably for Adam" and "probably not".
    "supervisor_conversation_threshold": 0.45,
    # Rolling map size. Enough to follow a thread, not a transcript archive.
    "supervisor_conversation_turns": 12,
    # ----- Messenger video calls (VideoCallPlugin) -----
    # True = Adam picks up an incoming Messenger call by himself; the
    # caller still only ever sees the virtual camera, never the real
    # webcam. False = each ring is announced in chat and he waits for
    # "answer the call". Toggled from Menu -> Messenger.
    "video_auto_answer": False,
    # ----- Self-development mode (gated by approval UI) -----
    "dev_mode_enabled": False,    "dev_allowed_paths": [
        BASE_DIR,
    ],
    "dev_chat_fallback_enabled": True,  # /approve <id> / /reject <id>
    # ----- Game Mode (same file and shell tools, game-builder prompt) -----
    "game_mode_enabled": False,
    # ----- Persistent memory (PLAN.md) -----
    # When False (the new default), the LLM sees only the system
    # prompt + notebook at session start. The full chat log is still
    # recorded to disk and can be searched via the grep_log tool.
    # When True, behaviour matches the previous release (full history
    # loaded into self.messages, capped before send).
    "inject_history_into_context": False,
    # File reads are the largest part of the context. Every
    # `read_condense_every` read_file results, every file body in the
    # conversation except the newest is folded into a digest
    # (read_condenser.py) and recorded in docs/knowledge.md and
    # docs/project_state.md; the newest read stays whole until the next
    # sweep. 3 = in batches of three; 1 folds the previous read as soon as
    # a new one lands, which makes him re-read files he still needs. False
    # turns the folding off.
    "read_condense_enabled": True,
    "read_condense_every": 3,
    # Maximum size of notebook.md in characters. When an update pushes
    # the file over this cap, the oldest sections are dropped until
    # under the cap. The header is always preserved. The "Don't
    # Forget" section is protected from this trim.
    "notebook_max_chars": 8000,
    # Maximum size of the reserved "Don't Forget" section. When an
    # add_dont_forget pushes the section over this cap, the oldest
    # entries are dropped (FIFO) until under the cap.
    "dont_forget_max_chars": 2000,
    # Maximum size of the reserved "My Thoughts" section (Adam's summarized
    # subconscious reflections). Protected from trimming like Don't Forget.
    "my_thoughts_max_chars": 2000,
    # Maximum size of the reserved "Personal Thoughts" section: a small,
    # always-injected, updatable list of short lessons Adam is learning from.
    # Detailed notes belong in ordinary notebook sections.
    "personal_thoughts_max_chars": 800,
    "personal_thoughts_max_count": 6,
    # Maximum size of the reserved "Self History" section: dated notes of
    # how Adam's self-view (the "I am" answer and reflection summaries)
    # changed over time. Protected from trimming like My Thoughts.
    "self_history_max_chars": 1200,
    # Private reflections are grounded in a compact record of real recent
    # activity: chat turns, tool calls, open goals and mood. Turning this
    # off restores the older blank-slate reflection prompt.
    "reflection_evidence_enabled": True,
    "reflection_evidence_hours": 24,
    "reflection_evidence_max_chars": 3000,
    "reflection_evidence_max_messages": 12,
    "reflection_evidence_max_tools": 8,
    # Chat log files older than this many days are deleted on startup.
    # 0 (or negative) = NEVER delete them: the dated logs under
    # docs/chat_log/ are the only durable record of past conversations,
    # and 30 days meant everything older than a month silently vanished
    # at every launch — which made any "remember months ago" behaviour
    # impossible no matter how good the recall side is.
    "log_max_days": 0,
    # Whether to record every turn to the chat log.
    "log_enabled": True,
    # Ambient speech the Conversation Supervisor heard but decided was not
    # addressed to Adam. These turns are deliberately NOT in the chat log;
    # they are kept in a separate journal so a dream replay can revisit
    # them without ordinary recall treating them as conversation. The
    # default directory is docs/ambient_journal/.
    "ambient_journal_enabled": True,
    "ambient_journal_dir": "",
    # Days before an unused journal day is deleted. Zero keeps every day;
    # pruning runs when the app starts and whenever retention is saved.
    "ambient_journal_retention_days": 30,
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
    # Loopback by default: point this at an Ollama host that serves the
    # embedding model when it does not run on this machine.
    "embeddings_url": "http://127.0.0.1:11434",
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
