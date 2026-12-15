# Sepian DNA — Map & Development Guide

A structural map of the Sepian ("Adam") codebase so you can make precise
changes without full-file reads, plus the procedures, flows, and hard-won
rules needed to work on it safely.

**Last verified:** 2026-11-06 against build 0.91726
(`sepianai.py` = 6,907 lines; every symbol index below was re-derived from
the AST on that date, not hand-copied).

**Line numbers are breadcrumbs, not contracts** — they drift with every
edit. Re-derive them in one command rather than trusting stale ones:

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
# classes + every method with line numbers
./venv/bin/python -c "
import ast; t=ast.parse(open('sepianai.py',encoding='utf-8',errors='replace').read())
[print(f'{n.name} {n.lineno}') if isinstance(n,ast.ClassDef) else None for n in t.body]"
# a single symbol
grep -n "def _send\b" sepianai.py
```

> Two sibling copies of this file exist (`~/Public/Adam_Core_Runtime/`,
> `~/Legion/`) and are **stale duplicates of an older document**. This path
> is the only authoritative one.

---

## 1. What this is

A single-user desktop agent: a Tkinter GUI with an animated avatar, full-duplex
voice (wake word in, TTS out, push-to-talk stop), plugin tools gated by human
approval, and LLM backends reached through Ollama-compatible APIs (local
`gemma4`/cloud, configurable). The main process is one 6,907-line
`sepianai.py`; everything else is imported modules, a plugin directory, and
config/memory files on disk.

---

## 2. Repository map

| Path | Role |
|---|---|
| `sepianai.py` | Everything: CLI/GUI entry (`__main__` 6824), `SepianApp`, `VoiceManager`, `TTSManager`, `VisualHead`, LLM plumbing, approval UIs, chat UI, terminal pane, video pane. |
| `prompts.py` | System prompt assembly; advertises plugin commands to the model (`plugin.get_commands()` at 280, 348). |
| `llm_utils.py` | Shared message helpers: `parse_tool_calls`, `convert_messages_for_server`, `_truncate_messages_for_persistence`, `_trim_leading_non_user` — imported at `sepianai.py:43`. |
| `memory.py` | Persistence: `append_chat_log()` (158) → `docs/chat_log/chat-YYYY-MM-DD.jsonl` (NDJSON, harness-only writer), curated `docs/notebook.md` + reserved "Don't Forget" section, the 4 memory tools via `MemoryPlugin`, embedding index (`docs/notebook_embeddings.npz`) for `--reindex`/`--recall`. |
| `supervisor.py` | Background meta-cognitive layer: assembles the live dossier (silence, Adam's open loops, mood, health, errors), injects its own operating brief from `docs/supervisor_notebook.md` plus the protected `## 🚫 Do Not Forget` block, and parses one JSON whisper. Its own thread, timeout, cooldown, repeat guard, session cap, and silence-on-failure behavior keep it off the reply path. |
| `ambient_journal.py` | Durable NDJSON journal for ambient turns the Conversation Supervisor judged not addressed to Adam: `append_unanswered()` → `docs/ambient_journal/ambient-YYYY-MM-DD.jsonl`. `pending_entries()` skips keys in `dreamed.jsonl`; `mark_dreamed()` updates that marker only after `dream_replay` saves text to `dreams.jsonl`. `pending_count()`/`status()` drive the `DreamJournalPlugin` status view, and `prune()` enforces `ambient_journal_retention_days` (0 = forever). Separate from the chat log so normal recall never sees rejected side talk. |
| `dream_replay.py` | Private dream prompt and model call: `build_user_message()` wraps journal fragments as untrusted ambient speech, and `generate_dream()` streams one first-person dream through the configured LLM. It never writes chat history or TTS. |
| `plugin_manager.py` | `PluginManager` (22): `register` (31), `load_from_directory` (51), `execute_command` (109), `load_config` (221). Persists `plugins/plugin_config.json`. |
| `sepian_utils.py` | `install_alsa_silencer()` — quiets ALSA spam at startup. |
| `sepian_link.py` / `sepian_link_client.py` | Local WSS link server (port 8085) + client; carries visemes/status to the remote head. |
| `emotion_classifier.py` / `emotion_engine.py` / `emotions.py` / `mood_controller.py` | Mood vectors updated per turn. |
| `stt_utils.py`, `neural_vad.py` | Transcription + Silero VAD helpers. |
| `PLAN.md`, `real_boy.md` | Referenced in code comments but **absent from the tree** — historical. |
| `plugins/` | 31 `*_plugin.py` files; the log's `[Plugin] Loaded:` lines are the authoritative list of what actually registered (duplicate class names are skipped). See §11 for the full index. |
| `FireSepianHead/` | **Desktop Tk head assets** (1380×752 wide frames) — see §5.4. |
| `AdamBody/` | **Web portrait body, gaze, wink, mouths, and blink** (`base.png`, `wink.png`, `eyes_left.png`, `eyes_right.png`, `turn_left.png`, `turn_right.png`, `mouth-*.png`, `eyes_closed.png`, 1536×2304 RGBA) — preferred by `FaceAssets`; the room photo sits behind it. |
| `AdamLegionApple/` | Legacy square head assets (1024×1024) — kept as automatic fallback. |
| `sepianfacemood/` | Cosmetic stills and folder animations; `wave/` and `shrug/` are the portrait web body combos. See §5.4. |
| `tests/` | Regression suites (see §4). |
| `tools/` | UI automation helpers (`xclick.py`, `xtype.py`) — see §13. |
| `docs/` | `notebook.md`, `supervisor_notebook.md`, `chat_log/`, `notebook_embeddings.npz`. |
| `launch_logs/` | Runtime logs: `sepianai.log`, `sepianlink.log`, `bridge.log`, `https.log`. |
| `~/sepian_server_mount/config.json` | **APP config** (§6). Also audit logs + SelfDev snapshots. |
| `~/sepian_server_mount/video_contacts.json` | Messenger contacts for the video-call picker. |
| `~/sepian_server_mount/video_profile/` | Dedicated Chrome profile — Facebook login persists here. |
| `plugins/desktop_input_plugin.py` | `DesktopInputPlugin` — screenshot capture, natural-language target grounding through the main app model when it is multimodal (`gemma4`) or an explicitly configured vision model, and XTEST (`python-xlib`) / ydotool mouse and keyboard actions, plus `open` (app, page or file) and `close` (named app by SIGTERM, else alt+F4). Wayland input uses the kernel virtual device in `uinput_input.py`, because XTEST never reaches native Wayland windows; the Wayland screenshot goes through the desktop's own screenshot tool. Approval is off by default (`approval_required: false`), so every action runs without a dialog; set it true to gate them, where a fresh trusted face (default `david`) can still authorize `click`/`move`/`scroll` and `type`/`key` ask. `dry_run` returns a plan; `find_target` is read-only. A click or move outside the screen is refused with the real size instead of clamped, and `close` returns `window_closed` (true/false for a named X11 window, "unknown" for a Wayland one). |
| `plugins/plugin_config.json` | **PLUGIN config** (§6). The root-level `plugin_config.json` is a decoy nothing reads. |
| `memory_vaults/` | `projects.md` / `people.md` / `system.md` — **orphaned**: no code reads or writes these (§8). |
| `adamtoeva/`, `eva_sul_server.py` | Cross-node bridge (Eva side): SUL protocol, approval sender. |

Not a git repository (`.gitignore` exists, no `.git`). Rollback story today =
SelfDevPlugin snapshots (`~/sepian_server_mount/snapshots`) + audit logs.
`git init` before any risky surgery is strongly recommended.

---

## 3. Running, restarting, and the rules

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
# 1) link server first (port 8085)
setsid ./venv/bin/python -u sepian_link.py > launch_logs/sepianlink.log 2>&1 < /dev/null & disown
sleep 3
# 2) the app — XENON_URL must point at localhost
setsid env XENON_URL=wss://127.0.0.1:8085 ./venv/bin/python -u sepianai.py \
  > launch_logs/sepianai.log 2>&1 < /dev/null & disown
```

- **`XENON_URL=wss://127.0.0.1:8085` is required at launch.** The default in
  `sepian_config.py` is the dead old-node address `wss://10.0.0.137:8085`;
  without the override you get endless non-fatal reconnect warnings.
- **Exactly one instance.** Two processes on one mic double all audio and
  break every RMS-based invariant.
- **Kill by pattern, never by `grep | kill`, and never include the literal
  name in the same command that does the killing** — `pkill -f sepianai.py`
  matches *your own* shell's command line and SIGTERMs it (this has now
  bitten twice). Safe pattern:
  ```bash
  pkill -f "[s]epianai.py"        # bracket prevents self-match
  ```
- The log is binary-flagged — always `grep -a`.
- No hot reload: edits to `sepianai.py` or plugins take effect on restart.
- CLI-only modes (no GUI): `--reindex [SECTION] [--force]`,
  `--recall "QUERY" [--k N] [--threshold T] [--raw]`.

### Health check (run after every change)

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
grep -a -c Traceback launch_logs/sepianai.log     # want 0
pgrep -af "[s]epianai.py" | grep -v "bash -c"     # want 1 python line
xwininfo -root -tree 2>/dev/null | grep -i sepian # window present + sized
grep -a "loop mode" launch_logs/sepianai.log | tail -1   # voice loop alive
grep -a -iE "could not load|toolbar restore failed|exception" launch_logs/sepianai.log
```

---

## 4. Testing

Suites live in `tests/` and run against the real source (source-wiring +
fake-object harness style — no Tk, no display needed):

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
for t in test_barge_wake test_barge_echo_guard test_barge_nodouble \
         test_barge_in test_barge_e2e test_barge_real \
         test_attach_terminal test_head_turn; do
  echo "$t: $(./venv/bin/python tests/$t.py 2>&1 | tail -1)"
done   # expected: failures: 0 for every suite
```

**Core set** (fast, safe anywhere): the 8 above — `test_barge_wake`
(wake-only barge architecture, authoritative), `test_barge_echo_guard`
(`_tts_spoken_text` echo guard), `test_barge_nodouble` (no duplicate voice
loops / AEC re-amp), `test_barge_in`, `test_barge_e2e`, `test_barge_real`,
`test_attach_terminal` (attachments + `T>` execution), `test_head_turn`
(tool-wait head turn stage math).

**Feature suites** (run after touching those features): `test_video_call`
(119 checks — Chrome argv, CDP, ring detection, incoming-call policy,
pane wiring), `test_virtual_cam` (ffmpeg feeder, pactl/wpctl parsers,
plugin dispatch, teardown wiring).

**Subsystem / integration** (need the related service running): the Eva/SUL
family (`test_eva_channel`, `test_sul`, `test_relay`, …) talks to Eva's box.
`test_acoustic_path` **plays a signal through the speakers** — run
deliberately. Known non-green and *not* gate material: `test_acoustic_path`,
`test_aec_residual`, `test_nlms_bug` (none import `sepianai.py`).

Templates: `tests/test_head_turn.py` (extracts a class from source without
importing Tk) and `tests/test_attach_terminal.py` (binds unbound methods to
a `Fake` object).

**Adam's self-test loop (SelfDevPlugin).** The AI must test its own code, not
only write it. `SelfDevPlugin.list_tests` discovers `tests/test_*.py` and
returns each exact test name plus the first line of its docstring.
`SelfDevPlugin.run_test` takes `{"test": "<name>"}`, asks for approval, runs
that test with the app Python from the project root, and adds the project
root to `PYTHONPATH` so tests can import project modules without a custom
path hack. The legacy `{"cmd": "..."}` form still runs a non-test command.
A code change is not done until the relevant test returns `ok=true` and
`exit_code=0`; add a focused test when none exists. The system prompt carries
the same rule.

**Game Mode (game builder).** Quick Settings -> Game Mode (or `/game on`)
sets `cfg["game_mode_enabled"]` and gives Adam the same SelfDevPlugin and
shell tools as Dev Mode, with a prompt that makes him plan, write, run, test
and fix a complete game in `games/<name>/`. The browser test is a
`#selftest=1` run that drives the game and asserts a score and restart, not
a page load. Every write and command still waits for approval. Turning Dev
Mode off keeps the tools on while Game Mode is on, and the reverse. Only the
local app or an unlocked browser may change the mode; a chat-only account
is refused. `prompts.game_builder_prompt` carries the workflow;
`GAME_REQUEST_PROMPT` is always on, so a plain "make a game" request uses
the same stance. `tests/test_game_mode.py` covers the prompt, the shared
tool switch, the toggle and `/game`.

---

## 5. Core flows

### 5.1 A chat turn (threading model)

```
_send (4212)
  empty-guard → _turn_active guard (4219)
  → T> terminal branch → slash commands (/approve, /sticky, /restart,
    /game on|off)
  → emotion update → file block → display User → messages.append
  → _save_chat_history → _query_llm (4312)
```

- **`_turn_active` re-entry guard (added 2026-10-22).** `_query_llm` (4313),
  `_on_command` (4024) and `_send` (4219) all bail when a turn is already
  active. A 4th guard lives in `_inject_peer_text` (4000) — it also checks
  `_shutting_down` and defers a peer note to the next turn rather than
  starting a competing query. Together these fixed a "double STT / double
  reply" bug: voice and chat could both start a query, spawning two daemon
  workers that each streamed and spoke. Flag is set at 4318, cleared in the
  `finally` at 4851.
  **If you add a new input path that can trigger a query, add this guard.**
- `_query_llm` sets status THINKING, injects prompt extras
  (`build_prompt_extras`: notebook + Don't Forget as leading `system`
  messages), defines nested `do_query()` (4337) and starts it **on a daemon
  thread** (spawn 4854).
- `do_query`: streams via `stream_llm_response` (916), chunks shown with
  `_after(0, _display_chunk, …)`; `parse_tool_calls` extracts calls; if the
  model *claims* an action without a call, `_reply_claims_action_without_call`
  (547) forces **one** retry (`_claim_retry_used`).
- Tool round: `head.begin_tool_wait()` (4628 → `begin_tool_wait` 2264) →
  `for tc in calls` (4631) → `plugin_manager.execute_command` (synchronous!) →
  results appended as `tool` messages → `_after(0, self._query_llm); return`
  (re-entry loop, capped by `max_tool_calls_per_turn`).
- Final path: empty-reply guard, thinking-fallback marker, append assistant
  turn, `_speak_reply` (4856) → TTS. `finally`: `_turn_active=False`.
- `<internal>...</internal>` is a non-spoken channel: the stream splitter
  renders it as an Internal transcript line, `split_internal_blocks` removes
  it before `parse_tool_calls` and `_speak_reply`, and an internal-only turn
  is saved to history but stays silent. Do not move this stripping after TTS.
- **UI thread**: `_after` (3344) only puts `(fn, args)` on `_ui_queue`;
  `_pump_ui` (3331) drains it on the Tk thread; `_animate_head` (3348) ticks
  every 40 ms. Rules: never block the Tk thread; from worker threads touch
  widgets **only** via `_after` — and it takes **positional args only**.
  For return values use `_after_result` (5260): `_after` + `Event` + box,
  3 s cap.

### 5.2 Tools & human approval

1. `prompts.py` advertises each plugin's commands (280, 348); the model emits
   tool-call syntax; `parse_tool_calls` (backed by `_find_balanced_json_objects`
   415) digs it out.
2. `plugin_manager.execute_command(plugin, command, args)` runs the tool on
   the worker thread.
3. Approval-gated tools call back into `SepianApp`:
   - `_shell_approval_request` (5514): schedules the modal via `_after`, then
     **blocks the worker on an Event for at most 90 s** — timeout auto-denies.
   - `_show_shell_approval` (5554): Deny / Approve / Approve+sticky. Single
     modal registry: a second request while one is pending is refused.
   - `_show_shell_approval_chat` (5716): chat fallback; `/approve`, `/reject`,
     `/sticky` resolve it (`_handle_shell_chat_command` 5751).
   - Dev-approval family (self-dev): `_dev_approval_request` 5787,
     `_show_dev_approval` 5818, chat fallback 6035, `/`-commands 6093,
     `_dev_restart` 6145.
   - Audit trails: `~/sepian_server_mount/approved_shell_audit.log`,
     `self_dev_audit.jsonl`.
4. This blocked window is exactly when the head-turn overlay animates (§5.4).
5. **Not approval-gated** (consent is in the flow): the video-call tools —
   `open_video_contacts` shows a picker; `start_video_call` shows a one-click
   confirm before camera+mic go live (§5.7).

### 5.3 Voice & barge-in (full duplex)

- `VoiceManager` (1545): modes `WAKE_LOOP` / `COMMAND_RECORD` / `ACTIVE_LISTEN`
  (1552-1554); loop telemetry `[VOICE] loop mode=…` (1930); wake word from cfg.
- Mode transitions: `_on_wake` (3973) → `COMMAND_RECORD`; a finished command
  → `WAKE_LOOP`; **`on_tts_event("end")` sets `ACTIVE_LISTEN`** (1604), so he
  listens again after speaking — that is normal, not a double-trigger.
- **Conversation Supervisor (2026-11-07).** `VoiceManager._dispatch_command`
  now passes a `direct` flag: one-shot commands, push-to-talk and web Talk are
  direct; `ACTIVE_LISTEN` in ordinary conversation mode is ambient, while a
  live call stays direct. `AppVoice._on_command` queues ambient turns off the
  Tk thread, and `AppLLM._observe_conversation` calls
  `Supervisor.observe_turn` to append a rolling map entry and decide whether
  Adam was addressed. The addressee model reads the latest words against the
  preceding turns and returns `likelihood` (0..1); the app answers only at or
  above `supervisor_conversation_threshold` (0.45), with a slight lean toward
  Adam on genuine ambiguity, so the verdict is "probably for Adam" or
  "probably not" rather than a name match. The map
  rides in each request as a private `CONVERSATION MAP` system-prompt block,
  with the current probability first; a `no` never appends a user turn or
  calls the model, and shows an Internal line instead. `_speak_reply` calls
  `Supervisor.record_reply`, so Adam's half of the exchange is in the same
  map. If the addressee model is unavailable, only a turn naming Adam or the
  wake word gets through; everything else stays silent. Config:
  `supervisor_conversation_enabled` (default true),
  `supervisor_conversation_threshold` (0.45),
  `supervisor_conversation_timeout_s` (8 s) and
  `supervisor_conversation_turns` (12). The background whisper loop is still
  entirely off the reply path.
- **Barge-in is wake-word-only by design.** VAD speech must NEVER stop TTS.
  Push-to-talk is the guaranteed stop: `_interrupt` (4954) sets
  `cancel_event`, `tts.stop()`, resets status/head (incl. `end_tool_wait`).
  Bound by `_bind_push_to_talk` (4880). Both live switches must be on for
  the AEC wake worker: either one going off makes queued checks inert.
- **Echo guard** `_tts_spoken_text` (`plugins/aec_vad_plugin.py`) is the
  *sole* discriminator for wake-barge: recognised text matching recently-spoken
  TTS is ignored.
- **Known-voice ID (2026-11-07).** `sepian_speaker.py` uses pyannote 3.4's
  WeSpeaker 256-d embedding (`pyannote/wespeaker-voxceleb-resnet34-LM`) to
  match a command against local profiles. `VoiceManager._identify_speaker`
  runs on the captured command frames before Whisper and stores the result in
  `last_speaker`. The loop passes a snapshot of that result with the
  transcript (`_dispatch_command`); `_on_command` must not read
  `last_speaker` later, because the next capture clears it at the top of
  `_record_one_command` and a matched Alex becomes "speaker unavailable".
  `AppVoice._on_command` maps a match to
  `boundary.for_user(name)` and an explicit miss to
  `boundary.for_unknown_speaker()` (per-turn only, source `turn` or
  `voice_unknown` in `identity_state`/the web badge). The miss must not
  fall back to `boundary_user`, or every unrecognized voice becomes David.
  A recognized voice is also checked against a face seen within
  `boundary_face_witness_s` (default 10 s). Matching names upgrade a
  tentative voice match to `high`; a mismatch leaves the voice name and
  confidence alone and records the face as a presence conflict. The voice
  is authoritative for the turn because the face may belong to someone
  else in frame. Evidence (face name, age, agreement) travels into the
  speaker metadata and the `CURRENT SPEAKER` note.
  `AppLLM._speaker_context_note()` then
  appends a per-request `CURRENT SPEAKER: <name>` block to the system prompt,
  and `_attach_speaker_metadata()` prefixes the latest user turn with
  `[SPEAKER METADATA] {"name": ..., "source": ..., "current_turn": true}`.
  The second copy is deliberate: older assistant turns that denied receiving
  metadata, or a truncated system prompt, must not make Adam deny the
  identity again. The tag is added to a copy of `msgs_to_send`, never to
  `self.messages`. Typed turns clear the voice override. Profiles are
  normalized embeddings in the
  git-ignored `voice_profiles.json` (mode 0600); raw audio is never kept.
  Enroll with `voice_enroll.py --name NAME --record 3`, and manage with
  `--list`/`--remove`; `--wav` imports clean single-speaker clips. Config:
  `voice_id_enabled` (default on), `voice_id_threshold` 0.50,
  `voice_id_margin` 0.10, `voice_id_confirm_threshold` 0.72,
  `voice_id_device` auto, `voice_profile_path`.
  The live-mic calibration matters: 0.70 missed David's own turns, while
  0.50 still kept Alex's profile well behind David on David's turns.
  A match below 0.72 is *tentative*: the prompt calls it a hint and says
  not to assert it, and an explicit first-person self-identification
  (`I'm Alex`, `this is Alex speaking`) overrides a tentative voiceprint.
  A second low-confidence band (0.35–0.50) accepts only when the
  runner-up is at most 0.35; this recovers clear David turns in a noisy
  room without naming a close Alex/David ambiguity.
  An empty voice-ID result (clip too short, model unavailable, no
  profiles) now goes to `for_unknown_speaker()` too; it must not inherit
  the configured `boundary_user`.
  pyannote 4.x is avoided because it requires torch >= 2.8; 3.4's
  `use_auth_token` download path is bypassed with `hf_hub_download` and the
  trusted official checkpoint is loaded with `weights_only=False` only for
  that one scoped load. `tests/test_speaker_id.py` covers matching, margin,
  persistence, and the no-profile path.
