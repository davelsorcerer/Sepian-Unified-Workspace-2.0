# Sepian Unified Workspace 2.0

<p align="center">
  <img src="AdamBody/base.png" alt="Adam, the Sepian AI" width="320">
</p>

**Sepian is an open-source AI companion for Linux and Android.** Its name is
Adam: an animated character that lives on your desktop and your Android
phone, talks with you by voice or text, remembers your conversations, and
helps with your computer and smart home. It can run with local models, so
your conversations can stay on your own machine.

## What Sepian is

Sepian is a personal assistant and companion, not just a chat window. It
combines:

- **A face and a voice.** Adam has an animated portrait face with moods,
  gaze and lip-sync. You can talk to him hands-free with a wake word, use
  push-to-talk, or type in the chat.
- **Memory and personality.** He keeps a notebook, searches past
  conversations by meaning, tracks goals, and runs a background Supervisor
  that can notice things, speak up at the right time, and replay quiet
  moments as private dreams.
- **Tools with approval.** Plugins let Adam send email and SMS from your
  Android phone, make phone calls and Facebook Messenger calls, read and
  send Messenger messages, control lights and Home Assistant, check Blink
  and Wyze cameras, generate and edit images, control the mouse and
  keyboard, and write and test code. Shell commands and code changes wait
  for your approval before they run.
- **Identity and boundaries.** A Boundary Layer remembers who is speaking
  (by voice, face, or signed-in account), limits what each person can ask,
  and lets Adam refuse requests that cross your limits.
- **Adam on your Android phone.** The HoMo Phone app
  (`android/Owner`) makes the phone another home for Adam. Adam is the
  home screen and app launcher, the custom lock screen and the live
  wallpaper. The phone can listen for the wake word and wake the screen
  when Adam answers. It connects to your Sepian server for voice and text
  chat and phone tools such as sending SMS. The phone shares its GPS, so
  Adam can tell you where you are and open turn-by-turn directions with
  Adam's HoMo Navigation on your phone. HoMo Phone also includes its own
  browser and companion apps for Market, Tunes, Vision and Write. The
  separate Little Tom's Big Tape app measures with the screen, a photo,
  or any object you know the length of.
- **Several ways to use it.** Run it as a desktop app (Tkinter), in a web
  browser on the same computer or on your LAN, use the HoMo desktop
  session (a small Linux desktop with its own window manager, panel and
  manager app), or use HoMo Phone on Android.
- **Your choice of AI model.** Use local models through Ollama-compatible
  APIs, or hosted models such as OpenRouter, Groq, Google Gemini and
  NVIDIA. Different tasks can use different models. A second Debian or
  Ubuntu computer with no GPU can run as a headless CPU node for the
  person detector and CPU models.

Sepian is written in Python. It is released under the MIT License. The rest
of this README explains installation, the desktop and web interfaces, and
how each subsystem works.

## Layout

`sepianai.py` split into small, concern-based files — same behaviour, no
7,600-line monolith. Everything here is only what Sepian actually loads.

```
sepianai.py            entry point: original import block, re-exports of the
                       whole old namespace, SepianApp assembled from mixins,
                       and the __main__ launcher  (226 lines)

sepian_env.py          import-time side effects, optional deps (PIL/sr/whisper/
                       pygame/edge_tts), BASE_DIR, config paths
sepian_defaults.py     DEFAULT_CONFIG + terminal command/category lists
sepian_text.py         tool-call parsing, reasoning stripping, internal-note
                       splitting, truncation, vision checks, wire-format
                       message conversion
sepian_llm.py          streaming/non-streaming requests, server discovery
ambient_journal.py     durable NDJSON journal of ambient turns the
                       Supervisor declined; pending entries feed dream replay
dream_replay.py        private dream prompt + model call for the replay
sepian_audio.py        microphone enumeration, audio tool/device probing
sepian_tts.py          visemes, TTSManager (edge/espeak), VoiceManager
                       (wake word, STT, barge-in)
sepian_head.py         VisualHead — face art, gaze, moods, folder animations
sepian_cli.py          --reindex / --recall

sepian_app_core.py     AppCore     construction, Eva/SUL/peer bridges,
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

## Installing

Python 3.11 or newer is needed (3.13 is what this tree runs on). On a fresh
clone, make a virtualenv and install the Python packages:

```bash
sudo apt-get install -y python3-tk portaudio19-dev libgl1 espeak-ng ffmpeg \
    pulseaudio-utils xvfb
