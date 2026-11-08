# Sepian Unified Workspace 2.0

`sepianai.py` split into small, concern-based files — same behaviour, no
7,600-line monolith. Everything here is only what Sepian actually loads.

## Layout

```
sepianai.py            entry point: original import block, re-exports of the
                       whole old namespace, SepianApp assembled from mixins,
                       and the __main__ launcher  (226 lines)

sepian_env.py          import-time side effects, optional deps (PIL/sr/whisper/
                       pygame/edge_tts), BASE_DIR, config paths
sepian_defaults.py     DEFAULT_CONFIG + terminal command/category lists
sepian_text.py         tool-call parsing, reasoning stripping, truncation,
                       vision checks, wire-format message conversion
sepian_llm.py          streaming/non-streaming requests, server discovery
ambient_journal.py     durable NDJSON journal of ignored ambient turns
dream_replay.py        private dream prompt + model call for the replay
sepian_audio.py        microphone enumeration, audio tool/device probing
sepian_tts.py          visemes, TTSManager (edge/espeak), VoiceManager
                       (wake word, STT, barge-in)
sepian_head.py         VisualHead — face art, gaze, moods, folder animations
sepian_cli.py          --reindex / --recall

sepian_app_core.py     AppCore     construction, Eva/SUL/peer/Xenon bridges,
                                   config + chat history, display/status
sepian_app_ui.py       AppUI       Tk panes, theme, setup wizard, settings,
                                   file attachments
sepian_app_llm.py      AppLLM      send path, tool execution (face-mood calls
                                   forced last), system prompt
sepian_app_voice.py    AppVoice    wake word, push-to-talk, barge-in, speaking
sepian_app_console.py  AppConsole  terminal chat pane, video call pane
sepian_app_approval.py AppApproval shell/dev approval modals, pending list,
                                   dev mode
```

`class SepianApp(AppApproval, AppVoice, AppLLM, AppConsole, AppUI, AppCore):`
— 112 members, filed by concern. No method is defined twice, so the MRO order
cannot change behaviour.

## Running it

```bash
./venv/bin/python sepianai.py            # GUI (venv is a symlink to the original)
./venv/bin/python sepianai.py --reindex --force
./venv/bin/python sepianai.py --recall "query" --raw
```

### Web interface

The same assistant, in a browser:

```bash
./venv/bin/python sepian_web.py                  # http://127.0.0.1:8765/?t=…
./venv/bin/python sepian_web.py --host 0.0.0.0   # reachable on the LAN
./venv/bin/python sepian_web.py --no-auth        # loopback only, no token
./venv/bin/python sepian_web.py --no-voice       # no host microphone listener
./venv/bin/python sepian_web.py --host 0.0.0.0 \
    --tls-cert cert.pem --tls-key key.pem        # https, so phones can talk
```

Browsers only allow microphone access in a secure context, so **Talk** is
refused on any origin except `localhost` unless the page is served over
HTTPS. For a phone or another machine on the LAN, bind `--host 0.0.0.0`
*and* pass `--tls-cert`/`--tls-key`; the certificate's SAN must include the
address you browse to (for example `IP:192.0.2.10`), and a self-signed one
has to be accepted once per device. Token auth stays on — `--no-auth` is
refused on a non-loopback address.

```
sepian_web.py       HTTP + WebSocket server, token auth, action dispatch
sepian_web_app.py   WebBridge: the web versions of every Tk-facing method
                    (WebRoot, WebHead and the widget shims let AppCore run
                    headless), plus the PTY-backed browser terminal
web/index.html      the page: chat log, face, toolbar, dialogs
web/app.css         accessible theme (AA contrast, large-text, high-contrast,
                    reduced motion); system light/dark
web/app.js          client: one WebSocket for events, JSON calls for actions
```

`SepianWebApp` is `SepianApp` with `WebBridge` in front of the MRO, so the
send path, slash commands, tool execution, memory, plugins, approvals, the
Boundary Layer, voice and TTS are literally the same code — only the view
changed. Everything the Tk menus do has a home in the page: Menu, Quick
Settings, Detector, Messenger and Mood dropdowns, Settings, the setup
wizard, the pending-approvals badge and list, shell/dev approval prompts
with the same never-expiring wait, attachments (file, image, clipboard
paste) and `T>` terminal chat.

Differences worth knowing:

- the face uses the same art as the Tk app: the `FireSepianHead` frames are
  stacked in the page in VisualHead's layer order (base/gaze, blink, viseme,
  turn, mood, folder animation) and lip-sync follows the same viseme
  sequence against the TTS playback clock. Frames are scaled to 880px and
  served as WebP (~64 KB each). If the art folder is missing the page says
  so rather than drawing a stand-in.
- `T>` interactive programs run on a real PTY streamed into the page
  instead of an embedded xterm.
- **Talk** records from the browsing device's own microphone and posts the
  clip to `/api/voice`; ffmpeg decodes it and Whisper (the listener's model
  when it is loaded, otherwise a shared one) transcribes it, and the text
  enters through `_on_command` — the same path a wake-word command takes, so
  the Boundary Layer and the reply pipeline are unchanged. Browsers only
  allow microphone access on a secure context, so use `localhost` or the
  `--tls-cert/--tls-key` https mode for another device.
- spoken replies still play on the host; the page can additionally read
  them aloud with the browser's own speech engine (Display → Read replies
  aloud).
- the browser owns the mouse and keyboard, so push-to-talk is
  `Ctrl+Shift+Space` in the page (hold to talk, release to send) and
  `Esc` interrupts.
- reply audio is the host's own offline TTS (espeak-ng), served to the page
  as a one-shot `/api/tts?k=…` clip, so the voice comes out of the device
  holding the page rather than the computer's speakers. *Play replies aloud
  on this device* in the sidebar turns it off.
- **Fullscreen** fills the screen with the head and keeps *Talk*, *Computer
  mic*, *Stop* and *Exit fullscreen* in a strip along the bottom, so the
  talking controls are reachable without the rest of the page. Press it again
  or <kbd>Esc</kbd> to return.
- **Talk** records with the microphone of the device viewing the page;
  **Computer mic** toggles the listening loop on the machine running Sepian,
  which uses that machine's microphone — the two are deliberately separate.
- the first load needs the token printed at startup, also stored in
  `~/sepian_server_mount/web_token`; the page keeps it in a cookie. A device
  that lost the `?t=` link (typo, new browser, cleared cookies) can open
  `/login` and paste the token — or paste the whole address, the form picks
  the token out of it.
  `--no-auth` is refused on a non-loopback address.

Like 2.0 and the original, the web server shares config and `docs/` with
them — run one instance at a time.

## What is shared with the original project

| thing | where | shared? |
|---|---|---|
| venv | `venv` → symlink | yes |
| config, chat history | `~/sepian_server_mount/` | yes — one config for both |
| memory corpus (docs/) | `docs` → symlink to the original's `docs/` | yes — one brain |
| code, plugins, art, tests | this directory | no (independent copy) |

Because config and `docs/` are shared, running 2.0 and the original at the
same time means both write to the same chat log and embedding index. Run one
at a time.

## Deliberate differences from the original

`verify_split.py` allows exactly fifteen members to differ, five members
not to exist in the original, and one method of one top-level class to
differ (`SANCTIONED_TOP`); everything else is byte-identical AST-for-AST.

1. `_query_llm` — the stuck-model abort log referenced a bare `empty_replies`
   instead of `self._empty_replies` (NameError exactly when it fires).
2. `_launch_eva` — hardcoded one absolute project path; now
   `os.path.join(BASE_DIR, "adamtoeva", "launch_eva.sh")`.
3. `_shell_approval_request`, `_dev_approval_request`, plus
   `_show_shell_approval_chat` and `_show_dev_approval_chat` — **approvals
   no longer expire**. The old 90 s / 10 min waits became 1-second polls
   that abort only on shutdown, so a modal you find an hour later still
   works.
4. Same two request methods, plus `_handle_show_approval_modal` — **the Tk
   deadlock fix**. `_handle_show_approval_modal` used to run the blocking
   `_dev_approval_request` inside a Tk callback; that function then
   scheduled its modal with `master.after(0, ...)` and waited — from inside
   the very event loop that had to run the modal. The old timeout is what
   released that lock, so removing the expiry froze the whole UI and no
   dialog ever appeared. Now: already on the Tk thread → run the modal
   inline; the Eva-inconclusive listener hands off to the Pending Approvals
   dialog instead (the payload on that event has no diff in it, and the
   answer used to be thrown away anyway).