- Three switches — **never conflate**:
  | Key | File | Meaning |
  |---|---|---|
  | `barge_wake_check` | `plugins/plugin_config.json` → `AecVadPlugin.config` | Effective wake-barge switch; the app sets it from `barge_mode` AND `barge_in_enabled`. |
  | `barge_in_enabled` | app config | Master barge-in enable; off leaves any installed AEC wrapper inert. |
  | `barge_mode` | app config | UI toggle `_toggle_barge_mode` (4971) — writes **app config only**; also required. |
- **Voice auto-start quirk:** a successful init logs
  `[Sepian] Voice auto-start failed: Microphone ready …` — the wording is
  wrong but the parenthetical means it *succeeded*. Don't chase it.

### 5.4 Head / avatar

- `VisualHead` (2012). Layers, bottom→top: `base` < `gaze` < `blink` <
  `expression` < `overlay` (viseme/`ai`) < `turn` < `mood`
  (`sepianfacemood/*.png`) < `anim` (`sepianfacemood/<folder>/`) <
  `tool_anim` (chair1..7, opaque scene on top).
  The bottom face is an item id (`_layer_base`) so it can be swapped.
- **Desktop assets: `FireSepianHead/` (since 2026-10-23).** The set (18
  files as of 2026-10-25), all authored on **one 1380×752 canvas** (wide,
  ≈1.835:1). This is the Tk/SepianLink head; the web app uses the portrait
  `AdamBody/` set below when that folder exists:
  - `base.png` = full opaque frame; the viseme/blink files are transparent
    **full-head** overlays (33-40% opaque, bbox spans the canvas) that stack
    on base at **(0,0)** — no per-file offsets. `lookleft`/`lookright` are
    full opaque frames like `base`, so they can take its place as the
    bottom layer.
  - `eyes_closed.png` = eyes-only overlay (bbox 558,276–928,403) → the blink.
  - Viseme overlays are **phoneme groups**: `aei` `bmp` `chjsh`
    `dgknstxyz` `douw` `ee` `fv` `l` `o` `r` `th` `uhu`.
  - `lookleft.png` / `lookright.png` = **full opaque frames** (like
    `base.png`) used whenever he looks left/right.
    `faceleft.png` / `faceright.png` are the older head-only look art and
    are **no longer referenced by any code** — don't wire them back in.
  - Display size **440×240** (`HEAD_W=440`, height derived from source aspect
    so nothing distorts). `AdamLegionApple/` (1024² square) is the fallback
    if the directory is missing.
  - `load_layer(fname, composite=True)` opens at native canvas → resizes any
    mismatch to source → `alpha_composite(base, img)` → scales to display.
- **Viseme mapping** lives in two places that must stay in sync:
  - `LETTER_TO_VISEME` (1272) maps chars → viseme keys. Currently
    `a→AEI`, `r→R` (both changed 2026-10-23 to use the dedicated art).
  - `viseme_assets` inside `VisualHead.__init__` (≈2148) maps keys →
    filenames; `self.viseme_files` (2039) lists the keys to preload
    (`AEI O U E F K L M S SH TH R`).
  - Generator: `text_to_viseme_sequence` (1285). Verified: every key it emits
    exists in the loader.
- **Gaze swaps the base face, it is not an overlay.** `set_gaze(zone)`
  maps `left/middleleft → "left"`, `center → "center"`,
  `middleright/right → "right"` (`_gaze_variant`), drops a pending flag
  and returns — the 40 ms `update_animation` loop applies it on the Tk
  thread (`_apply_base_variant`; never call that from the detector's
  monitor thread). The rebuild re-bakes `base`/`ai`/blink/12
  visemes/`turn_1..3`/expressions over the new bottom face (~17
  PhotoImages; the outgoing ones are parked in `_retired_images` until
  every item has been re-pointed) and bumps `pil_version()`, which the
  fullscreen head watches to re-scale its own copies
  (`FullscreenHeadPlugin._resync_base_face`). Zones that don't change do
  **no work at all**. Result: the look art persists through
  THINKING/SPEAKING/IDLE for as long as someone is detected on that side
  (previously the overlay layer painted over it, so he snapped back to
  the centre face whenever he thought or spoke).
  Expressions `happy/sad→base` (this set ships no dedicated frames).
  `blink→eyes_closed.png`. Tool-wait `turn_1..3` use `lookright.png`
  while he's neutral and the side he's already tracking otherwise — no
  `head_turn_*` frames in this set.
- **Tool-wait chair animation**: `begin_tool_wait` is idempotent per turn;
  `tool_anim_frame_index()` (the single clock both the main canvas and the
  fullscreen view read) steps `chair1..chair7` every
  `tool_anim_frame_seconds` (0.75 s) from `tool_anim_dir`, then holds the
  last frame until `end_tool_wait`. `SepianApp._mood_only_calls` keeps
  face-mood-only tool rounds out of it — a real tool mixed in still
  triggers it.
- **Web body: `AdamBody/` (portrait).** All seventy-four frames are drawn by
  `make_adam_body.py` (`venv/bin/python make_adam_body.py`; `--only`
  rebuilds named frames, `--out` writes elsewhere): one renderer owns the
  body, the head, the eyes and every viseme, so an overlay is the base
  face's own feature redrawn at the same anchor — that is what keeps them
  registered. Do not retouch a frame by hand; change the renderer and
  rebuild. The eye overlays paint the whole head with `eyes="none"` and set
  the new eyes on it, so a blink has no pale socket patch round it. The
  figure wears a plain black shirt: open down the front, with one flat
  collar leaf over each side of the neckline, a placket down each front
  with its buttons, and a hem over the hips, so the belt shows in the
  gap. The cloth is cut away in a V at the throat: the two front edges
  hang almost straight from the collar to the hem and narrow only a little
  at the belt, so the skin shows in a V that runs down to the waist, and
  the machine parts sit on him. The hat, the dress coat, the keychain and
  the staff are not part of this body. They are tools he can call:
  `wear_hat`, `wear_coat`, `carry_keys`, `hold_staff`, `wear_speedo` and
  `dress` are one-frame held poses in `sepianfacemood/`, each with
  `combo.json` (`{"mode": "base", "once": true, "hold": true}`; the
  hat and dress also set `"still": true`, so the shared head art cannot
  paint over the hat), so the pose has no timer and stays until a
  take-off command or `clear`; a mood or one-shot picture sits over it for
  its run and `WebHead` then puts the held pose back. `take_off_hat`,
  `take_off_coat`, `take_off_keys`, `put_down_staff` and
  `take_off_speedo` restore the plain body and forget the held pose.
  `wear_coat` adds the wide peaked lapels, the deep red lining and the
  two long tails; `wear_hat` adds the black top hat, drawn after the
  crop and before the crest so the mohawk stands in front of it;
  `carry_keys` adds the left-hip key ring with two keys, a folding tool
  and a brass bell; `hold_staff` puts the wooden staff with the carved
  snake in his right hand; `dress` wears all four at once; `wear_speedo`
  leaves the chest and legs bare and puts on a green brief with white
  dots on the side panels (the groin pouch is plain) and two rainbow
  suspenders. `clear` takes all of them off. Four
  processors are seated in the skin
  (dark package, gold pins, lit die, a short copper trace), and a bolted fan
  exhaust vents the chest under the circuit-board heart in its bolted chest
  window. The placket runs down each front with its buttons, and the two fronts
  hang apart to a hem over the hips, so the belt shows in the gap.
  The red trousers, cut a little closer to the leg now, and the leather belt
  stay. The forearms are exposed below the rolled sleeves, and each is a
  circuit board: a dark laminate
  etched with copper and lit-cyan tracks that jog
  at 45°, gold pads, drilled vias and one seated chip, with two power
  rails and cyan/magenta rim light down its length. The tracks are etched
  before the limb is shaded, so the pattern curves around the arm instead
  of lying on it. The limbs still meet at machined ball joints (dark
  socket, titanium ball, collar ring, two pins). The shoulder is different:
  a bolted steel socket plate lies on the slope of the deltoid over the
  sleeve, and the arm's titanium head ball sits in it and turns with the
  arm, so a raised arm still comes out of the socket. The hands are machine parts
  too: a dark wrist column leaves the ball and ends under a bolted steel palm
  plate with a lit power slot, and four ball-hinged, two-jointed titanium
  fingers and a thumb grow from the palm's edge. The column starts under the
  ball and ends under the palm, so the hand is attached in every pose; where
  a hand is held in front of the face (`POSES_FRONT`) the column and the hand
  are painted after the head, or the head would hide the join. Everything
  else is lit as a volume from a blurred coverage normal, with a rim light
  on the trousers and pelvis. The head is a human skull under a red mohawk:
  one crest about a third of the skull wide, from the forehead hairline over
  the crown, made of uneven spikes over a dark root fade, with a short black
  crop at the sides that comes down to the top of each ear and runs on into
  a sideburn in front of it. `teleport.png` / `teleportA.png`
  are RGBA with a portal glow, so the room photo shows through the flash.
  `happy.png`, `sad.png`, `angry.png`, `surprised.png`, `stressed.png`
  are full resting frames wearing one expression (`shrug.png` raises the
  shoulders too). `FaceAssets.EXPRESSION_FILES` folds them into
  `manifest["moods"]`, the map `set_mood()` validates a name against, so
  the portrait body has its own expression art instead of a base.png
  fallback; a same-named picture in `sepianfacemood/` still wins when it
  matches this board.
  `FaceAssets`
  (`sepian_web_app.py`) uses `AdamBody/base.png` when present; if it is
  absent, the first `baseN.png` (`base1.png`/`base2.png`) is promoted to
  the primary body so overlays still load. Missing `AdamBody/` falls back
  to `FireSepianHead/` (then `AdamLegionApple/`). The primary is a
  transparent full-body RGBA frame at **1536×2304** (the same 2:3 board the
  set has always used, rendered larger so the served 880 px asset stays
  crisp; `FaceAssets` reads the size from `base.png` and the browser sizes
  the stack from it, so the number is not hard-coded anywhere); overlays
  whose aspect ratio
  differs from it are deliberately skipped, so the old 1380×752
  mood/viseme frames cannot paint a second body over the portrait art.
  `base_variants` lists the primary plus every other same-aspect-ratio
  `baseN.png`; `web/app.js` starts on the manifest primary, picks a
  different one at the start of every chat turn, and swaps again on a
  random 30–60 s idle timer when the head is IDLE and not speaking. This
  guarantees at least one change per turn without rapid churn. The
  full-body `breathing.png` plate is intentionally ignored: it is drawn in
  the arms-out pose and would paint a second set of arms over
  `base1`/`base2`. `turn_left.png` / `turn_right.png` are the far-zone head
  frames. The browser stacks every frame at
  `(0, 0)` in `#face-stack` (`web/index.html`); `#face-base` is the bottom
  layer, and `#face-room` behind it shows the current room photo with
  `object-fit: cover` (a portrait crop of the square room image).
  `web/house.js` swaps that image when the house state changes, without
  opening the House dialog.
- **Portrait gaze (person detector).** `WebHead.set_gaze()` receives the
  detector's five zones. `FaceAssets.GAZE_ASSETS` gives the middle zones
  the eye-only overlays (`middleleft → eyes_left.png`,
  `middleright → eyes_right.png`); `FaceAssets.HEAD_ASSETS` gives the far
  zones the turned-head overlays (`left → turn_left.png`,
  `right → turn_right.png`), and `center` shows the base eyes. The browser
  paints the eye overlay at `#face-gaze` above `#face-base`, and the full
  head at `#face-head` above blink / mouth: the turn art already
  contains its own eyes and mouth, so the centered lip layers must not
  paint over it. The project copy of `turn_left.png` has its translucent
  white source matte removed (the original export is untouched). The
  manifest still exposes full-frame `lookleft.png` / `lookright.png` as
  base variants for legacy head art, but the portrait set uses the eye and
  head-turn overlays.
- **Portrait breathing plate retired.** `AdamBody/breathing.png` is a
  full-body frame in `base.png`'s arms-out pose, not a face-only overlay.
  The web face ignores it and exposes no `breath` field, so only one base
  body is visible at a time. The file remains on disk for future use, but
  it is not referenced by `web/index.html`, `web/app.js`, or `web/app.css`.
- **Portrait blink.** `AdamBody/eyes_closed.png` supplies
  `manifest.blink`; `web/app.js` toggles `#face-blink` for ~150 ms on its
  random 2.6–5.2 s timer, except while speaking or under reduced motion.
  Blink is above the eye-gaze layer, so the closed-eye art covers either
  eye look; a far-zone head turn paints its own open eyes above it.
- **Portrait lip sync.** The new `AdamBody/mouth-*.png` frames are
  primary viseme art, mapped in `FaceAssets.VISEME_ASSETS`: AEI→open,
  O→round, U→funnel, E→wide, F→fv, K/S→kg, L→l, M→closed, SH→funnel,
  TH→open, R→round. The old `FireSepianHead` names remain fallbacks for
  that board. `text_to_viseme_sequence()` emits these keys; the browser
  draws `face-viseme` while speaking with a live viseme, and uses `M`
  (mouth closed) as the resting overlay when not speaking. Mood images
  are suppressed only for a live viseme, so they can still cover the
  resting closed mouth. The mouth images are full portrait canvases, so
  they align with `AdamBody/base.png` without offsets.
- **Portrait sizing / 50-inch TV.** The server exposes `size` and the
  browser sets `--face-w` / `--face-h`, so the stack keeps the art's 2:3
  ratio at any width. `fitFullHead()` sizes the fullscreen character to the
  viewport height minus the composer strip; `.face-stack` is the only
  element that grows, so the head/body are shown at full display size
  rather than as a small inset. The shell assets are versioned together
  (`app.css`, `app.js`, `house.css`, `house.js` at `?v=19`) and the
  service-worker cache is `sepian-shell-v19`; bump all of them when changing
  the stage/room code, because `house.js` is cached separately and an old
  copy leaves the room layer untouched (dark stage). Face-asset URLs also
  include the source file's mtime and size, so replacing `base.png` behind
  the same key does not leave the old image in a browser cache. The authenticated
  index response is `Cache-Control: no-cache`, so a reload revalidates the
  shell instead of pinning an older set of asset URLs.
- **Wave base combo.** `sepianfacemood/wave/` contains `1-body.png`
  (the full-body `bodywave` base), four arm frames (`2-wave-a.png`,
  `3-wave-mid.png`, `4-wave-b.png`, `5-wave-mid2.png`) and `combo.json`
  (`{"mode": "base", "base": "1-body.png", "frames": 4,
  "duration": 6}`).
  `FaceAssets` records the folder in `manifest.base_anims` and the named
  base in `manifest.combo_bases`; the browser paints that base once and
  layers the two arm frames over it, so the torso and legs stay intact.
  It defaults to 3 seconds (`WebHead.set_anim`), while ordinary folders
  keep the 30-second default; when the timer ends it returns to the normal
  body. The project copy of `3-wave-b.png` has its translucent white
  source matte removed; the original in `Pictures/binaryadampics/` is
  untouched.
- **Feeling combos.** `sepianfacemood/happy/`, `excited/`, `uncertain/`,
  `sarcastic/` and `sad/` are five short full-body performances rendered
  by `make_adam_moods.py` from `make_adam_body.py` poses `happy_low` /
  `happy_high`, `excited_in` / `excited_out`, `uncertain`, `sarcastic`
  with `clap_open` / `clap_shut`, and `sad_slump`. Each frame names its own
  expression: `happy`, `excited`, `uncertain` and `sarcastic` are new
  entries in `EXPRESSIONS` (a `grin`, `wobble` and `smirk` in `MOUTHS`, a
  `gaze_dx` iris shift, and `Figure(tilt=…)`, which rotates the head about
  the neck). All five set `"once": true, "still": true`, so the browser
  plays them once with their baked-in faces and returns to the normal
  body. The expression mouths only render now that `_paint_head` no longer
  lets its `"rest"` default shadow `cfg["mouth"]`, which is why the
  expression stills and `laugh` / `slap` / `shocked` were rebuilt with
  this set.
- **Kit overlays.** The hat, coat, keychain and staff are four transparent
  layers on the body board: `AdamBody/kit_hat.png`, `kit_coat.png`,
  `kit_keys.png` and `kit_staff.png`, built by `make_adam_kit.py`. They
  are not body frames and are not painted into the normal body.
  `FaceMoodPlugin` exposes `wear_hat`, `wear_coat`, `carry_keys`,
  `hold_staff` and `dress`, plus `take_off_hat`, `take_off_coat`,
  `take_off_keys`, `put_down_staff` and `undress`; `WebHead.wear_kit`
  keeps the worn set in `equipment` and publishes it. `web/app.js` paints
  the set over any body, mood or animation, so a mood cannot undress him.
  The hat layer is the hat alone, solid, with a mohawk-shaped hole cut
  from the base crest; the page tips it with the head-tilt moods, so its
  brim and crest hole stay on the head. The staff lies under the body;
  `hold_staff` also plays
  `staff_body`, the plain staff-pose body that closes the hand round the
  shaft. The speedo is the one body look, not an overlay, because it
  removes the trousers, belt and shirt.
- **Sequences.** `sequence` (alias `chain`) takes `faces`, `wear` and
  `take_off` in one call. `WebHead.play_sequence` queues the faces and
  starts the next when the current one ends; a new sequence replaces any
  chain still waiting. A new user turn (`_begin_user_turn`) stops the old
  chain through `reset_face_actions()`; a `THINKING` re-query after a
  tool round keeps the face it just called.
  The overlay items go on at once; `speedo` returns as the body after the
  faces. A worn kit pose comes back after the sequence. `clear` empties
  the queue too. The page only receives the current mood or animation, so
  a chain needs no browser code.
- **Song.** The `singing` look plays Adam's built-in "Ta-Doot" song: a
  twelve-second scat WAV (`web/audio/ta_doot.wav`, built by
  `make_song.py`) and the `singing` combo (`sepianfacemood/singing/`, one
  twelve-second base still with the mouth open). `web/app.js` lists the
  combo in `ANIM_SOUNDS`, so the page starts the WAV when the combo
  starts. The lyric is the ta-doot line. Call it with a short line when
  the user asks for the song; it is cosmetic.
- **Speedo.** `wear_speedo` is rendered by `Figure(wear=("speedo",))`:
  the trousers, belt and shirt are skipped, `bare_leg` paints the legs
  and pelvis in skin, `speedo_brief` paints the green brief with a
  masked white-dot field and a plain pouch, and `suspenders` paints two
  rainbow tubes with brass clips at the waistband. `take_off_speedo`
  puts the trousers, shirt and belt back.
- **Hell Soul combo.** `sepianfacemood/hellsoul/` contains three full-body
  frames and `combo.json` (`{"mode": "base", "frames": 3, "duration": 7,
  "once": true, "still": true}`). It is the summon: `1-hellsoul.png`
  drops his arms and raises a low red glow, `2-hellsoul.png` throws both
  hands open and brings the full aura up, and `3-hellsoul.png` holds it.
  Each frame is rendered by `make_adam_moods.py` with `Figure(soul=...)`:
  a body-shaped red halo built from the figure's own alpha, red rim light,
  two rings of light that cross the body, and tapered flame tongues and
  embers at the legs. The face in all three is the `possessed` expression
  (brows down, lids low, mouth pressed). The summon is the aura alone:
  the hat, coat, keys, staff and speedo are separate kit tools and are not
  part of it.
- **Shrug base combo.** `sepianfacemood/shrug/` contains one full-body
  `1-body.png` and `combo.json` (`{"mode": "base", "frames": 1}`). The
  browser swaps the whole body for three seconds and returns to the normal
  base. The earlier wide `shrug.png` stays as `shrug-desktop.png` for the
  Tk head; the portrait web manifest rejects that board.
- **Bow base combo.** `sepianfacemood/bow/` contains the standing
  `bowA.png` and the bent-over `bowB.png` full-body frames and `combo.json`
  (`{"mode": "base", "frames": 2, "duration": 1.5, "once": true,
  "still": true}`). The browser replaces the body with A then B once,
  holds B until the short run ends, and returns to the normal body.
  `combo_stills` hides the shared face layers during the bow; `combo_once`
  makes the browser hold the final frame instead of looping back to A.
- **Shake-head overlay combo.** `sepianfacemood/shakehead/` contains a
  full-body `base.png`, turned-head overlays
  `1-turn_left.png`, `3-turn_right.png`, and `5-turn_left.png`, and
  transparent `2/4/6-neutral.png` gaps. `combo.json` names the base and
  sets `{"mode": "base", "base": "base.png", "frames": 6, "duration":
  4.2, "once": true, "still": true}`. The browser shows left → base →
  right → base → left → base while the torso and legs stay put. A named
  base plus `still` keeps the overlay frames visible but hides the shared
  eyes/mouth layers, so only the turn artwork supplies the face.
- **Slap base combo.** `sepianfacemood/slap/` contains three full-body
  frames, `1-slap.png`, `2-slap.png`, and `3-slap.png`, plus `combo.json`
  (`{"mode": "base", "frames": 3, "duration": 4.4, "once": true,
  "still": true}`). Frame 1 is the wind-up, frame 2 the impact, and frame
  3 the held grin. The browser plays 1 → 2 → 3, then holds 3 for the final
  3 seconds. `still` hides the shared face layers because each frame
  already contains its own expression; the original JPEGs remain under
  `slap/source/`.
- **Laugh base combo.** `sepianfacemood/laugh/` contains two full-body
  source expressions, saved as `1-laugh.png` and `2-laugh.png`, plus
  copies `3`–`6` that produce the sequence 1 → 2 → 1 → 2 → 1 → 2.
  `combo.json` sets `{"mode": "base", "frames": 6, "duration": 4.2,
  "once": true, "still": true}`. The browser alternates the two frames
  three times, then returns to the normal body. `still` hides the shared
  face layers because each full-body frame already contains its own
  expression; the original JPEGs remain under `laugh/source/`. The page
  plays `web/audio/laugh-edge.mp3` once when the laugh starts, generated
  through Sepian's edge TTS voice and following the same mute setting as
  spoken replies.