python3 -m venv venv
./venv/bin/python -m pip install --upgrade pip
./venv/bin/python -m pip install -r requirements.txt
```

`requirements.txt` includes `torch` and other large packages (about 2.5 GB
installed). The code has guards for most of them: a missing optional package
turns that feature off instead of stopping the app. The core packages needed
just to start the GUI are `aiohttp`, `psutil`, `numpy`, `requests`,
`websocket-client`, `websockets`, `Pillow` and `transformers`.

Config, API keys and chat history live in `~/sepian_server_mount/`. The app
creates that folder on first start. You can also create it yourself and put
`config.json` in it (see `sepian_defaults.py` for the default settings).

## Running it

```bash
./venv/bin/python sepianai.py            # GUI (this folder has its own venv)
./venv/bin/python sepianai.py --reindex --force
./venv/bin/python sepianai.py --recall "query" --raw
```

### The desktop: HoMo as a login session

The HoMo desktop is the window manager (`homo_wm.py`), the panel
(`homo_panel.py`) and HoMo Sepian Manager, plus the daemons a session needs:
`homo_session.py` (idle lock, media keys, autostart), `homo_notify.py`
(org.freedesktop.Notifications) and `homo_polkit_agent.py` (password prompts).

Install it as a session you can choose at login (the installer wants root for
the two files it writes, `/usr/local/bin/homo-session` and
`/usr/local/share/xsessions/homo.desktop`):

```bash
./install_homo_session.sh            # run as root
./install_homo_session.sh --remove   # undo, GNOME untouched
```

Log out, then pick "HoMo" in the session menu of the login screen. GNOME stays
installed; the choice is per login. To try it without logging out:

```bash
./homo_session.sh --nested     # inside a window (Xephyr)
./homo_session.sh --dry-run    # print what would start, start nothing
```

Settings are in `~/.config/homo/session.json` (`idle_seconds`, `lock_on_idle`,
`media_keys`, `autostart`, `brightness_step`). Shortcuts: Super+1…4 desktops,
Super+Shift+1…4 move the focused window, Super+h minimise, Super+Return manager,
Super+t terminal, Alt+Tab switch, Super+w close. The panel carries the open
windows, the desktops, the clock, and lock / log out / restart / shut down.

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
- a **HoMo Coder** panel sits below the chat log, with a file tree, a path
  bar, a line-numbered editor and fullscreen mode (Esc leaves it). It opens
  any file under the File Roller root: text is editable and saves with Ctrl+S
  or the Save button, while images and other binaries get a bounded read-only
  preview (hex for binary, image preview for pictures). Adam can also open a
  file in it after a `homo_coder` approval. The standalone **HoMo Browser**
  is the computer's own browser engine (Chromium when installed, otherwise
  Firefox) opened full screen with a separate HoMo profile, so any address —
  sign-in, video, downloads, web apps — works as in a normal browser. Its
  HoMo start page keeps search, quick links, bookmarks and history, and
  Sepian's sandboxed view is still available from its menu.
- `T>` interactive programs run on a real PTY streamed into the page
  instead of an embedded xterm.
- **Talk** records from the browsing device's own microphone and posts the
  clip to `/api/voice`; ffmpeg decodes it and Whisper (the listener's model
  when it is loaded, otherwise a shared one) transcribes it, and the text
  enters through `_on_command` — the same path a wake-word command takes, so
  the Boundary Layer and the reply pipeline are unchanged. Browsers only
  allow microphone access on a secure context, so use `localhost` or the
  `--tls-cert/--tls-key` https mode for another device.
- a reply to a browser conversation is spoken only in that browser, from
  the clip the page receives; the computer's speakers stay quiet. Room
  speech from the machine's own microphone still plays on the host. Each
  browser tab keeps its own conversation, while the shared daily chat log
  stays one file for all of them.
- the browser owns the mouse and keyboard, so push-to-talk is
  `Ctrl+Shift+Space` in the page (hold to talk, release to send) and
  `Esc` interrupts.
- reply audio is the host's own offline TTS (espeak-ng), served to the page
  as a one-shot `/api/tts?k=…` clip, so the voice comes out of the device
  holding the page rather than the computer's speakers. *Play replies aloud
  on this device* in the sidebar turns it off; the clip is sent only to the
  chat that asked, so other open browsers do not play it.
- **Fullscreen** fills the screen with the head and keeps *Talk*, *Computer
  mic*, *Stop* and *Exit fullscreen* in a strip along the bottom, so the
  talking controls are reachable without the rest of the page. Press it again
  or <kbd>Esc</kbd> to return.
- **Talk** records with the microphone of the device viewing the page;
  **Computer mic** toggles the listening loop on the machine running Sepian,
  which uses that machine's microphone — the two are deliberately separate.
- **Photo** takes a still with the camera of the device viewing the page and
  attaches it to the next message. **Let Adam see live** in that dialog posts
  one JPEG frame a second to `/api/camera/phone/frame`, so a phone can be the
  camera for Adam's camera vision (`describe_camera`, `send_snapshot` and
  the background CAMERA VIEW). While fresh frames arrive, CameraVisionPlugin
  uses them instead of the USB camera; 15 seconds after sharing stops, the
  USB camera takes over again. The camera preview dialog shows the shared
  frames too.
- the first load needs the token printed at startup, also stored in
  `~/sepian_server_mount/web_token`; the page keeps it in a cookie. A device
  that lost the `?t=` link (typo, new browser, cleared cookies) can open
  `/login` and paste the token — or paste the whole address, the form picks
  the token out of it.
  `--no-auth` is refused on a non-loopback address.

Like 2.0 and the original, the web server shares config and `docs/` with
them — run one instance at a time.

### Email the web link (Gmail)

`GmailPlugin` starts with an empty sender and recipient, so set both in
`plugins/plugin_config.json` (keep the other plugins already in that file):

```json
{
  "GmailPlugin": {
    "enabled": true,
    "config": {
      "sender": "you@gmail.com",
      "recipient": "you@gmail.com"
    }
  }
}
```

Turn on 2-Step Verification in your Google account, create a 16-character
Gmail App Password, then save it with:

```bash
./set_gmail_password.sh
```

The script prompts for the Gmail address (set `SEPIAN_GMAIL_ADDRESS` to skip
that prompt) and writes the App Password to
`~/sepian_server_mount/gmail_app_password` with mode 600. After that,
`./launch_sepian_web.sh` saves each new web link and `./sepian_link.sh` emails
it to the configured recipient. Without a saved App Password the link is
still saved to `~/sepian_server_mount/last_link.txt`, and the email is skipped.

## Hosted models (OpenRouter)

The main chat model and Supervisor can run on an OpenAI-compatible host
without Ollama. OpenRouter's free tier is enough to try this; free models
still need an account key, and are limited to 50 requests/day unless the
account has purchased at least 10 credits.

Create the key without putting it in shell history:

```bash
umask 077
read -rsp "OpenRouter API key: " OR_KEY
printf '%s\n' "$OR_KEY" > ~/sepian_server_mount/openrouter_api_key
unset OR_KEY
```

`llm_auth.py` reads `OPENROUTER_API_KEY` first, then that file. The key is
only attached to requests whose URL host is `openrouter.ai`; it is never
written to `config.json` by the app.

Point both the main model and the Supervisor at OpenRouter:

```json
{
  "server_url": "https://openrouter.ai/api",
  "server_type": "openai",
  "model": "nvidia/nemotron-3.5-super-vl:free",
  "supervisor_url": "https://openrouter.ai/api",
  "supervisor_server_type": "openai",
  "supervisor_model": "nvidia/nemotron-3.5-lightning:free"
}
```

`nvidia/nemotron-3.5-super-vl:free` accepts text, images and video and
supports tools; the lighter `nvidia/nemotron-3.5-lightning:free` keeps the
background Supervisor fast. Both are free, and free model IDs change, so
check `https://openrouter.ai/models?max_price=0` if one stops resolving.
Local embeddings still use `embeddings_url`; the Supervisor no longer falls
back to that host when `supervisor_url` is set.

### Supervisor on a different provider (Groq)

The Supervisor can use its own OpenAI-compatible provider and key while the
main model stays on OpenRouter. Groq's free plan fits the Supervisor's short,
periodic JSON calls better than a full chat model: its current models include
`openai/gpt-oss-20b` and `openai/gpt-oss-120b`, served at
`https://api.groq.com/openai/v1`.

Run this once, then restart Sepian:

