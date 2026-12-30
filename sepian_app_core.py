"""SepianApp mixin: construction, external bridges (Eva/SUL/peer),
config and chat-history persistence, and the shared
display/status output every other mixin writes through.
"""

import ambient_journal
import chat_time
import json
import os
import queue
import sepian_config
import tempfile
import threading
import time
import urllib.request

from emotion_classifier import EmotionClassifier
from emotion_engine import EmotionEngine
from boundary import BoundaryLayer
from face_identity import provider_from_config
from supervisor import Supervisor
from mood_controller import MoodController
from sepian_bus import SepianBus

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
from sepian_defaults import DEFAULT_CONFIG
from sepian_env import (    CHAT_HISTORY_FILE, CONFIG_FILE, MEMORY_AVAILABLE, MemoryPlugin,
    PLUGIN_MANAGER_AVAILABLE, PluginManager, append_chat_log,
    migrate_legacy_history, startup_prune_logs,
)
from sepian_llm import list_models, non_streaming_request
from sepian_sul import SepianSUL
from sepian_text import (    _strip_tool_calls_from_messages, _truncate_tool_results_in_messages,
)
from sepian_tts import TTSManager, VoiceManager

class AppCore:
    """SepianApp mixin: construction, external bridges (Eva/SUL/peer),
    config and chat-history persistence, and the shared
    display/status output every other mixin writes through.
    """
    def __init__(self, master):
        self.bus = SepianBus()
        self.master = master
        
        # Initialize Sepian Unified Link (SUL) for S2S communication.
        # Eva's address drives the AI approval hand-off (see
        # _handle_remote_event / _eva_approval_bridge). This node is the
        # SUL client, so Eva must be listening as a SUL server.
        self.sul = SepianSUL(host=sepian_config.EVA_HOST,
                             port=sepian_config.EVA_SUL_PORT,
                             is_server=False,
                             name=sepian_config.NODE_NAME)
        self.sul.on_message_received = self._handle_sul_message
        self.sul.start()

        # Register the UI listener for approval modals
        self.bus.on("show_approval_modal", self._handle_show_approval_modal)
        # Register the listener for automatic AI-driven approvals
        self.bus.on("execute_approval", self._handle_execute_approval)

        # Outbound Bridge: Forward specific events to the remote Sepian (Eva)
        remote_events = ["request_ai_audit", "execute_approval"]
        for event in remote_events:
            self.bus.on(event, lambda p, e=event: self._handle_remote_event(e, p))
        self._shutting_down = False
        self.cancel_event = threading.Event()
        self.messages = []
        # Presence awareness: when a direct human turn last arrived, and
        # the name attached to it. Read by _company_context_note().
        self._last_person_ts = 0.0
        self._last_person_name = ""
        # Messages loaded from an older history file have no send time.
        # Remember those objects so a later save does not relabel them
        # with today's time merely because the list is rewritten.
        self._untimed_history_ids = set()
        self._chat_stream_open = False
        # True while a user turn is being answered. The peer relay checks
        # this: a share that lands mid-turn joins the running answer's
        # context, but one that lands after we already spoke needs to
        # trigger its own short follow-up turn instead of being silently
        # dropped.
        self._turn_active = False
        # Conversation Supervisor: ambient utterances are checked one at a
        # time, off the Tk thread, and the latest addressee decision is
        # attached to the request context.
        self._conversation_pending = False
        self._conversation_queue = []
        self._conversation_decision = None
        # Spoken prompt held while a silent background run is cancelled.
        self._pending_voice_prompt = None
        # Set while a peer-relay follow-up turn runs, so a "NOTHING TO
        # ADD" verdict is dropped silently instead of spoken to David.
        self._relay_followup = False
        # Per-user-turn counter that caps the lie-refusal retry loop so a
        # stubborn model can't infinite-loop. Reset on each new _send().
        self._claim_retry_used = 0
        # Same idea for stuck-empty-stream: count consecutive empty
        # replies across the recursive _query_llm calls in one turn.
        self._empty_replies = 0
        self._used_thinking_fallback = False
        self.cfg = self._load_config()
        self.barge_mode = bool(self.cfg.get("barge_mode", True))
        self.terminal_chat = bool(self.cfg.get("terminal_chat", False))
        # Embedded xterm pane state (interactive T> commands, see
        # _run_interactive_terminal). All None while no pane is open.
        self._term_proc = None
        self._term_frame = None
        self._term_status = None
        self._term_cmd = ""
        self._video_dialog = None
        self.server_url = self.cfg["server_url"]
        self.model_name = self.cfg["model"]
        self.server_type = self.cfg["server_type"]
        self.wake_word = self.cfg["wake_word"]
        self.tts_voice = self.cfg["tts_voice"]
        self.tts_backend = self.cfg.get("tts_backend", "auto")
        self.tts_debug = self.cfg.get("tts_debug", True)
        self.echo_suppression = self.cfg.get("echo_suppression", True)
        # self.system_prompt is built later, after plugins are loaded,
        # by _rebuild_system_prompt(). All static prompt content lives
        # in prompts.py -- the only place to edit persona/tool-format/
        # routing/dev-workflow/memory wording.
        # Tail index for chat-log writes; advanced each time
        # _save_chat_history logs new messages to docs/chat_log/.
        self._last_logged_index = 0
        self._chunk_buffer = ""
        self._chunk_flush_id = None
        self._thinking_buffer = ""
        self._thinking_flush_id = None
        self._internal_buffer = ""
        self._internal_flush_id = None
        self._ui_queue = queue.Queue()
        self._pending_image = None          # PIL.Image or None
        self._pending_image_thumb = None    # ImageTk.PhotoImage for preview
        self._pending_files = []            # regular files: [{name, size, text, truncated}]
        self._chat_image_refs = []          # keep PhotoImage refs alive in chat
        # Last image actually sent to the model, as base64 JPEG. The local
        # image-edit tool reads this when the model asks for "attached";
        # keeping it here avoids re-reading browser temp files after send.
        self._last_user_image_b64 = None
        self._last_editable_image_b64 = None
        # Modal dedupe: when an approval request is in flight, the modal
        # Toplevel is tracked here so the Pending button / a second model
        # request can raise the existing dialog instead of opening a
        # duplicate that gets hidden behind the first one (the
        # "stuck until timeout" symptom).
        self._approval_modal_lock = threading.Lock()
        self._approval_modal = None         # tk.Toplevel or None
        self._approval_modal_owner = ""     # "shell" | "dev" | ""
        
        # Emotion System
        self.emotion_classifier = EmotionClassifier()
        self.emotion_engine = EmotionEngine()
        self.mood_controller = MoodController(self)
        self._current_emotion_params = {}

        # Boundary Layer (mychoice.md): per-person affinity map, and the
        # right to refuse. Lives next to config.json so it travels with
        # the rest of Sepian's persistent state. Identity is required:
        # until a name is known (Settings, "/whoami", or later a face
        # recognizer via boundary.face_provider) Sepian asks who is
        # there instead of answering a stranger.
        self.boundary = BoundaryLayer(
            os.path.join(os.path.dirname(str(CONFIG_FILE)),
                         "social_affinity.json"),
            cfg=self.cfg, emotion_engine=self.emotion_engine)
        # Route the low-stability "000000" glitch through the mood
        # engine, so it reaches the model via MoodController's notebook.
        self.boundary.noise_hook = self.emotion_engine.apply_stability_noise
        # Identity source. Off while boundary_face_url is empty (the
        # Xeon server is down); once it is set, recognized faces answer
        # the "who am I speaking to?" question automatically.
        try:
            face = provider_from_config(self.cfg)
        except Exception as e:
            print(f"[BOUNDARY] face provider unavailable: {e}", flush=True)
            face = None
        if face is not None:
            self.boundary.face_provider = face
            source = getattr(face, "source", None)
            if not source:
                source = (self.cfg.get("boundary_face_url")
                          or "local face signal")
            print(f"[BOUNDARY] face recognition: {source}", flush=True)
        if not self.boundary.default_user():
            print("[BOUNDARY] No user name set — Menu -> Settings, or say "
                  "'/whoami <name>' in chat.", flush=True)

        # Supervisor (Actonmyown.md): the meta-cognitive layer. A
        # background strategist that may decide Adam should speak first.
        # It never talks to the user itself -- it leaves a whisper in the
        # conversation and Adam turns that into words. Off the reply path
        # by construction: own thread, own timeout, and silence on every
        # failure (a dead cloud model must not touch the chat at all).
        self.supervisor = Supervisor(
            cfg=self.cfg,
            state_provider=lambda: getattr(self.emotion_engine, "state", {}),
            notebook_provider=self._supervisor_notebook,
            goals_provider=self._supervisor_goals,
            side_conversations_provider=lambda: ambient_journal.recent_entries(
                getattr(self, "cfg", {}) or {},
                max_entries=ambient_journal.MAX_CONTEXT_ENTRIES),
            inject=self._supervisor_inject,
            notify=self._supervisor_notify,
            speak=self._supervisor_speak,
            resume=self._supervisor_resume,
            subconscious=self._supervisor_subconscious,
            busy_provider=lambda: bool(getattr(self, "_turn_active", False)),
            mood_update=self.emotion_engine.update_emotion)
        self.supervisor.start()

        # Generation switch. Plugin work runs on worker threads, so only the
        # flag is touched there; the Supervisor's pause is an event, and the
        # responsibilities plugin queues its own Tk work.
        self._generation_lock = threading.Lock()
        self._generation_active = False
        
        self._pump_ui()

        self.plugin_manager = PluginManager(plugin_dir="plugins")
        # Plugin state has to be writable. A source checkout keeps the in-tree
        # file, so existing setups are untouched; an installed package lives in
        # a read-only tree, so state goes to the user's config dir instead and
        # is seeded once from the template the package ships.
        _cfg_local = os.path.join(self.plugin_manager.plugin_dir,
                                  "plugin_config.json")
        _cfg_user = os.path.join(os.path.expanduser("~/sepian_server_mount"),
                                 "plugin_config.json")
        if os.path.exists(_cfg_local) and os.access(_cfg_local, os.W_OK):
            self.plugin_manager.config_file = _cfg_local
        else:
            _template = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "plugin_config.example.json")
            if not os.path.exists(_cfg_user) and os.path.exists(_template):
                try:
                    import shutil as _shutil
                    os.makedirs(os.path.dirname(_cfg_user), exist_ok=True)
                    _shutil.copyfile(_template, _cfg_user)
                    os.chmod(_cfg_user, 0o600)
                    print(f"[Plugin Manager] seeded {_cfg_user} "
                          "from the packaged template", flush=True)
                except OSError as _exc:
                    print(f"[Plugin Manager] could not seed {_cfg_user}: {_exc}",
                          flush=True)
            self.plugin_manager.config_file = _cfg_user
        self.plugin_manager.load_from_directory()
        self.plugin_manager.load_config()
        # Apply the saved Barge Mode and Barge-in state to the freshly
        # loaded plugin. Without this, plugin config's barge_wake_check=true
        # would override a user who turned either switch off before quitting.
        _aec = self.plugin_manager.get_plugin("AecVadPlugin")
        if _aec is not None:
            _aec.barge_wake_check = (
                self.barge_mode
                and bool(self.cfg.get("barge_in_enabled", False)))
        if PLUGIN_MANAGER_AVAILABLE:
            # Avoid duplicate registration: only register classes whose plugin name
            # isn't already known to the manager (load_from_directory already
            # picked up files in ./plugins).
            existing_names = {getattr(p, "name", type(p).__name__)
                              for p in self.plugin_manager.get_all_plugins()}
            for module_path, class_name in [
                ("plugins.firetv_plugin", "FireTVPlugin"),
                ("plugins.manager_plugin", "ManagerPlugin"),
                ("plugins.self_dev_plugin", "SelfDevPlugin"),
                ("plugins.approved_shell_plugin", "ApprovedShellPlugin"),
            ]:
                try:
                    mod = __import__(module_path, fromlist=[class_name])
                    cls = getattr(mod, class_name)
                    inst = cls()
                    inst_name = getattr(inst, "name", class_name)
                    if inst_name in existing_names:
                        continue
                    self.plugin_manager.register(inst)
                    existing_names.add(inst_name)
                except Exception as e:
                    print(f"Plugin {class_name} not loaded: {e}")
                    import traceback
                    traceback.print_exc()

        # SelfDevPlugin: enable it when Dev Mode or Game Mode is on, and
        # wire its approval callback to the main-thread modal. Game Mode
        # builds games, so it needs the same file and shell tools.
        self._dev_plugin = self.plugin_manager.get_plugin("SelfDevPlugin")
        if self._dev_plugin is not None:
            self._dev_plugin.set_approval_callback(self._dev_approval_request)
            dev_on = (bool(self.cfg.get("dev_mode_enabled", False))
                      or bool(self.cfg.get("game_mode_enabled", False)))
            self._dev_plugin.enabled = dev_on
            if hasattr(self._dev_plugin, "set_config"):
                paths = self.cfg.get("dev_allowed_paths") or [_BASE_DIR]
                self._dev_plugin.set_config({"allowed_paths": paths})
            print(f"[Sepian] SelfDevPlugin: {'ENABLED' if dev_on else 'disabled'}")
        else:
            print("[Sepian] SelfDevPlugin not loaded")

        # MemoryPlugin: persistent memory tools (notebook, don't-forget,
        # grep_log). Always enabled — no approval gate. Registered here
        # so the LLM sees the commands in the "Available commands" list
        # below and the system-prompt block it gets after _query_llm.
        self._memory_plugin = None
        if MEMORY_AVAILABLE and MemoryPlugin is not None:
            try:
                self._memory_plugin = MemoryPlugin(
                    cfg_provider=lambda: self.cfg)
                self.plugin_manager.register(self._memory_plugin)
                print("[Sepian] MemoryPlugin: registered")
                # Migration + log prune: runs once at startup.
                try:
                    migrate_legacy_history(self.cfg, CHAT_HISTORY_FILE)
                except Exception as _mig_err:
                    print(f"[Sepian] migration failed: {_mig_err}")
                try:
                    pruned = startup_prune_logs(self.cfg)
                    if pruned:
                        print(f"[Sepian] pruned {pruned} old chat log file(s)")
                except Exception:
                    pass
            except Exception as _mp_err:
                print(f"[Sepian] MemoryPlugin not loaded: {_mp_err}")
        else:
            print("[Sepian] MemoryPlugin not available")

        # KnowledgePlugin: indexed study volumes (self, people, projects)
        # stored under docs/knowledge/ and searched on demand. Their notes
        # are never loaded into the automatic context.
        self._knowledge_plugin = None
        try:
            from knowledge import KnowledgePlugin
            self._knowledge_plugin = KnowledgePlugin(
                cfg_provider=lambda: self.cfg)
            self.plugin_manager.register(self._knowledge_plugin)
            try:
                self._knowledge_plugin._store().ensure()
            except Exception as _kn_err:
                print(f"[Sepian] Knowledge volumes init failed: {_kn_err}")
            print("[Sepian] KnowledgePlugin: registered")
        except Exception as _kn_err:
            print(f"[Sepian] KnowledgePlugin not loaded: {_kn_err}")

        # All static prompt content (persona, tool format, plugin
        # routing, memory tools, dev workflow, available commands,
        # example calls) is assembled by prompts.build_system_prompt.
        # Plugins must already be registered when this runs.
        self._rebuild_system_prompt()

        # Peer relay: share conversation context with the other node so
        # it can volunteer relevant information when we speak to David.
        # Silent by design — see peer_relay.py.
        try:
            from peer_relay import PeerRelay
            self.peer_relay = PeerRelay(
                app=self, bus=self.bus, sul=self.sul,
                node_name=sepian_config.NODE_NAME,
                peer_name=sepian_config.PEER_NAME,
                llm_url=sepian_config.RELAY_LLM_URL,
                llm_model=self.model_name,
                inject=self._inject_peer_text,
                enabled=bool(self.cfg.get("peer_relay_enabled", True)),
            )
            self.peer_name = sepian_config.PEER_NAME
            print(f"[Sepian] Peer relay ready: "
                  f"{self.peer_relay.status()}", flush=True)
        except Exception as e:
            self.peer_relay = None
            print(f"[Sepian] Peer relay unavailable: {e}", flush=True)

        for plugin in self.plugin_manager.get_all_plugins():
            if hasattr(plugin, "set_app"):
                try:
                    plugin.set_app(self)
                except Exception as e:
                    print(f"[Sepian] Failed to bind {plugin.name}: {e}")
            # Give the plugin the bus. EvaApprovalPlugin registers its
            # 'request_approval' and 'audit_result' listeners inside
            # set_bus(), so without this it silently never hears anything
            # and the Eva approval path does nothing at all.
            if hasattr(plugin, "set_bus"):
                try:
                    plugin.set_bus(self.bus)
                except Exception as e:
                    print(f"[Sepian] Failed to bind bus to {plugin.name}: {e}")
            # Wire the approval callback so plugins that need human approval
            # (ApprovedShellPlugin, SelfDevPlugin) can route requests to the
            # Tk main thread instead of touching widgets from worker threads.
            # IMPORTANT: each plugin gets the callback tailored to its own
            # payload schema. Using one callback for both made dev approvals
            # fall through to the shell modal (which only knows about
            # shell_command kind) and silently hang/deny.
            if hasattr(plugin, "set_approval_callback"):
                try:
                    if plugin.name == "SelfDevPlugin":
                        plugin.set_approval_callback(self._dev_approval_request)
                        print("[Sepian] Set approval callback for " + plugin.name + " to dev-style")
                    elif plugin.name == "ApprovedShellPlugin":
                        plugin.set_approval_callback(self._shell_approval_request)
                        print("[Sepian] Set approval callback for " + plugin.name + " to shell-style")
                    else:
                        # Other plugins: default to the shell-style handler
                        # so anything that calls _approval_callback still
                        # gets a working Tk modal.
                        plugin.set_approval_callback(self._shell_approval_request)
                except Exception as e:
                    print(f"[Sepian] Failed to wire approval cb for "
                          f"{plugin.name}: {e}")
        self._setup_theme()
        self._build_ui()
        # Setup visual emotion display (after UI is built so left_panel exists)
        self._setup_emotion_ui()
        self._update_emotion_visuals()
        self._load_chat_history()
        self.tts = TTSManager(voice=self.tts_voice, backend=self.tts_backend, debug=self.tts_debug, echo_suppression=self.echo_suppression, audio_latency_offset=self.cfg.get("tts_audio_latency_offset", 0.0))
        # Mood-driven prosody: the emotion engine's arousal/valence/stability
        # tip the voice's pace, pitch and volume, so how he sounds follows
        # the state the face is already showing.
        self.tts.mood_prosody = bool(self.cfg.get("tts_mood_prosody", True))
        self.tts.set_mood_provider(self.emotion_engine.get_current_state)
        print(f"[TTS] Mood prosody: {'on' if self.tts.mood_prosody else 'off'}", flush=True)
        self.tts.add_speaking_listener(self._on_tts_audio_event)
        self.voice = None
        # Local microphone input is enabled by default. Set
        # SEPIAN_DISABLE_VOICE=1 for environments that must not access audio.
        voice_enabled = os.environ.get("SEPIAN_DISABLE_VOICE") != "1"
        if not voice_enabled:
            print(
                "[Sepian] Local voice startup disabled "
                "(SEPIAN_DISABLE_VOICE=1)"
            )
        else:
            try:
                self.voice = VoiceManager(self.cfg, {
                    "on_wake_word": lambda text: self._after(0, self._on_wake, text),
                    "on_command":   lambda text, speaker=None, direct=True: self._after(
                        0, self._on_command, text, speaker, direct),
                    "on_status":    lambda msg:  self._after(0, self._set_status, msg),
                    "on_error":     lambda msg:  self._after(0, self._say, f"Voice Error: {msg}"),
                })
                self.tts.add_speaking_listener(self.voice.on_tts_event)
                ok, msg = self.voice.initialize_hardware()
                self.voice.tts = self.tts
                if ok:
                    self.voice.start()
                    if self.voice.whisper_model is None:
                        self._set_status(
                            f"Mic ready (device={self.voice._mic_device}) — "
                            "wake-word disabled (no STT backend available)")
                        self._say(
                            "Microphone is on, but offline speech recognition "
                            "(Whisper) couldn't load. Check the terminal for the "
                            "exact error. You can still type in the chat box.",
                            system=True,
                        )
                    else:
                        self._set_status(f"Say '{self.wake_word}' to wake me up...")
                    print(f"[Sepian] Voice auto-started: {msg}")
                # Push-to-talk hotkeys. Barge-in is wake-word-only now, so
                # these give a guaranteed instant stop that needs no
                # speech recognition at all.
                #
                # NOTE: this used to be a `try/except/else`, and `else` on
                # a try runs when NO exception occurred -- so every
                # SUCCESSFUL voice start printed "Voice auto-start failed"
                # and then did `self.voice = None`. The voice thread had
                # already been spawned, so it kept running (WAKE_LOOP lines
                # still appeared) while the app lost its only reference to
                # it. That silently disabled: the Listen button (which saw
                # `not self.voice` and built a SECOND VoiceManager, giving
                # two arecord processes and two wake loops), and any plugin
                # resolving voice through the app -- including call-scoped
                # conversation mode. Binding the hotkeys can never make a
                # working microphone unusable, so a failure here is logged
                # and nothing else.
                try:
                    self._bind_push_to_talk()
                except Exception as e:
                    print(f"[Sepian] push-to-talk unavailable: {e}", flush=True)
            except Exception as e:
                print(f"[Sepian] Voice auto-start error: {e}")
                self.voice = None
        self.master.protocol("WM_DELETE_WINDOW", self._on_close)
        self._animate_head()
        # Run connectivity check first; if the server is unreachable on a
        # fresh install, pop the setup wizard so the user can fix the URL
        # before we burn time trying to prewarm / list models.
        self._after(300, self._check_connectivity_and_setup)
        self._after(1200, self._validate_model)
        self._after(1500, self._prewarm_model)
        # Tk-liveness instrumentation. Every reply to a spoken word
        # reaches the speaker ONLY through this main loop: the LLM puts
        # `_speak_reply` on _ui_queue and _pump_ui runs it. If the pump
        # stalls, Adam generates replies nobody ever hears and they all
        # flush when it unblocks — observed live as 'he won't respond
        # until the call is over'.
        #
        # NOTE: _after() DISCARDS its ms argument (it only enqueues), so
        # these must go through master.after directly — scheduling this
        # heartbeat with _after re-queues it instantly and spins at
        # ~10k/s (which is exactly what the first version did: 56MB of
        # log in four minutes).
        self._ui_tick_n = 0
        self._last_pump = time.time()
        self.master.after(10000, self._ui_tick)
        threading.Thread(target=self._ui_watchdog, daemon=True).start()
        # Optional one-time startup thought cycle (set the env var for one
        # launch). Scheduled here, after __init__ has built system_prompt
        # and tts, and through master.after so the delay is honoured.
        try:
            if os.environ.get("SEPIAN_TRIGGER_THOUGHTS_ONCE", "").strip() \
                    .lower() in ("1", "true", "yes"):
                self.master.after(
                    5000, self.supervisor.trigger_all_thoughts_once)
        except Exception as _trig_err:
            print(f"[SUPERVISOR] startup thought trigger failed: "
                  f"{_trig_err}", flush=True)
        # Background camera context: a small local vision model watches the
        # camera while image generation is idle; the newest description is
        # loaded into the answering model's system prompt.
        self.camera_context = None
        try:
            from camera_context import CameraContext
            self.camera_context = CameraContext(self)
            self.camera_context.start()
            print("[CameraContext] background evaluation "
                  f"{'on' if self.cfg.get('camera_context_enabled', True) else 'off'}",
                  flush=True)
        except Exception as _cc_err:
            print(f"[CameraContext] not started: {_cc_err}", flush=True)

    def _ui_tick(self):
        """Self-rescheduling main-loop heartbeat (see __init__)."""
        try:
            self._ui_tick_n = getattr(self, "_ui_tick_n", 0) + 1
            print(f"[UI] tick {self._ui_tick_n}", flush=True)
        except Exception:
            pass
        try:
            self.master.after(10000, self._ui_tick)
        except Exception:
            pass

    def _ui_watchdog(self):
        """Side-thread watchdog: measures the pump's own liveness.

        Runs OFF the main thread precisely so it keeps reporting while
        the main thread is wedged: `age` is seconds since _pump_ui last
        ran at all, `q` is the backlog waiting behind the wedge. Healthy
        age is < 0.5s (the pump reschedules every 50ms).
        """
        import time as _t
        while True:
            _t.sleep(5)
            try:
                if getattr(self, "_shutting_down", False):
                    return
                age = _t.time() - getattr(self, "_last_pump", _t.time())
                q = self._ui_queue.qsize()
                if age > 1.0 or q > 3:
                    print(f"[UI] watchdog: pump age={age:.1f}s q={q} "
                          f"— MAIN LOOP STALLED" if age > 1.0 else
                          f"[UI] watchdog: pump age={age:.1f}s q={q}",
                          flush=True)
            except Exception:
                pass

    def _eva_approval_bridge(self, approval_id, approved):
        """Apply Eva's verdict to a pending SelfDevPlugin edit.

        SelfDevPlugin exposes these as *commands*, not methods, so they go
        through execute(). Approve deliberately uses "apply_pending"
        rather than "approve_edit": "approve_edit" would open a SECOND
        human approval modal, which defeats the point of routing the
        decision to Eva in the first place.
        """
        if self._dev_plugin is None:
            print(f"[SepianApp] Eva verdict for {approval_id} ignored: "
                  "SelfDevPlugin not loaded", flush=True)
            return {"ok": False, "error": "SelfDevPlugin not loaded"}
        command = "apply_pending" if approved else "reject_edit"
        try:
            result = self._dev_plugin.execute(
                command, {"edit_id": approval_id})
        except Exception as e:
            print(f"[SepianApp] Eva approval bridge failed for "
                  f"{approval_id}: {e}", flush=True)
            return {"ok": False, "error": str(e)}
        print(f"[Eva-Bridge] {command} -> {result}", flush=True)
        return result

    def _handle_show_approval_modal(self, payload):
        """Bus listener: Eva's audit was inconclusive, a human must decide.

        Runs on the Tk thread (marshalled with after) — but it must NOT
        hand off to _dev_approval_request, which blocks until the user
        answers. Blocking inside a Tk callback deadlocks the event loop:
        the modal it schedules through master.after(0, ...) can never be
        run by the loop we are sitting in, so the whole UI freezes and no
        dialog is ever drawn. With approvals no longer expiring, that
        freeze used to be released by the old 90s timeout; now it would
        be permanent.

        The payload on this event carries only the edit_id, so there is
        no diff to show here anyway. The Pending Approvals dialog holds
        the full diff, applies the decision, and — because applying
        signals the proposer still parked in its Eva wait — reports back
        without a second prompt. Hand off to that instead.
        """
        self.master.after(0, self._show_pending_approvals)

    def _handle_execute_approval(self, payload):
        """Bus listener that executes an auto-decision from the AI audit."""
        edit_id = payload.get('edit_id')
        approved = payload.get('approved', False)
        print(f"[SepianApp] Executing AI decision for {edit_id}: {'Approved' if approved else 'Rejected'}")
        self._eva_approval_bridge(edit_id, approved)

    def _handle_sul_message(self, message):
        """Route a message from the peer node onto the local bus."""
        event_name = message.get("event_name")
        payload = message.get("payload", {})
        sender = message.get("sender", "Unknown")

        if not event_name:
            print(f"[SUL] Received malformed message: {message}", flush=True)
            return

        # Ignore our own traffic if a loop ever delivers it back.
        if sender == sepian_config.NODE_NAME:
            return

        print(f"[SUL] Received '{event_name}' from {sender}", flush=True)
        if event_name == "person_signal":
            self._handle_remote_person_signal(payload, sender)
            return
        try:
            self.bus.emit(event_name, payload)
        except Exception as e:
            print(f"[SUL] Bus handler for '{event_name}' raised: {e}",
                  flush=True)

        # Peer context relay sits alongside the bus rather than on it: a
        # relayed packet must never itself be relayed, so this is checked
        # outside the bus so plugins cannot re-broadcast it.
        relay = getattr(self, "peer_relay", None)
        if relay is not None and relay.handle_peer_packet(message):
            return

    def _handle_remote_person_signal(self, payload, sender="node"):
        """Apply a peer node's presence signal to the local signal file.

        The ManagerPlugin, Boundary Layer and hand pointer already watch
        this file, so a person detector on the headless node feeds the
        same code paths as a local detector. The payload carries its
        source and receive time; the manager ignores it after 15 s if the
        SUL link dies while someone is still in view.
        """
        if not isinstance(payload, dict):
            return
        path = os.environ.get(
            "SEPIAN_PERSON_SIGNAL",
            os.path.join(_BASE_DIR, "sepian_person_signal"))
        signal = payload.get("signal")
        if payload.get("present") and isinstance(signal, dict):
            data = dict(signal)
            data["source_node"] = str(sender or "node")
            data["received_at"] = time.time()
            directory = os.path.dirname(path) or "."
            try:
                os.makedirs(directory, exist_ok=True)
                fd, temporary = tempfile.mkstemp(
                    prefix=".sepian_person_signal.", dir=directory)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        json.dump(data, fh)
                    os.replace(temporary, path)
                finally:
                    if os.path.exists(temporary):
                        os.remove(temporary)
            except OSError as exc:
                print(f"[SUL] could not write person signal: {exc}",
                      flush=True)
            return
        # Nobody in view: remove only a remote-written signal. A local
        # detector owns its own file and clears it by itself.
        try:
            if not os.path.exists(path):
                return
            with open(path, encoding="utf-8") as fh:
                current = json.load(fh)
            if isinstance(current, dict) and current.get("source_node"):
                os.remove(path)
        except (OSError, ValueError, TypeError):
            pass

    def _handle_remote_event(self, event_name, payload):
        """Wraps a local bus event into a SUL packet for the peer node."""
        packet = {
            "sender": sepian_config.NODE_NAME,
            "event_name": event_name,
            "payload": payload
        }
        peer = sepian_config.EVA_HOST
        if self.sul.send(packet):
            print(f"[SUL] Sent '{event_name}' to {peer}", flush=True)
        else:
            print(f"[SUL] '{event_name}' not delivered — no peer connected "
                  f"({peer})", flush=True)

    def _handle_ai_audit(self, payload):
        """Bus listener that performs the AI-driven security audit."""
        print(f"[Eva-Brain] Auditing change to {payload.get('path')}...")
        
        # Construct the audit prompt
        diff = payload.get('diff', '')
        rationale = payload.get('rationale', '')
        
        prompt = (
            f"SYSTEM: You are Eva, the Sepian Security Auditor. Your job is to protect the system from bugs or malicious code.\n"
            f"RATIONALE: {rationale}\n"
            f"DIFF:\n{diff}\n\n"
            f"Analyze this change. If it is safe and correct, respond ONLY with 'APPROVE'.\n"
            f"If it is dangerous or wrong, respond ONLY with 'REJECT' and a brief reason.\n"
            f"If you are unsure or it is a critical system change, respond ONLY with 'MANUAL'."
        )
        
        # Call the LLM (using the app's existing query mechanism)
        try:
            # We use a simplified query here to get a fast verdict
            response = self._query_llm(prompt)
            verdict = response.strip().upper()
            
            if 'APPROVE' in verdict and 'REJECT' not in verdict:
                result = 'approve'
            elif 'REJECT' in verdict:
                result = 'reject'
            else:
                result = 'manual'
                
            self.bus.emit("audit_result", {"edit_id": payload.get('edit_id'), "verdict": result, "response": response})
        except Exception as e:
            print(f"[Eva-Brain] Audit failed: {e}")
            self.bus.emit("audit_result", {"edit_id": payload.get('edit_id'), "verdict": 'manual', "response": 'Audit error'})

    def _on_tts_audio_event(self, event, duration=0.0, playback_start_time=None):
        print(f"[DEBUG] TTS Event: {event}, Duration: {duration}s, playback_start: {playback_start_time}", flush=True)
        if event == "start":
            # Mouth the text that is actually playing now. A reply can be
            # spoken as several parts, and the full reply was the head's
            # text from the start; using the TTS part keeps every sound on
            # its own audio.
            track = None
            try:
                tts = getattr(self, "tts", None)
                text = ""
                if tts is not None:
                    with tts.current_text_lock:
                        text = tts.current_text
                    track = getattr(tts, "_current_viseme_track", None)
                if text:
                    self.head.set_tts_text(text)
            except Exception as e:
                print(f"[DEBUG] Lip sync text error: {e}", flush=True)
            try:
                if track:
                    self.head.start_lip_sync(duration, playback_start_time,
                                             viseme_seq=track)
                else:
                    self.head.start_lip_sync(duration, playback_start_time)
            except Exception as e:
                print(f"[DEBUG] Lip sync start error: {e}", flush=True)
        elif event == "reply_end":
            # The mouth stops when the reply does, not after every sentence.
            try:
                self.head.stop_lip_sync()
            except Exception as e:
                print(f"[DEBUG] Lip sync stop error: {e}", flush=True)
        elif event == "end":
            # A sentence ending inside a reply is only a beat, not the end of
            # speaking: keeping lip-sync alive across it stops the mouth
            # flickering between sentences.
            tts = getattr(self, "tts", None)
            try:
                if tts is not None and tts.reply_in_progress():
                    return
            except Exception:
                pass
            try:
                self.head.stop_lip_sync()
            except Exception as e:
                print(f"[DEBUG] Lip sync stop error: {e}", flush=True)

    def _prewarm_model(self):
        if not self.cfg.get("preload_on_start", True):
            return
        prompt = self.cfg.get("preload_prompt", "hi")
        self._set_status(f"Warming up {self.model_name}...")

        def do_prewarm():
            try:
                opts = {
                    "num_ctx": self.cfg.get("num_ctx", 4096),
                    "temperature": 0.0,
                    "keep_alive": self.cfg.get("keep_alive", "30m"),
                    "stream_fallback": True,
                    "suppress_thinking": True,
                    "stream_chunk_timeout": 180,
                    "api_key_env": self.cfg.get("api_key_env", ""),
                    "api_key_file": self.cfg.get("api_key_file", ""),
                }
                content, _ = non_streaming_request(
                    self.server_url, self.model_name, self.server_type,
                    [{"role": "user", "content": prompt}],
                    "",
                    600,
                    opts,
                )
                print(f"[Sepian] Prewarm OK ({len(content)} chars).", flush=True)
                self._after(0, self._set_status, "Ready")
            except Exception as e:
                print(f"[Sepian] Prewarm failed (non-fatal): {e}", flush=True)
                self._after(0, self._set_status, "Ready")

        threading.Thread(target=do_prewarm, daemon=True).start()

    def _validate_model(self):
        def check():
            models = list_models(self.server_url, self.server_type,
                                 options=self.cfg)
            if not models:
                self._after(0, self._say, "Could not query server for model list.")
                return
            if self.model_name not in models:
                close = [m for m in models if self.model_name.split(":")[0] in m]
                msg = f"Model '{self.model_name}' not found on server."
                if close:
                    msg += f" Similar: {', '.join(close[:5])}"
                else:
                    msg += f" Available: {', '.join(models[:8])}"
                self._after(0, self._say, msg)
                print(f"[Sepian] {msg}", flush=True)
            else:
                print(f"[Sepian] Model '{self.model_name}' confirmed available.", flush=True)
        threading.Thread(target=check, daemon=True).start()

    def _load_config(self):
        try:
            if CONFIG_FILE.exists():
                with open(CONFIG_FILE, "r", encoding="utf-8") as f: cfg = json.load(f)
                for k, v in DEFAULT_CONFIG.items(): cfg.setdefault(k, v)
                # Existing installs may have saved the old 0.70/0.06
                # calibration. It rejected David's own live-mic turns,
                # while the winning profile still led the runner-up by a
                # wide margin. Move that exact old pair to the calibrated
                # defaults once; an explicit new setting is left alone.
                if cfg.get("voice_id_calibrated") != 2:
                    if (cfg.get("voice_id_threshold") == 0.70 and
                            cfg.get("voice_id_margin") == 0.06):
                        cfg["voice_id_threshold"] = DEFAULT_CONFIG[
                            "voice_id_threshold"]
                        cfg["voice_id_margin"] = DEFAULT_CONFIG[
                            "voice_id_margin"]
                    cfg["voice_id_calibrated"] = 2
                return cfg
        except: pass
        return DEFAULT_CONFIG.copy()

    def _save_config(self):
        try:
            print(f"[CONFIG] Saving config with {len(self.cfg)} keys")
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
                f.flush()
            print("[CONFIG] Save complete")
        except Exception as e:
            print(f"[CONFIG] Save failed: {e}")

        except: pass

    # ------------------------------------------------------------------
    # Generation switch: park the Supervisor and the reminders while the
    # model box renders, and put them back from Generation over.
    # ------------------------------------------------------------------
    @property
    def generation_active(self) -> bool:
        with self._generation_lock:
            return self._generation_active

    def begin_generation(self, kind: str = "image") -> bool:
        """Pause background model work for the duration of a render.

        A picture or clip can hold the model box's card for many minutes.
        The Supervisor's whisper tick and the responsibilities reminder both
        make model calls on that same machine, and a reload mid-render is
        what pushed earlier video jobs into CUDA out-of-memory. This is a
        runtime pause only: the saved ``supervisor_enabled`` and plugin
        enabled values are untouched, so end_generation() restores exactly
        what was running before.
        """
        with self._generation_lock:
            first = not self._generation_active
            self._generation_active = True
        if not first:
            return False
        supervisor = getattr(self, "supervisor", None)
        if supervisor is not None and hasattr(supervisor, "pause_background"):
            try:
                supervisor.pause_background(kind)
            except Exception as exc:
                print(f"[GENERATION] could not pause Supervisor: {exc}",
                      flush=True)
        try:
            manager = getattr(self, "plugin_manager", None)
            plugin = (manager.get_plugin("ResponsibilitiesPlugin")
                      if manager is not None else None)
            if plugin is not None and hasattr(plugin, "pause_reminders"):
                plugin.pause_reminders(kind)
        except Exception as exc:
            print(f"[GENERATION] could not pause reminders: {exc}", flush=True)
        print(f"[GENERATION] {kind} started: Supervisor and reminders paused",
              flush=True)
        return True

    def end_generation(self) -> bool:
        """Undo begin_generation(): background model work may run again."""
        with self._generation_lock:
            was_active = self._generation_active
            self._generation_active = False
        supervisor = getattr(self, "supervisor", None)
        if supervisor is not None and hasattr(supervisor, "resume_background"):
            try:
                supervisor.resume_background()
            except Exception as exc:
                print(f"[GENERATION] could not resume Supervisor: {exc}",
                      flush=True)
        try:
            manager = getattr(self, "plugin_manager", None)
            plugin = (manager.get_plugin("ResponsibilitiesPlugin")
                      if manager is not None else None)
            if plugin is not None and hasattr(plugin, "resume_reminders"):
                plugin.resume_reminders()
        except Exception as exc:
            print(f"[GENERATION] could not resume reminders: {exc}", flush=True)
        if was_active:
            print("[GENERATION] over: Supervisor and reminders back on",
                  flush=True)
            self._rewarm_models_after_generation()
        return was_active

    def _generation_over(self) -> dict:
        """The Generation over button: put background work back on."""
        resumed = self.end_generation()
        return {
            "ok": True,
            "resumed": bool(resumed),
            "message": ("Supervisor and reminders back on." if resumed
                        else "Nothing was paused."),
        }

    def _rewarm_models_after_generation(self) -> None:
        """Put the local models back on the GPU after a render is over.

        The image service evicts every Ollama model (keep_alive 0) before a
        render, and the Supervisor's keep-warm is paused while generation is
        active. "Generation over" releases an idle image pipeline first, then
        warms the Supervisor model and, when it is a different local Ollama
        model, the main one. The work runs in a background thread so the
        button answers at once; a hosted (NVIDIA) model has nothing to load.
        """
        def run():
            try:
                import homo_memory
                homo_memory.optimize(self, True)
            except Exception as exc:
                print(f"[GENERATION] local image model release skipped: {exc}",
                      flush=True)
            # The separate image service on the model box holds the card with
            # its cached pipelines; drop them if it is idle so the Ollama
            # model has room again. A running job is never disturbed.
            try:
                manager = getattr(self, "plugin_manager", None)
                plugin = (manager.get_plugin("ImageGenerationPlugin")
                          if manager is not None else None)
                cfg = ((getattr(plugin, "config", None) or {})
                       if plugin is not None else {})
                remote = str(cfg.get("remote_url") or "").strip().rstrip("/")
                if remote:
                    post = getattr(plugin, "_remote_post", None)
                    if callable(post):
                        reply = post("/memory", {"unload_models": True}, cfg,
                                     timeout=120)
                    else:
                        headers = {"Content-Type": "application/json"}
                        token_env = str(cfg.get("remote_token_env") or "").strip()
                        token = os.environ.get(token_env, "") if token_env else ""
                        if token:
                            headers["X-Image-Token"] = token
                        request = urllib.request.Request(
                            remote + "/memory",
                            data=json.dumps({"unload_models": True}).encode("utf-8"),
                            headers=headers)
                        with urllib.request.urlopen(request, timeout=120) as response:
                            reply = json.loads(response.read() or b"{}")
                    print("[GENERATION] image service: "
                          + str(reply.get("summary") or reply.get("error")
                                or "memory reply received")[:160],
                          flush=True)
            except Exception as exc:
                print(f"[GENERATION] image service release skipped: {exc}",
                      flush=True)
            supervisor = getattr(self, "supervisor", None)
            warm = (getattr(supervisor, "_warm_model", None)
                    if supervisor is not None else None)
            if callable(warm):
                try:
                    if warm():
                        print("[GENERATION] Supervisor model reloaded",
                              flush=True)
                except Exception as exc:
                    print(f"[GENERATION] Supervisor reload failed: {exc}",
                          flush=True)
            try:
                if self._rewarm_main_model(supervisor):
                    print("[GENERATION] main model reloaded", flush=True)
            except Exception as exc:
                print(f"[GENERATION] main model reload failed: {exc}",
                      flush=True)

        threading.Thread(target=run, name="sepian-generation-rewarm",
                         daemon=True).start()

    def _rewarm_main_model(self, supervisor=None) -> bool:
        """Load the main Ollama model back into memory after a render.

        Only local Ollama models are warmed; hosted models have nothing to
        load. When the Supervisor already loaded the same model from the same
        host, a second request is not needed.
        """
        cfg = self.cfg or {}
        if str(cfg.get("server_type") or "ollama").strip().lower() != "ollama":
            return False
        model = str(cfg.get("model") or "").strip()
        url = str(cfg.get("server_url") or "").strip().rstrip("/")
        if not model or not url or ":cloud" in model or "-cloud" in model:
            return False
        if supervisor is not None:
            try:
                if (str(getattr(supervisor, "model", "") or "") == model
                        and str(getattr(supervisor, "url", "") or "").rstrip("/") == url):
                    return False
            except Exception:
                pass
        payload = {
            "model": model,
            "prompt": "",
            "keep_alive": str(cfg.get("keep_alive", "30m")),
            "options": {"num_predict": 1,
                        "num_ctx": int(cfg.get("num_ctx", 4096) or 4096)},
        }
        request = urllib.request.Request(
            url + "/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as response:
            response.read()
        return True

    # ------------------------------------------------------------------
    # Detector menu (Menu -> Detector): pick what happens when the person
    # detector sees someone. ManagerPlugin owns the mode and persists it;
    # this only forwards the choice and keeps the radio buttons honest.
    # ------------------------------------------------------------------
    def _set_person_mode(self, mode):
        try:
            plug = None
            pm = getattr(self, "plugin_manager", None)
            if pm is not None and hasattr(pm, "get_plugin"):
                plug = pm.get_plugin("manager")
                if (plug is None or not hasattr(plug, "set_mode")) and \
                        hasattr(pm, "get_all_plugins"):
                    plug = next((p for p in pm.get_all_plugins()
                                 if hasattr(p, "set_mode")
                                 and hasattr(p, "get_mode")), None)
            if plug is None:
                print(f"[UI] manager plugin not loaded — "
                      f"'{mode}' not applied", flush=True)
                self._person_mode_var.set(
                    str(self.cfg.get("person_mode", "wake")))
                return
            res = plug.set_mode(mode)
            if isinstance(res, dict) and not res.get("ok", True):
                print(f"[UI] set_mode rejected: {res.get('error')}",
                      flush=True)
                self._person_mode_var.set(plug.get_mode())
                return
            active = plug.get_mode()
            self.cfg["person_mode"] = active
            self._save_config()
            self._person_mode_var.set(active)
            if hasattr(self, "_set_status"):
                self._set_status(
                    "Detector: wake on person" if active == "wake"
                    else "Detector: follow only (no wake)")
            print(f"[UI] detector mode -> {active}", flush=True)
        except Exception as e:
            print(f"[UI] detector mode error: {e}", flush=True)

    def _toggle_person_detector(self):
        """Detector menu -> 'Person detector' checkbutton.

        Kills/starts the OpenCV detector process via ManagerPlugin.
        Persistence matters: without cfg["person_detector_enabled"]
        every app restart would come back with the detector on, which
        reads as 'the toggle does nothing after a restart'.
        """
        try:
            on = bool(self._person_det_var.get())
            pm = getattr(self, "plugin_manager", None)
            plug = pm.get_plugin("manager") if (pm is not None and
                                                hasattr(pm, "get_plugin")) else None
            if plug is None or not hasattr(plug, "set_enabled"):
                print("[UI] manager plugin not loaded — detector "
                      "toggle not applied", flush=True)
                self._person_det_var.set(
                    bool(self.cfg.get("person_detector_enabled", True)))
                return
            res = plug.set_enabled(on)
            if isinstance(res, dict) and not res.get("ok", True):
                print(f"[UI] detector toggle rejected: "
                      f"{res.get('error')}", flush=True)
                self._person_det_var.set(bool(plug.get_enabled()))
                return
            self.cfg["person_detector_enabled"] = on
            self._save_config()
            if hasattr(self, "_set_status"):
                self._set_status("Detector: on" if on else
                                 "Detector: off (CPU freed)")
            print(f"[UI] person detector -> "
                  f"{'on' if on else 'off'}", flush=True)
        except Exception as e:
            print(f"[UI] detector toggle error: {e}", flush=True)

    def _load_chat_history(self):
        # PLAN.md: when inject_history_into_context is False (the new
        # default), start each session with an empty self.messages. The
        # notebook is injected later in build_messages / the system
        # prompt, and past turns can still be reached via grep_log.
        if not self.cfg.get("inject_history_into_context", False):
            self.messages = []
            self._untimed_history_ids = set()
            return
        try:
            if CHAT_HISTORY_FILE.exists():
                with open(CHAT_HISTORY_FILE, "r", encoding="utf-8") as f: self.messages = json.load(f)
                # Defensively clean any stale <tool_call> blocks left over
                # from previous versions of the app, so the next turn
                # doesn't see the model's old call as content.
                cleaned = _strip_tool_calls_from_messages(self.messages)
                if cleaned is not self.messages:
                    self.messages = cleaned
                # Same idea for tool results: an older history file may
                # contain 100KB+ read_file payloads. Summarise them on
                # load so we don't blow the context window next turn.
                trimmed = _truncate_tool_results_in_messages(self.messages)
                if trimmed is not self.messages:
                    self.messages = trimmed
        except: self.messages = []
        self._untimed_history_ids = {
            id(m) for m in self.messages
            if isinstance(m, dict) and not m.get("ts")
        }

    def _append_msg(self, msg, **log_extra):
        """
        to docs/chat_log/ (best-effort). Wraps every mutation site so
        the chat log stays in sync without each call site having to
        """
        chat_time.stamp_message(msg)
        self.messages.append(msg)
        if MEMORY_AVAILABLE and append_chat_log is not None:
            try:
                role = msg.get("role", "user")
                content = msg.get("content") or ""
                # Tool results: log only the preview so the JSONL stays small.
                if role == "tool":
                    label = (msg.get("tool_name")
                             or msg.get("name")
                             or log_extra.get("tool")
                             or "")
                    arg_blob = json.dumps(
                        msg.get("args", {}), ensure_ascii=False
                    ) if msg.get("args") else ""
                    extra = dict(log_extra)
                    if label and "tool" not in extra:
                        extra["tool"] = label
                    if arg_blob and "args" not in extra:
                        extra["args"] = msg.get("args", {})
                    if "result_chars" not in extra and isinstance(
                            content, str):
                        extra["result_chars"] = len(content)
                        extra["result_preview"] = content[:200]
                    append_chat_log(self.cfg, role, content, **extra)
                else:
                    append_chat_log(self.cfg, role, content, **log_extra)
            except Exception as _log_err:
                print(f"[Sepian] log append failed: {_log_err}",
                      flush=True)
        return msg

    def _save_chat_history(self):
        try:
            # Every newly appended message gets one wall-clock stamp. Saving
            # happens immediately after each append, so this is the time the
            # message was actually sent. Loaded legacy messages are remembered
            # by identity and never relabelled with today's time.
            self._untimed_history_ids = getattr(
                self, "_untimed_history_ids", set())
            live_ids = {id(m) for m in self.messages if isinstance(m, dict)}
            self._untimed_history_ids.intersection_update(live_ids)
            for message in self.messages:
                if (isinstance(message, dict)
                        and id(message) not in self._untimed_history_ids):
                    chat_time.stamp_message(message)
            # PLAN.md: write any new messages to the append-only chat log
            # in docs/chat_log/. We tail from _last_logged_index so each
            # message is logged exactly once, regardless of which code
            # path appended it. System messages injected by
            # build_prompt_extras (the notebook + Don't Forget blocks) are
            # skipped - they live in the prompt, not the conversation.
            if MEMORY_AVAILABLE and append_chat_log is not None:
                try:
                    start = getattr(self, "_last_logged_index", 0)
                    # find the first real (non-system) message after `start`;
                    # system messages injected by build_prompt_extras sit
                    # at the head of self.messages and must not be logged.
                    log_from = start
                    while log_from < len(self.messages) and \
                            self.messages[log_from].get("role") == "system":
                        log_from += 1
                    for m in self.messages[log_from:]:
                        role = m.get("role", "user")
                        content = m.get("content") or ""
                        extra = {}
                        if role == "tool":
                            label = (m.get("tool_name")
                                     or m.get("name") or "")
                            if label:
                                extra["tool"] = label
                            if m.get("args"):
                                extra["args"] = m.get("args")
                            if isinstance(content, str):
                                extra["result_chars"] = len(content)
                                extra["result_preview"] = content[:200]
                                content = ""  # keep JSONL small
                        append_chat_log(self.cfg, role, content, **extra)
                    self._last_logged_index = len(self.messages)
                except Exception as _log_err:
                    print(f"[Sepian] chat-log write failed: {_log_err}",
                          flush=True)
            # Build the persisted copy:
            #   - Strip <tool_call> blocks from assistant messages so the
            #     next session doesn't see stale tool calls as content.
            #   - Summarise large tool results (e.g. 100KB read_file
            #     payloads) so the history file stays small and the
            #     next turn doesn't blow past the context window.
            # The raw content stays in self.messages during the live
            # turn (parse_tool_calls + the model's synthesis pass need
            # it).
            base = list(self.messages)
            if not self.cfg.get("save_images_in_history", True):
                # strip image base64 to keep history file small
                base = []
                for m in self.messages:
                    if "images" in m:
                        mm = {k: v for k, v in m.items() if k != "images"}
                        mm["_had_image"] = True
                        base.append(mm)
                    else:
                        base.append(m)
            to_save = _truncate_tool_results_in_messages(
                _strip_tool_calls_from_messages(base)
            )
            self._write_chat_history_file(to_save)
        except: pass

    def _write_chat_history_file(self, messages):
        """Persist one conversation to CHAT_HISTORY_FILE.

        Web mode overrides this: there the file belongs to the local/main
        chat, and a remote connection's chat must never overwrite it.
        """
        with open(CHAT_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(messages, f, indent=2)

    def _pump_ui(self):
        if self._shutting_down: return
        # _last_pump is the watchdog's liveness signal (see _ui_watchdog):
        # stamped on EVERY entry, including empty batches, so an
        # uninterrupted pump keeps `age` near zero even when idle.
        self._last_pump = time.time()
        slowest, slow_name, n = 0.0, "", 0
        try:
            while True:
                fn, args = self._ui_queue.get_nowait()
                t0 = time.time()
                try:
                    fn(*args)
                except Exception as e:
                    print(f"[UI_PUMP] Error in "
                          f"{getattr(fn, '__name__', fn)}: {e}",
                          flush=True)
                took = time.time() - t0
                n += 1
                if took > slowest:
                    slowest, slow_name = took, \
                        getattr(fn, "__name__", str(fn))
        except queue.Empty:
            pass
        # Callbacks run SYNCHRONOUSLY here, so one blocking callback
        # freezes every reply behind it. Log any batch that wasn't
        # instantaneous — during a call, 'which callback took the time'
        # is the whole question.
        if slowest > 0.5:
            print(f"[UI_PUMP] batch n={n} slowest={slowest:.2f}s "
                  f"fn={slow_name}", flush=True)
        self.master.after(50, self._pump_ui)

    def _after(self, ms, fn, *args):
        if self._shutting_down: return
        self._ui_queue.put((fn, args))

    def _animate_head(self):
        if not self._shutting_down:
            try:
                # Also a main-thread liveness probe: this chain runs on
                # the same thread as _pump_ui, so a head_renderer socket
                # that won't take data wedges replies too — the watchdog
                # shows the stall, this line names the culprit.
                t0 = time.time()
                self.head.update_animation()
                took = time.time() - t0
                if took > 0.5:
                    print(f"[HEAD] update_animation took {took:.2f}s "
                          f"— blocking the UI pump", flush=True)
                self.master.after(40, self._animate_head)
            except Exception as e:
                print(f"[HEAD] Animation loop error: {e}", flush=True)
                self._shutting_down = True

    def _user_label(self, speaker=None):
        """What to call the person in the chat.

        A spoken turn is labelled with the name voice ID recognised, so the
        transcript shows who actually said it instead of a bare "User".
        Anything unidentifiable (or typed, where there is no voice to
        recognise) stays "User".
        """
        name = ""
        if isinstance(speaker, dict):
            name = str(speaker.get("name") or "").strip()
        return name or "User"

    def _display(self, sender, msg, system=False, from_user=False):
        if self._shutting_down: return
        try:
            self._chat_stream_open = False
            self.chat.configure(state="normal")
            # from_user keeps the user colour for a spoken turn labelled
            # with a recognised name rather than the literal "User".
            tag = "system" if system else (
                "user" if (from_user or sender == "User") else "ai")
            stamp = chat_time.format_display()
            self.chat.insert("end", f"[{stamp}] [{sender}] {msg}\n\n", tag)
            self.chat.configure(state="disabled")
            self.chat.see("end")
        except Exception as e:
            print(f"[DISPLAY] error: {e}", flush=True)

    def _display_chunk(self, text):
        self._chunk_buffer += text
        if len(self._chunk_buffer) >= 50:
            self._flush_chunks()
        elif self._chunk_flush_id is None:
            self._chunk_flush_id = self.master.after(80, self._flush_chunks)

    def _flush_chunks(self):
        if self._shutting_down:
            self._chunk_buffer = ""
            self._chunk_flush_id = None
            # Also flush any pending thinking/internal text so it doesn't
            # get stuck in the buffer if the app is shutting down mid-stream.
            self._flush_thinking()
            self._flush_internal()
            return
        if not self._chunk_buffer:
            self._chunk_flush_id = None
        else:
            try:
                self.chat.configure(state="normal")
                if not getattr(self, "_chat_stream_open", False):
                    stamp = chat_time.format_display()
                    self.chat.insert("end", f"[{stamp}] [Adam] ", "ai")
                    self._chat_stream_open = True
                self.chat.insert("end", self._chunk_buffer, "ai")
                self.chat.configure(state="disabled")
                self.chat.see("end")
            except Exception as e:
                print(f"[FLUSH] error: {e}", flush=True)
            finally:
                self._chunk_buffer = ""
                self._chunk_flush_id = None
        # Always also flush any pending thinking/internal text so the two
        # streams land on screen together.
        self._flush_thinking()
        self._flush_internal()

    def _display_thinking_chunk(self, text):
        """
        _display_chunk. Prevents per-token "[Thinking] word" spam when
        """
        self._thinking_buffer += text
        if len(self._thinking_buffer) >= 50:
            self._flush_thinking()
        elif self._thinking_flush_id is None:
            self._thinking_flush_id = self.master.after(
                80, self._flush_thinking)

    def _flush_thinking(self):
        if self._shutting_down:
            self._thinking_buffer = ""
            self._thinking_flush_id = None
            return
        if not self._thinking_buffer:
            self._thinking_flush_id = None
            return
        try:
            self.chat.configure(state="normal")
            self.chat.insert("end", self._thinking_buffer, "thinking")
            self.chat.configure(state="disabled")
            self.chat.see("end")
        except Exception as e:
            print(f"[FLUSH-THINK] error: {e}", flush=True)
        finally:
            self._thinking_buffer = ""
            self._thinking_flush_id = None

    def _display_internal_chunk(self, text):
        """Buffer Adam's private notes for a separate, unspoken line."""
        if self._shutting_down:
            return
        self._internal_buffer += text
        if len(self._internal_buffer) >= 50:
            self._flush_internal()
        elif self._internal_flush_id is None:
            self._internal_flush_id = self.master.after(
                80, self._flush_internal)

    def _flush_internal(self):
        if self._shutting_down:
            self._internal_buffer = ""
            self._internal_flush_id = None
            return
        body = self._internal_buffer.strip()
        self._internal_buffer = ""
        self._internal_flush_id = None
        if not body:
            return
        try:
            self.chat.configure(state="normal")
            self.chat.insert("end", f"[Internal] {body}\n\n", "internal")
            self.chat.configure(state="disabled")
            self.chat.see("end")
        except Exception as e:
            print(f"[FLUSH-INTERNAL] error: {e}", flush=True)

    def _set_status(self, text):
        if self._shutting_down: return
        try:
            # Change whole frame color to green when listening
            if "Listening" in text:
                color = "#2e7d32"
                fg = "white"
                self.main_pane.config(bg=color)
                self.left_panel.config(bg=color)
                self.right_panel.config(bg=color)
                self.head_canvas.config(bg=color)
                self.status_label.config(text=f"Status: {text}", bg=color, fg=fg)
            else:
                self.main_pane.config(bg="#222222")
                self.left_panel.config(bg=self.bg)
                self.right_panel.config(bg=self.bg)
                self.head_canvas.config(bg=self.bg)
                self.status_label.config(text=f"Status: {text}", bg=self.bg, fg=self.user_col)
        except: pass

    def _set_head_state(self, state):
        try: self.head.set_state(state)
        except: pass

    def _say(self, text, system=True):
        self._display("System", text, system=system)
        self.tts.speak(text)

    def _handle_enrollment_reply(self, text, speaker=None):
        """Give the manager first refusal on a name for an unknown face.

        The manager asks who the person is after the detector reports an
        unknown face.  That answer must not become a normal model turn, and
        it must work for both typed and spoken input even though an unknown
        speaker is normally stopped by the Boundary Layer.
        """
        if not text:
            return False
        try:
            pm = getattr(self, "plugin_manager", None)
            if pm is None or not hasattr(pm, "get_plugin"):
                return False
            manager = pm.get_plugin("manager")
            if manager is None:
                manager = pm.get_plugin("ManagerPlugin")
            handler = getattr(manager, "handle_enrollment_reply", None)
            if callable(handler):
                return bool(handler(text, speaker))
        except Exception as e:
            print(f"[ENROLL] reply dispatch failed: {e}", flush=True)
        return False

    def _inject_peer_text(self, text):
        """Drop a peer's volunteered information into the conversation.

        Uses role="user" with a clear attribution rather than "system" so
        the model treats it as something the other node said, not as an
        instruction from David. Kept out of the persisted history: this is
        ambient cross-talk, not part of the transcript David is having with
        this node.

        The other node takes tens of seconds to answer, so its share
        usually arrives *after* this node has already replied to David.
        Folding the words into the conversation would then be silent, so
        when no turn is running we start a short follow-up turn whose only
        job is to pass the information on.
        """
        note = (f"[{getattr(self, 'peer_name', 'peer')} said] {text}\n"
                f"(Use this if it answers what David just asked. If it does "
                f"not help, ignore it.)")
        self.messages.append({"role": "user", "content": note})
        print(f"[Sepian] peer note folded into conversation "
              f"({len(self.messages)} msgs)", flush=True)

        # The Boundary Layer tracks people, and a peer is a person. Score
        # its words against ITS name, not David's, so one rude node
        # cannot quietly drag down the human's trust score.
        peer_id = str(getattr(self, "peer_name", "") or "").strip()
        if peer_id and text:
            threading.Thread(
                target=self._boundary_score_quietly,
                args=(text, peer_id), daemon=True).start()

        if self._turn_active or self._shutting_down:
            # Mid-turn: the model is still reading context, or a turn is
            # already in flight. The note will be picked up next turn.
            return

        # Nothing running. Ask for one short relay turn so David actually
        # hears the peer's contribution instead of it vanishing into
        # history. Deferred off the SUL reader thread.
        follow = (f"Pass on what {getattr(self, 'peer_name', 'your peer')} "
                  f"just told you, in one or two sentences. Do not repeat "
                  f"your previous answer. If it does not add anything to "
                  f"what you already told David, reply with exactly: "
                  f"NOTHING TO ADD.")
        self._after(0, self._display, "System",
                    f"{getattr(self, 'peer_name', 'peer')} added something",
                    True)
        try:
            self._begin_user_turn()
        except Exception:
            pass
        self.messages.append({"role": "user", "content": follow})
        # Marked so the "NOTHING TO ADD" reply can be dropped silently
        # instead of being spoken to David.
        self._relay_followup = True
        self._after(0, self._query_llm)

    def _on_close(self):
        self._shutting_down = True
        # An embedded xterm outlives its parent window — stop it too,
        # or closing the app leaves an orphan terminal on the desktop.
        try:
            if self._term_proc is not None and self._term_proc.poll() is None:
                self._term_proc.terminate()
        except Exception:
            pass
        # Same for a video-call browser window.
        try:
            vp = self.plugin_manager.get_plugin("VideoCallPlugin")
            if vp is not None and hasattr(vp, "shutdown"):
                vp.shutdown()
        except Exception:
            pass
        # ...and for the avatar feeder / virtual mic (killing the app
        # must not leave ffmpeg writing to a loopback or pactl modules
        # and a `pactl subscribe` mover running forever).
        try:
            vc = self.plugin_manager.get_plugin("VirtualCamPlugin")
            if vc is not None and hasattr(vc, "shutdown"):
                vc.shutdown()
        except Exception:
            pass
        # The desktop body is a separate window: close it with the app.
        try:
            if getattr(self, "desktop_avatar", None) is not None:
                self.desktop_avatar.close()
                self.desktop_avatar = None
        except Exception:
            pass
        try:
            if getattr(self, "camera_context", None) is not None:
                self.camera_context.stop()
        except Exception:
            pass
        self.cancel_event.set()
        if self.voice: self.voice.stop()
        self.tts.shutdown()
        self._save_chat_history()
        try: self.master.destroy()
        except: pass