- **Shocked still base.** `sepianfacemood/shocked/` contains one full-body
  `1-body.png` and `combo.json` (`{"mode": "base", "frames": 1,
  "duration": 30, "still": true}`). It replaces the body for 30 seconds.
  `FaceAssets` lists it in `manifest.combo_stills`; the browser then hides
  the shared gaze, blink, viseme, turn, and mood layers while it is active,
  because the hands-over-mouth pose is complete on its own. The idle body
  swap is already paused for every base combo.
- **Pointing base poses.** `sepianfacemood/leftpoint/`,
  `centerpoint/`, and `rightpoint/` each contain one full-body
  `1-body.png` and `combo.json` (`{"mode": "base", "frames": 1,
  "duration": 10, "viseme_offset": [...]}`). They replace the resting body
  for 10 seconds with no arm animation, then return to the body that was
  showing before. The web idle base-swap timer pauses while any base combo
  is active, so a random resting body cannot change the pose underneath it.
  `combo_viseme_offsets` carries `[57, 0]` for left and `[-132, 0]` for
  right; the browser translates `face-viseme` by those source-board pixels,
  keeping the moving mouth on the shifted face.
- **Face moods**: every picture in `sepianfacemood/` is a cosmetic tool
  (`FaceMoodPlugin`: filename minus extension = command, optional
  `{"duration": seconds}`, `clear` to reset, no approval). Reloading the face art also
  rebuilds the cached system prompt, so commands for newly copied pictures
  are available without a restart. Drawn on the
  `mood` layer above everything but the chair, hidden only while a viseme
  is actually rendering so lip sync stays readable. In a mixed round
  `SepianApp._mood_calls_last()` reorders the calls so **every expression
  runs after every real tool** — the new face is the last thing the turn
  does before he answers (real-tool order is preserved; mood-only rounds
  pass through untouched). On the portrait web board, a same-named
  `AdamBody/<mood>.png` overrides the legacy wide mood for the browser
  while keeping the command name; `wink` uses this so the Tk head keeps
  `sepianfacemood/wink.png` (1380×752) and the web gets
  `AdamBody/wink.png` (1536×2304).
- **Folder animations**: any **subfolder** of `sepianfacemood/` is a
  frame-sequence tool — folder name = command, its pictures play one per
  `face_anim_frame_seconds` (0.75 s) in natural filename order
  (`turn2` < `turn10`), looping for `face_anim_duration` (30 s;
  `duration: 0` = until `clear`); the portrait web `wave/` and `shrug/`
  combos are the exceptions at 3 s unless `combo.json` sets a `duration`
  (the point poses use 10 s). Shipped example: `sepianfacemood/turn/`
  (`turn1..3.png` = his head sweeping left → centre → right).
  Own `anim` layer directly above `mood` (same hide-while-speaking rule),
  below the chair. `_natural_key` / `_anim_key` normalise the names on
  **both** sides (plugin ↔ head). Stills and animations are **mutually
  exclusive — whichever was called last wins** — and `clear` stops both.
  The fullscreen view scales every frame up-front and asks
  `head.anim_state()` for `(folder, frame index)` so both canvases show
  the identical frame. On the web, `FaceMoodPlugin.get_commands()` filters
  its list against the loaded `FaceAssets` manifest, so the old wide
  `turn/` folder and wide root moods are filtered out; a portrait override
  such as `wink` is still advertised under its original command. The Tk
  head has no manifest and keeps the original unfiltered list. Shipped
  examples: `turn/` (Tk), `wave/` (portrait web base + arm overlays),
  `shrug/` (portrait web single-frame base), and `leftpoint/`,
  `centerpoint/`, `rightpoint/` (10 s held portrait base poses).
- 40 ms loop `_animate_head` (3348) → `update_animation` (2381): `THINKING`
  shows the neutral face; `SPEAKING` steps the viseme sequence and forwards
  visemes over SepianLink; blink/gaze/expression expire on their own timers.
- **Tool-wait turn**: `begin_tool_wait` (2264, idempotent), `_turn_stage`
  (2280), `end_tool_wait` (2273) clears at final-reply / exception /
  `_interrupt` — deliberately **not** in `_on_speech_end`.
- `set_state` (2256) clears the viseme queue whenever state leaves SPEAKING.
- Canvas is `self.head_canvas` (3163) — a Tk `Canvas` in the left panel; the
  virtual-camera feeder captures exactly this widget's screen rect (§5.7).

### 5.5 Layout & window geometry (the mutter fight)

- Window is forced to **950×520 at +100+100** so it fits the 1280×720 monitor
  with the chat input and Send/Listen/Attach/Stop buttons all visible.
  `<Map>`/`<Configure>` handlers re-assert it because mutter otherwise
  re-maximizes. Observed Tk actual size 950×552 at +100+137 (bottom edge 689,
  inside 720). `xdotool`/`wmctrl`/XMoveResize are all ignored by mutter here —
  don't waste time on them.
- `right_panel` (3168) uses **grid, not pack** (converted 2026-10-22):
  `top` bar row 0, `devbar` row 1, `chat` row **2 with
  `grid_rowconfigure(2, weight=1)`** (this is what makes it expand),
  `bottom` row 3 (input entry row 1 inside it; Attach/Listen/Stop/Send on
  row 2). With pack, the chat's growth pushed the input row off-screen.
  **Keep `weight=1` on row 2** — that's what pins the input to the bottom.
  Rows as built: `top.grid` 3176 · `chat.grid` 3188 · `bottom.grid` 3197 ·
  `devbar.grid` 3234 · `input_entry.grid` 3214.
- `main_pane` (3159) is a horizontal `PanedWindow` packed
  `fill="both", expand=True` (3160). Anything packed into the root *after*
  it gets squeezed into leftover space — see the fullscreen bug in §10.

### 5.6 Chat extras

- **Terminal chat (T>)**: Menu checkbutton → `_toggle_terminal_chat` (5003).
  `_send` routes `text.startswith("T>")`.
  - **Batch** → `_run_terminal_line` (5199): bash, 30 s timeout, 8000-char cap;
    rendered with the `terminal` tag (green `#4af626`). The command + result is
    appended as a **user** message and saved so the model sees it next turn.
    T> never triggers a query by itself.
  - **Interactive** (`_is_interactive_command` 5025) →
    `_run_interactive_terminal` (5076): runs inside the chat in a real xterm
    with a TTY (`T>nano`, `T>htop`, `T>ssh` fully usable).
    - Detection constants `TERM_WRAPPERS` 227, `SHELL_CMDS` 228,
      `PYTHON_CMDS` 229, `INTERACTIVE_CMDS` 230.
    - Wrapper `_build_terminal_script` (5053); watcher `_watch_terminal`
      (5152) restores chat packing when xterm exits.
    - Teardown: `_close_terminal_pane` (5173) for ✕, `_kill_terminal` (5164)
      from `_on_close` **and** `/restart` — no orphan xterm.
- **Attachments**: `_attach_from_file` (4053) — multi-select. PIL-openable →
  image; PDFs → `pdftotext -layout`; NUL-bytes in first 8 KB → rejected as
  binary; text capped at `cfg["attach_max_bytes"]` (30000). Inlined by
  `_build_file_block` (4137); image paste via `_on_ctrl_v` (4041).

### 5.7 Video calls & broadcasting

Facebook exposes **no API for placing Messenger calls**, so the design embeds
messenger.com and drives it via CDP; two plugins own the two halves.

**`plugins/video_call_plugin.py` (class 845) — the call window:**
- Chat shrinks to `VIDEO_CHAT_LINES = 4` (239); `_video_pane_show` (5298) /
  `_video_pane_hide` (5328) / `_video_pane_geometry` (5284). **Pack order
  matters**: chat lives *inside* the wrapper, so `pack_forget()` must happen
  **before** `wrap.destroy()` — otherwise the chat widget is destroyed too.
- Chrome opens in `--app=` mode with a dedicated profile, remote debugging
  port + `--remote-allow-origins=*`, `--use-fake-ui-for-media-stream`.
- Chrome-154 gotchas (all were silent killers): suppress Origin on DevTools
  websockets (403 otherwise), no `DevToolsActivePort` file (rediscover by
  scanning `/proc` cmdline), `SYNC_JS` targets modern relative hrefs.
- **Camera routing**: Chrome takes the *first* V4L2 device it enumerates, so
  PipeWire defaults don't apply — `MEDIA_PATCH_JS` re-points `getUserMedia`
  at the *adam virtual* camera / *adam* mic.
- Consent: `open_video_contacts` picker = consent; `start_video_call` shows a
  one-click confirm before camera+mic. Incoming: watcher probes every page
  with `find_ring` every 1.5 s; auto-answer only fires when
  `virtual_cam_status` reports `ready` (never silently exposes the real webcam).
- Commands: `open_video_contacts`, `start_video_call`, `end_video_call`,
  `sync_video_contacts`, `listen_for_calls`, `answer_incoming_call`,
  `decline_incoming_call`.
- **`auto_answer` / `auto_arm` are `false` in BOTH config files** (root and
  `plugins/`) — they were set that way (2026-10-22) to stop Chrome/Messenger
  auto-opening and covering the chat. `sepianai.py:2574` redirects
  `config_file` to `plugins/plugin_config.json`; **the root
  `plugin_config.json` is not read by anything.**

