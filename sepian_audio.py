"""Audio hardware probing: microphone enumeration, tool detection
and audio file duration.
"""

import re
import shutil
import subprocess

def _safe_enumerate_microphones() -> list[str]:
    """Enumerate microphone devices using pactl/arecord instead of PyAudio to avoid segfaults."""
    names = ["default"]
    # Try pactl first (PipeWire/PulseAudio)
    try:
        result = subprocess.run(
            ["pactl", "list", "short", "sources"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0:
            for line in result.stdout.strip().split("\n"):
                parts = line.split("\t")
                if len(parts) >= 2:
                    name = parts[1]
                    # Filter for input sources (not monitors)
                    if ".monitor" not in name:
                        names.append(name)
    except Exception:
        pass

    # Fallback to arecord (ALSA)
    if len(names) == 1:
        try:
            result = subprocess.run(
                ["arecord", "-l"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if result.returncode == 0:
                for line in result.stdout.strip().split("\n"):
                    # Parse lines like: "card 0: C920 [HD Pro Webcam C920], device 0: USB Audio [USB Audio]"
                    if line.strip().startswith("card"):
                        # Extract card name
                        import re
                        m = re.search(r"card \d+: ([^[]+)", line)
                        if m:
                            card_name = m.group(1).strip().rstrip(",")
                            names.append(card_name)
        except Exception:
            pass

    return names

def detect_audio_tools():
    tools = {}
    for name in ["paplay", "aplay", "ffplay", "play", "mpg123", "cvlc", "pico2wave", "arecord", "parec", "sox", "ffmpeg", "ffprobe"]:
        path = shutil.which(name)
        tools[name] = path
    return {k: v for k, v in tools.items() if v}

_audio_tools = detect_audio_tools()

def list_input_devices():
    if "arecord" not in _audio_tools:
        return []
    try:
        result = subprocess.run(["arecord", "-l"], capture_output=True, text=True, timeout=5)
        lines = result.stdout.splitlines()
        devices = []
        for line in lines:
            m = re.search(r"card\s+(\d+):\s+([^\s]+)\s+\[([^\]]+)\].*device\s+(\d+):", line)
            if m:
                card_num, card_id, card_name, dev_num = m.groups()
                devices.append((f"hw:{card_num},{dev_num}", f"{card_name}: {line.strip()}"))
        return devices
    except Exception as e:
        print(f"[Sepian] list_input_devices: {e}")
        return []

def get_audio_duration(audio_file):
    try:
        if "ffprobe" in _audio_tools:
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", audio_file],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0 and result.stdout.strip():
                return float(result.stdout.strip())
    except Exception:
        pass
    try:
        import mutagen
        audio = mutagen.File(audio_file)
        if audio and audio.info:
            return audio.info.length
    except Exception:
        pass
    return None
