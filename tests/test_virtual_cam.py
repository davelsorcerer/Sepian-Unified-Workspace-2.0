"""Tests for the virtual-camera broadcast feature (VirtualCamPlugin).

Covers the pure helpers (ffmpeg argv builder, wpctl/pactl parsers, the
status description), the command surface with a fake app, and the
sepianai.py wiring (app-close teardown of the plugin).
"""
import json
import os
import sys
import threading

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail and not cond:
        print(f"        {detail}")


import plugins.virtual_cam_plugin as vcp
from plugins.virtual_cam_plugin import (
    VirtualCamPlugin, ffmpeg_feed_argv, parse_wpctl_id,
    parse_wpctl_section_default, parse_pactl_modules, is_our_module,
    our_audio_modules, count_our_loopbacks, parse_sink_inputs,
    sinks_present, describe_status, INSTALL_STEPS, LOOP_DEV, CARD_LABEL,
    TTS_SINK, MIC_SINK, TTS_PLAYERS, find_aloop_io)

HAS_DEV = os.path.exists(LOOP_DEV)

# ---------------- ffmpeg feeder argv ----------------
argv = ffmpeg_feed_argv(418, 297, 400, 450)
check("x11grab input with crop offset",
      f"{':1'}+418,297" in argv[argv.index("-i") + 1])
check("input sized to the head canvas",
      "400x450" in argv[argv.index("-video_size") + 1])
check("capture framerate set", "-framerate" in argv and "15" in argv)
i_v4l2 = argv.index("v4l2")
check("writes v4l2 to the loopback device",
      argv[-1] == LOOP_DEV and argv[i_v4l2 - 1] == "-f"
      and argv[argv.index("-f") + 1] == "x11grab")
vf = argv[argv.index("-vf") + 1]
check("aspect-fit + letterbox (no squish)",
      "force_original_aspect_ratio=decrease" in vf and "pad=" in vf)
check("yuv420p for device compatibility", "format=yuv420p" in vf)
check("output 640x480", "640x480" in argv)
argv2 = ffmpeg_feed_argv(0, 0, 100, 100, device="/tmp/out.y4m",
                         disp=":0", fps=10, fmt="y4m")
check("file-format mode for tests",
      argv2[-1] == "/tmp/out.y4m" and "v4l2" not in argv2
      and ":0+0,0" in argv2[argv2.index("-i") + 1])
check("tiny rects clamped", ffmpeg_feed_argv(0, 0, 0, 0)[
      argv_feed_i := ffmpeg_feed_argv(0, 0, 0, 0).index("-video_size") + 1]
      == "2x2")

# ---------------- wpctl parsing ----------------
WPCTL = """Video
 ├─ Devices:
 │      53. HD Pro Webcam C920                  [v4l2]
 │      54. HD Pro Webcam C920                  [v4l2]
 ├─ Sinks:
 │
 ├─ Sources:
 │  *   73. HD Pro Webcam C920 (V4L2)
 │      91. Adam Virtual Camera
 ├─ Filters:
 │
 └─ Streams:

Audio
 ├─ Devices:
"""
check("find node id by label",
      parse_wpctl_id(WPCTL, "Adam Virtual Camera") == 91)
check("label match is case-insensitive",
      parse_wpctl_id(WPCTL, "adam virtual camera") == 91)
check("no match -> None", parse_wpctl_id(WPCTL, "Nope Cam") is None)
check("empty needle -> None", parse_wpctl_id(WPCTL, "") is None)
check("section default is the starred node",
      parse_wpctl_section_default(WPCTL, "Video") == 73)
check("section default ignores other sections",
      parse_wpctl_section_default(WPCTL, "Audio") is None)
WPCTL2 = WPCTL.replace(" │  *   73. HD Pro Webcam C920 (V4L2)\n", "")
check("no star -> None", parse_wpctl_section_default(WPCTL2, "Video")
      is None)