```bash
./venv/bin/python configure_groq_supervisor.py
```

The script asks for the key with hidden input, saves it to
`~/sepian_server_mount/supervisor_api_key` (mode 0600), and updates only
`supervisor_url`, `supervisor_server_type`, `supervisor_model`, and
`supervisor_api_key_file`. The main `server_url`, model, and OpenRouter key
stay untouched. `supervisor_api_key_env` and `supervisor_api_key_file`
override the main key settings only for the Supervisor request.

### Main model on Google Gemini

Google's free tier includes `gemini-3.5-flash-lite`, a 1M-token multimodal model
that accepts text and images. Sepian routes its OpenAI-compatible endpoint
(`https://generativelanguage.googleapis.com/v1beta/openai`) without adding
the extra `/v1` that other providers need. Streaming, image attachments,
and the existing prompt-based tool calls continue to use the same code path.

Create a key at `https://aistudio.google.com/api-keys`, then run:

```bash
./venv/bin/python configure_google_main.py
```

The script asks for the key with hidden input, saves it to
`~/sepian_server_mount/google_api_key` (mode 0600), and changes only the
main model fields. The Supervisor stays on Groq. Free-tier prompts may be
used to improve Google's products; check AI Studio for the active RPM/RPD
limits before relying on it for a long session.

### Main model on NVIDIA

NVIDIA's API catalog is also OpenAI-compatible. Point the main model at
`https://integrate.api.nvidia.com/v1` and `z-ai/glm-5.3-flash` with:

```bash
./venv/bin/python configure_nvidia_main.py
./venv/bin/python configure_nvidia_main.py --all   # Supervisor too
./venv/bin/python configure_nvidia_main.py \
    --model nvidia/nemotron-3.5-lightning-30b-a3b
```

The script asks for the key with hidden input, saves it to
`~/sepian_server_mount/nvidia_api_key` (mode 0600), and keeps it out of
`config.json`. Without `--all`, the Supervisor stays on its current provider.
The endpoint keeps its single `/v1`; Sepian does not add a second one.

## What is shared with the original project

| thing | where | shared? |
|---|---|---|
| venv | `venv/` | no — this copy has its own |
| config, chat history | `~/sepian_server_mount/` | yes — one config for both |
| memory corpus (docs/) | `docs/` | no — this copy has its own |
| code, plugins, art, tests | this directory | no (independent copy) |

Config and chat history are shared, so two copies running at the same time
write to the same chat log. Run one at a time. Each copy keeps its own
`docs/` corpus.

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
face_identity.py   local signal + remote HTTP face identity providers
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
(`0.1` per point of trust below it). Below `0.3` (30%) the context is
handed to the emotion engine's `apply_stability_noise`, so the existing
`000000` glitch reaches the model through MoodController — that is
roadmap phase 3, wired to machinery that already existed.

**Sentiment → trust.** Each accepted turn is folded into the speaker's
record (roadmap phase 1). Valence in `0.35..0.65` is treated as noise
(flat talk, misspelled words, misread text) and moves nothing. Warmth
moves affinity at `0.05/turn`; coldness moves it at only `0.01/turn`, so
distrust is slow and needs repeated clear hostility. Trust trails
affinity back toward neutral. A rude message dents a friendship, it does
not erase it. Peer-relayed words are scored against the **peer's own**
name, so one bad node cannot drag down David's score.

**Adam knows his refusals.** A refusal is spoken by the gate without a
model call, and the plain refusal sentence is saved in the conversation.
While someone is refused today, each request carries a `BOUNDARY STATE`
prompt block naming them, so Adam does not deny or forget a refusal he
already made.

**Face recognition (local).** The person detector is now a face
recognizer too. It trains an OpenCV LBPH model from
`face_profiles/<name>/`, publishes the recognized name in
`sepian_person_signal`, and the Boundary Layer reads that signal
through `LocalFaceSignalProvider`. A recognized face outranks the typed
name. Unknown, stale, or missing faces return `None`, so the typed name
and `/whoami` fallback still work.

When a voice turn is recognized, the Boundary Layer also looks for a
face recognized within `boundary_face_witness_s` (default 10 seconds).
If the names agree, the camera corroborates the voice: a tentative voice
match is upgraded to `high`, and the prompt/metadata mark it as
`corroborated`. If they disagree, neither identity is boosted. The voice
remains the speaker—it owns the utterance—and the face is recorded only
as a presence conflict, because the face in frame may be someone else.

When the detector sees a face it does not know, Adam now asks who it is.
After the answer, he pauses the detector and camera, captures **20 face
samples**, stops the microphone listener, records **three voice samples**,
enrolls both profiles, and restores the detector and listener. The answer
can be spoken or typed. Existing face or voice names are refused, so a
stranger cannot overwrite a known profile. Set
`"auto_enroll_unknown": false` in the config to turn the prompt off.

Enroll someone manually with the camera free (Detector → Person detector
off):

```bash
./venv/bin/python plugins/person_detector.py --enroll David
./venv/bin/python plugins/person_detector.py --list-people
```

Turn the detector back on afterward. Profiles are local biometric data
and are gitignored. On this machine the detector uses the UVC stream at
`/dev/video2` over MJPG at 640×480; raw YUYV only exposes 176×144, which
is too small for reliable Haar detection. If the camera moves to another
node, set `SEPIAN_CAM_INDEX` or pass `--camera`. Re-enroll at the higher
resolution for the best recognition confidence. Recognition is conservative: LBPH distance above
`SEPIAN_FACE_THRESHOLD` (default `75`) is reported as unknown rather than
assigned to the nearest person. Set `boundary_local_face_enabled=false`
to keep presence/gaze but stop using the identity. A remote service can
still be used by setting `boundary_face_url`; it takes precedence and
expects `GET {url}/identify?camera=0` → `{"name": "david", "conf": 0.91}`.
A recognizer that is down, slow or lying returns `None` and falls back
to the typed name — an offline server must never lock David out of his
own box.

Store: `~/sepian_server_mount/social_affinity.json`, written atomically
(temp file + rename) because a torn affinity map is worse than none.
`tests/test_boundary.py` covers all of it — identity, refusal odds,
the cost, sentiment drift, corrupt/concurrent writes, and the face hook.

## Known-voice identification (local)

Adam can attach a name to a spoken command when the voice matches a locally
enrolled profile. This is an identity hint for the conversation and the
Boundary Layer, **not** a login or a security check: a recording of an
enrolled person can match too.