**`plugins/virtual_cam_plugin.py` (class 308):** v4l2loopback
`/dev/video10` "Adam Virtual Camera" fed by an x11grab capture of
`head_canvas` at 15 fps; two null sinks + loopbacks so TTS lands in
`adam_tts` → `adam_mic` (the caller's mic) while David still hears Adam.
**Never** loop the default sink into `adam_mic` (that echoes the partner
back to themselves). Commands: `virtual_cam_status`, `start_avatar_camera`,
`stop_avatar_camera`, `start_virtual_audio`, `stop_virtual_audio`.

---

## 6. Configuration — two files, never mixed

| | APP config | PLUGIN config |
|---|---|---|
| Path | `~/sepian_server_mount/config.json` | `plugins/plugin_config.json` |
| Written by | `_save_config` (2986) and direct `cfg` writers | `PluginManager` (path set at `sepianai.py:2574`) |
| Shape | flat keys | `{PluginName: {enabled, config}}` |
| Loaded by | `_load_config` (2977) over `DEFAULT_CONFIG` (241) | `load_config` (221) → `set_config` only for keys **already present** |

**Notable app keys:** `server_url`, `server_type`, `model`, `num_ctx`,
`wake_word`, `wake_sensitivity`, `mic_device`, `tts_backend`, `tts_voice`,
`whisper_model`, `energy_threshold`, `terminal_chat`, `barge_mode`,
`barge_in_enabled`, `inject_history_into_context`, `max_tool_calls_per_turn`,
`attach_max_bytes`, `notebook_path`, `auto_recall_*`, `dev_mode_enabled`,
`game_mode_enabled`.

**Notable plugin keys:** `AecVadPlugin.config` (AEC/barge tuning),
`ApprovedShellPlugin`, `SelfDevPlugin`, `WebSearchPlugin`,
`VideoCallPlugin.config` (`auto_answer`, `auto_arm`, browser override),
`VirtualCamPlugin.config` (`device`, `fps`, `size`).

**Rule:** never write one file with the other's contents. An earlier version
of the barge toggle dumped the app config over the plugin config and
destroyed every plugin's settings — `_toggle_barge_mode`'s docstring exists
to keep that scar visible.

**TTS on this machine:** `EDGE_TTS_AVAILABLE = False` at **both** line 154
and line 200 (line 200 carries the comment: Microsoft edge-tts returns 403
here). `_generate_audio` (1416) therefore falls through to
`_generate_wav_espeak` (1513), which shells out to `espeak-ng -v en-gb`.
**Do not "fix" this by re-enabling edge-tts** — it 403s.
`pico2wave` was extracted to `/tmp` but needs unwritable `/usr/share/pico`
data files, so it is unusable.

---

## 7. Memory & context

- `append_chat_log` (memory.py:158) → `docs/chat_log/chat-YYYY-MM-DD.jsonl`,
  append-only; the AI reads it **only** through `grep_log`.
- `docs/notebook.md`: curated long-term memory; the reserved "Don't Forget"
  section is always injected and protected from trimming
  (`build_prompt_extras`, memory.py:2671).
- `docs/supervisor_notebook.md`: the Supervisor's separate operating brief.
  `Supervisor._briefing()` splits out `## 🚫 Do Not Forget`; `build_prompt()`
  injects both parts on every tick. This file is not read by Adam's memory
  loader and does not enter Adam's prompt. `supervisor_notebook_path`
  overrides the default; a missing file falls back to built-in capability
  and safety text.
- `inject_history_into_context` defaults **false** → `self.messages` starts
  empty each session; cross-session continuity is the notebook's job.
  `_save_chat_history` (3059) logs from `_last_logged_index`; `_load_chat_history`
  (2998) never touches the text widget — a fresh boot shows an empty chat even
  though `chat_history.json` exists.
- Context guardrails: `_truncate_tool_results_in_messages` (790),
  `_summarise_read_file` (704) / `_head_tail` (779), plus cfg caps.
- `memory.py:safe_write` (2814) does `fcntl` locked writes but has **no
  callers** — `write_notebook` (1658) is a plain `write_text`.

---

## 8. Corrections to earlier DNA maps

Errors found in previous documents (kept so they don't come back):

1. **`_RealPluginManager` is not nested in `VisualHead`.** It is a module-level
   `try: from plugin_manager import PluginManager` with a no-op stub on
   `ImportError` (`sepianai.py` ≈2448, sets `PLUGIN_MANAGER_AVAILABLE`).
2. **`ManagerPlugin` is not an overlord plugin.** It manages the external
   person detector and triggers greetings/wake (`plugins/manager_plugin.py`).
   Since 2026-10-25 it has **two modes**: `wake` (the original behaviour —
   greet, push the voice into `ACTIVE_LISTEN`, describe the scene) and
   `follow` (track the person with the avatar's eyes/head only; TTS and the
   voice are never touched). Pick one from the **Detector** menubar
   (`SepianApp._set_person_mode` → `ManagerPlugin.set_mode`, persisted as
   `cfg["person_mode"]`) or call `manager:set_mode` / `manager:get_mode`.
   The monitor loop gates every wake side effect on
   `get_mode() == "wake"`; gaze follows in **both** modes. The detector
   now also runs local LBPH face recognition from `face_profiles/<name>/`
   (enroll with `python plugins/person_detector.py --enroll NAME`), puts
   `name`/`confidence` in `sepian_person_signal`, and exposes
   `manager:who_is_here`. `face_identity.LocalFaceSignalProvider` feeds that
   name to the Boundary Layer; no profiles means unknown, not a guess.
   The provider also keeps a short face witness (10 s by default) so a
   voice turn can use a face seen just before it; an explicit unknown face
   clears the witness rather than lending the previous name.
   The detector prefers `/dev/video2` and requests MJPG 640×480 because raw
   YUYV on this camera only exposes 176×144, where Haar frequently lost the
   face. Re-enroll after changing the camera format for the best LBPH
   confidence.
3. **The vault system is not wired in.** `memory_vaults/*` exist on disk but
   **zero code** references `memory_vaults`.
4. **Write-safety claims were false.** The real writer (`write_notebook`) has
   no locking; the `fcntl`-locked `safe_write` is dead code.
5. **No "Xeon server central memory hub" or network sync exists.** Real
   persistence is local.
6. **PluginManager does not "map natural-language requests to tool calls."**
   The LLM does that; PluginManager only advertises commands and executes by
   exact name.
7. **Duplicate-name shadowing:** `convert_messages_for_server` is imported
   from `llm_utils` at line 43 then redefined at line 828 — the local def wins.
   `_truncate_tool_result_content` exists in *both* modules with **different
   signatures**. Check which module you are in.
8. **`sepian_config.py` still defaults `XENON_URL` to the dead node
   `wss://10.0.0.137:8085`** and `EVA_HOST` to `10.0.0.131` — those machines
   are gone. Always launch with `XENON_URL=wss://127.0.0.1:8085` (§3).
9. Sibling copies of this file are stale duplicates of the old document.

---

## 9. Invariants & gotchas (hard-won)

- **One app instance.** Duplicate processes double all mic audio.
- **VAD never stops TTS.** Wake word (or push-to-talk) only. Guard:
  `_tts_spoken_text` echo check.
- **Every new query-triggering input path needs the `_turn_active` guard**
  (§5.1) — this is what fixed the double-reply bug.
- **Barge toggle writes app config only** (§6).
- **The AEC plugin never amplifies**: output RMS ≤ input×1.05 or it returns
  raw input — don't "fix" silence by boosting gain.
- **Approvals**: one modal at a time, 90 s auto-deny, chat fallback exists.
- **`_after` is positional-only** and is the *only* cross-thread UI path;
  `_after_result` is the only way back (return values).
- **Internal notes never reach TTS.** `<internal>...</internal>` is split
  out before tool parsing and speech; only the public reply is voiced.
- **`_on_close` is a teardown chain**: xterm → `VideoCallPlugin.shutdown()` →
  `VirtualCamPlugin.shutdown()`. Any new subprocess-holding feature must hook
  in here or it outlives the window.
- **Video pane pack order**: `pack_forget()` before `wrap.destroy()`, always.
- **Right panel is grid, not pack** (§5.5) — don't convert it back.
- **Root-level pack order decides visibility**: `main_pane` is packed
  `expand=True`, so anything packed after it is squeezed (§10 bug 1).
- **Virtual mic echo rule**: only `adam_tts` loops into `adam_mic`.
- **Camera before call**: feeder must be running when Chrome enumerates
  devices (`exclusive_caps=1`).
- Never `grep … | kill`; never `pkill -f` with the literal name in your own
  command line; never trust the log without `grep -a`.
- Screenshots: `DISPLAY=:1 XAUTHORITY=/run/user/1000/gdm/Xauthority ffmpeg
  -y -loglevel error -f x11grab -video_size 1920x1080 -i :1 -frames:v 1 out.png`
  (`:0` fails).
- Attach: NUL-byte scan rejects binaries; T> bypasses the model as a query but
  not as history.
- Per-turn budgets `_claim_retry_used` and `_empty_replies` reset in `_send`;
  don't reset mid-turn.
- Head init can fail partway: `layer_*` stay `None` — every render path
  guards for that; keep it that way.
- **`loop mode=ACTIVE_LISTEN` is normal**, not a stuck state — see §5.3.
- **`Voice auto-start failed: Microphone ready …` is a success** with wrong
  wording — see §5.3.
- **The user may be at the keyboard.** Screenshot first, read-only, before any
  XTest click/type.

---

## 10. Bugs already paid for (do not reintroduce)

1. **Fullscreen button vanished after exiting** (fixed 2026-10-23,
   `plugins/fullscreen_head_plugin.py`). `_exit` re-packed the toolbar with
   `pack(in_=master, …)`, which **appends** it after `main_pane`
   (`expand=True, fill="both"`). `main_pane` claims the whole window first and
   the toolbar collapsed from 28px → 15px, clipping the button to nothing.
   It only worked on first launch because the toolbar is packed *before*
   `main_pane` in `_add_ui_controls`. Fix: pack with `before=main_pane`.
   Two companion bugs: `_exit` is called directly by the **Esc** and
   `WM_DELETE_WINDOW` bindings (bypassing `_toggle`), so the label was never
   refreshed — and the refresh must run *after* `_is_fullscreen = False` or it
   reads stale state. The original `except: pass` hid all of this while the log
   showed a clean `Entered`/`Exited`.
2. **Double reply / double STT** (fixed 2026-10-22): no re-entry guard on
   `_query_llm` — see §5.1.
3. **`/restart` used a hardcoded wrong path** (`sepianai.py` pointed at
   `Sepian-Unified-Workspace`); now `os.path.abspath(__file__)` in `_dev_restart`
   (6145).
4. **`_video_pane_hide` destroyed the chat widget**; it now repacks chat into
   `right_panel` before `wrap.destroy()` (5328).
5. **edge-tts 403 crash** — disabled via `EDGE_TTS_AVAILABLE = False` (§6).
6. **Chat input pushed off-screen** — root cause was `pack` layout; converted
   to `grid` (§5.5).
7. **Chrome/Messenger auto-opening over the chat** — `auto_answer`/`auto_arm`
   set `false` in both config files (§5.7).

---

## 11. Symbol index (re-derived from the AST, 2026-10-23)

> These were machine-generated, not hand-copied. Regenerate with the snippet
> in the header if they drift.

### `sepianai.py` — classes

| Class | Line | Key methods (line) |
|---|---|---|
| `TTSManager` | 1308 | `add_speaking_listener` 1329 · `_select_backend` 1338 · `speak` 1349 · `stop` 1377/1469 · `_ensure_worker` 1391 · `_worker` 1397 · `_generate_audio` 1416 · `_get_play_cmd` 1438 · `_speak_sync` 1449 · `_play_subprocess` 1472 · `_generate_mp3` 1492 · **`_generate_wav_espeak` 1513** · `_generate_wav_pico` 1525 · `_mp3_to_wav` 1536 |
| `VoiceManager` | 1545 | modes 1552-1554 · `set_mode` 1592 · `_call` 1598 · **`on_tts_event` 1604** (TTS end → `ACTIVE_LISTEN`) · `initialize_hardware` 1623 · `start` 1676 · `_read_audio` 1711 · `_contains_wake` 1759 · `_transcribe_frames` 1810 · `_record_one_command` 1845 · **`_run` 1918** (mode dispatch) · `_wait_for_frames` 2003 |
| `VisualHead` | 2012 | `start_link_client` 2195 · `set_state` 2256 · `begin_tool_wait` 2264 · `end_tool_wait` 2273 · `_turn_stage` 2280 · `set_gaze` 2295 · `set_expression` 2301 · `start_lip_sync` 2318 · `_get_current_viseme` 2346 · **`update_animation` 2381** |
| `SepianApp` | 2474 | see below |
| CLI `__main__` | 6824 | `_cli_load_config` 6750 · `_cli_reindex` 6766 · `_cli_recall` 6786 |

### `SepianApp` methods (grouped by concern)

**Lifecycle / config** — `__init__` 2475 · `_load_config` 2977 ·
`_save_config` 2986 · `_load_chat_history` 2998 · `_append_msg` 3023 ·
`_save_chat_history` 3059 · `_setup_theme` 3124 · `_build_ui` 3137 ·
`_setup_emotion_ui` 3283 · `_show_settings` 3772 · `_save_settings` 3744 ·
`_on_close` 5436

**UI plumbing (threading)** — `_pump_ui` 3331 · `_after` 3344 ·
`_animate_head` 3348 · `_after_result` 5260 · `_display` 3580 ·
`_display_chunk` 3591 · `_flush_chunks` 3598 · `_set_status` 3653 ·
`_set_head_state` 3673 · `_tk_usable` 6023

**Connectivity / model** — `_check_connectivity_and_setup` 3357 ·
`_show_setup_wizard` 3383 · `_validate_model` 2958 · `_prewarm_model` 2927 ·
`_rebuild_system_prompt` 6222

**Voice I/O** — `_start_voice` 3951 · `_on_wake` 3973 ·
**`_inject_peer_text` 3978** (guard 4000, also checks `_shutting_down`) ·
**`_on_command` 4022** (guarded 4024) · `_bind_push_to_talk` 4880 ·
`_capture_and_send_ptt` 4933 · `_interrupt` 4954 · `_on_speech_end` 4873 ·
`_toggle_barge_mode` 4971

**Chat / query (the turn)** — **`_send` 4212** (guard 4219) ·
**`_query_llm` 4312** (guard 4313, sets flag 4318) · nested `do_query` 4337 ·
`for tc in calls` 4631 · worker spawn 4854 · flag cleared 4851 ·
`_speak_reply` 4856

**Attachments** — `_on_ctrl_v` 4041 · `_attach_from_file` 4053 ·
`_attach_one` 4077 · `_append_text_file` 4117 · `_build_file_block` 4137 ·
`_set_pending_image` 4169 · `_clear_pending_image` 4182

**Terminal (T>)** — `_toggle_terminal_chat` 5003 · `_display_terminal` 5014 ·
`_is_interactive_command` 5025 · `_build_terminal_script` 5053 ·
`_run_interactive_terminal` 5076 · `_watch_terminal` 5152 ·
`_kill_terminal` 5164 · `_close_terminal_pane` 5173 · `_run_terminal_line` 5199

**Video pane** — `_video_pane_geometry` 5284 · `_video_pane_show` 5298 ·
`_video_pane_hide` 5328 · `_video_contacts_dialog` 5358 ·
`_video_confirm_call` 5409

**Approvals** — `_register_approval_modal` 5472 · `_clear_approval_modal` 5508 ·
`_shell_approval_request` 5514 · `_show_shell_approval` 5554 ·
`_show_shell_approval_chat` 5716 · `_handle_shell_chat_command` 5751 ·
`_pending_button_label` 6281 · `_approval_modal_visible` 6305 ·
`_refresh_pending_badge` 6409 · `_shell_quick_list` 6439 ·
`_show_pending_approvals` 6460 · `_build_pending_dev_row` 6535 ·
`_build_pending_shell_rows` 6713

**Dev mode / self-edit** — `_dev_approval_request` 5787 ·
`_show_dev_approval` 5818 · `_show_dev_approval_chat` 6035 ·
`_handle_dev_chat_command` 6093 · `_dev_restart_offer` 6128 ·
**`_dev_restart` 6145** · `_toggle_dev_mode` 6189 ·
`_rebuild_dev_workflow_prompt` 6252

**Cross-node / links** — `_eva_approval_bridge` 2790 ·
`_handle_show_approval_modal` 2814 · `_handle_execute_approval` 2819 ·
`_handle_sul_message` 2826 · `_handle_remote_event` 2854 ·
`_handle_ai_audit` 2868 · `_on_tts_audio_event` 2903 ·
**`_handle_xenon_message` 2916**

### `sepianai.py` — module functions & constants

Functions — `_safe_enumerate_microphones` 57 · `_silence_stderr` 208 ·
`_strip_reasoning_wrappers` 392 · `_find_balanced_json_objects` 415 ·
`_reply_claims_action_without_call` 547 · `is_vision_model` 576 ·
`image_to_base64` 583 · `_strip_tool_calls_from_message` 625 ·
`_strip_tool_calls_from_messages` 655 · `_summarise_read_file` 704 ·
`_truncate_tool_result_content` 738 · `_head_tail` 779 ·
`_truncate_tool_results_in_messages` 790 · **`convert_messages_for_server` 828
(local — shadows the `llm_utils` import at 43)** · `non_streaming_request` 872 ·
`stream_llm_response` 916 · `test_server_connection` 1145 ·
`_scan_for_ollama` 1154 · `list_models` 1206 · `detect_audio_tools` 1225 ·
`list_input_devices` 1234 · `get_audio_duration` 1251 ·
**`text_to_viseme_sequence` 1285**

Constants — `XENON_URL` 108 · `BASE_DIR` 148 · `PIL_AVAILABLE` 150 ·
`SR_AVAILABLE` 151 · `WHISPER_AVAILABLE` 152 · `PYGAME_AVAILABLE` 153 ·
**`EDGE_TTS_AVAILABLE` 154 and 200 (disabled)** · `REQUESTS_AVAILABLE` 155 ·
`CONFIG_DIR` 216 · `CONFIG_FILE` 217 · `CHAT_HISTORY_FILE` 218 ·
`TERM_WRAPPERS` 227 · `SHELL_CMDS` 228 · `PYTHON_CMDS` 229 ·
`INTERACTIVE_CMDS` 230 · `VIDEO_CHAT_LINES` 239 · `DEFAULT_CONFIG` 241 ·
`TOOL_CALL_RE` 368 · `TOOL_CALL_RE_FENCED` 411 · `VISION_MODEL_PATTERNS` 568 ·
**`LETTER_TO_VISEME` 1272**

### Other files

- `prompts.py`: `get_commands()` advertising at 280, 348
- `memory.py` (2,993 lines): `append_chat_log` 158 · `write_notebook` 1658 ·
  `build_prompt_extras` 2671 · `safe_write` 2814 (dead code)
- `plugin_manager.py` (250 lines): `PluginManager` 22 · `register` 31 ·
  `load_from_directory` 51 · `execute_command` 109 · `load_config` 221
- `sepian_link.py` (246 lines): local WSS link server, port 8085
- `llm_utils.py` (288 lines), `sepian_utils.py`, `stt_utils.py`, `neural_vad.py`

### `plugins/` — class index (file → class, line)

| File | Class | Line | Commands |
|---|---|---|---|
| `aec_vad_plugin.py` | `AecVadPlugin` (`NlmsAec` 44) | 195 | `aec_enable disable status set_mode set_delay set_converge calibrate test_device` |
| `approved_shell_plugin.py` | `ApprovedShellPlugin` | 42 | `run_command list_approvals revoke_approvals set_sticky_window allowed_paths max_output_size` |
| `app_launcher_plugin.py` | `AppLauncherPlugin` | 69 | `launch_app list_apps find_app` |
| `avatar_plugin.py` | `AvatarPlugin` | 40 | `set_expression reset_expression` |
| `calendar_plugin.py` | `CalendarPlugin` | 328 | `add list upcoming remove edit search today week month review default_tz` |
| `camera_vision_plugin.py` | `CameraVisionPlugin` | 54 | `describe_camera ask_camera capture_frame get_camera_status toggle_preview` |
| `datetime_plugin.py` | `DatetimePlugin` | 36 | — |
| `system_diagnostics_plugin.py` | `SystemDiagnosticsPlugin` | 115 | `get_system_stats get_process_list check_plugin_health` |
| `eva_approval_plugin.py` | `EvaApprovalPlugin` | 13 | `check_status update_trust_level` |
| `eva_channel_plugin.py` | `EvaChannelPlugin` | 52 | `status last_message reply ack check_now` |
| `firetv_plugin.py` | `FireTVPlugin` | 11 | `home power up down left right select back menu volume_* launch_* type connect disconnect` |
| **`fullscreen_head_plugin.py`** | `FullscreenHeadPlugin` | 23 | `toggle_head_fullscreen` (see §10.1) |
| `homeassistant_plugin.py` | `HomeAssistantPlugin` | 54 | `list_entities find_entity get_state turn_on turn_off` |
| `wiz_plugin.py` | `WizPlugin` | 111 | `discover list_devices status turn_on turn_off toggle set_brightness set_color set_temp set_scene` |
| `manager_plugin.py` | `ManagerPlugin` | 12 | — |
| `map_plugin.py` | `MapPlugin` | 7 | `show hide` |
| `pacman_plugin.py` | `PacmanPlugin` | 3 | — |
| `responsibilities_plugin.py` | `ResponsibilitiesPlugin` | 76 | `open status add remind done wait` |
| `satellite_audio_plugin.py` | `SatelliteAudioPlugin` | 12 | — |
| `satellite_plugin.py` | `SatellitePlugin` | 20 | `open launch show` |
| `section_reader_plugin.py` | `SectionReaderPlugin` | 156 | `read_section read_page head tail count_lines` |
| `self_dev_plugin.py` | `SelfDevPlugin` | 45 | `list_files read_file search_code propose_edit write_file list_pending approve_edit reject_edit apply_pending list_tests run_test snapshot_create snapshot_list snapshot_restore` |
| `tictactoe_plugin.py` | `TicTacToePlugin` | 364 | — |
| `time_plugin.py` | `TimePlugin` | 156 | `now parse diff offset default_tz` |
| **`video_call_plugin.py`** | `VideoCallPlugin` | 845 | `open_video_contacts start_video_call end_video_call sync_video_contacts listen_for_calls answer_incoming_call decline_incoming_call` |
| **`virtual_cam_plugin.py`** | `VirtualCamPlugin` | 308 | `virtual_cam_status start_avatar_camera stop_avatar_camera start_virtual_audio stop_virtual_audio` |
| `web_search_plugin.py` | `WebSearchPlugin` | 338 | `search fetch summarize_url news status backend max_results` |

**Launcher behavior.** `AppLauncherPlugin` reads visible Desktop Entries from
`$XDG_DATA_HOME/applications`, each `$XDG_DATA_DIRS/*/applications`, and any
`desktop_dirs` listed in `plugins/plugin_config.json`. It supports
`launch_app` (`app_name`, optional `uri`), `list_apps`, and `find_app`.
`launch_app` uses `gio launch` first, then `gtk-launch`, then the desktop file's
`Exec` line; it never passes a name through a shell. Names match display name,
desktop id, executable, generic name, or keywords. Hidden/NoDisplay entries are
skipped. Regression coverage lives in `tests/test_app_launcher_plugin.py`.

---

> **Testing and documentation are part of done.** Any code change — new files,
> plugins, commands, config keys, behavior, tests, or an important fix — must
> add or update a focused test and run it, then update this map in the same
> task. Keep the plugin/class index and command lists accurate, add the
> behavior or gotcha a future agent needs, and update stale line breadcrumbs
> you touched. Code is not finished until the relevant test passes and
> `sepianDNA.md` describes it. Adam's system prompt carries both rules.

## 12. Adding a new option (recipes)

Pick the recipe by what the option *is*. The three traps are: wrong config
file (§6), forgetting the query guard (§5.1), and forgetting teardown (§9).

### 12a. A new **app config** setting (a preference the app reads)

1. Add the default to `DEFAULT_CONFIG` (`sepianai.py:241`) — this is what
   makes it exist for users who have no saved value yet.
2. Read it as `self.cfg["your_key"]` wherever needed (it arrives via
   `_load_config` 2977).
3. To let the user change it: add a Tk control in `_show_settings` (3772)
   and persist in `_save_settings` (3744) / `_save_config` (2986).
4. **Do not** touch `plugins/plugin_config.json` — §6.
5. For a menu-level toggle copy the `_toggle_terminal_chat` (5003) pattern:
   `BooleanVar` + `m.add_checkbutton` in `_build_ui` (3137), writing
   `self.cfg[...]` then `_save_config`.

### 12b. A new **plugin config** value

1. Add `{ "YourPlugin": { "enabled": true, "config": { "your_key": val } } }`
   to **`plugins/plugin_config.json`** (not the root copy).
2. Read it in the plugin as `self.config.get("your_key", default)`.
3. `load_config` (221) only calls `set_config` for keys **already present** in
   the file — a missing key means the plugin silently keeps its own defaults.
   So the key must actually be in the JSON.

### 12c. A new **model-callable tool**

1. Create `plugins/your_plugin.py` with a class extending `SepianPlugin`
   (`from sepian_plugin import SepianPlugin`):
   ```python
   from sepian_plugin import SepianPlugin

   class YourPlugin(SepianPlugin):
       name = "YourPlugin"
       enabled = True

       def get_description(self): ...
       def get_commands(self): return ["do_the_thing"]
       def set_app(self, app): self.app = app          # optional
       def execute(self, command, args):               # args is a dict
           if command == "do_the_thing":
               return {"ok": True, "result": "..."}
           return {"ok": False, "error": f"unknown: {command}"}
   ```
2. It registers automatically on restart — confirm via
   `grep -a "\[Plugin\] Loaded" launch_logs/sepianai.log` (the log, not the
   directory listing, is authoritative: duplicates are skipped).
3. `prompts.py` advertises it automatically via `get_commands()` (280, 348),
   so the model can call it **by exact name**.
4. Command names must be **unique across all plugins** — dispatch is by exact
   name.
5. The `execute` runs on the **worker thread**. Touching Tk from it requires
   `_after` (§5.1). Returning a value is fine (it's a plain dict).
6. If the tool spawns a subprocess/window, register teardown in `_on_close`
   (5436) or it outlives the app (§9).
7. If it needs human sign-off, copy `_shell_approval_request` (5514) —
   schedule the modal with `_after`, block on an `Event` for ≤90 s.

### 12d. A new **head/avatar frame** (viseme, gaze, expression, blink)

1. Drop the PNG into `FireSepianHead/` — it **must** be 1380×752 (or it will
   be resized to source, which is fine only if it's the same content area).
   Transparent background, stacked at (0,0).
2. Map it in `VisualHead.__init__`:
   - viseme → add the key to `viseme_assets` **and** to `self.viseme_files`
     (2039); if letters should produce it, add to `LETTER_TO_VISEME` (1272).
     **Keep 1272 and `viseme_assets` in sync** — a key in one and not the
     other silently never renders.
   - gaze → `gaze_assets`; expression → `expression_assets`;
     blink → the `'blink'` branch in the preload loop.
3. Restart (no hot reload) and check for `[HEAD] Could not load …`.
4. If you add a `turn_*`-style overlay, note the fullscreen plugin re-scales
   `head_pil` — it reads `src_pil["base"].size` so it adapts to any aspect
   ratio automatically.

### 12e. A new **UI panel / button**

- Existing toolbar row: `devbar`/bottom row live in `right_panel`, which is
  **grid** (§5.5). Give new widgets `row`/`column` + `sticky="w"`; never
  introduce `pack` in that container (it will fight the grid and push the
  input row off-screen).
- A global-at-top toolbar like the fullscreen one packs into `master`
  **before** `main_pane`, or use `before=` when re-packing (§10.1).
- Dialogs: `tk.Toplevel(self.master)` + `transient(master)` — see
  `_video_confirm_call` (5409) for the confirm-dialog pattern.

---

## 13. Diagnosing errors

### 13a. Read the log first

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
grep -a -c Traceback launch_logs/sepianai.log        # 0 = clean start
grep -a -B3 -A25 Traceback launch_logs/sepianai.log  # the actual stack
tail -50 launch_logs/sepianai.log                    # most recent activity
grep -a "\[Plugin\] Loaded" launch_logs/sepianai.log # what actually registered
grep -a -iE "could not load|failed|error|exception" launch_logs/sepianai.log | tail -30
```
Always `grep -a` (the log is binary-flagged). `sepianlink.log` for the link
server; a dead link is *not* an app crash.

### 13b. Log tag → subsystem

| Tag | Subsystem | Where |
|---|---|---|
| `[Sepian]` | general lifecycle, voice init, ALSA | throughout |
| `[QUERY]` / `[QUERY-DEBUG]` | LLM turn start/finish, payload size, roles | `_query_llm` / `do_query` |
| `[LLM]` | streaming, retries, non-streaming fallback | `stream_llm_response` 916 |
| `[VOICE] loop mode=…` | voice state machine heartbeat (every cycle) | `_run` 1930 |
| `[Voice]` / `[STT]` | transcription, mic enumeration | `VoiceManager` |
| `[TTS]` | backend selection, generation, playback | `TTSManager` 1308 |
| `[HEAD]` / `[VisualHead]` | asset loading, lip-sync, animation errors | `VisualHead` 2012 |
| `[DISPLAY]` | chat rendering (incl. user+image errors) | `_display` 3580 |
| `[UI]` / `[UI_PUMP]` | the `_after` queue | `_pump_ui` 3331 |
| `[CONFIG]` | config load/save | `_load_config` 2977 |
| `[FullscreenHead]` | fullscreen enter/exit + toolbar restore | the plugin |
| `[Plugin] Loaded:` | authoritative plugin registration list | `plugin_manager` |
| `[SHELL APPROVAL REQUIRED]` | approval gate firing | `_shell_approval_request` 5514 |
| `[SUL]` / `[Satellite]` / `[Eva-Brain]` | cross-node bridge | SUL/relay code |
| `[reindex]` / `[recall]` | CLI embedding modes | `_cli_reindex` 6766 |

### 13c. Symptom → likely location

| Symptom | Check first |
|---|---|
| **Replies twice / STT taken twice** | Missing `_turn_active` guard on your new input path (§5.1). Look for `Query already in progress`. Also confirm only one process: `pgrep -af "[s]epianai.py"`. |
| **Window too big / buttons off-screen** | mutter re-maximized it; layout must be `grid` in `right_panel` (§5.5). Check `xwininfo -root -tree \| grep -i sepian`. |
| **Button/toolbar disappeared after a state change** | Root-level pack order vs `main_pane` (§10.1). Verify with `winfo_height()` vs `winfo_reqheight()`. |
| **No sound from speakers** | Not the mixer — check sink/port/loopback: `pactl info \| grep 'Default Sink'`, `pactl list sinks \| grep -E 'Mute\|Active Port'`, `amixer -c 3 contents`. Codec `Loopback Mixing` enabled was the culprit once. TTS path: `espeak-ng` present? (`shutil.which`). |
| **edge-tts / 403** | Expected — it's deliberately disabled (§6). Don't re-enable. |
| **Voice dead, endless reconnects** | `XENON_URL` default points at the dead node — launch with `XENON_URL=wss://127.0.0.1:8085` (§3). Check `sepianlink.log`. |
| **`Voice auto-start failed: Microphone ready …`** | False alarm, it succeeded (§9). |
| **`loop mode=ACTIVE_LISTEN` forever** | Normal after TTS ends (§5.3), not a bug. |
| **Push-to-talk bind fails (`'SepianApp' object has no attribute 'root'`)** | Known non-fatal at startup; the Ctrl+Space binding still installs via the other path. |
| **Plugin not doing anything** | Is it in the log's `[Plugin] Loaded:` list? Is its key present in **`plugins/plugin_config.json`** (missing key = defaults)? Is the command name unique? (§12c) |
| **Edit had no effect** | No hot reload — restart (§3). |
| **Avatar frames invisible / misaligned** | `[HEAD] Could not load …` in the log; wrong canvas size; missing entry in `viseme_assets` *and* `viseme_files` *and* `LETTER_TO_VISEME` (§12d). |
| **Chat black / messenger covering it** | Chrome auto-open: `auto_answer`/`auto_arm` must be `false` in **both** config files (§5.7); `pgrep -af messenger`. |
| **Your shell dies when you try to kill Sepian** | `pkill -f sepianai.py` matched your own command line — use the bracket form (§3). |
| **Silent misbehaviour with a clean log** | Find the bare `except: pass` swallowing it (this is exactly how bug §10.1 hid). Add a log line instead. |

### 13d. Fast isolation techniques

```bash
# Is it the app or the plugin? Compile-check without running:
./venv/bin/python -m py_compile sepianai.py plugins/your_plugin.py

# Does the asset/logic work headlessly? (no Tk needed)
./venv/bin/python -c "from PIL import Image; print(Image.open('FireSepianHead/base.png').size)"

# Is the window where you think it is?
xwininfo -root -tree 2>/dev/null | grep -i sepian

# Which sink/source is actually default?
pactl info | grep -E 'Default Sink|Default Source'

# Reproduce a Tk layout bug without launching the whole app:
# build the same widget tree in a script, then compare
# winfo_height() to winfo_reqheight() (this is how §10.1 was found).
```

For UI state you can't log, prefer a **read-only screenshot** over driving
the GUI — and remember the user may be at the keyboard (§9).

---

## 14. UI automation on this machine

Driving the real GUI (menus, chat input) needs `python-xlib` (installed in the
app venv) and the right display:

```bash
export DISPLAY=:1 XAUTHORITY=/run/user/1000/gdm/Xauthority
PY="./venv/bin/python"
"$PY" tools/xclick.py 1150,977          # click x,y
"$PY" tools/xtype.py 'hello\n'          # "\n" types Enter
"$PY" tools/xtype.py $'\x18'            # Ctrl-X; also \x1b Esc,
                                        # \x7f Backspace, \t Tab
```
Coordinates are screen-space and depend on window position — re-check with
`xwininfo -root -tree` after any move. As of 2026-10-23 the Tk window client
sits at +100+137 (size 950×552); the outer mutter frame is 1072×711+39+45.

**Focus rule (learned the hard way):** OpenCode's own window re-raises itself
between tool calls and swallows keystrokes. Chain `raise-titlebar →
click-target → xtype` in **one** shell call, and prefer a read-only
screenshot to inspect state. Never issue a bare `xtype` in its own call.

`xdotool`, `wmctrl` and XMoveResize are **ignored by mutter** on this machine
# Sepian DNA — Map & Development Guide

A structural map of the Sepian ("Adam") codebase so you can make precise
changes without full-file reads, plus the procedures, flows, and hard-won
rules needed to work on it safely.

**Last verified:** 2026-11-06 against build 0.91726
(`sepianai.py` = 6,907 lines; every symbol index below was re-derived from
the AST on that date, not hand-copied).

**Line numbers are breadcrumbs, not contracts** — they drift with every
edit. Re-derive them in one command rather than trusting stale ones:

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
# classes + every method with line numbers
./venv/bin/python -c "
import ast; t=ast.parse(open('sepianai.py',encoding='utf-8',errors='replace').read())
[print(f'{n.name} {n.lineno}') if isinstance(n,ast.ClassDef) else None for n in t.body]"
# a single symbol
grep -n "def _send\b" sepianai.py
```

> Two sibling copies of this file exist (`~/Public/Adam_Core_Runtime/`,
> `~/Legion/`) and are **stale duplicates of an older document**. This path
> is the only authoritative one.

---

## 1. What this is

A single-user desktop agent: a Tkinter GUI with an animated avatar, full-duplex
voice (wake word in, TTS out, push-to-talk stop), plugin tools gated by human
approval, and LLM backends reached through Ollama-compatible APIs (local
`gemma4`/cloud, configurable). The main process is one 6,907-line
`sepianai.py`; everything else is imported modules, a plugin directory, and
config/memory files on disk.

---

## 2. Repository map

| Path | Role |
|---|---|
| `sepianai.py` | Everything: CLI/GUI entry (`__main__` 6824), `SepianApp`, `VoiceManager`, `TTSManager`, `VisualHead`, LLM plumbing, approval UIs, chat UI, terminal pane, video pane. |
| `prompts.py` | System prompt assembly; advertises plugin commands to the model (`plugin.get_commands()` at 280, 348). |
| `llm_utils.py` | Shared message helpers: `parse_tool_calls`, `convert_messages_for_server`, `_truncate_messages_for_persistence`, `_trim_leading_non_user` — imported at `sepianai.py:43`. |
| `memory.py` | Persistence: `append_chat_log()` (158) → `docs/chat_log/chat-YYYY-MM-DD.jsonl` (NDJSON, harness-only writer), curated `docs/notebook.md` + reserved "Don't Forget" section, the 4 memory tools via `MemoryPlugin`, embedding index (`docs/notebook_embeddings.npz`) for `--reindex`/`--recall`. |
| `supervisor.py` | Background meta-cognitive layer: assembles the live dossier (silence, Adam's open loops, mood, health, errors), injects its own operating brief from `docs/supervisor_notebook.md` plus the protected `## 🚫 Do Not Forget` block, and parses one JSON whisper. Its own thread, timeout, cooldown, repeat guard, session cap, and silence-on-failure behavior keep it off the reply path. |
| `ambient_journal.py` | Durable NDJSON journal for ambient turns the Conversation Supervisor judged not addressed to Adam: `append_unanswered()` → `docs/ambient_journal/ambient-YYYY-MM-DD.jsonl`. `pending_entries()` skips keys in `dreamed.jsonl`; `mark_dreamed()` updates that marker only after `dream_replay` saves text to `dreams.jsonl`. `pending_count()`/`status()` drive the `DreamJournalPlugin` status view, and `prune()` enforces `ambient_journal_retention_days` (0 = forever). Separate from the chat log so normal recall never sees rejected side talk. |
| `dream_replay.py` | Private dream prompt and model call: `build_user_message()` wraps journal fragments as untrusted ambient speech, and `generate_dream()` streams one first-person dream through the configured LLM. It never writes chat history or TTS. |
| `plugin_manager.py` | `PluginManager` (22): `register` (31), `load_from_directory` (51), `execute_command` (109), `load_config` (221). Persists `plugins/plugin_config.json`. |
| `sepian_utils.py` | `install_alsa_silencer()` — quiets ALSA spam at startup. |
| `sepian_link.py` / `sepian_link_client.py` | Local WSS link server (port 8085) + client; carries visemes/status to the remote head. |
| `emotion_classifier.py` / `emotion_engine.py` / `emotions.py` / `mood_controller.py` | Mood vectors updated per turn. |
| `stt_utils.py`, `neural_vad.py` | Transcription + Silero VAD helpers. |
| `PLAN.md`, `real_boy.md` | Referenced in code comments but **absent from the tree** — historical. |
| `plugins/` | 31 `*_plugin.py` files; the log's `[Plugin] Loaded:` lines are the authoritative list of what actually registered (duplicate class names are skipped). See §11 for the full index. |
| `FireSepianHead/` | **Desktop Tk head assets** (1380×752 wide frames) — see §5.4. |
| `AdamBody/` | **Web portrait body, gaze, wink, mouths, and blink** (`base.png`, `wink.png`, `eyes_left.png`, `eyes_right.png`, `turn_left.png`, `turn_right.png`, `mouth-*.png`, `eyes_closed.png`, 1536×2304 RGBA) — preferred by `FaceAssets`; the room photo sits behind it. |
| `AdamLegionApple/` | Legacy square head assets (1024×1024) — kept as automatic fallback. |
| `sepianfacemood/` | Cosmetic stills and folder animations; `wave/` and `shrug/` are the portrait web body combos. See §5.4. |
| `tests/` | Regression suites (see §4). |
| `tools/` | UI automation helpers (`xclick.py`, `xtype.py`) — see §13. |
| `docs/` | `notebook.md`, `supervisor_notebook.md`, `chat_log/`, `notebook_embeddings.npz`. |
| `launch_logs/` | Runtime logs: `sepianai.log`, `sepianlink.log`, `bridge.log`, `https.log`. |
| `~/sepian_server_mount/config.json` | **APP config** (§6). Also audit logs + SelfDev snapshots. |
| `~/sepian_server_mount/video_contacts.json` | Messenger contacts for the video-call picker. |
| `~/sepian_server_mount/video_profile/` | Dedicated Chrome profile — Facebook login persists here. |
| `plugins/desktop_input_plugin.py` | `DesktopInputPlugin` — screenshot capture, natural-language target grounding through the main app model when it is multimodal (`gemma4`) or an explicitly configured vision model, and XTEST (`python-xlib`) / ydotool mouse and keyboard actions, plus `open` (app, page or file) and `close` (named app by SIGTERM, else alt+F4). Wayland input uses the kernel virtual device in `uinput_input.py`, because XTEST never reaches native Wayland windows; the Wayland screenshot goes through the desktop's own screenshot tool. Approval is off by default (`approval_required: false`), so every action runs without a dialog; set it true to gate them, where a fresh trusted face (default `david`) can still authorize `click`/`move`/`scroll` and `type`/`key` ask. `dry_run` returns a plan; `find_target` is read-only. A click or move outside the screen is refused with the real size instead of clamped, and `close` returns `window_closed` (true/false for a named X11 window, "unknown" for a Wayland one). |
| `plugins/plugin_config.json` | **PLUGIN config** (§6). The root-level `plugin_config.json` is a decoy nothing reads. |
| `memory_vaults/` | `projects.md` / `people.md` / `system.md` — **orphaned**: no code reads or writes these (§8). |
| `adamtoeva/`, `eva_sul_server.py` | Cross-node bridge (Eva side): SUL protocol, approval sender. |

Not a git repository (`.gitignore` exists, no `.git`). Rollback story today =
SelfDevPlugin snapshots (`~/sepian_server_mount/snapshots`) + audit logs.
`git init` before any risky surgery is strongly recommended.

---

## 3. Running, restarting, and the rules

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
# 1) link server first (port 8085)
setsid ./venv/bin/python -u sepian_link.py > launch_logs/sepianlink.log 2>&1 < /dev/null & disown
sleep 3
# 2) the app — XENON_URL must point at localhost
setsid env XENON_URL=wss://127.0.0.1:8085 ./venv/bin/python -u sepianai.py \
  > launch_logs/sepianai.log 2>&1 < /dev/null & disown
```

- **`XENON_URL=wss://127.0.0.1:8085` is required at launch.** The default in
  `sepian_config.py` is the dead old-node address `wss://10.0.0.137:8085`;
  without the override you get endless non-fatal reconnect warnings.
- **Exactly one instance.** Two processes on one mic double all audio and
  break every RMS-based invariant.
- **Kill by pattern, never by `grep | kill`, and never include the literal
  name in the same command that does the killing** — `pkill -f sepianai.py`
  matches *your own* shell's command line and SIGTERMs it (this has now
  bitten twice). Safe pattern:
  ```bash
  pkill -f "[s]epianai.py"        # bracket prevents self-match
  ```
- The log is binary-flagged — always `grep -a`.
- No hot reload: edits to `sepianai.py` or plugins take effect on restart.
- CLI-only modes (no GUI): `--reindex [SECTION] [--force]`,
  `--recall "QUERY" [--k N] [--threshold T] [--raw]`.

### Health check (run after every change)

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
grep -a -c Traceback launch_logs/sepianai.log     # want 0
pgrep -af "[s]epianai.py" | grep -v "bash -c"     # want 1 python line
xwininfo -root -tree 2>/dev/null | grep -i sepian # window present + sized
grep -a "loop mode" launch_logs/sepianai.log | tail -1   # voice loop alive
grep -a -iE "could not load|toolbar restore failed|exception" launch_logs/sepianai.log
```

---

## 4. Testing

Suites live in `tests/` and run against the real source (source-wiring +
fake-object harness style — no Tk, no display needed):

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
for t in test_barge_wake test_barge_echo_guard test_barge_nodouble \
         test_barge_in test_barge_e2e test_barge_real \
         test_attach_terminal test_head_turn; do
  echo "$t: $(./venv/bin/python tests/$t.py 2>&1 | tail -1)"
done   # expected: failures: 0 for every suite
```

**Core set** (fast, safe anywhere): the 8 above — `test_barge_wake`
(wake-only barge architecture, authoritative), `test_barge_echo_guard`
(`_tts_spoken_text` echo guard), `test_barge_nodouble` (no duplicate voice
loops / AEC re-amp), `test_barge_in`, `test_barge_e2e`, `test_barge_real`,
`test_attach_terminal` (attachments + `T>` execution), `test_head_turn`
(tool-wait head turn stage math).

**Feature suites** (run after touching those features): `test_video_call`
(119 checks — Chrome argv, CDP, ring detection, incoming-call policy,
pane wiring), `test_virtual_cam` (ffmpeg feeder, pactl/wpctl parsers,
plugin dispatch, teardown wiring).

**Subsystem / integration** (need the related service running): the Eva/SUL
family (`test_eva_channel`, `test_sul`, `test_relay`, …) talks to Eva's box.
`test_acoustic_path` **plays a signal through the speakers** — run
deliberately. Known non-green and *not* gate material: `test_acoustic_path`,
`test_aec_residual`, `test_nlms_bug` (none import `sepianai.py`).

Templates: `tests/test_head_turn.py` (extracts a class from source without
importing Tk) and `tests/test_attach_terminal.py` (binds unbound methods to
a `Fake` object).

**Adam's self-test loop (SelfDevPlugin).** The AI must test its own code, not
only write it. `SelfDevPlugin.list_tests` discovers `tests/test_*.py` and
returns each exact test name plus the first line of its docstring.
`SelfDevPlugin.run_test` takes `{"test": "<name>"}`, asks for approval, runs
that test with the app Python from the project root, and adds the project
root to `PYTHONPATH` so tests can import project modules without a custom
path hack. The legacy `{"cmd": "..."}` form still runs a non-test command.
A code change is not done until the relevant test returns `ok=true` and
`exit_code=0`; add a focused test when none exists. The system prompt carries
the same rule.

**Game Mode (game builder).** Quick Settings -> Game Mode (or `/game on`)
sets `cfg["game_mode_enabled"]` and gives Adam the same SelfDevPlugin and
shell tools as Dev Mode, with a prompt that makes him plan, write, run, test
and fix a complete game in `games/<name>/`. The browser test is a
`#selftest=1` run that drives the game and asserts a score and restart, not
a page load. Every write and command still waits for approval. Turning Dev
Mode off keeps the tools on while Game Mode is on, and the reverse. Only the
local app or an unlocked browser may change the mode; a chat-only account
is refused. `prompts.game_builder_prompt` carries the workflow;
`GAME_REQUEST_PROMPT` is always on, so a plain "make a game" request uses
the same stance. `tests/test_game_mode.py` covers the prompt, the shared
tool switch, the toggle and `/game`.

---

## 5. Core flows

### 5.1 A chat turn (threading model)

```
_send (4212)
  empty-guard → _turn_active guard (4219)
  → T> terminal branch → slash commands (/approve, /sticky, /restart,
    /game on|off)
  → emotion update → file block → display User → messages.append
  → _save_chat_history → _query_llm (4312)
```

- **`_turn_active` re-entry guard (added 2026-10-22).** `_query_llm` (4313),
  `_on_command` (4024) and `_send` (4219) all bail when a turn is already
  active. A 4th guard lives in `_inject_peer_text` (4000) — it also checks
  `_shutting_down` and defers a peer note to the next turn rather than
  starting a competing query. Together these fixed a "double STT / double
  reply" bug: voice and chat could both start a query, spawning two daemon
  workers that each streamed and spoke. Flag is set at 4318, cleared in the
  `finally` at 4851.
  **If you add a new input path that can trigger a query, add this guard.**
- `_query_llm` sets status THINKING, injects prompt extras
  (`build_prompt_extras`: notebook + Don't Forget as leading `system`
  messages), defines nested `do_query()` (4337) and starts it **on a daemon
  thread** (spawn 4854).
- `do_query`: streams via `stream_llm_response` (916), chunks shown with
  `_after(0, _display_chunk, …)`; `parse_tool_calls` extracts calls; if the
  model *claims* an action without a call, `_reply_claims_action_without_call`
  (547) forces **one** retry (`_claim_retry_used`).
- Tool round: `head.begin_tool_wait()` (4628 → `begin_tool_wait` 2264) →
  `for tc in calls` (4631) → `plugin_manager.execute_command` (synchronous!) →
  results appended as `tool` messages → `_after(0, self._query_llm); return`
  (re-entry loop, capped by `max_tool_calls_per_turn`).
- Final path: empty-reply guard, thinking-fallback marker, append assistant
  turn, `_speak_reply` (4856) → TTS. `finally`: `_turn_active=False`.
- `<internal>...</internal>` is a non-spoken channel: the stream splitter
  renders it as an Internal transcript line, `split_internal_blocks` removes
  it before `parse_tool_calls` and `_speak_reply`, and an internal-only turn
  is saved to history but stays silent. Do not move this stripping after TTS.
- **UI thread**: `_after` (3344) only puts `(fn, args)` on `_ui_queue`;
  `_pump_ui` (3331) drains it on the Tk thread; `_animate_head` (3348) ticks
  every 40 ms. Rules: never block the Tk thread; from worker threads touch
  widgets **only** via `_after` — and it takes **positional args only**.
  For return values use `_after_result` (5260): `_after` + `Event` + box,
  3 s cap.

### 5.2 Tools & human approval

1. `prompts.py` advertises each plugin's commands (280, 348); the model emits
   tool-call syntax; `parse_tool_calls` (backed by `_find_balanced_json_objects`
   415) digs it out.
2. `plugin_manager.execute_command(plugin, command, args)` runs the tool on
   the worker thread.
3. Approval-gated tools call back into `SepianApp`:
   - `_shell_approval_request` (5514): schedules the modal via `_after`, then
     **blocks the worker on an Event for at most 90 s** — timeout auto-denies.
   - `_show_shell_approval` (5554): Deny / Approve / Approve+sticky. Single
     modal registry: a second request while one is pending is refused.
   - `_show_shell_approval_chat` (5716): chat fallback; `/approve`, `/reject`,
     `/sticky` resolve it (`_handle_shell_chat_command` 5751).
   - Dev-approval family (self-dev): `_dev_approval_request` 5787,
     `_show_dev_approval` 5818, chat fallback 6035, `/`-commands 6093,
     `_dev_restart` 6145.
   - Audit trails: `~/sepian_server_mount/approved_shell_audit.log`,
     `self_dev_audit.jsonl`.
4. This blocked window is exactly when the head-turn overlay animates (§5.4).
5. **Not approval-gated** (consent is in the flow): the video-call tools —
   `open_video_contacts` shows a picker; `start_video_call` shows a one-click
   confirm before camera+mic go live (§5.7).

### 5.3 Voice & barge-in (full duplex)

- `VoiceManager` (1545): modes `WAKE_LOOP` / `COMMAND_RECORD` / `ACTIVE_LISTEN`
  (1552-1554); loop telemetry `[VOICE] loop mode=…` (1930); wake word from cfg.
- Mode transitions: `_on_wake` (3973) → `COMMAND_RECORD`; a finished command
  → `WAKE_LOOP`; **`on_tts_event("end")` sets `ACTIVE_LISTEN`** (1604), so he
  listens again after speaking — that is normal, not a double-trigger.
- **Conversation Supervisor (2026-11-07).** `VoiceManager._dispatch_command`
  now passes a `direct` flag: one-shot commands, push-to-talk and web Talk are
  direct; `ACTIVE_LISTEN` in ordinary conversation mode is ambient, while a
  live call stays direct. `AppVoice._on_command` queues ambient turns off the
  Tk thread, and `AppLLM._observe_conversation` calls
  `Supervisor.observe_turn` to append a rolling map entry and decide whether
  Adam was addressed. The addressee model reads the latest words against the
  preceding turns and returns `likelihood` (0..1); the app answers only at or
  above `supervisor_conversation_threshold` (0.45), with a slight lean toward
  Adam on genuine ambiguity, so the verdict is "probably for Adam" or
  "probably not" rather than a name match. The map
  rides in each request as a private `CONVERSATION MAP` system-prompt block,
  with the current probability first; a `no` never appends a user turn or
  calls the model, and shows an Internal line instead. `_speak_reply` calls
  `Supervisor.record_reply`, so Adam's half of the exchange is in the same
  map. If the addressee model is unavailable, only a turn naming Adam or the
  wake word gets through; everything else stays silent. Config:
  `supervisor_conversation_enabled` (default true),
  `supervisor_conversation_threshold` (0.45),
  `supervisor_conversation_timeout_s` (8 s) and
  `supervisor_conversation_turns` (12). The background whisper loop is still
  entirely off the reply path.
- **Barge-in is wake-word-only by design.** VAD speech must NEVER stop TTS.
  Push-to-talk is the guaranteed stop: `_interrupt` (4954) sets
  `cancel_event`, `tts.stop()`, resets status/head (incl. `end_tool_wait`).
  Bound by `_bind_push_to_talk` (4880). Both live switches must be on for
  the AEC wake worker: either one going off makes queued checks inert.
- **Echo guard** `_tts_spoken_text` (`plugins/aec_vad_plugin.py`) is the
  *sole* discriminator for wake-barge: recognised text matching recently-spoken
  TTS is ignored.
- **Known-voice ID (2026-11-07).** `sepian_speaker.py` uses pyannote 3.4's
  WeSpeaker 256-d embedding (`pyannote/wespeaker-voxceleb-resnet34-LM`) to
  match a command against local profiles. `VoiceManager._identify_speaker`
  runs on the captured command frames before Whisper and stores the result in
  `last_speaker`. The loop passes a snapshot of that result with the
  transcript (`_dispatch_command`); `_on_command` must not read
  `last_speaker` later, because the next capture clears it at the top of
  `_record_one_command` and a matched Alex becomes "speaker unavailable".
  `AppVoice._on_command` maps a match to
  `boundary.for_user(name)` and an explicit miss to
  `boundary.for_unknown_speaker()` (per-turn only, source `turn` or
  `voice_unknown` in `identity_state`/the web badge). The miss must not
  fall back to `boundary_user`, or every unrecognized voice becomes David.
  A recognized voice is also checked against a face seen within
  `boundary_face_witness_s` (default 10 s). Matching names upgrade a
  tentative voice match to `high`; a mismatch leaves the voice name and
  confidence alone and records the face as a presence conflict. The voice
  is authoritative for the turn because the face may belong to someone
  else in frame. Evidence (face name, age, agreement) travels into the
  speaker metadata and the `CURRENT SPEAKER` note.
  `AppLLM._speaker_context_note()` then
  appends a per-request `CURRENT SPEAKER: <name>` block to the system prompt,
  and `_attach_speaker_metadata()` prefixes the latest user turn with
  `[SPEAKER METADATA] {"name": ..., "source": ..., "current_turn": true}`.
  The second copy is deliberate: older assistant turns that denied receiving
  metadata, or a truncated system prompt, must not make Adam deny the
  identity again. The tag is added to a copy of `msgs_to_send`, never to
  `self.messages`. Typed turns clear the voice override. Profiles are
  normalized embeddings in the
  git-ignored `voice_profiles.json` (mode 0600); raw audio is never kept.
  Enroll with `voice_enroll.py --name NAME --record 3`, and manage with
  `--list`/`--remove`; `--wav` imports clean single-speaker clips. Config:
  `voice_id_enabled` (default on), `voice_id_threshold` 0.50,
  `voice_id_margin` 0.10, `voice_id_confirm_threshold` 0.72,
  `voice_id_device` auto, `voice_profile_path`.
  The live-mic calibration matters: 0.70 missed David's own turns, while
  0.50 still kept Alex's profile well behind David on David's turns.
  A match below 0.72 is *tentative*: the prompt calls it a hint and says
  not to assert it, and an explicit first-person self-identification
  (`I'm Alex`, `this is Alex speaking`) overrides a tentative voiceprint.
  A second low-confidence band (0.35–0.50) accepts only when the
  runner-up is at most 0.35; this recovers clear David turns in a noisy
  room without naming a close Alex/David ambiguity.
  An empty voice-ID result (clip too short, model unavailable, no
  profiles) now goes to `for_unknown_speaker()` too; it must not inherit
  the configured `boundary_user`.
  pyannote 4.x is avoided because it requires torch >= 2.8; 3.4's
  `use_auth_token` download path is bypassed with `hf_hub_download` and the
  trusted official checkpoint is loaded with `weights_only=False` only for
  that one scoped load. `tests/test_speaker_id.py` covers matching, margin,
  persistence, and the no-profile path.
- Three switches — **never conflate**:
  | Key | File | Meaning |
  |---|---|---|
  | `barge_wake_check` | `plugins/plugin_config.json` → `AecVadPlugin.config` | Effective wake-barge switch; the app sets it from `barge_mode` AND `barge_in_enabled`. |
  | `barge_in_enabled` | app config | Master barge-in enable; off leaves any installed AEC wrapper inert. |
  | `barge_mode` | app config | UI toggle `_toggle_barge_mode` (4971) — writes **app config only**; also required. |
- **Voice auto-start quirk:** a successful init logs
  `[Sepian] Voice auto-start failed: Microphone ready …` — the wording is
  wrong but the parenthetical means it *succeeded*. Don't chase it.

### 5.4 Head / avatar

- `VisualHead` (2012). Layers, bottom→top: `base` < `gaze` < `blink` <
  `expression` < `overlay` (viseme/`ai`) < `turn` < `mood`
  (`sepianfacemood/*.png`) < `anim` (`sepianfacemood/<folder>/`) <
  `tool_anim` (chair1..7, opaque scene on top).
  The bottom face is an item id (`_layer_base`) so it can be swapped.
- **Desktop assets: `FireSepianHead/` (since 2026-10-23).** The set (18
  files as of 2026-10-25), all authored on **one 1380×752 canvas** (wide,
  ≈1.835:1). This is the Tk/SepianLink head; the web app uses the portrait
  `AdamBody/` set below when that folder exists:
  - `base.png` = full opaque frame; the viseme/blink files are transparent
    **full-head** overlays (33-40% opaque, bbox spans the canvas) that stack
    on base at **(0,0)** — no per-file offsets. `lookleft`/`lookright` are
    full opaque frames like `base`, so they can take its place as the
    bottom layer.
  - `eyes_closed.png` = eyes-only overlay (bbox 558,276–928,403) → the blink.
  - Viseme overlays are **phoneme groups**: `aei` `bmp` `chjsh`
    `dgknstxyz` `douw` `ee` `fv` `l` `o` `r` `th` `uhu`.
  - `lookleft.png` / `lookright.png` = **full opaque frames** (like
    `base.png`) used whenever he looks left/right.
    `faceleft.png` / `faceright.png` are the older head-only look art and
    are **no longer referenced by any code** — don't wire them back in.
  - Display size **440×240** (`HEAD_W=440`, height derived from source aspect
    so nothing distorts). `AdamLegionApple/` (1024² square) is the fallback
    if the directory is missing.
  - `load_layer(fname, composite=True)` opens at native canvas → resizes any
    mismatch to source → `alpha_composite(base, img)` → scales to display.
- **Viseme mapping** lives in two places that must stay in sync:
  - `LETTER_TO_VISEME` (1272) maps chars → viseme keys. Currently
    `a→AEI`, `r→R` (both changed 2026-10-23 to use the dedicated art).
  - `viseme_assets` inside `VisualHead.__init__` (≈2148) maps keys →
    filenames; `self.viseme_files` (2039) lists the keys to preload
    (`AEI O U E F K L M S SH TH R`).
  - Generator: `text_to_viseme_sequence` (1285). Verified: every key it emits
    exists in the loader.
- **Gaze swaps the base face, it is not an overlay.** `set_gaze(zone)`
  maps `left/middleleft → "left"`, `center → "center"`,
  `middleright/right → "right"` (`_gaze_variant`), drops a pending flag
  and returns — the 40 ms `update_animation` loop applies it on the Tk
  thread (`_apply_base_variant`; never call that from the detector's
  monitor thread). The rebuild re-bakes `base`/`ai`/blink/12
  visemes/`turn_1..3`/expressions over the new bottom face (~17
  PhotoImages; the outgoing ones are parked in `_retired_images` until
  every item has been re-pointed) and bumps `pil_version()`, which the
  fullscreen head watches to re-scale its own copies
  (`FullscreenHeadPlugin._resync_base_face`). Zones that don't change do
  **no work at all**. Result: the look art persists through
  THINKING/SPEAKING/IDLE for as long as someone is detected on that side
  (previously the overlay layer painted over it, so he snapped back to
  the centre face whenever he thought or spoke).
  Expressions `happy/sad→base` (this set ships no dedicated frames).
  `blink→eyes_closed.png`. Tool-wait `turn_1..3` use `lookright.png`
  while he's neutral and the side he's already tracking otherwise — no
  `head_turn_*` frames in this set.
- **Tool-wait chair animation**: `begin_tool_wait` is idempotent per turn;
  `tool_anim_frame_index()` (the single clock both the main canvas and the
  fullscreen view read) steps `chair1..chair7` every
  `tool_anim_frame_seconds` (0.75 s) from `tool_anim_dir`, then holds the
  last frame until `end_tool_wait`. `SepianApp._mood_only_calls` keeps
  face-mood-only tool rounds out of it — a real tool mixed in still
  triggers it.
- **Web body: `AdamBody/` (portrait).** All seventy-four frames are drawn by
  `make_adam_body.py` (`venv/bin/python make_adam_body.py`; `--only`
  rebuilds named frames, `--out` writes elsewhere): one renderer owns the
  body, the head, the eyes and every viseme, so an overlay is the base
  face's own feature redrawn at the same anchor — that is what keeps them
  registered. Do not retouch a frame by hand; change the renderer and
  rebuild. The eye overlays paint the whole head with `eyes="none"` and set
  the new eyes on it, so a blink has no pale socket patch round it. The
  figure wears a plain black shirt: open down the front, with one flat
  collar leaf over each side of the neckline, a placket down each front
  with its buttons, and a hem over the hips, so the belt shows in the
  gap. The cloth is cut away in a V at the throat: the two front edges
  hang almost straight from the collar to the hem and narrow only a little
  at the belt, so the skin shows in a V that runs down to the waist, and
  the machine parts sit on him. The hat, the dress coat, the keychain and
  the staff are not part of this body. They are tools he can call:
  `wear_hat`, `wear_coat`, `carry_keys`, `hold_staff`, `wear_speedo` and
  `dress` are one-frame held poses in `sepianfacemood/`, each with
  `combo.json` (`{"mode": "base", "once": true, "hold": true}`; the
  hat and dress also set `"still": true`, so the shared head art cannot
  paint over the hat), so the pose has no timer and stays until a
  take-off command or `clear`; a mood or one-shot picture sits over it for
  its run and `WebHead` then puts the held pose back. `take_off_hat`,
  `take_off_coat`, `take_off_keys`, `put_down_staff` and
  `take_off_speedo` restore the plain body and forget the held pose.
  `wear_coat` adds the wide peaked lapels, the deep red lining and the
  two long tails; `wear_hat` adds the black top hat, drawn after the
  crop and before the crest so the mohawk stands in front of it;
  `carry_keys` adds the left-hip key ring with two keys, a folding tool
  and a brass bell; `hold_staff` puts the wooden staff with the carved
  snake in his right hand; `dress` wears all four at once; `wear_speedo`
  leaves the chest and legs bare and puts on a green brief with white
  dots on the side panels (the groin pouch is plain) and two rainbow
  suspenders. `clear` takes all of them off. Four
  processors are seated in the skin
  (dark package, gold pins, lit die, a short copper trace), and a bolted fan
  exhaust vents the chest under the circuit-board heart in its bolted chest
  window. The placket runs down each front with its buttons, and the two fronts
  hang apart to a hem over the hips, so the belt shows in the gap.
  The red trousers, cut a little closer to the leg now, and the leather belt
  stay. The forearms are exposed below the rolled sleeves, and each is a
  circuit board: a dark laminate
  etched with copper and lit-cyan tracks that jog
  at 45°, gold pads, drilled vias and one seated chip, with two power
  rails and cyan/magenta rim light down its length. The tracks are etched
  before the limb is shaded, so the pattern curves around the arm instead
  of lying on it. The limbs still meet at machined ball joints (dark
  socket, titanium ball, collar ring, two pins). The shoulder is different:
  a bolted steel socket plate lies on the slope of the deltoid over the
  sleeve, and the arm's titanium head ball sits in it and turns with the
  arm, so a raised arm still comes out of the socket. The hands are machine parts
  too: a dark wrist column leaves the ball and ends under a bolted steel palm
  plate with a lit power slot, and four ball-hinged, two-jointed titanium
  fingers and a thumb grow from the palm's edge. The column starts under the
  ball and ends under the palm, so the hand is attached in every pose; where
  a hand is held in front of the face (`POSES_FRONT`) the column and the hand
  are painted after the head, or the head would hide the join. Everything
  else is lit as a volume from a blurred coverage normal, with a rim light
  on the trousers and pelvis. The head is a human skull under a red mohawk:
  one crest about a third of the skull wide, from the forehead hairline over
  the crown, made of uneven spikes over a dark root fade, with a short black
  crop at the sides that comes down to the top of each ear and runs on into
  a sideburn in front of it. `teleport.png` / `teleportA.png`
  are RGBA with a portal glow, so the room photo shows through the flash.
  `happy.png`, `sad.png`, `angry.png`, `surprised.png`, `stressed.png`
  are full resting frames wearing one expression (`shrug.png` raises the
  shoulders too). `FaceAssets.EXPRESSION_FILES` folds them into
  `manifest["moods"]`, the map `set_mood()` validates a name against, so
  the portrait body has its own expression art instead of a base.png
  fallback; a same-named picture in `sepianfacemood/` still wins when it
  matches this board.
  `FaceAssets`
  (`sepian_web_app.py`) uses `AdamBody/base.png` when present; if it is
  absent, the first `baseN.png` (`base1.png`/`base2.png`) is promoted to
  the primary body so overlays still load. Missing `AdamBody/` falls back
  to `FireSepianHead/` (then `AdamLegionApple/`). The primary is a
  transparent full-body RGBA frame at **1536×2304** (the same 2:3 board the
  set has always used, rendered larger so the served 880 px asset stays
  crisp; `FaceAssets` reads the size from `base.png` and the browser sizes
  the stack from it, so the number is not hard-coded anywhere); overlays
  whose aspect ratio
  differs from it are deliberately skipped, so the old 1380×752
  mood/viseme frames cannot paint a second body over the portrait art.
  `base_variants` lists the primary plus every other same-aspect-ratio
  `baseN.png`; `web/app.js` starts on the manifest primary, picks a
  different one at the start of every chat turn, and swaps again on a
  random 30–60 s idle timer when the head is IDLE and not speaking. This
  guarantees at least one change per turn without rapid churn. The
  full-body `breathing.png` plate is intentionally ignored: it is drawn in
  the arms-out pose and would paint a second set of arms over
  `base1`/`base2`. `turn_left.png` / `turn_right.png` are the far-zone head
  frames. The browser stacks every frame at
  `(0, 0)` in `#face-stack` (`web/index.html`); `#face-base` is the bottom
  layer, and `#face-room` behind it shows the current room photo with
  `object-fit: cover` (a portrait crop of the square room image).
  `web/house.js` swaps that image when the house state changes, without
  opening the House dialog.
- **Portrait gaze (person detector).** `WebHead.set_gaze()` receives the
  detector's five zones. `FaceAssets.GAZE_ASSETS` gives the middle zones
  the eye-only overlays (`middleleft → eyes_left.png`,
  `middleright → eyes_right.png`); `FaceAssets.HEAD_ASSETS` gives the far
  zones the turned-head overlays (`left → turn_left.png`,
  `right → turn_right.png`), and `center` shows the base eyes. The browser
  paints the eye overlay at `#face-gaze` above `#face-base`, and the full
  head at `#face-head` above blink / mouth: the turn art already
  contains its own eyes and mouth, so the centered lip layers must not
  paint over it. The project copy of `turn_left.png` has its translucent
  white source matte removed (the original export is untouched). The
  manifest still exposes full-frame `lookleft.png` / `lookright.png` as
  base variants for legacy head art, but the portrait set uses the eye and
  head-turn overlays.
- **Portrait breathing plate retired.** `AdamBody/breathing.png` is a
  full-body frame in `base.png`'s arms-out pose, not a face-only overlay.
  The web face ignores it and exposes no `breath` field, so only one base
  body is visible at a time. The file remains on disk for future use, but
  it is not referenced by `web/index.html`, `web/app.js`, or `web/app.css`.
- **Portrait blink.** `AdamBody/eyes_closed.png` supplies
  `manifest.blink`; `web/app.js` toggles `#face-blink` for ~150 ms on its
  random 2.6–5.2 s timer, except while speaking or under reduced motion.
  Blink is above the eye-gaze layer, so the closed-eye art covers either
  eye look; a far-zone head turn paints its own open eyes above it.
- **Portrait lip sync.** The new `AdamBody/mouth-*.png` frames are
  primary viseme art, mapped in `FaceAssets.VISEME_ASSETS`: AEI→open,
  O→round, U→funnel, E→wide, F→fv, K/S→kg, L→l, M→closed, SH→funnel,
  TH→open, R→round. The old `FireSepianHead` names remain fallbacks for
  that board. `text_to_viseme_sequence()` emits these keys; the browser
  draws `face-viseme` while speaking with a live viseme, and uses `M`
  (mouth closed) as the resting overlay when not speaking. Mood images
  are suppressed only for a live viseme, so they can still cover the
  resting closed mouth. The mouth images are full portrait canvases, so
  they align with `AdamBody/base.png` without offsets.
- **Portrait sizing / 50-inch TV.** The server exposes `size` and the
  browser sets `--face-w` / `--face-h`, so the stack keeps the art's 2:3
  ratio at any width. `fitFullHead()` sizes the fullscreen character to the
  viewport height minus the composer strip; `.face-stack` is the only
  element that grows, so the head/body are shown at full display size
  rather than as a small inset. The shell assets are versioned together
  (`app.css`, `app.js`, `house.css`, `house.js` at `?v=19`) and the
  service-worker cache is `sepian-shell-v19`; bump all of them when changing
  the stage/room code, because `house.js` is cached separately and an old
  copy leaves the room layer untouched (dark stage). Face-asset URLs also
  include the source file's mtime and size, so replacing `base.png` behind
  the same key does not leave the old image in a browser cache. The authenticated
  index response is `Cache-Control: no-cache`, so a reload revalidates the
  shell instead of pinning an older set of asset URLs.
- **Wave base combo.** `sepianfacemood/wave/` contains `1-body.png`
  (the full-body `bodywave` base), four arm frames (`2-wave-a.png`,
  `3-wave-mid.png`, `4-wave-b.png`, `5-wave-mid2.png`) and `combo.json`
  (`{"mode": "base", "base": "1-body.png", "frames": 4,
  "duration": 6}`).
  `FaceAssets` records the folder in `manifest.base_anims` and the named
  base in `manifest.combo_bases`; the browser paints that base once and
  layers the two arm frames over it, so the torso and legs stay intact.
  It defaults to 3 seconds (`WebHead.set_anim`), while ordinary folders
  keep the 30-second default; when the timer ends it returns to the normal
  body. The project copy of `3-wave-b.png` has its translucent white
  source matte removed; the original in `Pictures/binaryadampics/` is
  untouched.
- **Feeling combos.** `sepianfacemood/happy/`, `excited/`, `uncertain/`,
  `sarcastic/` and `sad/` are five short full-body performances rendered
  by `make_adam_moods.py` from `make_adam_body.py` poses `happy_low` /
  `happy_high`, `excited_in` / `excited_out`, `uncertain`, `sarcastic`
  with `clap_open` / `clap_shut`, and `sad_slump`. Each frame names its own
  expression: `happy`, `excited`, `uncertain` and `sarcastic` are new
  entries in `EXPRESSIONS` (a `grin`, `wobble` and `smirk` in `MOUTHS`, a
  `gaze_dx` iris shift, and `Figure(tilt=…)`, which rotates the head about
  the neck). All five set `"once": true, "still": true`, so the browser
  plays them once with their baked-in faces and returns to the normal
  body. The expression mouths only render now that `_paint_head` no longer
  lets its `"rest"` default shadow `cfg["mouth"]`, which is why the
  expression stills and `laugh` / `slap` / `shocked` were rebuilt with
  this set.
- **Kit overlays.** The hat, coat, keychain and staff are four transparent
  layers on the body board: `AdamBody/kit_hat.png`, `kit_coat.png`,
  `kit_keys.png` and `kit_staff.png`, built by `make_adam_kit.py`. They
  are not body frames and are not painted into the normal body.
  `FaceMoodPlugin` exposes `wear_hat`, `wear_coat`, `carry_keys`,
  `hold_staff` and `dress`, plus `take_off_hat`, `take_off_coat`,
  `take_off_keys`, `put_down_staff` and `undress`; `WebHead.wear_kit`
  keeps the worn set in `equipment` and publishes it. `web/app.js` paints
  the set over any body, mood or animation, so a mood cannot undress him.
  The hat layer is the hat alone, solid, with a mohawk-shaped hole cut
  from the base crest; the page tips it with the head-tilt moods, so its
  brim and crest hole stay on the head. The staff lies under the body;
  `hold_staff` also plays
  `staff_body`, the plain staff-pose body that closes the hand round the
  shaft. The speedo is the one body look, not an overlay, because it
  removes the trousers, belt and shirt.
- **Sequences.** `sequence` (alias `chain`) takes `faces`, `wear` and
  `take_off` in one call. `WebHead.play_sequence` queues the faces and
  starts the next when the current one ends; a new sequence replaces any
  chain still waiting. A new user turn (`_begin_user_turn`) stops the old
  chain through `reset_face_actions()`; a `THINKING` re-query after a
  tool round keeps the face it just called.
  The overlay items go on at once; `speedo` returns as the body after the
  faces. A worn kit pose comes back after the sequence. `clear` empties
  the queue too. The page only receives the current mood or animation, so
  a chain needs no browser code.
- **Song.** The `singing` look plays Adam's built-in "Ta-Doot" song: a
  twelve-second scat WAV (`web/audio/ta_doot.wav`, built by
  `make_song.py`) and the `singing` combo (`sepianfacemood/singing/`, one
  twelve-second base still with the mouth open). `web/app.js` lists the
  combo in `ANIM_SOUNDS`, so the page starts the WAV when the combo
  starts. The lyric is the ta-doot line. Call it with a short line when
  the user asks for the song; it is cosmetic.
- **Speedo.** `wear_speedo` is rendered by `Figure(wear=("speedo",))`:
  the trousers, belt and shirt are skipped, `bare_leg` paints the legs
  and pelvis in skin, `speedo_brief` paints the green brief with a
  masked white-dot field and a plain pouch, and `suspenders` paints two
  rainbow tubes with brass clips at the waistband. `take_off_speedo`
  puts the trousers, shirt and belt back.
- **Hell Soul combo.** `sepianfacemood/hellsoul/` contains three full-body
  frames and `combo.json` (`{"mode": "base", "frames": 3, "duration": 7,
  "once": true, "still": true}`). It is the summon: `1-hellsoul.png`
  drops his arms and raises a low red glow, `2-hellsoul.png` throws both
  hands open and brings the full aura up, and `3-hellsoul.png` holds it.
  Each frame is rendered by `make_adam_moods.py` with `Figure(soul=...)`:
  a body-shaped red halo built from the figure's own alpha, red rim light,
  two rings of light that cross the body, and tapered flame tongues and
  embers at the legs. The face in all three is the `possessed` expression
  (brows down, lids low, mouth pressed). The summon is the aura alone:
  the hat, coat, keys, staff and speedo are separate kit tools and are not
  part of it.
- **Shrug base combo.** `sepianfacemood/shrug/` contains one full-body
  `1-body.png` and `combo.json` (`{"mode": "base", "frames": 1}`). The
  browser swaps the whole body for three seconds and returns to the normal
  base. The earlier wide `shrug.png` stays as `shrug-desktop.png` for the
  Tk head; the portrait web manifest rejects that board.
- **Bow base combo.** `sepianfacemood/bow/` contains the standing
  `bowA.png` and the bent-over `bowB.png` full-body frames and `combo.json`
  (`{"mode": "base", "frames": 2, "duration": 1.5, "once": true,
  "still": true}`). The browser replaces the body with A then B once,
  holds B until the short run ends, and returns to the normal body.
  `combo_stills` hides the shared face layers during the bow; `combo_once`
  makes the browser hold the final frame instead of looping back to A.
- **Shake-head overlay combo.** `sepianfacemood/shakehead/` contains a
  full-body `base.png`, turned-head overlays
  `1-turn_left.png`, `3-turn_right.png`, and `5-turn_left.png`, and
  transparent `2/4/6-neutral.png` gaps. `combo.json` names the base and
  sets `{"mode": "base", "base": "base.png", "frames": 6, "duration":
  4.2, "once": true, "still": true}`. The browser shows left → base →
  right → base → left → base while the torso and legs stay put. A named
  base plus `still` keeps the overlay frames visible but hides the shared
  eyes/mouth layers, so only the turn artwork supplies the face.
- **Slap base combo.** `sepianfacemood/slap/` contains three full-body
  frames, `1-slap.png`, `2-slap.png`, and `3-slap.png`, plus `combo.json`
  (`{"mode": "base", "frames": 3, "duration": 4.4, "once": true,
  "still": true}`). Frame 1 is the wind-up, frame 2 the impact, and frame
  3 the held grin. The browser plays 1 → 2 → 3, then holds 3 for the final
  3 seconds. `still` hides the shared face layers because each frame
  already contains its own expression; the original JPEGs remain under
  `slap/source/`.
- **Laugh base combo.** `sepianfacemood/laugh/` contains two full-body
  source expressions, saved as `1-laugh.png` and `2-laugh.png`, plus
  copies `3`–`6` that produce the sequence 1 → 2 → 1 → 2 → 1 → 2.
  `combo.json` sets `{"mode": "base", "frames": 6, "duration": 4.2,
  "once": true, "still": true}`. The browser alternates the two frames
  three times, then returns to the normal body. `still` hides the shared
  face layers because each full-body frame already contains its own
  expression; the original JPEGs remain under `laugh/source/`. The page
  plays `web/audio/laugh-edge.mp3` once when the laugh starts, generated
  through Sepian's edge TTS voice and following the same mute setting as
  spoken replies.
- **Shocked still base.** `sepianfacemood/shocked/` contains one full-body
  `1-body.png` and `combo.json` (`{"mode": "base", "frames": 1,
  "duration": 30, "still": true}`). It replaces the body for 30 seconds.
  `FaceAssets` lists it in `manifest.combo_stills`; the browser then hides
  the shared gaze, blink, viseme, turn, and mood layers while it is active,
  because the hands-over-mouth pose is complete on its own. The idle body
  swap is already paused for every base combo.
- **Pointing base poses.** `sepianfacemood/leftpoint/`,
  `centerpoint/`, and `rightpoint/` each contain one full-body
  `1-body.png` and `combo.json` (`{"mode": "base", "frames": 1,
  "duration": 10, "viseme_offset": [...]}`). They replace the resting body
  for 10 seconds with no arm animation, then return to the body that was
  showing before. The web idle base-swap timer pauses while any base combo
  is active, so a random resting body cannot change the pose underneath it.
  `combo_viseme_offsets` carries `[57, 0]` for left and `[-132, 0]` for
  right; the browser translates `face-viseme` by those source-board pixels,
  keeping the moving mouth on the shifted face.
- **Face moods**: every picture in `sepianfacemood/` is a cosmetic tool
  (`FaceMoodPlugin`: filename minus extension = command, optional
  `{"duration": seconds}`, `clear` to reset, no approval). Reloading the face art also
  rebuilds the cached system prompt, so commands for newly copied pictures
  are available without a restart. Drawn on the
  `mood` layer above everything but the chair, hidden only while a viseme
  is actually rendering so lip sync stays readable. In a mixed round
  `SepianApp._mood_calls_last()` reorders the calls so **every expression
  runs after every real tool** — the new face is the last thing the turn
  does before he answers (real-tool order is preserved; mood-only rounds
  pass through untouched). On the portrait web board, a same-named
  `AdamBody/<mood>.png` overrides the legacy wide mood for the browser
  while keeping the command name; `wink` uses this so the Tk head keeps
  `sepianfacemood/wink.png` (1380×752) and the web gets
  `AdamBody/wink.png` (1536×2304).
- **Folder animations**: any **subfolder** of `sepianfacemood/` is a
  frame-sequence tool — folder name = command, its pictures play one per
  `face_anim_frame_seconds` (0.75 s) in natural filename order
  (`turn2` < `turn10`), looping for `face_anim_duration` (30 s;
  `duration: 0` = until `clear`); the portrait web `wave/` and `shrug/`
  combos are the exceptions at 3 s unless `combo.json` sets a `duration`
  (the point poses use 10 s). Shipped example: `sepianfacemood/turn/`
  (`turn1..3.png` = his head sweeping left → centre → right).
  Own `anim` layer directly above `mood` (same hide-while-speaking rule),
  below the chair. `_natural_key` / `_anim_key` normalise the names on
  **both** sides (plugin ↔ head). Stills and animations are **mutually
  exclusive — whichever was called last wins** — and `clear` stops both.
  The fullscreen view scales every frame up-front and asks
  `head.anim_state()` for `(folder, frame index)` so both canvases show
  the identical frame. On the web, `FaceMoodPlugin.get_commands()` filters
  its list against the loaded `FaceAssets` manifest, so the old wide
  `turn/` folder and wide root moods are filtered out; a portrait override
  such as `wink` is still advertised under its original command. The Tk
  head has no manifest and keeps the original unfiltered list. Shipped
  examples: `turn/` (Tk), `wave/` (portrait web base + arm overlays),
  `shrug/` (portrait web single-frame base), and `leftpoint/`,
  `centerpoint/`, `rightpoint/` (10 s held portrait base poses).
- 40 ms loop `_animate_head` (3348) → `update_animation` (2381): `THINKING`
  shows the neutral face; `SPEAKING` steps the viseme sequence and forwards
  visemes over SepianLink; blink/gaze/expression expire on their own timers.
- **Tool-wait turn**: `begin_tool_wait` (2264, idempotent), `_turn_stage`
  (2280), `end_tool_wait` (2273) clears at final-reply / exception /
  `_interrupt` — deliberately **not** in `_on_speech_end`.
- `set_state` (2256) clears the viseme queue whenever state leaves SPEAKING.
- Canvas is `self.head_canvas` (3163) — a Tk `Canvas` in the left panel; the
  virtual-camera feeder captures exactly this widget's screen rect (§5.7).

### 5.5 Layout & window geometry (the mutter fight)

- Window is forced to **950×520 at +100+100** so it fits the 1280×720 monitor
  with the chat input and Send/Listen/Attach/Stop buttons all visible.
  `<Map>`/`<Configure>` handlers re-assert it because mutter otherwise
  re-maximizes. Observed Tk actual size 950×552 at +100+137 (bottom edge 689,
  inside 720). `xdotool`/`wmctrl`/XMoveResize are all ignored by mutter here —
  don't waste time on them.
- `right_panel` (3168) uses **grid, not pack** (converted 2026-10-22):
  `top` bar row 0, `devbar` row 1, `chat` row **2 with
  `grid_rowconfigure(2, weight=1)`** (this is what makes it expand),
  `bottom` row 3 (input entry row 1 inside it; Attach/Listen/Stop/Send on
  row 2). With pack, the chat's growth pushed the input row off-screen.
  **Keep `weight=1` on row 2** — that's what pins the input to the bottom.
  Rows as built: `top.grid` 3176 · `chat.grid` 3188 · `bottom.grid` 3197 ·
  `devbar.grid` 3234 · `input_entry.grid` 3214.
- `main_pane` (3159) is a horizontal `PanedWindow` packed
  `fill="both", expand=True` (3160). Anything packed into the root *after*
  it gets squeezed into leftover space — see the fullscreen bug in §10.

### 5.6 Chat extras

- **Terminal chat (T>)**: Menu checkbutton → `_toggle_terminal_chat` (5003).
  `_send` routes `text.startswith("T>")`.
  - **Batch** → `_run_terminal_line` (5199): bash, 30 s timeout, 8000-char cap;
    rendered with the `terminal` tag (green `#4af626`). The command + result is
    appended as a **user** message and saved so the model sees it next turn.
    T> never triggers a query by itself.
  - **Interactive** (`_is_interactive_command` 5025) →
    `_run_interactive_terminal` (5076): runs inside the chat in a real xterm
    with a TTY (`T>nano`, `T>htop`, `T>ssh` fully usable).
    - Detection constants `TERM_WRAPPERS` 227, `SHELL_CMDS` 228,
      `PYTHON_CMDS` 229, `INTERACTIVE_CMDS` 230.
    - Wrapper `_build_terminal_script` (5053); watcher `_watch_terminal`
      (5152) restores chat packing when xterm exits.
    - Teardown: `_close_terminal_pane` (5173) for ✕, `_kill_terminal` (5164)
      from `_on_close` **and** `/restart` — no orphan xterm.
- **Attachments**: `_attach_from_file` (4053) — multi-select. PIL-openable →
  image; PDFs → `pdftotext -layout`; NUL-bytes in first 8 KB → rejected as
  binary; text capped at `cfg["attach_max_bytes"]` (30000). Inlined by
  `_build_file_block` (4137); image paste via `_on_ctrl_v` (4041).

### 5.7 Video calls & broadcasting

Facebook exposes **no API for placing Messenger calls**, so the design embeds
messenger.com and drives it via CDP; two plugins own the two halves.

**`plugins/video_call_plugin.py` (class 845) — the call window:**
- Chat shrinks to `VIDEO_CHAT_LINES = 4` (239); `_video_pane_show` (5298) /
  `_video_pane_hide` (5328) / `_video_pane_geometry` (5284). **Pack order
  matters**: chat lives *inside* the wrapper, so `pack_forget()` must happen
  **before** `wrap.destroy()` — otherwise the chat widget is destroyed too.
- Chrome opens in `--app=` mode with a dedicated profile, remote debugging
  port + `--remote-allow-origins=*`, `--use-fake-ui-for-media-stream`.
- Chrome-154 gotchas (all were silent killers): suppress Origin on DevTools
  websockets (403 otherwise), no `DevToolsActivePort` file (rediscover by
  scanning `/proc` cmdline), `SYNC_JS` targets modern relative hrefs.
- **Camera routing**: Chrome takes the *first* V4L2 device it enumerates, so
  PipeWire defaults don't apply — `MEDIA_PATCH_JS` re-points `getUserMedia`
  at the *adam virtual* camera / *adam* mic.
- Consent: `open_video_contacts` picker = consent; `start_video_call` shows a
  one-click confirm before camera+mic. Incoming: watcher probes every page
  with `find_ring` every 1.5 s; auto-answer only fires when
  `virtual_cam_status` reports `ready` (never silently exposes the real webcam).
- Commands: `open_video_contacts`, `start_video_call`, `end_video_call`,
  `sync_video_contacts`, `listen_for_calls`, `answer_incoming_call`,
  `decline_incoming_call`.
- **`auto_answer` / `auto_arm` are `false` in BOTH config files** (root and
  `plugins/`) — they were set that way (2026-10-22) to stop Chrome/Messenger
  auto-opening and covering the chat. `sepianai.py:2574` redirects
  `config_file` to `plugins/plugin_config.json`; **the root
  `plugin_config.json` is not read by anything.**

**`plugins/virtual_cam_plugin.py` (class 308):** v4l2loopback
`/dev/video10` "Adam Virtual Camera" fed by an x11grab capture of
`head_canvas` at 15 fps; two null sinks + loopbacks so TTS lands in
`adam_tts` → `adam_mic` (the caller's mic) while David still hears Adam.
**Never** loop the default sink into `adam_mic` (that echoes the partner
back to themselves). Commands: `virtual_cam_status`, `start_avatar_camera`,
`stop_avatar_camera`, `start_virtual_audio`, `stop_virtual_audio`.

---

## 6. Configuration — two files, never mixed

| | APP config | PLUGIN config |
|---|---|---|
| Path | `~/sepian_server_mount/config.json` | `plugins/plugin_config.json` |
| Written by | `_save_config` (2986) and direct `cfg` writers | `PluginManager` (path set at `sepianai.py:2574`) |
| Shape | flat keys | `{PluginName: {enabled, config}}` |
| Loaded by | `_load_config` (2977) over `DEFAULT_CONFIG` (241) | `load_config` (221) → `set_config` only for keys **already present** |

**Notable app keys:** `server_url`, `server_type`, `model`, `num_ctx`,
`wake_word`, `wake_sensitivity`, `mic_device`, `tts_backend`, `tts_voice`,
`whisper_model`, `energy_threshold`, `terminal_chat`, `barge_mode`,
`barge_in_enabled`, `inject_history_into_context`, `max_tool_calls_per_turn`,
`attach_max_bytes`, `notebook_path`, `auto_recall_*`, `dev_mode_enabled`,
`game_mode_enabled`.

**Notable plugin keys:** `AecVadPlugin.config` (AEC/barge tuning),
`ApprovedShellPlugin`, `SelfDevPlugin`, `WebSearchPlugin`,
`VideoCallPlugin.config` (`auto_answer`, `auto_arm`, browser override),
`VirtualCamPlugin.config` (`device`, `fps`, `size`).

**Rule:** never write one file with the other's contents. An earlier version
of the barge toggle dumped the app config over the plugin config and
destroyed every plugin's settings — `_toggle_barge_mode`'s docstring exists
to keep that scar visible.

**TTS on this machine:** `EDGE_TTS_AVAILABLE = False` at **both** line 154
and line 200 (line 200 carries the comment: Microsoft edge-tts returns 403
here). `_generate_audio` (1416) therefore falls through to
`_generate_wav_espeak` (1513), which shells out to `espeak-ng -v en-gb`.
**Do not "fix" this by re-enabling edge-tts** — it 403s.
`pico2wave` was extracted to `/tmp` but needs unwritable `/usr/share/pico`
data files, so it is unusable.

---

## 7. Memory & context

- `append_chat_log` (memory.py:158) → `docs/chat_log/chat-YYYY-MM-DD.jsonl`,
  append-only; the AI reads it **only** through `grep_log`.
- `docs/notebook.md`: curated long-term memory; the reserved "Don't Forget"
  section is always injected and protected from trimming
  (`build_prompt_extras`, memory.py:2671).
- `docs/supervisor_notebook.md`: the Supervisor's separate operating brief.
  `Supervisor._briefing()` splits out `## 🚫 Do Not Forget`; `build_prompt()`
  injects both parts on every tick. This file is not read by Adam's memory
  loader and does not enter Adam's prompt. `supervisor_notebook_path`
  overrides the default; a missing file falls back to built-in capability
  and safety text.
- `inject_history_into_context` defaults **false** → `self.messages` starts
  empty each session; cross-session continuity is the notebook's job.
  `_save_chat_history` (3059) logs from `_last_logged_index`; `_load_chat_history`
  (2998) never touches the text widget — a fresh boot shows an empty chat even
  though `chat_history.json` exists.
- Context guardrails: `_truncate_tool_results_in_messages` (790),
  `_summarise_read_file` (704) / `_head_tail` (779), plus cfg caps.
- `memory.py:safe_write` (2814) does `fcntl` locked writes but has **no
  callers** — `write_notebook` (1658) is a plain `write_text`.

---

## 8. Corrections to earlier DNA maps

Errors found in previous documents (kept so they don't come back):

1. **`_RealPluginManager` is not nested in `VisualHead`.** It is a module-level
   `try: from plugin_manager import PluginManager` with a no-op stub on
   `ImportError` (`sepianai.py` ≈2448, sets `PLUGIN_MANAGER_AVAILABLE`).
2. **`ManagerPlugin` is not an overlord plugin.** It manages the external
   person detector and triggers greetings/wake (`plugins/manager_plugin.py`).
   Since 2026-10-25 it has **two modes**: `wake` (the original behaviour —
   greet, push the voice into `ACTIVE_LISTEN`, describe the scene) and
   `follow` (track the person with the avatar's eyes/head only; TTS and the
   voice are never touched). Pick one from the **Detector** menubar
   (`SepianApp._set_person_mode` → `ManagerPlugin.set_mode`, persisted as
   `cfg["person_mode"]`) or call `manager:set_mode` / `manager:get_mode`.
   The monitor loop gates every wake side effect on
   `get_mode() == "wake"`; gaze follows in **both** modes. The detector
   now also runs local LBPH face recognition from `face_profiles/<name>/`
   (enroll with `python plugins/person_detector.py --enroll NAME`), puts
   `name`/`confidence` in `sepian_person_signal`, and exposes
   `manager:who_is_here`. `face_identity.LocalFaceSignalProvider` feeds that
   name to the Boundary Layer; no profiles means unknown, not a guess.
   The provider also keeps a short face witness (10 s by default) so a
   voice turn can use a face seen just before it; an explicit unknown face
   clears the witness rather than lending the previous name.
   The detector prefers `/dev/video2` and requests MJPG 640×480 because raw
   YUYV on this camera only exposes 176×144, where Haar frequently lost the
   face. Re-enroll after changing the camera format for the best LBPH
   confidence.
3. **The vault system is not wired in.** `memory_vaults/*` exist on disk but
   **zero code** references `memory_vaults`.
4. **Write-safety claims were false.** The real writer (`write_notebook`) has
   no locking; the `fcntl`-locked `safe_write` is dead code.
5. **No "Xeon server central memory hub" or network sync exists.** Real
   persistence is local.
6. **PluginManager does not "map natural-language requests to tool calls."**
   The LLM does that; PluginManager only advertises commands and executes by
   exact name.
7. **Duplicate-name shadowing:** `convert_messages_for_server` is imported
   from `llm_utils` at line 43 then redefined at line 828 — the local def wins.
   `_truncate_tool_result_content` exists in *both* modules with **different
   signatures**. Check which module you are in.
8. **`sepian_config.py` still defaults `XENON_URL` to the dead node
   `wss://10.0.0.137:8085`** and `EVA_HOST` to `10.0.0.131` — those machines
   are gone. Always launch with `XENON_URL=wss://127.0.0.1:8085` (§3).
9. Sibling copies of this file are stale duplicates of the old document.

---

## 9. Invariants & gotchas (hard-won)

- **One app instance.** Duplicate processes double all mic audio.
- **VAD never stops TTS.** Wake word (or push-to-talk) only. Guard:
  `_tts_spoken_text` echo check.
- **Every new query-triggering input path needs the `_turn_active` guard**
  (§5.1) — this is what fixed the double-reply bug.
- **Barge toggle writes app config only** (§6).
- **The AEC plugin never amplifies**: output RMS ≤ input×1.05 or it returns
  raw input — don't "fix" silence by boosting gain.
- **Approvals**: one modal at a time, 90 s auto-deny, chat fallback exists.
- **`_after` is positional-only** and is the *only* cross-thread UI path;
  `_after_result` is the only way back (return values).
- **Internal notes never reach TTS.** `<internal>...</internal>` is split
  out before tool parsing and speech; only the public reply is voiced.
- **`_on_close` is a teardown chain**: xterm → `VideoCallPlugin.shutdown()` →
  `VirtualCamPlugin.shutdown()`. Any new subprocess-holding feature must hook
  in here or it outlives the window.
- **Video pane pack order**: `pack_forget()` before `wrap.destroy()`, always.
- **Right panel is grid, not pack** (§5.5) — don't convert it back.
- **Root-level pack order decides visibility**: `main_pane` is packed
  `expand=True`, so anything packed after it is squeezed (§10 bug 1).
- **Virtual mic echo rule**: only `adam_tts` loops into `adam_mic`.
- **Camera before call**: feeder must be running when Chrome enumerates
  devices (`exclusive_caps=1`).
- Never `grep … | kill`; never `pkill -f` with the literal name in your own
  command line; never trust the log without `grep -a`.
- Screenshots: `DISPLAY=:1 XAUTHORITY=/run/user/1000/gdm/Xauthority ffmpeg
  -y -loglevel error -f x11grab -video_size 1920x1080 -i :1 -frames:v 1 out.png`
  (`:0` fails).
- Attach: NUL-byte scan rejects binaries; T> bypasses the model as a query but
  not as history.
- Per-turn budgets `_claim_retry_used` and `_empty_replies` reset in `_send`;
  don't reset mid-turn.
- Head init can fail partway: `layer_*` stay `None` — every render path
  guards for that; keep it that way.
- **`loop mode=ACTIVE_LISTEN` is normal**, not a stuck state — see §5.3.
- **`Voice auto-start failed: Microphone ready …` is a success** with wrong
  wording — see §5.3.
- **The user may be at the keyboard.** Screenshot first, read-only, before any
  XTest click/type.

---

## 10. Bugs already paid for (do not reintroduce)

1. **Fullscreen button vanished after exiting** (fixed 2026-10-23,
   `plugins/fullscreen_head_plugin.py`). `_exit` re-packed the toolbar with
   `pack(in_=master, …)`, which **appends** it after `main_pane`
   (`expand=True, fill="both"`). `main_pane` claims the whole window first and
   the toolbar collapsed from 28px → 15px, clipping the button to nothing.
   It only worked on first launch because the toolbar is packed *before*
   `main_pane` in `_add_ui_controls`. Fix: pack with `before=main_pane`.
   Two companion bugs: `_exit` is called directly by the **Esc** and
   `WM_DELETE_WINDOW` bindings (bypassing `_toggle`), so the label was never
   refreshed — and the refresh must run *after* `_is_fullscreen = False` or it
   reads stale state. The original `except: pass` hid all of this while the log
   showed a clean `Entered`/`Exited`.
2. **Double reply / double STT** (fixed 2026-10-22): no re-entry guard on
   `_query_llm` — see §5.1.
3. **`/restart` used a hardcoded wrong path** (`sepianai.py` pointed at
   `Sepian-Unified-Workspace`); now `os.path.abspath(__file__)` in `_dev_restart`
   (6145).
4. **`_video_pane_hide` destroyed the chat widget**; it now repacks chat into
   `right_panel` before `wrap.destroy()` (5328).
5. **edge-tts 403 crash** — disabled via `EDGE_TTS_AVAILABLE = False` (§6).
6. **Chat input pushed off-screen** — root cause was `pack` layout; converted
   to `grid` (§5.5).
7. **Chrome/Messenger auto-opening over the chat** — `auto_answer`/`auto_arm`
   set `false` in both config files (§5.7).

---

## 11. Symbol index (re-derived from the AST, 2026-10-23)

> These were machine-generated, not hand-copied. Regenerate with the snippet
> in the header if they drift.

### `sepianai.py` — classes

| Class | Line | Key methods (line) |
|---|---|---|
| `TTSManager` | 1308 | `add_speaking_listener` 1329 · `_select_backend` 1338 · `speak` 1349 · `stop` 1377/1469 · `_ensure_worker` 1391 · `_worker` 1397 · `_generate_audio` 1416 · `_get_play_cmd` 1438 · `_speak_sync` 1449 · `_play_subprocess` 1472 · `_generate_mp3` 1492 · **`_generate_wav_espeak` 1513** · `_generate_wav_pico` 1525 · `_mp3_to_wav` 1536 |
| `VoiceManager` | 1545 | modes 1552-1554 · `set_mode` 1592 · `_call` 1598 · **`on_tts_event` 1604** (TTS end → `ACTIVE_LISTEN`) · `initialize_hardware` 1623 · `start` 1676 · `_read_audio` 1711 · `_contains_wake` 1759 · `_transcribe_frames` 1810 · `_record_one_command` 1845 · **`_run` 1918** (mode dispatch) · `_wait_for_frames` 2003 |
| `VisualHead` | 2012 | `start_link_client` 2195 · `set_state` 2256 · `begin_tool_wait` 2264 · `end_tool_wait` 2273 · `_turn_stage` 2280 · `set_gaze` 2295 · `set_expression` 2301 · `start_lip_sync` 2318 · `_get_current_viseme` 2346 · **`update_animation` 2381** |
| `SepianApp` | 2474 | see below |
| CLI `__main__` | 6824 | `_cli_load_config` 6750 · `_cli_reindex` 6766 · `_cli_recall` 6786 |

### `SepianApp` methods (grouped by concern)

**Lifecycle / config** — `__init__` 2475 · `_load_config` 2977 ·
`_save_config` 2986 · `_load_chat_history` 2998 · `_append_msg` 3023 ·
`_save_chat_history` 3059 · `_setup_theme` 3124 · `_build_ui` 3137 ·
`_setup_emotion_ui` 3283 · `_show_settings` 3772 · `_save_settings` 3744 ·
`_on_close` 5436

**UI plumbing (threading)** — `_pump_ui` 3331 · `_after` 3344 ·
`_animate_head` 3348 · `_after_result` 5260 · `_display` 3580 ·
`_display_chunk` 3591 · `_flush_chunks` 3598 · `_set_status` 3653 ·
`_set_head_state` 3673 · `_tk_usable` 6023

**Connectivity / model** — `_check_connectivity_and_setup` 3357 ·
`_show_setup_wizard` 3383 · `_validate_model` 2958 · `_prewarm_model` 2927 ·
`_rebuild_system_prompt` 6222

**Voice I/O** — `_start_voice` 3951 · `_on_wake` 3973 ·
**`_inject_peer_text` 3978** (guard 4000, also checks `_shutting_down`) ·
**`_on_command` 4022** (guarded 4024) · `_bind_push_to_talk` 4880 ·
`_capture_and_send_ptt` 4933 · `_interrupt` 4954 · `_on_speech_end` 4873 ·
`_toggle_barge_mode` 4971

**Chat / query (the turn)** — **`_send` 4212** (guard 4219) ·
**`_query_llm` 4312** (guard 4313, sets flag 4318) · nested `do_query` 4337 ·
`for tc in calls` 4631 · worker spawn 4854 · flag cleared 4851 ·
`_speak_reply` 4856

**Attachments** — `_on_ctrl_v` 4041 · `_attach_from_file` 4053 ·
`_attach_one` 4077 · `_append_text_file` 4117 · `_build_file_block` 4137 ·
`_set_pending_image` 4169 · `_clear_pending_image` 4182

**Terminal (T>)** — `_toggle_terminal_chat` 5003 · `_display_terminal` 5014 ·
`_is_interactive_command` 5025 · `_build_terminal_script` 5053 ·
`_run_interactive_terminal` 5076 · `_watch_terminal` 5152 ·
`_kill_terminal` 5164 · `_close_terminal_pane` 5173 · `_run_terminal_line` 5199

**Video pane** — `_video_pane_geometry` 5284 · `_video_pane_show` 5298 ·
`_video_pane_hide` 5328 · `_video_contacts_dialog` 5358 ·
`_video_confirm_call` 5409

**Approvals** — `_register_approval_modal` 5472 · `_clear_approval_modal` 5508 ·
`_shell_approval_request` 5514 · `_show_shell_approval` 5554 ·
`_show_shell_approval_chat` 5716 · `_handle_shell_chat_command` 5751 ·
`_pending_button_label` 6281 · `_approval_modal_visible` 6305 ·
`_refresh_pending_badge` 6409 · `_shell_quick_list` 6439 ·
`_show_pending_approvals` 6460 · `_build_pending_dev_row` 6535 ·
`_build_pending_shell_rows` 6713

**Dev mode / self-edit** — `_dev_approval_request` 5787 ·
`_show_dev_approval` 5818 · `_show_dev_approval_chat` 6035 ·
`_handle_dev_chat_command` 6093 · `_dev_restart_offer` 6128 ·
**`_dev_restart` 6145** · `_toggle_dev_mode` 6189 ·
`_rebuild_dev_workflow_prompt` 6252

**Cross-node / links** — `_eva_approval_bridge` 2790 ·
`_handle_show_approval_modal` 2814 · `_handle_execute_approval` 2819 ·
`_handle_sul_message` 2826 · `_handle_remote_event` 2854 ·
`_handle_ai_audit` 2868 · `_on_tts_audio_event` 2903 ·
**`_handle_xenon_message` 2916**

### `sepianai.py` — module functions & constants

Functions — `_safe_enumerate_microphones` 57 · `_silence_stderr` 208 ·
`_strip_reasoning_wrappers` 392 · `_find_balanced_json_objects` 415 ·
`_reply_claims_action_without_call` 547 · `is_vision_model` 576 ·
`image_to_base64` 583 · `_strip_tool_calls_from_message` 625 ·
`_strip_tool_calls_from_messages` 655 · `_summarise_read_file` 704 ·
`_truncate_tool_result_content` 738 · `_head_tail` 779 ·
`_truncate_tool_results_in_messages` 790 · **`convert_messages_for_server` 828
(local — shadows the `llm_utils` import at 43)** · `non_streaming_request` 872 ·
`stream_llm_response` 916 · `test_server_connection` 1145 ·
`_scan_for_ollama` 1154 · `list_models` 1206 · `detect_audio_tools` 1225 ·
`list_input_devices` 1234 · `get_audio_duration` 1251 ·
**`text_to_viseme_sequence` 1285**

Constants — `XENON_URL` 108 · `BASE_DIR` 148 · `PIL_AVAILABLE` 150 ·
`SR_AVAILABLE` 151 · `WHISPER_AVAILABLE` 152 · `PYGAME_AVAILABLE` 153 ·
**`EDGE_TTS_AVAILABLE` 154 and 200 (disabled)** · `REQUESTS_AVAILABLE` 155 ·
`CONFIG_DIR` 216 · `CONFIG_FILE` 217 · `CHAT_HISTORY_FILE` 218 ·
`TERM_WRAPPERS` 227 · `SHELL_CMDS` 228 · `PYTHON_CMDS` 229 ·
`INTERACTIVE_CMDS` 230 · `VIDEO_CHAT_LINES` 239 · `DEFAULT_CONFIG` 241 ·
`TOOL_CALL_RE` 368 · `TOOL_CALL_RE_FENCED` 411 · `VISION_MODEL_PATTERNS` 568 ·
**`LETTER_TO_VISEME` 1272**

### Other files

- `prompts.py`: `get_commands()` advertising at 280, 348
- `memory.py` (2,993 lines): `append_chat_log` 158 · `write_notebook` 1658 ·
  `build_prompt_extras` 2671 · `safe_write` 2814 (dead code)
- `plugin_manager.py` (250 lines): `PluginManager` 22 · `register` 31 ·
  `load_from_directory` 51 · `execute_command` 109 · `load_config` 221
- `sepian_link.py` (246 lines): local WSS link server, port 8085
- `llm_utils.py` (288 lines), `sepian_utils.py`, `stt_utils.py`, `neural_vad.py`

### `plugins/` — class index (file → class, line)

| File | Class | Line | Commands |
|---|---|---|---|
| `aec_vad_plugin.py` | `AecVadPlugin` (`NlmsAec` 44) | 195 | `aec_enable disable status set_mode set_delay set_converge calibrate test_device` |
| `approved_shell_plugin.py` | `ApprovedShellPlugin` | 42 | `run_command list_approvals revoke_approvals set_sticky_window allowed_paths max_output_size` |
| `app_launcher_plugin.py` | `AppLauncherPlugin` | 69 | `launch_app list_apps find_app` |
| `avatar_plugin.py` | `AvatarPlugin` | 40 | `set_expression reset_expression` |
| `calendar_plugin.py` | `CalendarPlugin` | 328 | `add list upcoming remove edit search today week month review default_tz` |
| `camera_vision_plugin.py` | `CameraVisionPlugin` | 54 | `describe_camera ask_camera capture_frame get_camera_status toggle_preview` |
| `datetime_plugin.py` | `DatetimePlugin` | 36 | — |
| `system_diagnostics_plugin.py` | `SystemDiagnosticsPlugin` | 115 | `get_system_stats get_process_list check_plugin_health` |
| `eva_approval_plugin.py` | `EvaApprovalPlugin` | 13 | `check_status update_trust_level` |
| `eva_channel_plugin.py` | `EvaChannelPlugin` | 52 | `status last_message reply ack check_now` |
| `firetv_plugin.py` | `FireTVPlugin` | 11 | `home power up down left right select back menu volume_* launch_* type connect disconnect` |
| **`fullscreen_head_plugin.py`** | `FullscreenHeadPlugin` | 23 | `toggle_head_fullscreen` (see §10.1) |
| `homeassistant_plugin.py` | `HomeAssistantPlugin` | 54 | `list_entities find_entity get_state turn_on turn_off` |
| `wiz_plugin.py` | `WizPlugin` | 111 | `discover list_devices status turn_on turn_off toggle set_brightness set_color set_temp set_scene` |
| `manager_plugin.py` | `ManagerPlugin` | 12 | — |
| `map_plugin.py` | `MapPlugin` | 7 | `show hide` |
| `pacman_plugin.py` | `PacmanPlugin` | 3 | — |
| `responsibilities_plugin.py` | `ResponsibilitiesPlugin` | 76 | `open status add remind done wait` |
| `satellite_audio_plugin.py` | `SatelliteAudioPlugin` | 12 | — |
| `satellite_plugin.py` | `SatellitePlugin` | 20 | `open launch show` |
| `section_reader_plugin.py` | `SectionReaderPlugin` | 156 | `read_section read_page head tail count_lines` |
| `self_dev_plugin.py` | `SelfDevPlugin` | 45 | `list_files read_file search_code propose_edit write_file list_pending approve_edit reject_edit apply_pending list_tests run_test snapshot_create snapshot_list snapshot_restore` |
| `tictactoe_plugin.py` | `TicTacToePlugin` | 364 | — |
| `time_plugin.py` | `TimePlugin` | 156 | `now parse diff offset default_tz` |
| **`video_call_plugin.py`** | `VideoCallPlugin` | 845 | `open_video_contacts start_video_call end_video_call sync_video_contacts listen_for_calls answer_incoming_call decline_incoming_call` |
| **`virtual_cam_plugin.py`** | `VirtualCamPlugin` | 308 | `virtual_cam_status start_avatar_camera stop_avatar_camera start_virtual_audio stop_virtual_audio` |
| `web_search_plugin.py` | `WebSearchPlugin` | 338 | `search fetch summarize_url news status backend max_results` |

**Launcher behavior.** `AppLauncherPlugin` reads visible Desktop Entries from
`$XDG_DATA_HOME/applications`, each `$XDG_DATA_DIRS/*/applications`, and any
`desktop_dirs` listed in `plugins/plugin_config.json`. It supports
`launch_app` (`app_name`, optional `uri`), `list_apps`, and `find_app`.
`launch_app` uses `gio launch` first, then `gtk-launch`, then the desktop file's
`Exec` line; it never passes a name through a shell. Names match display name,
desktop id, executable, generic name, or keywords. Hidden/NoDisplay entries are
skipped. Regression coverage lives in `tests/test_app_launcher_plugin.py`.

---

> **Testing and documentation are part of done.** Any code change — new files,
> plugins, commands, config keys, behavior, tests, or an important fix — must
> add or update a focused test and run it, then update this map in the same
> task. Keep the plugin/class index and command lists accurate, add the
> behavior or gotcha a future agent needs, and update stale line breadcrumbs
> you touched. Code is not finished until the relevant test passes and
> `sepianDNA.md` describes it. Adam's system prompt carries both rules.

## 12. Adding a new option (recipes)

Pick the recipe by what the option *is*. The three traps are: wrong config
file (§6), forgetting the query guard (§5.1), and forgetting teardown (§9).

### 12a. A new **app config** setting (a preference the app reads)

1. Add the default to `DEFAULT_CONFIG` (`sepianai.py:241`) — this is what
   makes it exist for users who have no saved value yet.
2. Read it as `self.cfg["your_key"]` wherever needed (it arrives via
   `_load_config` 2977).
3. To let the user change it: add a Tk control in `_show_settings` (3772)
   and persist in `_save_settings` (3744) / `_save_config` (2986).
4. **Do not** touch `plugins/plugin_config.json` — §6.
5. For a menu-level toggle copy the `_toggle_terminal_chat` (5003) pattern:
   `BooleanVar` + `m.add_checkbutton` in `_build_ui` (3137), writing
   `self.cfg[...]` then `_save_config`.

### 12b. A new **plugin config** value

1. Add `{ "YourPlugin": { "enabled": true, "config": { "your_key": val } } }`
   to **`plugins/plugin_config.json`** (not the root copy).
2. Read it in the plugin as `self.config.get("your_key", default)`.
3. `load_config` (221) only calls `set_config` for keys **already present** in
   the file — a missing key means the plugin silently keeps its own defaults.
   So the key must actually be in the JSON.

### 12c. A new **model-callable tool**

1. Create `plugins/your_plugin.py` with a class extending `SepianPlugin`
   (`from sepian_plugin import SepianPlugin`):
   ```python
   from sepian_plugin import SepianPlugin

   class YourPlugin(SepianPlugin):
       name = "YourPlugin"
       enabled = True

       def get_description(self): ...
       def get_commands(self): return ["do_the_thing"]
       def set_app(self, app): self.app = app          # optional
       def execute(self, command, args):               # args is a dict
           if command == "do_the_thing":
               return {"ok": True, "result": "..."}
           return {"ok": False, "error": f"unknown: {command}"}
   ```
2. It registers automatically on restart — confirm via
   `grep -a "\[Plugin\] Loaded" launch_logs/sepianai.log` (the log, not the
   directory listing, is authoritative: duplicates are skipped).
3. `prompts.py` advertises it automatically via `get_commands()` (280, 348),
   so the model can call it **by exact name**.
4. Command names must be **unique across all plugins** — dispatch is by exact
   name.
5. The `execute` runs on the **worker thread**. Touching Tk from it requires
   `_after` (§5.1). Returning a value is fine (it's a plain dict).
6. If the tool spawns a subprocess/window, register teardown in `_on_close`
   (5436) or it outlives the app (§9).
7. If it needs human sign-off, copy `_shell_approval_request` (5514) —
   schedule the modal with `_after`, block on an `Event` for ≤90 s.

### 12d. A new **head/avatar frame** (viseme, gaze, expression, blink)

1. Drop the PNG into `FireSepianHead/` — it **must** be 1380×752 (or it will
   be resized to source, which is fine only if it's the same content area).
   Transparent background, stacked at (0,0).
2. Map it in `VisualHead.__init__`:
   - viseme → add the key to `viseme_assets` **and** to `self.viseme_files`
     (2039); if letters should produce it, add to `LETTER_TO_VISEME` (1272).
     **Keep 1272 and `viseme_assets` in sync** — a key in one and not the
     other silently never renders.
   - gaze → `gaze_assets`; expression → `expression_assets`;
     blink → the `'blink'` branch in the preload loop.
3. Restart (no hot reload) and check for `[HEAD] Could not load …`.
4. If you add a `turn_*`-style overlay, note the fullscreen plugin re-scales
   `head_pil` — it reads `src_pil["base"].size` so it adapts to any aspect
   ratio automatically.

### 12e. A new **UI panel / button**

- Existing toolbar row: `devbar`/bottom row live in `right_panel`, which is
  **grid** (§5.5). Give new widgets `row`/`column` + `sticky="w"`; never
  introduce `pack` in that container (it will fight the grid and push the
  input row off-screen).
- A global-at-top toolbar like the fullscreen one packs into `master`
  **before** `main_pane`, or use `before=` when re-packing (§10.1).
- Dialogs: `tk.Toplevel(self.master)` + `transient(master)` — see
  `_video_confirm_call` (5409) for the confirm-dialog pattern.

---

## 13. Diagnosing errors

### 13a. Read the log first

```bash
cd "/home/davel/Public/Clean Adam 0.91726"
grep -a -c Traceback launch_logs/sepianai.log        # 0 = clean start
grep -a -B3 -A25 Traceback launch_logs/sepianai.log  # the actual stack
tail -50 launch_logs/sepianai.log                    # most recent activity
grep -a "\[Plugin\] Loaded" launch_logs/sepianai.log # what actually registered
grep -a -iE "could not load|failed|error|exception" launch_logs/sepianai.log | tail -30
```
Always `grep -a` (the log is binary-flagged). `sepianlink.log` for the link
server; a dead link is *not* an app crash.

### 13b. Log tag → subsystem

| Tag | Subsystem | Where |
|---|---|---|
| `[Sepian]` | general lifecycle, voice init, ALSA | throughout |
| `[QUERY]` / `[QUERY-DEBUG]` | LLM turn start/finish, payload size, roles | `_query_llm` / `do_query` |
| `[LLM]` | streaming, retries, non-streaming fallback | `stream_llm_response` 916 |
| `[VOICE] loop mode=…` | voice state machine heartbeat (every cycle) | `_run` 1930 |
| `[Voice]` / `[STT]` | transcription, mic enumeration | `VoiceManager` |
| `[TTS]` | backend selection, generation, playback | `TTSManager` 1308 |
| `[HEAD]` / `[VisualHead]` | asset loading, lip-sync, animation errors | `VisualHead` 2012 |
| `[DISPLAY]` | chat rendering (incl. user+image errors) | `_display` 3580 |
| `[UI]` / `[UI_PUMP]` | the `_after` queue | `_pump_ui` 3331 |
| `[CONFIG]` | config load/save | `_load_config` 2977 |
| `[FullscreenHead]` | fullscreen enter/exit + toolbar restore | the plugin |
| `[Plugin] Loaded:` | authoritative plugin registration list | `plugin_manager` |
| `[SHELL APPROVAL REQUIRED]` | approval gate firing | `_shell_approval_request` 5514 |
| `[SUL]` / `[Satellite]` / `[Eva-Brain]` | cross-node bridge | SUL/relay code |
| `[reindex]` / `[recall]` | CLI embedding modes | `_cli_reindex` 6766 |

### 13c. Symptom → likely location

| Symptom | Check first |
|---|---|
| **Replies twice / STT taken twice** | Missing `_turn_active` guard on your new input path (§5.1). Look for `Query already in progress`. Also confirm only one process: `pgrep -af "[s]epianai.py"`. |
| **Window too big / buttons off-screen** | mutter re-maximized it; layout must be `grid` in `right_panel` (§5.5). Check `xwininfo -root -tree \| grep -i sepian`. |
| **Button/toolbar disappeared after a state change** | Root-level pack order vs `main_pane` (§10.1). Verify with `winfo_height()` vs `winfo_reqheight()`. |
| **No sound from speakers** | Not the mixer — check sink/port/loopback: `pactl info \| grep 'Default Sink'`, `pactl list sinks \| grep -E 'Mute\|Active Port'`, `amixer -c 3 contents`. Codec `Loopback Mixing` enabled was the culprit once. TTS path: `espeak-ng` present? (`shutil.which`). |
| **edge-tts / 403** | Expected — it's deliberately disabled (§6). Don't re-enable. |
| **Voice dead, endless reconnects** | `XENON_URL` default points at the dead node — launch with `XENON_URL=wss://127.0.0.1:8085` (§3). Check `sepianlink.log`. |
| **`Voice auto-start failed: Microphone ready …`** | False alarm, it succeeded (§9). |
| **`loop mode=ACTIVE_LISTEN` forever** | Normal after TTS ends (§5.3), not a bug. |
| **Push-to-talk bind fails (`'SepianApp' object has no attribute 'root'`)** | Known non-fatal at startup; the Ctrl+Space binding still installs via the other path. |
| **Plugin not doing anything** | Is it in the log's `[Plugin] Loaded:` list? Is its key present in **`plugins/plugin_config.json`** (missing key = defaults)? Is the command name unique? (§12c) |
| **Edit had no effect** | No hot reload — restart (§3). |
| **Avatar frames invisible / misaligned** | `[HEAD] Could not load …` in the log; wrong canvas size; missing entry in `viseme_assets` *and* `viseme_files` *and* `LETTER_TO_VISEME` (§12d). |
| **Chat black / messenger covering it** | Chrome auto-open: `auto_answer`/`auto_arm` must be `false` in **both** config files (§5.7); `pgrep -af messenger`. |
| **Your shell dies when you try to kill Sepian** | `pkill -f sepianai.py` matched your own command line — use the bracket form (§3). |
| **Silent misbehaviour with a clean log** | Find the bare `except: pass` swallowing it (this is exactly how bug §10.1 hid). Add a log line instead. |

### 13d. Fast isolation techniques

```bash
# Is it the app or the plugin? Compile-check without running:
./venv/bin/python -m py_compile sepianai.py plugins/your_plugin.py

# Does the asset/logic work headlessly? (no Tk needed)
./venv/bin/python -c "from PIL import Image; print(Image.open('FireSepianHead/base.png').size)"

# Is the window where you think it is?
xwininfo -root -tree 2>/dev/null | grep -i sepian

# Which sink/source is actually default?
pactl info | grep -E 'Default Sink|Default Source'

# Reproduce a Tk layout bug without launching the whole app:
# build the same widget tree in a script, then compare
# winfo_height() to winfo_reqheight() (this is how §10.1 was found).
```

For UI state you can't log, prefer a **read-only screenshot** over driving
the GUI — and remember the user may be at the keyboard (§9).

---

## 14. UI automation on this machine

Driving the real GUI (menus, chat input) needs `python-xlib` (installed in the
app venv) and the right display:

```bash
export DISPLAY=:1 XAUTHORITY=/run/user/1000/gdm/Xauthority
PY="./venv/bin/python"
"$PY" tools/xclick.py 1150,977          # click x,y
"$PY" tools/xtype.py 'hello\n'          # "\n" types Enter
"$PY" tools/xtype.py $'\x18'            # Ctrl-X; also \x1b Esc,
                                        # \x7f Backspace, \t Tab
```
Coordinates are screen-space and depend on window position — re-check with
`xwininfo -root -tree` after any move. As of 2026-10-23 the Tk window client
sits at +100+137 (size 950×552); the outer mutter frame is 1072×711+39+45.

**Focus rule (learned the hard way):** OpenCode's own window re-raises itself
between tool calls and swallows keystrokes. Chain `raise-titlebar →
click-target → xtype` in **one** shell call, and prefer a read-only
screenshot to inspect state. Never issue a bare `xtype` in its own call.

`xdotool`, `wmctrl` and XMoveResize are **ignored by mutter** on this machine
(window re-maximizes) — don't rely on them for geometry (§5.5).


## 15. Plugin Command Reference

### DreamJournalPlugin
- `dream`: Replay waiting entries in a private dream and mark them dreamed.
- `dream_all`: Batch process all pending ambient fragments into dreams sequentially.
