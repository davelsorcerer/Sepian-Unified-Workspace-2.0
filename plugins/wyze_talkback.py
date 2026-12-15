#!/usr/bin/env python3
"""Send one spoken phrase to a Wyze camera speaker through the local bridge.

Why this does not open its own WebRTC session
---------------------------------------------
Wyze's mars signaling proxy will answer a second KVS offer, and DTLS will even
connect, but the camera never sends RTP/RTCP to that peer.  Its media stays
bound to the first viewer (the bridge's go2rtc).  A second aiortc session is
therefore silent in both directions no matter what the SDP offers.

So talkback uses the session that already works.  The bridge's go2rtc is built
with one small change: the Wyze KVS client offers its audio m-line as
``sendrecv`` instead of ``recvonly``.  The camera accepts that (PCMU/8000) and
go2rtc exposes both halves of the line: the camera mic keeps flowing to normal
viewers, and the spare send half is a speaker backchannel.

go2rtc's "stream to camera" API then plays a local file into that backchannel::

    POST /api/streams?dst=<camera>&src=ffmpeg:/media/wyze_audio/<file>#audio=pcmu#input=file

The bridge mounts ``~/sepian_server_mount/wyze_audio`` at
``/media/wyze_audio`` read-only, which is how the container sees the file.

The module prints one JSON object on stdout and diagnostics on stderr.  The
signaling URL, TURN credentials and camera UID/ENR are never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_CONTAINER = "sepian-wyze-bridge"
DEFAULT_VOICE = "en-GB-RyanNeural"
DEFAULT_API = "http://127.0.0.1:1984"
CONTAINER_AUDIO_DIR = "/media/wyze_audio"
HOST_AUDIO_DIR = Path.home() / "sepian_server_mount" / "wyze_audio"


class TalkbackError(RuntimeError):
    """A user-facing talkback failure."""


# ---------------------------------------------------------------------------
# Speech
# ---------------------------------------------------------------------------

async def synthesize(text: str, voice: str, directory: Path) -> tuple[Path, str]:
    """Make speech with edge-tts, falling back to espeak-ng."""
    mp3 = directory / "speech.mp3"
    try:
        import edge_tts  # type: ignore

        communicate = edge_tts.Communicate(text, voice)
        await asyncio.wait_for(communicate.save(str(mp3)), timeout=15)
        if mp3.exists() and mp3.stat().st_size > 500:
            return mp3, "edge-tts"
    except Exception as exc:
        print(f"edge-tts unavailable ({exc}); using espeak-ng", file=sys.stderr)

    wav = directory / "speech.wav"
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if not espeak:
        raise TalkbackError("No speech synthesizer is available (edge-tts failed and espeak-ng is missing).")
    try:
        subprocess.run(
            [espeak, "-v", "en-gb", "-s", "165", "-w", str(wav), text],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=12,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise TalkbackError(f"The speech synthesizer failed: {exc}") from exc
    if not wav.exists() or wav.stat().st_size < 500:
        raise TalkbackError("The speech synthesizer produced no audio.")
    return wav, "espeak-ng"


def apply_gain(path: Path, percent: int, directory: Path) -> Path:
    """Scale the synthesized speech before it goes to the camera.

    Adam's volume control lives here because Wyze Cam v4's own speaker
    volume is fixed by firmware.  The camera's codec is PCMU/8000, so the
    output is already mono 16 kHz; go2rtc's ffmpeg source downsamples it.
    """
    percent = max(0, min(200, int(percent)))
    if percent == 100:
        return path
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise TalkbackError(
            "ffmpeg is needed to change Adam's speech volume. Install it with: "
            "sudo apt-get install -y ffmpeg")
    target = directory / "speech-volume.wav"
    gain = percent / 100.0
    filters = f"volume={gain:.3f}"
    if gain > 1:
        filters += ",alimiter=limit=0.95"
    last_error = ""
    for chain in (filters, f"volume={gain:.3f}"):
        try:
            subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                 "-y", "-i", str(path), "-filter:a", chain,
                 "-ar", "16000", "-ac", "1", str(target)],
                check=True, capture_output=True, timeout=20)
            break
        except (OSError, subprocess.SubprocessError) as exc:
            detail = getattr(exc, "stderr", b"") or b""
            message = detail.decode("utf-8", "replace").strip()
            last_error = message or str(exc)
    else:
        raise TalkbackError(f"Could not set the speech volume: {last_error}")
    if not target.exists() or target.stat().st_size < 500:
        raise TalkbackError("The volume-adjusted speech file was empty.")
    return target


def audio_seconds(path: Path, text: str) -> float:
    """Best-effort duration so the speaker is not cut off mid-word."""
    try:
        import av  # type: ignore

        with av.open(str(path)) as container:
            if container.duration:
                return max(0.5, float(container.duration) / 1_000_000.0)
    except Exception:
        pass
    return max(1.5, len(text) / 13.0)


# ---------------------------------------------------------------------------
# go2rtc API
# ---------------------------------------------------------------------------

def api_call(url: str, method: str = "GET", timeout: float = 10.0) -> dict:
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace").strip()
        if len(detail) > 300:
            detail = detail[:300] + "..."
        raise TalkbackError(detail or f"go2rtc returned HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise TalkbackError(
            "The camera bridge's go2rtc is not answering on 127.0.0.1:1984. "
            "Check ./wyze_bridge.sh status.") from exc
    if not raw.strip():
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise TalkbackError("go2rtc returned an unreadable response.") from exc


def stream_state(api: str, stream: str) -> dict:
    data = api_call(f"{api}/api/streams?" + urllib.parse.urlencode({"src": stream}))
    # GET with ?src= returns the stream object itself; GET without it returns
    # a map of every stream. Accept either shape.
    if isinstance(data, dict) and ("producers" in data or "consumers" in data):
        state = data
    elif isinstance(data, dict):
        state = data.get(stream)
    else:
        state = None
    if not isinstance(state, dict):
        raise TalkbackError(
            f"The bridge has no camera stream called {stream!r}. "
            "Check that the camera is discovered in the Wyze bridge.")
    return state


def media_totals(media: dict, key: str) -> tuple[int, int]:
    packets = 0
    octets = 0
    for item in media.get(key) or []:
        if not isinstance(item, dict):
            continue
        packets = max(packets, int(item.get("packets") or 0))
        octets = max(octets, int(item.get("bytes") or 0))
    return packets, octets


def _exec_producer(state: dict) -> dict | None:
    for producer in state.get("producers") or []:
        if not isinstance(producer, dict):
            continue
        if str(producer.get("source") or "").startswith("exec:ffmpeg"):
            return producer
    return None


def verify_mount(container: str) -> None:
    """Fail early if the bridge cannot see the shared audio folder."""
    docker = shutil.which("docker")
    if not docker or not container:
        return
    try:
        result = subprocess.run(
            [docker, "exec", container, "test", "-r", CONTAINER_AUDIO_DIR],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return
    if result.returncode != 0:
        raise TalkbackError(
            "The Wyze bridge does not mount the speech folder. "
            "Run ./wyze_bridge.sh start to recreate it.")


def play(api: str, stream: str, container_path: str, duration: float,
         timeout: float) -> dict:
    """Ask go2rtc to play one file into the camera's speaker backchannel."""
    source = f"ffmpeg:{container_path}#audio=pcmu#input=file"
    play_url = f"{api}/api/streams?" + urllib.parse.urlencode(
        {"dst": stream, "src": source})
    stop_url = f"{api}/api/streams?" + urllib.parse.urlencode(
        {"dst": stream, "src": ""})

    stream_state(api, stream)
    try:
        api_call(play_url, method="POST", timeout=max(10.0, min(timeout, 30.0)))
    except TalkbackError as exc:
        if "can't find consumer" in str(exc).lower():
            raise TalkbackError(
                "The bridge's go2rtc has no camera-speaker backchannel. "
                "Reinstall the talkback build with tools/build_wyze_go2rtc.sh, "
                "then restart the bridge.") from exc
        raise
    started = time.monotonic()
    deadline = started + max(duration + 4.0, min(timeout, 60.0))
    seen_exec = False
    gone_since: float | None = None
    packets = octets = 0
    camera_packets = camera_bytes = 0
    camera_returns_audio = False

    try:
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                state = stream_state(api, stream)
            except TalkbackError:
                break
            producer = _exec_producer(state)
            if producer is not None:
                seen_exec = True
                gone_since = None
                got = media_totals(producer, "receivers")
                packets = max(packets, got[0])
                octets = max(octets, got[1])
            elif seen_exec:
                # Keep watching briefly: the talkback connection is torn down
                # just after the file ends, and its counters are the proof
                # that the camera mic was coming back during playback.
                gone_since = gone_since or time.monotonic()
                if time.monotonic() - gone_since >= 1.0:
                    break
            for consumer in state.get("consumers") or []:
                if not isinstance(consumer, dict):
                    continue
                medias = [str(m) for m in consumer.get("medias") or []]
                if not any(m.startswith("audio, sendonly") for m in medias):
                    continue
                camera_returns_audio = camera_returns_audio or any(
                    m.startswith("audio, recvonly") for m in medias)
                sent = media_totals(consumer, "senders")
                packets = max(packets, sent[0])
                octets = max(octets, sent[1])
                # The receivers also carry video; only count the mic audio.
                for item in consumer.get("receivers") or []:
                    codec = item.get("codec") or {}
                    if codec.get("codec_type") == "audio":
                        camera_packets = max(camera_packets, int(item.get("packets") or 0))
                        camera_bytes = max(camera_bytes, int(item.get("bytes") or 0))
    finally:
        try:
            api_call(stop_url, method="POST", timeout=10)
        except TalkbackError:
            pass

    if not seen_exec and packets <= 0:
        raise TalkbackError(
            "go2rtc accepted the speech file but never started playing it.")
    return {
        "packets": packets,
        "bytes": octets,
        "seconds": round(time.monotonic() - started, 2),
        "camera_audio": camera_returns_audio,
        "camera_packets": camera_packets,
        "camera_bytes": camera_bytes,
    }