```bash
./venv/bin/python voice_enroll.py --name David --record 3
./venv/bin/python voice_enroll.py --list
./venv/bin/python voice_enroll.py --remove David
```

The recorder uses the configured microphone, 16 kHz mono, three six-second
clips by default. Existing clean WAVs can be used with `--wav` (repeat the
flag); `--replace` overwrites an existing profile instead of averaging into
it. Enroll each person, then speak normally. `sepian_speaker.py` uses
pyannote's WeSpeaker model, stores only normalized embeddings in the
git-ignored `voice_profiles.json` (mode 0600), and deletes the temporary
command clip after identification. A match requires cosine similarity at
least `voice_id_threshold` (0.50) and a lead of `voice_id_margin` (0.10)
over the second-best profile. A match below
`voice_id_confirm_threshold` (0.72) is treated as tentative: the name is
a hint, not a fact, and an explicit “I’m Alex” / “this is Alex speaking”
overrides it. A separate low-confidence band (`0.35–0.50`) accepts only
when the runner-up is at most `0.35`, which recovers clear David turns in
a noisy room without turning a close Alex/David ambiguity into a name.
If voice ID is enabled but returns no result at all, the turn stays
unidentified instead of falling back to the configured user.
It sets the per-turn Boundary Layer speaker and the web identity badge; `_speaker_context_note()` adds a
`CURRENT SPEAKER: <name>` block to that request's system prompt, and
`_attach_speaker_metadata()` prefixes the latest user message with an
explicit `[SPEAKER METADATA]` tag, so the model cannot miss who is talking
even if an earlier reply claimed it had no metadata. An unknown voice is
logged with its best and second-best scores and stays unidentified; it no
longer inherits the configured user's name, so Alex cannot be answered as
David just because David is the configured default. Toggle with
`voice_id_enabled`; the first use loads the model (CUDA when available).
Model weights are gated on
Hugging Face, so a new machine must run `hf auth login` and accept the
model terms first.

## The Supervisor (the meta-cognitive layer)

From `Actonmyown.md`: Adam stops being purely reactive. A background
strategist watches the silence, the notebook and the machine, and decides
whether Adam should speak first — then leaves a **whisper** in the
conversation for Adam to act on.

```
supervisor.py      Supervisor — the dossier, the decision, the conversation map, the whisper
tests/test_supervisor.py   the decision path, with a fake clock and no network
tests/test_supervisor_mood_feedback.py  mood-driven odds, urgency mood, whisper feedback
tests/test_conversation_supervisor.py  the rolling map and ambient addressee gate
```

**It never talks to the user itself, but it can make Adam do it.** A
whisper is appended to the conversation as a `[supervisor]` system
message, and `/supervisor` in chat shows the state and the last decision.
On some accepted whispers Adam also takes the floor and speaks (below);
the rest wait quietly in context for his next reply.

**Private reflections use real evidence.** The quiet reflection turns
(`Think about what I am`, the daily reflection, the subconscious
thoughts) include a short `YOUR RECENT ACTIVITY` block: the last day's
answered turns and tool calls from the dated chat log, open goals with
their last failures, the current mood, and the last inner whisper. This
keeps the reflection about what Adam actually did, instead of a blank
slate. Set `reflection_evidence_enabled` to `false` to turn it off; the
window and caps are `reflection_evidence_hours` (24),
`reflection_evidence_max_chars` (3000), `reflection_evidence_max_messages`
(12) and `reflection_evidence_max_tools` (8).

**He keeps improving himself.** Every `supervisor_self_improve_interval_s`
(10800 s, three hours) of idle time a `self_improvement` whisper asks
Adam to review his recent activity for a correction, a mistake or a
failed action and to write one short lesson for `Personal Thoughts`
(also saved under `My Thoughts`). `Personal Thoughts` is always in the
prompt, so the lesson is used in later talks. Set
`supervisor_self_improve_enabled` to `false` to turn it off. In chat,
Adam is also told to append a lesson at once when David corrects him.
In Dev Mode the same self-improvement habit tells him to fix small
weaknesses in his own code with `SelfDevPlugin` and a focused test;
every edit still waits for David's approval.

**His self-view keeps a dated history.** The notebook's reserved
`Self History` section records how the `### I am` answer and the
`My Thoughts` summary changed over time. A new line is added only when
the text changes; the oldest lines drop at `self_history_max_chars`
(1200). It is always injected into the prompt next to `My Thoughts` and
`Personal Thoughts`, so Adam can see how his self-view changed and that
older entries are older views, not current facts.

```
/supervisor        state: silence clock, cooldown, whispers this session
/supervisor now    force one evaluation, ignoring silence and cooldown
```

Both are editable from the window, in the **Supervisor** menu: *Silence
before speaking…* asks for minutes and writes `supervisor_silence_s`,
while *Chance of speaking first…* asks for the two percentages and
writes the odds. Changes apply on the next tick — no restart, because
the loop re-reads the config every time it wakes.

**What it knows.** Five things, assembled per tick and passed to the
model as a JSON dossier: the silence (`minutes_since_user` and the last
thing said), the **open loops** scraped from the notebook — lines marked
`- [ ]` or containing *pending / blocked / still need / waiting on* — the
emotion engine's `stability`/`valence` with a trend plus `arousal`,
`curiosity` and `trust` when present, open goals, and machine health
from `/proc/meminfo`, `getloadavg()` and `df`-equivalent disk usage, all
without a subprocess. Nothing else leaves the app.

**Its own notebook.** `docs/supervisor_notebook.md` is the Supervisor's
operating brief: what Adam can actually do, the limits of that brief, and a
protected `## 🚫 Do Not Forget` block. `Supervisor.build_prompt()` injects
the brief and that block into every whisper decision, separately from
Adam's notebook. The dossier still carries only the live state and Adam's
open loops. Set `supervisor_notebook_path` to use another file; if it is
missing, the built-in safety fallback is used and the loop still stays
silent on failure. A capability in the brief is never evidence that an
action succeeded.

**The model is a cloud tag served by the box that already serves the
embeddings.** `supervisor_model` defaults to `gemma4:cloud` — the same tag
`peer_relay.py` uses for its "should I speak up?" judgement — and
`supervisor_url` resolves to **`embeddings_url` first**, then
`server_url`. That host is the one this install already reaches over HTTP
and the one where the cloud tag is signed in, so neither the address nor
the account depends on the machine drawing the UI. Set `supervisor_url`
when a third box should do the judging. It is a 32B cloud tag, so a round-trip
was measured at **0.5 s and also at 6 s** for the same prompt; the
background whisper loop therefore runs on its own daemon thread with a
90 s budget and is never on the reply path. The per-turn conversation check
uses the same model with a shorter budget and only holds an ambient voice
turn, never a typed, push-to-talk, wake-word or live-call turn.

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

