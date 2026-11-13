#!/usr/bin/env python3
"""Enroll a known speaker or manage Adam's local voice profiles.

Examples:
    ./venv/bin/python voice_enroll.py --name David --record 3
    ./venv/bin/python voice_enroll.py --name David --wav sample1.wav --wav sample2.wav
    ./venv/bin/python voice_enroll.py --list
    ./venv/bin/python voice_enroll.py --remove David
"""

import argparse
import subprocess
import tempfile
import time
from pathlib import Path

from sepian_cli import _cli_load_config
from sepian_speaker import SpeakerIdentifier


def _record(path, seconds, device):
    cmd = [
        "arecord", "-D", device or "default", "-f", "S16_LE",
        "-r", "16000", "-c", "1", "-q", "-d", str(seconds), str(path),
    ]
    subprocess.run(cmd, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", help="person to enroll")
    parser.add_argument("--wav", action="append", default=[],
                        help="existing 16 kHz mono WAV; repeat for multiple clips")
    parser.add_argument("--record", type=int, default=0,
                        help="record N new clips from the microphone (default 3 "
                             "when no --wav is supplied)")
    parser.add_argument("--seconds", type=int, default=6,
                        help="seconds per recorded clip (default 6)")
    parser.add_argument("--device", default="",
                        help="ALSA capture device; defaults to config mic_device")
    parser.add_argument("--replace", action="store_true",
                        help="replace an existing profile instead of averaging")
    parser.add_argument("--list", action="store_true",
                        help="list enrolled profiles")
    parser.add_argument("--remove", metavar="NAME",
                        help="remove an enrolled profile")
    args = parser.parse_args()

    cfg = _cli_load_config()
    sid = SpeakerIdentifier(cfg)

    if args.list:
        profiles = sid.list_profiles()
        if not profiles:
            print(f"No voice profiles in {sid.profile_path}")
            return
        print(f"Voice profiles in {sid.profile_path}:")
        for name, info in profiles.items():
            print(f"  {name}: {info['samples']} sample(s), updated {info['updated']}")
        return

    if args.remove:
        if sid.remove(args.remove):
            print(f"Removed voice profile: {args.remove}")
        else:
            print(f"No profile named {args.remove!r}")
        return

    if not args.name:
        parser.error("--name is required unless using --list or --remove")

    wavs = [Path(p).expanduser() for p in args.wav]
    if not wavs:
        count = args.record or 3
        device = args.device or cfg.get("mic_device") or "default"
        print(f"Recording {count} sample(s) at {args.seconds}s each from {device}.")
        print("Please speak naturally, one person only, with no music or TV.")
        time.sleep(1.0)
        tmpdir = tempfile.TemporaryDirectory(prefix="sepian-voice-")
        try:
            for i in range(count):
                path = Path(tmpdir.name) / f"sample-{i + 1}.wav"
                print(f"Recording {i + 1}/{count}... speak now.")
                _record(path, max(2, args.seconds), device)
                wavs.append(path)
            result = sid.enroll(args.name, wavs, replace=args.replace)
        finally:
            tmpdir.cleanup()
    else:
        result = sid.enroll(args.name, wavs, replace=args.replace)

    print(f"Enrolled {result['name']} with {result['samples']} sample(s).")
    print(f"Profile file: {result['path']}")


if __name__ == "__main__":
    main()