# ---------------- pactl module parsing ----------------
MODS = (f"7\tmodule-null-sink\tsink_name={TTS_SINK} "
        f"sink_properties=device.description=Adam_TTS\t0\n"
        f"8\tmodule-null-sink\tsink_name={MIC_SINK}\t0\n"
        "9\tmodule-loopback\tsource=adam_tts.monitor "
        "sink=adam_mic latency_msec=40\t1\n"
        "10\tmodule-loopback\tsource=adam_tts.monitor "
        "sink=alsa_output.pci-0000_03_00.1.hdmi-stereo\t1\n"
        "11\tmodule-alsa-card\tindex=0\t0\n")
mods = parse_pactl_modules(MODS)
check("module rows parsed", len(mods) == 5 and mods[0]["id"] == 7)
check("our null sinks detected",
      our_audio_modules(MODS) == [7, 8, 9, 10])
check("foreign modules ignored", 11 not in our_audio_modules(MODS))
check("is_our_module on loopback", is_our_module(mods[2]))
check("is_our_module on foreign card module", not is_our_module(mods[4]))
check("loopback counter", count_our_loopbacks(MODS) == 2)
check("empty text -> nothing", our_audio_modules("") == []
      and count_our_loopbacks("") == 0)

# ---------------- sink-input parsing (the mover's eyes) ----------------
SI = """Sink Input #74
        Driver: protocol-native.c
        Sink: alsa_output.pci-0000_03_00.1.hdmi-stereo
        Properties:
                application.name = "paplay"
                application.process.binary = "paplay"
                media.name = "audio.wav"
Sink Input #75
        Driver: protocol-native.c
        Sink: alsa_output.pci-0000_03_00.1.hdmi-stereo
        Properties:
                application.name = "google-chrome"
Sink Input #76
        Driver: protocol-native.c
        Sink: alsa_output.pci-0000_00_1b.0.analog-stereo
        Properties:
                application.name = "ffplay"
"""
sis = parse_sink_inputs(SI)
check("all sink-inputs parsed", len(sis) == 3)
check("paplay entry carries id/sink/name",
      sis[0] == {"id": 74,
                 "sink": "alsa_output.pci-0000_03_00.1.hdmi-stereo",
                 "name": "paplay"})
tts = [s for s in sis if s["name"] in TTS_PLAYERS]
check("mover would move paplay+ffplay but not chrome",
      [s["id"] for s in tts] == [74, 76])
check("paplay/ffplay/aplay are known TTS players",
      {"paplay", "ffplay", "aplay"} <= TTS_PLAYERS)
check("empty text -> []", parse_sink_inputs("") == [])

# ---------------- sinks_present ----------------
sp = sinks_present(f"1\t{MIC_SINK}\tmodule-null-sink\t1\n"
                   f"2\talsa_output.x\tmodule-alsa-card\t0\n")
check("mic sink detected, tts missing",
      sp[MIC_SINK] is True and sp[TTS_SINK] is False)

# ---------------- status description ----------------
st = describe_status({"device": False, "feeder": False, "audio": {},
                      "cam_default": False})
check("status reports not-ready without module",
      st["ready"] is False and st["video"]["module_loaded"] is False)
check("status ships the exact sudo fix",
      st["install_once"] == INSTALL_STEPS
      and "v4l2loopback-dkms" in st["next_step"]
      and "sudo" in st["next_step"])
st = describe_status({"device": True, "feeder": False,
                      "audio": {"tts": True, "mic": True, "loopbacks": 2,
                                "mover": True,
                                "caller": {"device": True,
                                           "loopback": True}},
                      "cam_default": False})
check("next step after module = start camera",
      st["next_step"].startswith("run start_avatar_camera"))
st = describe_status({"device": True, "feeder": True,
                      "audio": {"tts": False, "mic": False, "loopbacks": 0,
                                "mover": False},
                      "cam_default": False})
check("camera on but no audio -> start audio",
      "start_virtual_audio" in st["next_step"])
st = describe_status({"device": True, "feeder": True,
                      "audio": {"tts": True, "mic": True, "loopbacks": 2,
                                "mover": True,
                                "caller": {"device": True,
                                           "loopback": True}},
                      "cam_default": False})