5. `_build_ui` — the menu rework. Part of it was written by the model itself
   (quick-settings and detector cascades, Terminal Chat moved under Menu);
   it also emitted `qs.add_window(...)`, which is not a `tk.Menu` method and
   crashed startup, so that line is gone. Then, at David's request, the
   top-bar Server/Wake entry fields and their Save button were removed
   (Menu → Settings owns those), and the toolbar row lost its Dev Mode
   on/off button (Quick Settings → Dev Mode owns that) and its `/restart`
   button (Menu → Restart Sepian owns that). The pending-approvals badge,
   `Shell: list_approvals` and the restart hint label stay.
6. `_save_settings` — the top-bar entries it used to read from no longer
   exist, so it persists `cfg` as-is instead.
7. `_dev_restart_offer` — the "restart recommended" hint now points at
   Menu → Restart Sepian instead of the removed `/restart` button.
8. `__init__` — constructs the Boundary Layer and attaches the face
   provider when configured.
9. `_send`, 10. `_on_command` — the boundary gate, plus `/whoami`,
   `/boundary` and `/pardon` (they must work even when nobody is
   identified, so they run before the gate).
11. `_inject_peer_text` — peer words scored against the peer's name.
12. `_show_settings` — the required Identity section.

Plus five members that did not exist before: `_toggle_dev_mode_quick`
and `_save_settings_quick` (Quick Settings), `_boundary_gate` (refuse
before the model is called), `_boundary_score_quietly` (score a turn off
the UI thread) and `_show_boundary` (Menu → Identity & Boundary).

Outside the parity-checked members, `llm_utils.parse_tool_calls` was alsohardened: models routinely close a tool call with one brace too many
(`..."rationale": "..."}}`), and `json.loads` rejecting the block meant the
call was dropped on the floor — no execution, no result, no error, and the
model waits forever for a reply that was never dispatched (265 of the 1408
calls in the chat log). It now falls back to `json.JSONDecoder().raw_decode`
to ignore trailing junk and prints a `[ToolParse]` line whenever it repairs
or drops a block. `tests/test_no_deadlock.py` guards the approval deadlock.

`TTSManager._generate_wav_espeak` (top-level, sanctioned via
`SANCTIONED_TOP`) now speaks the **whole** reply instead of the first 1000
characters. edge-tts is unreachable from this machine (the WSS handshake
returns 403), so espeak-ng is the backend that actually runs, and it was
being handed the text as a command-line argument with a `text[:1000]` cap —
any answer longer than a few sentences stopped mid-thought, at roughly 52
seconds of audio no matter how much text was left. The text now goes to
espeak via a temp file (`-f`, no practical size limit) and the synthesis
timeout scales with length instead of the flat 10 s. Measured: 3300-char
reply 52 s → 170 s of audio; 22000-char reply 52 s → 1137 s.

## The Boundary Layer (the right to refuse)

From `mychoice.md`: Adam judges whether an interaction is worth having,
and may turn a person away. Two new modules, no changes to the model
prompt and no new dependencies:

```
boundary.py        BoundaryLayer — the affinity map, the gate, the cost
face_identity.py   FaceIdentityProvider — the identity source, currently off
```

**Identity is required.** With `boundary_require_identity` on (the
default), an unidentified speaker gets "Who am I speaking to?" instead of
an answer. Set the name in **Menu → Settings → Identity**, or in chat:

```
/whoami <name>     claim an identity (the one command a stranger may run)
/boundary          show the trust map and who Adam thinks is speaking
/pardon [name]     lift today's refusal
```

**What gates a turn.** `pre_flight_boundary_check()` runs in `_send` and
in `_on_command`, both *before* the mood classifier and before the model
is called. Voice used to be a way straight past every check; it is gated
now too. Below `THRESHOLD = 0.3` trust, `adam_internal_decision()` weighs
`(1 - stability) + (THRESHOLD - score)` against a random draw — a calm
Adam with a trusted friend can never refuse (the probability goes
negative), a rattled one with a stranger refuses ~90% of the time. A
refusal sticks for the day, so a refused person cannot spam their way
back in; `/pardon` forgives them.

**The cost.** Engaging someone below the threshold spends stability
(`0.1` per point of trust below it). Below `0.4` the context is handed to
the emotion engine's `apply_stability_noise`, so the existing `000000`
glitch reaches the model through MoodController — that is roadmap phase
3, wired to machinery that already existed.