async def run(args: argparse.Namespace) -> dict:
    text = " ".join(str(args.text or "").split())
    if not text:
        raise TalkbackError("What should Adam say?")
    if len(text) > 500:
        raise TalkbackError("Keep the spoken phrase under 500 characters.")
    if not args.camera:
        raise TalkbackError("No camera stream was selected.")

    audio_dir = Path(os.environ.get("WYZE_AUDIO_DIR") or HOST_AUDIO_DIR)
    try:
        audio_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TalkbackError(f"Could not open the shared speech folder: {exc}") from exc
    verify_mount(args.container)

    work = Path(tempfile.mkdtemp(prefix=".speak-", dir=str(audio_dir)))
    try:
        audio_path, engine = await synthesize(text, args.voice, work)
        audio_path = apply_gain(audio_path, args.volume, work)
        duration = min(audio_seconds(audio_path, text), max(1.0, args.max_seconds))
        container_path = f"{CONTAINER_AUDIO_DIR}/{work.name}/{audio_path.name}"
        stats = play(args.api, args.camera, container_path, duration,
                     max(8.0, args.timeout))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    return {
        "ok": True,
        "camera": args.camera,
        "engine": engine,
        "via": "go2rtc",
        "packets": stats["packets"],
        "bytes": stats["bytes"],
        "seconds": stats["seconds"],
        "camera_audio": stats["camera_audio"],
        "camera_packets": stats["camera_packets"],
        "camera_bytes": stats["camera_bytes"],
        "text": text,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Speak through a Wyze camera speaker.")
    parser.add_argument("--text", required=True, help="phrase to speak")
    parser.add_argument("--camera", required=True, help="bridge stream slug, e.g. garage_cam")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help="edge-tts voice")
    parser.add_argument("--volume", type=int, default=100,
                        help="speech level, 0-200 percent")
    parser.add_argument("--container", default=DEFAULT_CONTAINER, help="Wyze bridge container")
    parser.add_argument("--api", default=os.environ.get("WYZE_GO2RTC_API", DEFAULT_API),
                        help="go2rtc API base URL")
    parser.add_argument("--timeout", type=float, default=25.0,
                        help="cap on waiting for playback to finish")
    parser.add_argument("--max-seconds", type=float, default=30.0,
                        help="cap on spoken audio duration")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.ERROR, stream=sys.stderr)
    for noisy in ("websockets", "edge_tts"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    args = build_parser().parse_args(argv)
    try:
        result = asyncio.run(run(args))
    except TalkbackError as exc:
        result = {"ok": False, "error": str(exc)}
    except Exception as exc:  # keep a traceback out of Adam's tool result
        if os.environ.get("WYZE_TALKBACK_DEBUG"):
            import traceback
            traceback.print_exc(file=sys.stderr)
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