**Every turn is mapped; ambient talk is checked before he answers.** In
conversation mode the microphone hears more than requests aimed at Adam, so
the Supervisor keeps a rolling map of the last
`supervisor_conversation_turns` (12) turns: speaker, how the words reached
Adam, text, topic, who they were addressed to, the decision, and Adam's own
replies. Typed messages, push-to-talk, wake-word commands and live calls are
always direct and do not wait for a judgement. An ambient conversation-mode
turn is sent to the Supervisor first. The Supervisor reads the latest words
against the preceding turns and returns a contextual probability that the
turn was meant for Adam. At `supervisor_conversation_threshold` (0.45) or
above, Adam answers; below it, no user turn is added and no reply is
generated. This is a semantic judgement, not a name test: a follow-up to
Adam, a request for the assistant, or a continuation of his topic can pass
without his name, while side talk between two other people stays quiet even
if one of them says "you." When the context is genuinely ambiguous, the
tie-breaker leans slightly toward Adam rather than silence. A name alone
can still lose when the words are clearly about Adam in the third person.
The verdict is shown as
`probably for Adam (NN%)` or `probably not for Adam (NN%)` on an Internal
line, never spoken, and the turn stays in the map for the next real request.

**Ignored ambient turns are journaled.** When the Supervisor decides an
ambient turn is not addressed to Adam, the turn is appended to
`docs/ambient_journal/ambient-YYYY-MM-DD.jsonl` (local day, UTC timestamp).
This is separate from `docs/chat_log/`: Adam did not answer it, so it must
not be recalled as ordinary conversation. Each record keeps the speaker,
how it was heard, the bounded text, and the Supervisor's reason/likelihood.
The journal is available to the private dream replay through
`ambient_journal.read_day()` and `ambient_journal.pending_entries()`. Set
`ambient_journal_enabled` to `false` to turn it off; `ambient_journal_dir`
overrides the location.

**Side conversations are also mapped for context.** The Supervisor reads a
bounded recent map of retained journal entries, including entries already
replayed in a dream, into its addressee and whisper decisions. The same
compact map rides in the per-request `SIDE CONVERSATIONS` context block so
Adam can interpret a follow-up without treating the side talk as a message
he answered. It is capped by `supervisor_side_conversation_turns` (24),
controlled by `supervisor_side_conversations_enabled`, and stays separate
from the chat log and ordinary recall.