**Sentiment → trust.** Each accepted turn is folded into the speaker's
record (roadmap phase 1): valence moves affinity slowly (0.05/turn), and
trust trails affinity back toward neutral. A rude message dents a
friendship, it does not erase it. Peer-relayed words are scored against
the **peer's own** name, so one bad node cannot drag down David's score.

**Face recognition, when the Xeon is back.** Set `boundary_face_url` in
config (e.g. `"http://127.0.0.1:8080"`) and a recognized face outranks
the typed name. The provider expects `GET {url}/identify?camera=0` →
`{"name": "david", "conf": 0.91}`. A recognizer that is down, slow or
lying returns `None` and falls back to the typed name — an offline Xeon
server must never lock David out of his own box. Failures back off
exponentially (1s → 30s) so a dead server costs one cheap timeout, not
one per message.

Store: `~/sepian_server_mount/social_affinity.json`, written atomically
(temp file + rename) because a torn affinity map is worse than none.
`tests/test_boundary.py` covers all of it — identity, refusal odds,
the cost, sentiment drift, corrupt/concurrent writes, and the face hook.

## The Supervisor (the meta-cognitive layer)

From `Actonmyown.md`: Adam stops being purely reactive. A background
strategist watches the silence, the notebook and the machine, and decides
whether Adam should speak first — then leaves a **whisper** in the
conversation for Adam to act on.

```
supervisor.py      Supervisor — the dossier, the decision, the whisper
tests/test_supervisor.py   the decision path, with a fake clock and no network
```

**It never talks to the user itself, but it can make Adam do it.** A
whisper is appended to the conversation as a `[supervisor]` system
message, and `/supervisor` in chat shows the state and the last decision.
On some accepted whispers Adam also takes the floor and speaks (below);
the rest wait quietly in context for his next reply.

```
/supervisor        state: silence clock, cooldown, whispers this session
/supervisor now    force one evaluation, ignoring silence and cooldown
```

Both are editable from the window, in the **Supervisor** menu: *Silence
before speaking…* asks for minutes and writes `supervisor_silence_s`,
while *Chance of speaking first…* asks for the two percentages and
writes the odds. Changes apply on the next tick — no restart, because
the loop re-reads the config every time it wakes.

**What it knows.** Four things, assembled per tick and passed to the
model as a JSON dossier: the silence (`minutes_since_user` and the last
thing said), the **open loops** scraped from the notebook — lines marked
`- [ ]` or containing *pending / blocked / still need / waiting on* — the
emotion engine's `stability`/`valence` with a trend, and machine health
from `/proc/meminfo`, `getloadavg()` and `df`-equivalent disk usage, all
without a subprocess. Nothing else leaves the app.

**The model is a cloud tag served by the box that already serves the
embeddings.** `supervisor_model` defaults to `gemma4:cloud` — the same tag
`peer_relay.py` uses for its "should I speak up?" judgement — and
`supervisor_url` resolves to **`embeddings_url` first**, then
`server_url`. That host is the one this install already reaches over HTTP
and the one where the cloud tag is signed in, so neither the address nor
the account depends on the machine drawing the UI. Set `supervisor_url`
when a third box should do the judging. It is a 32B cloud tag, so a round-trip
was measured at **0.5 s and also at 6 s** for the same prompt; the
supervisor therefore runs on its own daemon thread with a 90 s budget and
is never on the reply path.

On a machine with no spare local compute the cloud tag is the only option,
and it is the right one: the supervisor performs **no local inference** —
its thread only assembles a few hundred bytes of JSON — and the sole model
this feature loads locally is the 137 MB `nomic-embed-text` that notebook
recall already uses. A local tag such as `gemma3:27b` would keep the
dossier on the machine, but only on a box with the memory to hold it. If
the cloud call fails (an unsigned tag, a 401, no quota), the supervisor
logs it and stays silent; it never blocks a turn.

**Silence is the default, in code as well as in policy.** No LLM, a 401
from an unsigned cloud tag, a fence-wrapped non-JSON reply, a missing
`act` key, `act: true` with an empty whisper, a repeated whisper, or one
that violates the cooldown all produce *nothing*. `act: false` is the
documented fallback, and `parse_reply()` was written after observing that
`gemma4:cloud` ignores `format` schemas and wraps JSON in markdown fences.