check("all up but PipeWire default is the real cam -> still READY "
      "(PipeWire never makes the loopback default; Chrome is patched)",
      st["ready"] is True
      and "re-points getUserMedia" in st["next_step"])
st = describe_status({"device": True, "feeder": True,
                      "audio": {"tts": True, "mic": True, "loopbacks": 2,
                                "mover": True,
                                "caller": {"device": True,
                                           "loopback": True}},
                      "cam_default": True})
check("fully ready", st["ready"] is True
      and "Facebook sees Adam" in st["next_step"])
st = describe_status({"device": True, "feeder": True,
                      "audio": {"tts": True, "mic": True, "loopbacks": 1,
                                "mover": True},
                      "cam_default": True})
check("one loopback is not enough (echo safety)",
      st["ready"] is False and "start_virtual_audio" in st["next_step"])

# The caller hears Adam acoustically (TTS -> TV -> the regular mic), so
# the snd-aloop card is optional: its absence must NOT block answering.
st = describe_status({"device": True, "feeder": True,
                      "audio": {"tts": True, "mic": True, "loopbacks": 2,
                                "mover": True,
                                "caller": {"device": False,
                                           "loopback": False}},
                      "cam_default": True})
check("no snd-aloop card is still READY (caller hears Adam via the TV)",
      st["ready"] is True
      and st["audio"]["caller_device"] is False)
st = describe_status({"device": True, "feeder": True,
                      "audio": {"tts": True, "mic": True, "loopbacks": 2,
                                "mover": True,
                                "caller": {"device": True,
                                           "loopback": False}},
                      "cam_default": True})
check("status still reports the caller device for diagnostics",
      st["audio"]["caller_device"] is True
      and st["audio"]["caller_loopback"] is False)
check("the snd-aloop load step ships in the status",
      "snd-aloop" in st["install_once_audio"]
      and 'card_label="Adam Voice"' in st["install_once_audio"])
check("aloop io discovery finds both directions",
      find_aloop_io(
          "87\tLoopback Analog Stereo\tPipeWire\tfloat32le 2ch\tIDLE\n",
          "84\tLoopback Analog Stereo\tPipeWire\tfloat32le 2ch\tIDLE\n")
      == {"sink": "Loopback Analog Stereo", "source": "Loopback Analog Stereo"})
check("aloop io discovery ignores monitor sources",
      find_aloop_io("", "99\tLoopback Analog Stereo.monitor\tPipeWire\t"
                         "float32le 2ch\tIDLE\n")["source"] is None)
check("aloop io discovery returns None when the module is absent",
      find_aloop_io("", "") == {"sink": None, "source": None})

# ---------------- plugin surface ----------------
pl = VirtualCamPlugin()
check("five commands registered",
      pl.get_commands() == ["virtual_cam_status", "start_avatar_camera",
                            "stop_avatar_camera", "start_virtual_audio",
                            "stop_virtual_audio"])
check("plugin has set_app binding", callable(getattr(pl, "set_app", None)))
check("unknown command refused",
      pl.execute("nope", {}).get("ok") is False)
# The avatar no longer lives on the app's Tk canvas — that rect had to be
# read through the Tk thread, so a missing app meant failure. It lives on
# the private Xvfb display at a FIXED origin, so no geometry is needed at
# all. Assert that at source level rather than by starting the real
# pipeline: this test must stay hermetic (no Xvfb, no ffmpeg, no
# /dev/video10 contention with a running app).
_vcam_src = open(vcp.__file__, encoding="utf8").read()
check("start cam defaults the capture rect to the private display origin",
      "geo = (0, 0, HEAD_W, HEAD_H)" in _vcam_src)
check("start cam no longer requires the app's Tk canvas geometry",
      "_after_result(self._canvas_geometry)" not in _vcam_src)
check("the feeder is brought up before the private display is used",
      _vcam_src.find("self._ensure_head_display() or self._ensure_head_renderer()")
      < _vcam_src.find("geo = (0, 0, HEAD_W, HEAD_H)"))