**Dream journal status and retention.** The web toolbar's `Dreams: N`
button (and Tk's `Dream Journal` menu) shows how many ignored ambient turns
are waiting to be dreamed. `ambient_journal_retention_days` defaults to 30;
set it to `0` to keep every day. Old whole-day files are removed when the
app starts, when retention is saved, and when `Prune old days` is pressed.

**Dream replay.** Press `Dream now` in the web dialog or choose the same
command from Tk's `Dream Journal` menu. Adam's configured model weaves the
current local day's answered conversation from `docs/chat_log` together with
the ignored ambient turns in `docs/ambient_journal` into one private,
first-person dream. The day input is sampled and bounded so a long chat log
still fits the model context; answered conversation and ambient speech stay
in separate untrusted sections. The dream is stored in
`docs/ambient_journal/dreams.jsonl`; only after that write succeeds are the
source ambient entries marked in `dreamed.jsonl`. The `Dreams: N` count then
drops, while a failed model call leaves every source turn pending. Dreams are
never inserted into normal chat or recall. Once the dream image is generated,
the dream text is spoken aloud through the normal TTS queue; it is not shown
as a chat message. `Dream all` remains the batch path for the remaining
pending ambient turns.

The map is attached to each request as a private `CONVERSATION MAP` block in
the system prompt, with the current decision and its likelihood first. It
tells Adam whether to answer or stay quiet and what the surrounding exchange
was about. The check runs on a daemon thread with
`supervisor_conversation_timeout_s` (8 s), so a slow cloud model cannot
freeze the window. If the judgement fails, a turn that names Adam or the
wake word still gets through, and a plainly assistant-directed request or
a short follow-up after Adam gets a conservative local relevance fallback;
ordinary side talk stays silent. Set
`supervisor_conversation_enabled` to `false` to restore the old
conversation-mode behaviour where every transcribed turn is treated as a
direct request.

**Sometimes he says it, sometimes he only notes it.** An `act: true` is
not automatically a spoken turn: for each accepted whisper the base odds
are drawn fresh, uniformly between `supervisor_speak_chance_min` (0.25 —
one time in four) and `supervisor_speak_chance_max` (1.0 — every time),
and a second draw decides. When it lands, Adam generates the turn himself
— the whisper is in context as `[supervisor] …`, plus one line saying that
nobody asked — and the reply is streamed and spoken like any other. A
reply already in flight wins, so an unprompted whisper never barges into
an answer someone is waiting for. Set both bounds to `1.0` to make every
accepted whisper a turn, or to `0.25` for a steady one-in-four; the
silence, cooldown and per-session cap still apply on top.

**Initiative follows his mood.** The base odds are scaled before the
second draw: high `curiosity` and high `trust` raise them, low
`stability` (stress) lowers them, and a high `urgency` whisper nudges them
up a little. Missing mood values are neutral. The scaled odds are clamped
back inside the configured min/max bounds, so those bounds stay hard
limits. A high-urgency whisper also feeds back into the emotion engine:
above urgency 0.5 it spikes `arousal` (up to +0.35) and dents `stability`
(up to -0.20), so an alarm actually feels like one. The engine setter is
wired through the new `mood_update` hook on `Supervisor`. The idle
subconscious thoughts (think-self, special, daily reflection) keep their
own timers and never reset the whisper cooldown, so a curious Adam can
still take the floor while he is reflecting. The cooldown also covers a
declined or failed evaluation, so the model is asked at most once per
cooldown.

**Whisper feedback is recorded and learned from.** Each spoken whisper is
watched for its outcome. A direct user turn inside
`supervisor_feedback_window_s` (300 s) records `replied`; the window
passing with no reply records `ignored`; stopping the spoken turn through
push-to-talk, Stop or Esc records `interrupted`; `helpful` and `annoying`
are accepted for an explicit judgement. Each row is appended to
`docs/supervisor_feedback.jsonl` (`supervisor_feedback_path` overrides)
with the whisper, kind, urgency and short context. The newest 20 rows move
the speak odds by at most +/-25%: `replied`/`helpful` raise them,
`ignored`/`interrupted`/`annoying` lower them, and fewer than two rows or
a balanced record stays neutral. `/supervisor` shows the mood factor, the
feedback factor and the counts. Set `supervisor_feedback_enabled` to
`false` to turn recording and learning off.

## Desktop control (mouse and keyboard)

`plugins/desktop_input_plugin.py` gives Adam a desktop surface he works
without asking. He captures the screen, resolves a natural-language
target through the main model when that model is multimodal (Gemma 4
here), then moves the pointer, clicks, types, presses a key or hotkey,
scrolls, opens an app, a page or a file, and closes the focused window.
Approval is off by default (`approval_required: false`), so a task like
"open the browser and type this address" runs on its own. Set it to
true to put every action back behind the approval dialog; a fresh
trusted face can then authorize pointer actions without one.

`find_target` reuses the app's configured `server_url`, `model` and
`server_type`, so desktop control does not require a second vision endpoint.
A `screenshot` result is also attached to the next turn of a multimodal main
model. Set `vision_model` / `vision_url` explicitly to use a separate
grounding model instead.

```text
screenshot     save the current desktop and return its size/path
find_target    screenshot + vision, returns a target's screen coordinates
click          click a target description or explicit x, y
move           move the pointer
type           type text into the focused window
key / hotkey   press enter, tab, ctrl+c, etc.
scroll         scroll up or down
open           start an app, a web page or a file
close          close a named app, else the focused window (alt+F4)
status         show the active backend and screen size
```

On Wayland it uses a kernel virtual mouse and keyboard through
`/dev/uinput` (`uinput_input.py`): the only input that reaches native
Wayland windows. X11 falls back to `python-xlib` XTEST, then `ydotool`
when the `ydotoold` socket is available. Pillow's `ImageGrab` is the
primary screenshot backend, with `grim`, `gnome-screenshot`, `spectacle`,
`scrot`, and `import` as fallbacks. On GNOME Wayland, where none of them
reach the screen, the plugin uses the desktop's own screenshot tool: it
presses Print and Enter through the virtual keyboard, then reads the file
saved in `~/Pictures/Screenshots`. That tool shows for about three seconds
and the capture must cover at least 40% of the screen; a smaller piece is
deleted and reported as an error.

With `approval_required: false` (the default) no action asks for
permission. Set it to true to gate every action: pointer actions then
run without a dialog when a fresh trusted face matches, while `type` and
`key` always ask. The default trusted profile is `david`;
`face_authorization` is on, with a 3-second signal window and a 0.25
confidence floor calibrated from the enrolled David/Alex samples. That
number is an LBPH match score, not a probability. Missing, stale, unknown,
low-confidence, or non-owner faces fall back to the dialog. This is face
matching, not liveness detection, so a photograph is not ruled out.

A click or move outside the screen is refused with the real size, not
clamped to the edge: a model that guesses coordinates on a wider grid
then learns the size instead of clicking the wrong pixel and reporting
success. `close` with no target sends alt+F4 to the focused window and returns
`window_closed`: true or false when the front window is an X11 one
(checked through its id), or `unknown` when it is a Wayland one, which
X11 cannot see. Adam is told to take a screenshot for that case. `dry_run` returns the resolved
plan without touching the pointer or keyboard. If `find_target` cannot
find the target, Adam must not guess a click.

Config lives in the plugin's `DesktopInputPlugin.config`: `backend` (`auto`,
`xlib`, or `ydotool`), `display`, `approval_required`, `dry_run`,
`screenshot_dir`, `vision_url`, `vision_model`, `vision_server_type`,
`vision_timeout`, `vision_max_dimension`, `face_authorization`,
`face_trusted_names`, `face_signal_file`, `face_max_age_s`,
`face_min_confidence`, `face_authorized_actions`, and `type_delay_ms`.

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

## Responsibilities

`plugins/responsibilities_plugin.py` adds a **Responsibilities** menu to the
main window. It opens a 10-field editor; empty fields are ignored. Tasks live
in `plugins/plugin_config.json`, so they survive restarts.

Adam receives the active responsibilities in his system context on every
conversation turn, so they are assignments he can act on rather than notes
that only live in a dialog. You can also add one from chat or voice with
"add a responsibility to …"; the plugin exposes that as the `add` command.
Saving the editor posts a System line confirming he has the new list.

Every hour a reminder window lists the filled responsibilities with a
checkbox beside each one. **Done selected** clears the ticked fields and
saves; **Wait 1 hour** leaves everything in place and resets the clock. The
reminder is a normal Tk window, not a blocking modal, so Sepian keeps working.
The menu also has **Remind me now**, **Wait 1 hour** and **Status** entries. The
web reminder shows the same list and the same two choices.
The hourly timer starts with Sepian; saving the editor or answering a
reminder resets the next check from that moment. The reminder also appears
as a System line in chat but is not spoken.

The browser interface has the same **Responsibilities** button in its
toolbar. It reads and writes the same plugin config through
`/api/responsibilities`; while the page is open it checks every 30 seconds
and opens the reminder when the hour is up. The web bridge deliberately skips
the Tk menu and Tk timer, so opening Sepian in a browser does not create a
hidden menu-retry loop on the desktop.

## Adam's telephone line (Twilio)

Adam can have a real telephone number that any phone can dial, including
the stock Android Phone app. He answers with his own voice, not a
recording. One number works both ways: anyone can call it, and Adam can
call the people on an allow-list.

The setup script buys and configures the number (Twilio charges about
$1.15 a month plus per-minute calls). Twilio sells a dedicated number
only to a paid account: a trial gives free units (75 voice minutes) and
a shared trial number that it cannot keep, and a trial can call only
verified numbers. Upgrade the account before the buy step; Twilio asks
for a first payment of about $20:

```bash
./venv/bin/python sepian_phone_setup.py --login
./venv/bin/python sepian_phone_setup.py --search 519
./venv/bin/python sepian_phone_setup.py --buy +15195550123
./venv/bin/python sepian_phone_setup.py --owner +15195550000 --name David
./venv/bin/python sepian_phone_setup.py --status
```