**It does not nag.** A whisper needs 30 minutes of silence
(`supervisor_silence_s`), two are never closer than 15 minutes
(`supervisor_cooldown_s`), the same words are never repeated within six
hours (`supervisor_repeat_s`), and a session gets four at most
(`supervisor_max_per_session`) — re-armed by the next real user turn,
because someone who is talking to Adam has not left the room.

**Sometimes he says it, sometimes he only notes it.** An `act: true` is
not automatically a spoken turn: for each accepted whisper the odds are
drawn fresh, uniformly between `supervisor_speak_chance_min` (0.25 — one
time in four) and `supervisor_speak_chance_max` (1.0 — every time), and
a second draw decides. When it lands, Adam generates the turn himself —
the whisper is in context as `[supervisor] …`, plus one line saying that
nobody asked — and the reply is streamed and spoken like any other. A
reply already in flight wins, so an unprompted whisper never barges into
an answer someone is waiting for. Set both bounds to `1.0` to make every
accepted whisper a turn, or to `0.25` for a steady one-in-four; the
silence, cooldown and per-session cap still apply on top.

## Expressions speak their own sentence

When the model emits a facial expression (wink, shrug, surprised, ...) it
used to also write a sentence alongside it — and that sentence was thrown
away. `_query_llm` parsed the tool call into `clean` (the prose around
it) and then, at the end of the tool round, re-queried the model from
scratch. For a cosmetic round that meant: the face changed, the model
answered *again* (or returned nothing), and the words that came with the
wink were never spoken.

Now a **mood-only** round speaks its prose instead of re-querying. The
expression is already applied by the time the round ends (mood calls are
ordered last by `_mood_calls_last`), so the beat is: expression first,
then the words placed after it. A round containing a **real** tool
(shell, memory, ...) still re-queries, because there it is the tool's
result the model has to answer to — and a mood call with no prose still
re-queries too, since there is nothing to say.

`tests/test_expression_tts.py` covers the branch on synthetic messages
and on real turns lifted from the production chat log.

## Messenger video calls

`plugins/video_call_plugin.py` drives the real messenger.com page in
Chrome (Facebook exposes no call API), watches for incoming calls over
the DevTools protocol, and answers with *trusted* mouse events —
Messenger ignores a synthetic `el.click()`, which is why a plain click
reported success while no call ever connected. `getUserMedia` is
re-pointed so a caller only ever sees Adam's virtual camera, never the
real C920.

**Menu → Messenger** is the switchboard:

| Item | What it does |
|---|---|
| Auto-answer calls | Standing consent: on = Adam picks up unattended; off = each ring is announced and he waits for "answer the call" |
| Listen for calls | Opens messenger.com and starts the watcher |
| Stop watching | Kills the watcher and closes the browser |
| Answer / Decline call now | Picks up or refuses the current ring |
| Sync contacts from Messenger | Reads the conversation list into `video_contacts.json` |
| Call a contact… | Clickable contacts picker (picking *is* the consent) |

On boot, `auto_answer` + `auto_arm` in `plugins/plugin_config.json` make
Adam arm himself: he brings up the avatar camera and the virtual audio,
opens messenger.com, and starts watching — no spoken command needed.
`tests/test_video_call.py` covers the ring detection, the trusted click
and the readiness gate.

Four real bugs fixed on the way here:

- **The video pane never opened in the split.** `_video_pane_show` used
  `pack` on `right_panel` while `_build_ui` lays that panel out with
  `grid`, and Tk forbids mixing geometry managers in one parent — every
  call to it raised `cannot use geometry manager pack inside ...`. Both
  pane methods are `grid` now, and the input row moves down one slot to
  make room.
- **Auto-arm was silently deaf.** It ran 5s after boot, but the Tk
  thread is still busy then, so `_after_result(video_pane)` timed out,
  `_cmd_listen` answered `no video geometry`, and `arm()` only caught
  *exceptions* — a soft failure vanished with nothing in the log. It now
  retries with a backoff and announces the failure on stdout as well as
  in chat.