class MirrorHead:
    def __init__(self):
        self.state = "SPEAKING"
        self._tts_text_lock = threading.Lock()
        self._tts_text = "A longer spoken response"
        self._lip_sync_active = True
        self._lip_sync_duration = 12.0
        self._viseme_start = 1234.5


mirror = VirtualCamPlugin()
mirror.set_app(type("App", (), {"head": MirrorHead()})())
mirrored = mirror._read_head_state()
check("camera head mirror preserves the actual lip-sync duration",
      mirrored.get("lipsync", {}).get("duration") == 12.0,
      str(mirrored.get("lipsync")))

if not HAS_DEV:
    r = pl.execute("start_avatar_camera", {})
    check("start cam without device fails cleanly + explains sudo",
          r.get("ok") is False and "v4l2loopback" in json.dumps(r)
          and "install_once" in r)


class FakeApp:
    def __init__(self):
        self.scheduled = []

    def _after(self, ms, fn, *a):
        self.scheduled.append((ms, fn, a))

    def _display(self, *a):
        pass

    def _after_result(self, fn):
        return fn()


fake = FakeApp()
pl.set_app(fake)
r = pl.execute("virtual_cam_status", {})
check("status runs with a bound app", r.get("ok") is True
      and "next_step" in r)
r = pl.execute("stop_avatar_camera", {})
check("stop camera with nothing running is safe",
      r.get("ok") is True and r.get("stopped") is False)

# --- stop_virtual_audio must be SAFE ON A LIVE BOX ---------------------
# This used to call the real `pactl`. _cmd_stop_audio deliberately sweeps
# up modules "left by a previous app run", so with the app actually
# running it found the LIVE adam_tts/adam_mic loopbacks and unloaded them
# -- tearing down the running app's call audio just to satisfy a test.
# Observed for real: a live app lost its audio mid-session. Stub _run so
# the sweep sees an empty, quiet system and unloads nothing.
_real_run = pl._run
pl._run = lambda argv, **kw: type("P", (), {"stdout": "", "returncode": 0,
                                            "stderr": b""})()
try:
    r = pl.execute("stop_virtual_audio", {})
finally:
    pl._run = _real_run
check("stop audio with nothing loaded is safe",
      r.get("ok") is True and r.get("unloaded") == 0,
      f"got {r}")
check("...and it never shells out to the real pactl",
      pl._run is _real_run)
# shutdown() delegates to _cmd_stop_audio(), so it needs the same shield.
pl._run = lambda argv, **kw: type("P", (), {"stdout": "", "returncode": 0,
                                            "stderr": b""})()
try:
    check("shutdown is safe headless", pl.shutdown() is True)
finally:
    pl._run = _real_run
check("default config exposes device/fps/size and keeps the system mic",
      set(pl.get_default_config()) == {"device", "fps", "size",
                                       "set_default_mic"}
      and pl.get_default_config()["set_default_mic"] is False)
check("default device is /dev/video10",
      pl.get_default_config()["device"] == LOOP_DEV)

# ---------------- sepianai wiring ----------------
src = "".join(open(_p, encoding="utf-8").read()
              for _p in [os.path.join(BASE, _n) for _n in ("sepian_text.py", "sepian_llm.py", "sepian_env.py", "sepian_defaults.py", "sepian_audio.py", "sepian_tts.py", "sepian_head.py", "sepian_cli.py", "sepian_app_ui.py", "sepian_app_llm.py", "sepian_app_console.py", "sepian_app_core.py", "sepian_app_approval.py", "sepian_app_voice.py", "sepianai.py")])
check("_on_close tears down the virtual cam too",
      "VirtualCamPlugin" in src[src.find("def _on_close"):][:3000]
      and "vc.shutdown()" in src)
check("video plugin teardown still present",
      "VideoCallPlugin" in src)
check("plugin file auto-loads (matches *_plugin.py)",
      os.path.exists(os.path.join(BASE, "plugins",
                                  "virtual_cam_plugin.py")))

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