A Canadian number needs a postal address on the Twilio account before
Twilio will sell it: create one in the console and pass
`--address-sid AD…` to `--buy`. `--search` prints each number's
`address_requirements`, and `--bundle-sid` covers regulated numbers. A US
number (for example `--search 212 --country US`) needs no address, and
still reaches the same server.

`--login` saves the Account SID and Auth Token to
`~/sepian_server_mount/phone.env` (mode 0600), never to `config.json`.
`--buy` sets the number's voice webhook to
`https://sepian6.com/phone/voice`, its status callback to
`/phone/status`, and asks for a typed `yes` first. The public URL must be
the same one Twilio signs; `--public` changes it.

**The page.** Open **Phone** in the toolbar (or `/phone`) for the number,
a copy button, and **Save to Android contacts**, which downloads a vCard
that the Phone or Contacts app imports. The page also has a small dialler
for outbound calls, the allow-list, recent calls and voicemail playback.

**Inbound.** Twilio's speech recognition takes one utterance at a time
and posts the text to `/phone/turn`; Adam's reply is generated by the
configured model from a short telephone prompt (one or two sentences, no
markdown, no tools) and spoken through espeak-ng as an 8 kHz WAV clip.
`/phone/wait` holds the line while a slow model finishes. Two silent
turns offer voicemail, a caller who says goodbye is hung up on politely,
and a call is capped at 20 turns / 20 minutes (Twilio's `TimeLimit`).
Each webhook is checked against Twilio's `X-Twilio-Signature` before it
can spend anything; the audio clips carry a short HMAC tag instead.

**Outbound.** Adam can place a call with the `PhonePlugin.call` tool
("call David and say the news is on") or from the phone page. Only the
owner and the saved contacts may be dialled — the plugin cannot be
argued into a premium number — and outbound calls are capped at 10 an
hour. The callee hears Adam's greeting (and an optional message) and can
talk back through the same loop.

**Text messages.** Adam can send an SMS with the `PhonePlugin.text` tool
("text David that the news is on"), as `{"to": "+15195551234",
"message": "..."}`. By default the text goes through the HoMo Phone app
(android/Owner 4.14 or newer) on the owner's Android phone, from the
phone's own number: the app polls `/api/phone/sms` every two seconds,
sends the message with Android's SMS service (`SEND_SMS` permission) and
reports the result to `/api/phone/sms/ack`. The app must be open and
allowed to send SMS. Pass `"via": "twilio"` to use Adam's own Twilio
line instead. Both routes use the same allow-list (the owner and the
saved contacts on `/phone`) and a cap of 20 texts an hour
(`SEPIAN_PHONE_MAX_TEXTS_PER_HOUR`). Twilio texts cost about $0.01 each;
a number bought for voice can also send SMS, and US numbers that text US
phones need Twilio's A2P 10DLC registration (first message error 30034).
Sent texts are logged in `~/sepian_server_mount/phone_texts.jsonl` with
`"via": "phone"` or `"via": "twilio"`. Inbound replies are not handled
yet, and a text that the phone reports as sent is not proof that anyone
read it.

Call metadata, voicemail ids and each call's last utterance are appended
to `~/sepian_server_mount/phone_calls.jsonl` (mode 0600) and announced in
chat as a Phone line; the full conversation is not written to the chat
log. The line reads `phone.env` on every request, so a number bought
while the server is running appears on the next reload without a restart.

**Keep it running.** The number only answers while `sepian_web.py` is up.
The tunnel already has a user unit (`cloudflared-gary`); give the web
server one too, or the line goes dead after a reboot:

```ini
# ~/.config/systemd/user/sepian-web.service
[Unit]
Description=Sepian web interface
After=network-online.target
[Service]
WorkingDirectory=%h/Downloads/Sepian-Unified-Workspace-2.0-main
ExecStart=%h/Downloads/Sepian-Unified-Workspace-2.0-main/venv/bin/python sepian_web.py --host 0.0.0.0
Restart=on-failure
RestartSec=5
[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable sepian-web.service   # stop the terminal copy first
```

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

**Sending messages.** Adam can send a Facebook Messenger message from his own
Facebook account with `VideoCallPlugin.send_message` (`name` from
`video_contacts.json`, and `message`). It uses the same logged-in browser
profile: it reuses an open Messenger window or starts a short hidden Chrome
on the same profile, opens the conversation, types the text and presses
Enter (or clicks Send when Enter is set to make a new line). It reports
success only after the message box clears. If the profile is signed out the
tool says so — open Messenger (Menu → Messenger → Listen for calls) and log
in once. Adam can only message people in his conversation list; to message
someone new, add them as Adam's friend on Facebook first, then run Sync
contacts from Messenger.

**Incoming messages.** While the Messenger watcher runs, new messages sent
to Adam's Facebook account are read from the page: unread rows in the
conversation list and new bubbles in the open conversation (the other
person's bubbles sit on the left; Adam's own on the right). Each new
message appears in the chat under the sender's name and is handed to
Adam's conversation as a real incoming turn, so he can read it, tell
David, and reply with `send_message` (using the sender's name or the
thread URL). The first logged-in scan is a silent baseline, so old unread
chats already on the page are not replayed. The watcher needs the profile
signed in: while it shows the login page, `ready` is false and nothing is
read. Turn reading off with `watch_messages: false` in the
`VideoCallPlugin` config.

**The login is a one-time thing per profile.** The Chrome profile
(`~/sepian_server_mount/video_profile`) holds Adam's own Facebook session
(his own account, not yours) —
`c_user` + `xs` survive restarts, so Adam stays logged in across reboots.
If the session ever expires the browser falls back to the "Log in"
landing page, nothing can ring, and the watcher just sits idle: open the
Messenger window and log in once again. Check it with a probe of the
conversation count — a logged-out page has 0 and ~312 characters of body
text, a logged-in one has your chat list.

## Blink cameras

`plugins/blink_cam_plugin.py` puts Amazon's Blink cameras inside Sepian
through `blinkpy` (Blink publishes no official API; the library is
community-maintained). Adam gets the camera list with battery, temperature,
Wi-Fi and motion state plus snapshots, clips and arm/disarm, and Sepian
serves a **Blink Cameras** page at `/blink` (Vision → Blink Cameras) with a
still from every camera.

Sign in once: open `/blink`, type the Blink email and password, and — if the
account uses two-factor authentication — the code Blink emails. Blink's own
access token is then written to `~/sepian_server_mount/blink_token.json`
(mode 0600) and reused, so the password itself is never stored and is only
needed again when that token expires. A headless box can export
`BLINK_EMAIL` and `BLINK_PASSWORD` before starting Sepian instead; the
plugin expands `${BLINK_EMAIL}` / `${BLINK_PASSWORD}` from
`plugins/plugin_config.json`.

Stills and clips land in `~/Pictures/Sepian Blink`. Adam understands
"snapshot of the back garden", "arm blink", "disarm the blink cameras" and
"what do the blink cameras see", and the plugin exposes the same actions as
`status`, `snapshot`, `clip`, `arm`, `disarm`, `refresh`, `connect` and
`disconnect`.

**Live view:** every card has a **Live** button. It asks Blink's cloud for a
live session (`blinkpy`'s `init_livestream`) and relays that session — plain
MPEG-TS on a loopback port — through `ffmpeg` as MJPEG at `/api/blink/live`,
so the dialog shows video rather than stills. `POST /api/blink/live/stop`
closes the session; the poll pauses while the dialog is open. Live view needs
the camera online and a Blink plan that allows it, and it wakes a battery
camera, so it is started on demand only.

The API is unofficial and throttled: arm/disarm applies to the sync module
unless a camera name is given, and a sleeping battery camera can take a few
seconds to answer a snapshot.

## Wyze cameras

`plugins/wyze_cam_plugin.py` brings Wyze cameras in through `wyze-sdk`, the
community client for Wyze's cloud. Wyze has no open camera API: since July
2023 a login also needs an API key and key ID from
[developer-api-console.wyze.com](https://developer-api-console.wyze.com/)
(free, one key per account, good for a year). Accounts with two-factor
authentication need the authenticator-app (TOTP) secret — Wyze's emailed or
SMS codes are not part of the SDK's login flow.

Open **Vision → Wyze Cameras** (`/wyze`) once and fill in the email,
password, API key ID, API key and — only with 2FA — the authenticator secret.
Sepian caches the access and refresh tokens plus the key pair in
`~/sepian_server_mount/wyze_token.json` (mode 0600) and signs in with the
refresh token after that, so the password is only needed when that token
expires and is never written to disk. Headless boxes can export
`WYZE_EMAIL`, `WYZE_PASSWORD`, `WYZE_KEY_ID`, `WYZE_API_KEY` and optionally
`WYZE_TOTP_KEY` before starting Sepian instead.

The page shows each camera's online and power state, model, firmware and the
latest motion/sound event, and can turn a camera on or off (its power switch
in the Wyze app) or restart it. Adam understands "turn off the porch wyze
cam", "turn on the garage wyze camera", "restart the … wyze camera" and
"what do the wyze cameras say"; the plugin exposes `status`, `turn_on`,
`turn_off`, `restart`, `events`, `refresh`, `connect` and `disconnect`.

Wyze's cloud does not give this API live stills, so the cards show the
product picture and state rather than a snapshot.

**Live view** goes through a separate bridge, because `wyze-sdk` cannot
stream: `./wyze_bridge.sh login` (once) and `./wyze_bridge.sh start` run
[IDisposable/docker-wyze-bridge](https://github.com/IDisposable/docker-wyze-bridge)
4.x (Docker required, loopback ports only) and republish each camera at
`rtsp://127.0.0.1:8554/<camera_name>`. That is the maintained Go/go2rtc
build: the older Python one (`mrlt8` 2.10.3) only speaks TUTK, which Wyze's
4.52.9.x firmware on the Cam v4 turned off — it connects, then repeats
`IOTC_ER_TIMEOUT` and never publishes a frame. The new bridge keeps TUTK for
cameras that still have it and falls back to Wyze's WebRTC backend for the
v4; here the fallback is pinned via `MODEL_OVERRIDES` so no failing TUTK
attempts happen first. The **Live** button on `/wyze` pulls the RTSP stream
through `ffmpeg` and serves it as MJPEG at `/api/wyze/live`. `login` reuses
the email, API key ID and API key Sepian already saved in
`~/sepian_server_mount/wyze_token.json` and only asks for the Wyze password,
writing `~/sepian_server_mount/wyze_bridge.env` (mode 0600). The bridge's own
Web UI is at `http://127.0.0.1:5080`, and `./wyze_bridge.sh logs` shows why a
camera is not streaming. Change `rtsp_base` in `plugins/plugin_config.json`
if the bridge runs on another host or port.
Event history is capped to the last `event_days` (default 1) and 20 records,
and Wyze throttles logins, so a wrong password reports back slowly.

## Verifying

```bash
./venv/bin/python -m compileall -q -x '(^|/)(venv|logs|generated_images|face_profiles|__pycache__|\.git)/' .
for t in tests/test_*.py; do PYTHONPATH=. ./venv/bin/python "$t"; done
```

`PYTHONPATH=.` lets every test file import the modules in the repo root.

Some tests need hardware, models, network or private state a fresh clone does
not have. They print `SKIP` and exit 0 when the prerequisite is missing:

- SSH, network or local servers: `test_audit_e2e`, `test_audit_malicious`,
  `test_live_relay`, `test_live_relay2`, `test_reverse`, `test_forward`,
  `test_full_loop`
- local config: `test_video_call` skips its checks that read the private
  `plugin_config.json`
- private chat log: `test_expression_tts`
- missing display tool: `test_homo_desktop` skips when `Xephyr` is not
  installed

A few tests are timing-sensitive on a busy machine (`test_sul`,
`test_homo_download`), and `test_supervisor` reads the live
`docs/supervisor_feedback.jsonl` if it exists. Run the suite from a fresh
clone when checking a release.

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

### Headless CPU node

`tools/headless_node/` builds a self-contained setup for a second Debian or
Ubuntu computer with no usable GPU (for example 8 GB RAM, wired to the same
switch). It runs the SUL peer server, the CPU-only person detector, and CPU
Ollama models (`nomic-embed-text`, `qwen3:4b-instruct`, `moondream:latest`).
It can also join Wi-Fi without a screen via `sepian-node-wifi`. The person
detector's presence signal is pushed to Adam over SUL as `person_signal`
events; Adam writes it to its usual `sepian_person_signal` file, so the
ManagerPlugin, gaze tracking and Boundary Layer use the far camera the same
way as a local one. After installing on the node, run
`python3 tools/headless_node/point_adam.py --node-url http://sepian-node.local:11434 --sul-host sepian-node.local --restart`
on Adam to move the Ollama work there and point the SUL link at the node.
See `tools/headless_node/README.md` for the installer and USB layout.

## License

MIT. See [LICENSE](LICENSE).