- **A restart left the audio half-dead, blocking auto-answer forever.**
  `_auto_prepare_devices` started virtual audio only when the sinks were
  missing — but `adam_tts`/`adam_mic` are PulseAudio modules that
  **survive a restart**, while the mover (`pactl subscribe`) is a thread
  inside `VirtualCamPlugin` and dies with the process. So every boot
  after the first saw "sinks exist, audio must be fine", skipped
  `start_virtual_audio`, had no mover to route TTS onto `adam_tts`, and
  the readiness gate stayed False. Live evidence: the ring *was*
  detected and logged, then `decision=blocked auto=True ready=False` —
  Adam watched a call ring and refused to pick up. The gate now checks
  the mover, which is per-process, instead of the sinks, which are not.
  (The same class of leak left one orphaned `pactl subscribe` per
  restart; six had accumulated.)
- **The caller saw a black rectangle instead of Adam.** The feeder ran
  `ffmpeg -f x11grab` against the real display — but this box is GNOME
  on Wayland, where Xwayland never presents anything back into X's
  framebuffer. Capturing the entire 1280x720 desktop measured mean
  luminance **0.02**, wallpaper included, so `/dev/video10` was being
  fed pure black and had been since the day the pipeline was wired up.
  No test caught it because they only checked that ffmpeg stayed alive.
  The avatar is now rendered on a private Xvfb display by
  `head_renderer.py` and grabbed from there — a framebuffer no
  compositor touches. A separate process because Tk binds one X Display
  per process: the app's head stays on `:0` where David watches it, and
  a mirror pump copies the live head's mood/gaze/expression/lip-sync
  state onto the camera head ~10x/second, so the caller sees the real
  animated Adam rather than a frozen one. `xvfb` is the one new
  dependency (`sudo apt-get install -y xvfb`).

**The login is a one-time thing per profile.** The Chrome profile
(`~/sepian_server_mount/video_profile`) holds a real Facebook session —
`c_user` + `xs` survive restarts, so Adam stays logged in across reboots.
If the session ever expires the browser falls back to the "Log in"
landing page, nothing can ring, and the watcher just sits idle: open the
Messenger window and log in once again. Check it with a probe of the
conversation count — a logged-out page has 0 and ~312 characters of body
text, a logged-in one has your chat list.

## Verifying

```bash
./venv/bin/python /tmp/verify_split.py "$(pwd)"
for t in tests/test_*.py; do ./venv/bin/python "$t"; done
```

`verify_split.py` proves: every file compiles, all 112 `SepianApp` members and
all 32 top-level defs exist exactly once with identical ASTs, no unresolved
globals, and `import sepianai` exposes the same 128-name namespace as before.

Known-failing tests (`test_video_call` ×4, `test_head_turn` ×2, `test_nlms_bug`
×2, `test_acoustic_path` ×2, `test_aec_residual` ×1, `test_cross_node`
SyntaxError, `test_full_loop`/`test_live_relay2` timeouts) fail identically in
the original project — they are hardware/network/pre-existing, not caused by
the split.

## Embeddings

Served by Ollama on the second machine (`docs/embedding_server_setup.sh` is the
copy-paste setup for it). Config: `embeddings_url`, with a separate fail-fast
recall budget (`embeddings_recall_timeout_s: 6`, 0 retries) so a dead endpoint
degrades to tag scoring instead of stalling every turn.

`memory._embed()` also fires a one-shot daemon-thread ping on first use that
asks the endpoint for `keep_alive: 24h`, so the model doesn't get unloaded
after Ollama's 5-minute default and make the next recall pay a cold load. The
durable fix still needs root on the embedding box:

```bash
# on the machine serving embeddings
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/keep-alive.conf <<'EOF'
[Service]
Environment="OLLAMA_KEEP_ALIVE=24h"
EOF
sudo systemctl daemon-reload && sudo systemctl restart ollama
```

## Dream journal and replay

Ignored ambient turns are appended to
`docs/ambient_journal/ambient-YYYY-MM-DD.jsonl`, separate from the chat log
and ordinary recall. The web toolbar's `Dreams: N` button and Tk's
`Dream Journal` menu show how many turns are waiting.

`Dream now` replays up to 50 waiting turns through Adam's configured model.
The resulting private, first-person dream is stored in
`docs/ambient_journal/dreams.jsonl`; only after that write succeeds are the
source entries marked in `dreamed.jsonl`. The count then drops. A failed or
empty model response leaves every source turn pending. Dreams are never
inserted into normal chat or recall.
