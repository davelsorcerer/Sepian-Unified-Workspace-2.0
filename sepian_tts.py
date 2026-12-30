"""Speech: viseme mapping, the TTSManager (edge/espeak playback)
and the VoiceManager (wake word, STT, barge-in).
"""

import asyncio
import math
import numpy as np
import os
import queue
import re
import struct
import subprocess
import tempfile
import threading
import time

from difflib import SequenceMatcher
from sepian_audio import _audio_tools, get_audio_duration
from sepian_env import (    EDGE_TTS_AVAILABLE, NeuralVAD, WHISPER_AVAILABLE, edge_tts,
    load_whisper_model, whisper, whisper_fp16,
)

LETTER_TO_VISEME = {
    'a': 'AEI', 'e': 'E', 'i': 'E', 'y': 'E',
    'o': 'O', 'u': 'U',
    'f': 'F', 'v': 'F',
    'k': 'K', 'g': 'K', 'c': 'K',
    'l': 'L', 'n': 'K', 'd': 'K', 't': 'K',
    'm': 'M', 'b': 'M', 'p': 'M',
    's': 'S', 'z': 'S', 'x': 'S',
    'h': 'SH', 'w': 'U', 'r': 'R',
    'q': 'K', 'j': 'SH',
    ' ': None, '.': None, ',': None, '!': None, '?': None,
}

def _pactl_available():
    """Is `pactl` on PATH?

    Kept separate because _ensure_mic_gain runs on every start, including
    on machines with no PulseAudio at all, where the gain simply does not
    apply and a missing binary must not be reported as an error.
    """
    return any(os.path.isfile(os.path.join(d, "pactl"))
               for d in (os.environ.get("PATH") or "").split(os.pathsep) if d)


def parse_source_volume(pactl_output):
    """Percent gain of a Pulse source from `pactl get-source-volume`.

    Live input (this box, before the fix):

        Volume: front-left: 13205 /  20% / -41.74 dB, front-right: 13205 /  20% / -41.74 dB

    Returns the first channel's integer percent, or None when the shape
    is not recognized — a caller deciding whether to raise the gain must
    never act on a guess.
    """
    # Mono USB microphones report `mono:`, not `front-left:`; the old
    # pattern returned None for them, so _ensure_mic_gain silently left a
    # 34% source untouched. Accept both shapes.
    m = re.search(r"(?:front-left|mono):\s*\d+\s*/\s*(\d+)\s*%",
                  str(pactl_output or ""))
    return int(m.group(1)) if m else None


# Letter groups that make one mouth shape in speech. The scan tries the
# list in order, so longer groups ("ough") win over shorter ones ("ou").
_WORD_RULES = (
    ("ough", ("O",)), ("augh", ("O",)),
    ("tion", ("SH", "AEI", "K")), ("sion", ("SH", "AEI", "K")),
    ("igh", ("AEI",)),
    ("sh", ("SH",)), ("ch", ("SH",)), ("th", ("TH",)), ("ph", ("F",)),
    ("wh", ("U",)), ("gh", ()), ("ck", ("K",)), ("qu", ("K", "U")),
    ("ee", ("E",)), ("ea", ("E",)), ("ie", ("E",)), ("ei", ("E",)),
    ("ey", ("E",)),
    ("oo", ("U",)), ("ou", ("U",)), ("ue", ("U",)), ("ew", ("U",)),
    ("ui", ("U",)),
    ("ai", ("AEI",)), ("ay", ("AEI",)),
    ("oa", ("O",)), ("oe", ("O",)), ("ow", ("O",)), ("au", ("O",)),
    ("aw", ("O",)), ("oi", ("O",)), ("oy", ("O",)),
    ("ar", ("AEI", "R")), ("or", ("O", "R")),
    ("er", ("E", "R")), ("ir", ("E", "R")), ("ur", ("E", "R")),
)
# A held vowel is longer than a consonant closure in normal speech (~150
# words per minute). These lengths are scaled to the real audio length
# when the TTS manager reports it.
_VOWEL_MS = {"AEI": 110, "O": 105, "U": 105, "E": 95}
_CONSONANT_MS = {"F": 65, "K": 55, "L": 55, "M": 65, "S": 65,
                 "SH": 70, "TH": 70, "R": 55}
_WORD_GAP_MS = 35
_PUNCT_PAUSE_MS = {".": 300, "!": 300, "?": 300, "\u2026": 300,
                   ",": 170, ";": 170, ":": 170, "\u2014": 170,
                   "-": 60, "\n": 300, "\t": 35}
_VOWELS = "aeiouy"


def _word_visemes(word):
    """Mouth shapes for one word, the way the word is said.

    A double consonant moves the mouth once, a digraph or vowel group makes
    one held shape, and a silent final "e" is skipped. The shapes are the
    viseme keys the head art loads.
    """
    if (len(word) > 2 and word.endswith("e")
            and word[-2] not in _VOWELS and not word.endswith("le")
            and any(c in _VOWELS for c in word[:-1])):
        word = word[:-1]
    out = []
    i = 0
    prev = ""
    while i < len(word):
        ch = word[i]
        if ch == "'":
            i += 1
            continue
        if ch == prev and ch not in _VOWELS:
            i += 1
            continue
        matched = False
        for letters, shapes in _WORD_RULES:
            if word.startswith(letters, i):
                for shape in shapes:
                    out.append((shape, _VOWEL_MS.get(shape)
                                or _CONSONANT_MS.get(shape, 60)))
                prev = letters[-1]
                i += len(letters)
                matched = True
                break
        if matched:
            continue
        prev = ch
        i += 1
        if ch == "c":
            shape = "S" if (i < len(word) and word[i] in "eiy") else "K"
        elif ch == "h":
            shape = "AEI"          # a breath opens the mouth
        elif ch == "x":
            out.append(("K", 55))
            out.append(("S", 65))
            continue
        else:
            shape = LETTER_TO_VISEME.get(ch)
        if shape is None:
            continue
        out.append((shape, _VOWEL_MS.get(shape)
                    or _CONSONANT_MS.get(shape, 55)))
    # Two letters with the same shape hold one mouth move, without a
    # flicker in and out of the same frame.
    merged = []
    for shape, ms in out:
        if merged and merged[-1][0] == shape:
            merged[-1] = (shape, min(170, merged[-1][1] + ms))
        else:
            merged.append((shape, ms))
    return merged


def text_to_viseme_sequence(text, target_duration_ms=None):
    """Speech-like (viseme, ms) steps for a line of natural language.

    Words move through their sounds, not their letters: digraphs and
    vowel groups make one shape, a comma or full stop closes the mouth
    for a pause, and a word gap shows the closed mouth briefly. When
    target_duration_ms is given (the TTS clip length), the whole track
    is scaled to fit so the lips stop with the audio.
    """
    text = str(text or "").lower()
    raw_sequence = []
    word = ""

    def flush_word():
        nonlocal word
        if word:
            raw_sequence.extend(_word_visemes(word))
            word = ""

    for ch in text:
        if ch.isalpha() or ch == "'":
            word += ch
            continue
        flush_word()
        if ch in _PUNCT_PAUSE_MS:
            pause = _PUNCT_PAUSE_MS[ch]
            if raw_sequence and raw_sequence[-1][0] is None:
                raw_sequence[-1] = (None, raw_sequence[-1][1] + pause)
            else:
                raw_sequence.append((None, pause))
        elif ch.isspace():
            if raw_sequence and raw_sequence[-1][0] is not None:
                raw_sequence.append((None, _WORD_GAP_MS))
        else:
            raw_sequence.append((None, 40))
    flush_word()
    if not raw_sequence:
        return []
    if target_duration_ms is None or target_duration_ms <= 0:
        return raw_sequence
    total_raw = sum(d for _, d in raw_sequence)
    if total_raw <= 0:
        return raw_sequence
    scale = target_duration_ms / total_raw
    scaled = []
    for viseme, dur in raw_sequence:
        scaled.append((viseme, max(18, int(round(dur * scale)))))
    return scaled


def _append_timed(out, viseme, ms):
    if ms <= 0:
        return
    if out and out[-1][0] == viseme:
        if viseme is None:
            out[-1] = (None, out[-1][1] + ms)
        else:
            out[-1] = (viseme, min(170, out[-1][1] + ms))
    else:
        out.append((viseme, ms))


def visemes_from_word_boundaries(word_boundaries, target_duration_ms=None):
    """Mouth track timed to the real word offsets of a TTS clip.

    word_boundaries is [(offset_ms, duration_ms, word), ...] from the TTS
    engine. Each word's mouth shapes fill that word's real audio span, and
    the gaps between words and the leading/trailing silence close the mouth.
    Returns [] when no usable word boundary exists.
    """
    timed = []
    cursor = 0.0
    for offset_ms, duration_ms, word in word_boundaries or []:
        try:
            off = max(0.0, float(offset_ms))
            dur = max(0.0, float(duration_ms))
        except (TypeError, ValueError):
            continue
        clean = re.sub(r"[^a-z']+", "", str(word or "").lower())
        shapes = _word_visemes(clean) if clean else []
        if not shapes:
            continue
        if off > cursor + 12:
            _append_timed(timed, None, int(round(off - cursor)))
        raw_total = sum(ms for _, ms in shapes) or 1
        scale = (dur / raw_total) if dur > 0 else 1.0
        for shape, ms in shapes:
            _append_timed(timed, shape, max(15, int(round(ms * scale))))
        cursor = max(cursor, off + (dur if dur > 0 else raw_total * scale))
    if not timed:
        return []
    if target_duration_ms and target_duration_ms > 0:
        if cursor < target_duration_ms - 15:
            _append_timed(timed, None, int(round(target_duration_ms - cursor)))
        total = sum(ms for _, ms in timed)
        if total > 0 and abs(total - target_duration_ms) > 1:
            scale = float(target_duration_ms) / total
            timed = [(v, max(1, int(round(ms * scale)))) for v, ms in timed]
    return timed


class TTSManager:
    def __init__(self, voice="en-GB-RyanNeural", backend="auto", debug=True, echo_suppression=True, audio_latency_offset=0.0):
        self.voice = voice
        self.backend_pref = backend
        self.debug = debug
        self.echo_suppression = echo_suppression
        self.audio_latency_offset = float(audio_latency_offset)
        # A streamed reply arrives as many short fragments, and speech is
        # slower than text, so the queue has to hold a whole long answer.
        self.queue = queue.Queue(maxsize=60)
        self.busy = threading.Event()
        self.stop_flag = threading.Event()
        self.worker = None
        self.on_start = None
        self.on_end = None
        self._tools = _audio_tools
        self._active_backend = self._select_backend()
        print(f"[TTS] Backend: {self._active_backend}, audio_latency_offset: {self.audio_latency_offset:.3f}s", flush=True)
        # Mood-driven prosody. mood_provider returns the emotion engine's
        # dict ({stability, valence, arousal, ...}); the app does the wiring
        # so this module keeps no hard dependency on the mood stack.
        self.mood_provider = None
        self.mood_prosody = True
        self._last_prosody = None
        self.current_text = ""
        self.current_text_lock = threading.Lock()
        # Real word timings from the TTS engine, keyed by the spoken text,
        # so the mouth track can follow the audio's own word clock.
        self._boundary_lock = threading.Lock()
        self._word_boundaries = {}
        self._current_viseme_track = None
        self._speaking_listeners = []
        self._last_duration = 0.0
        # A streamed reply arrives as several fragments. A "run" is one
        # stretch of speech: it opens with the first fragment and closes once
        # the queue is empty and no more are expected, so the face and the
        # microphone switch once per reply instead of once per sentence.
        self._run_lock = threading.Lock()
        self._run_open = False
        self._parts_open = False
        self._last_part_at = 0.0
        # If a run is left open (a fragment queued after finish_parts, or an
        # exception between the last sentence and the finish), it is closed
        # anyway after this long, so the face and the mic never stay stuck.
        # The stream refreshes this clock while it is still producing, so
        # this only trips when the reply has genuinely gone quiet.
        self.part_grace_s = 30.0
        self._ready_audio = None      # (text, (path, duration)) made ahead

    def add_speaking_listener(self, listener):
        self._speaking_listeners.append(listener)

    def _fire_speaking(self, event, duration=0.0, playback_start_time=None):
        for cb in self._speaking_listeners:
            try: cb(event, duration, playback_start_time)
            except Exception as e:
                print(f"[TTS] listener error: {e}")

    def _select_backend(self):
        pref = self.backend_pref
        if pref == "paplay" and "paplay" in self._tools: return "paplay"
        if pref == "aplay" and "aplay" in self._tools: return "aplay"
        if pref == "ffplay" and "ffplay" in self._tools: return "ffplay"
        if pref == "mpg123" and "mpg123" in self._tools: return "mpg123"
        if pref == "pico2wave" and "pico2wave" in self._tools: return "pico2wave"
        for tool in ["paplay", "mpg123", "ffplay", "aplay", "play", "cvlc"]:
            if tool in self._tools: return tool
        return "fallback"

    def set_mood_provider(self, provider):
        """Wire the emotion engine in. `provider` returns the mood dict
        ({stability, valence, arousal, ...}), read once per utterance, so
        a mood that shifts mid-sentence only shapes the next reply."""
        self.mood_provider = provider

    def _mood_prosody(self):
        """edge-tts prosody for the current mood, or None for plain speech.

        Arousal sets the pace (bored -> slow, hectic -> fast) and valence
        sets the pitch (cold -> lower, warm -> higher). Low stability pulls
        both back toward neutral and drops the volume a little: a
        destabilising mood should sound less fluent and less forthright,
        not merely faster.
        """
        if not self.mood_prosody or not self.mood_provider:
            return None
        try:
            state = self.mood_provider() or {}
            arousal = max(0.0, min(1.0, float(state.get("arousal", 0.5))))
            valence = max(0.0, min(1.0, float(state.get("valence", 0.5))))
            calm = max(0.0, min(1.0, float(state.get("stability", 1.0))))
        except Exception as e:
            print(f"[TTS] mood prosody skipped: {e}", flush=True)
            return None
        swing = 0.5 + 0.5 * calm        # an unstable mood uses half the range
        rate = (arousal - 0.5) * 60.0 * swing     # -30% .. +30%
        pitch = (valence - 0.5) * 24.0 * swing    # -12Hz .. +12Hz
        volume = -10.0 * (1.0 - calm)             # 0% .. -10%
        prosody = {"rate": f"{rate:+.0f}%",
                   "pitch": f"{pitch:+.0f}Hz",
                   "volume": f"{volume:+.0f}%"}
        self._last_prosody = prosody
        return prosody

    def speak(self, text, on_start=None, on_end=None, blocking=False, part=False):
        if not text: return
        clean = re.sub(r"<tool_call>.*?</tool_call>", "", text, flags=re.DOTALL).strip()
        # A legacy expression tag is a face instruction, not words. Drop
        # the whole tag and its mood word so TTS never says them aloud.
        clean = re.sub(r"<\s*expression\b[^>]*>.*?(?:<\s*/\s*expression\s*>|$)",
                       "", clean, flags=re.DOTALL | re.IGNORECASE).strip()
        # Asterisks are never spoken: drop bold/italic marks and role-play
        # action stars before the text goes to speech.
        if "*" in clean:
            clean = re.sub(r"[ \t]{2,}", " ", clean.replace("*", ""))
            clean = re.sub(r"[ \t]+([,.!?;:])", r"\1", clean).strip()
        if not clean: return
        if part:
            # One fragment of a longer reply: keep the hooks the first
            # fragment set, and tell the worker more may still be coming so
            # it does not end the speech run between sentences.
            if on_start is not None: self.on_start = on_start
            if on_end is not None: self.on_end = on_end
            with self._run_lock:
                self._parts_open = True
                self._last_part_at = time.time()
        else:
            self.on_start = on_start
            self.on_end = on_end

        if blocking:
            self.busy.set()
            with self.current_text_lock: self.current_text = clean
            if on_start:
                try: on_start()
                except: pass
            try: self._speak_sync(clean)
            except Exception as e: print(f"[TTS] blocking error: {e}")
            with self.current_text_lock: self.current_text = ""
            self.busy.clear()
            if on_end:
                try: on_end()
                except: pass
            return

        try:
            if part:
                # Fragments of one reply: wait for the worker to drain a
                # little rather than drop the end of a sentence stream.
                self.queue.put(clean, timeout=5.0)
            else:
                self.queue.put_nowait(clean)
            # Diagnostic: distinguishes "queued but the worker never
            # drained it" from "never queued at all" when Adam goes
            # silent. qsize matters: a worker stuck in playback shows a
            # growing depth here, one reply at a time.
            print(f"[TTS] queued len={len(clean)} depth="
                  f"{self.queue.qsize()}/{self.queue.maxsize}", flush=True)
        except queue.Full:
            # This used to be a bare `pass`: a reply vanished with no
            # trace anywhere, which reads exactly as 'he didn't respond'.
            print(f"[TTS] QUEUE FULL ({self.queue.maxsize}) — DROPPED "
                  f"reply, len={len(clean)}", flush=True)
        self._ensure_worker()

    def finish_parts(self):
        """No more fragments are coming: end the run once the queue drains."""
        with self._run_lock:
            self._parts_open = False
        self._close_run_if_done()

    def note_stream_activity(self):
        """The reply stream is still producing text.

        Called for every chunk of a streamed reply. The watchdog in
        _close_run_if_done() closes a run that is left open without a
        finish_parts(); refreshing the last-activity clock here means a long
        pause between two sentences is not mistaken for the end of the
        reply.
        """
        with self._run_lock:
            if self._parts_open:
                self._last_part_at = time.time()

    def stop(self):
        self.stop_flag.set()
        try:
            while True: self.queue.get_nowait()
        except queue.Empty: pass
        with self.current_text_lock: self.current_text = ""
        # Drop audio made ahead for a reply that is now cancelled.
        with self._run_lock:
            ready, self._ready_audio = self._ready_audio, None
            self._run_open = False
            self._parts_open = False
            self.on_start = None
            self.on_end = None
        if ready and ready[1] and ready[1][0]:
            try: os.unlink(ready[1][0])
            except Exception: pass
        time.sleep(0.05)
        self.stop_flag.clear()
        self.busy.clear()
        self._fire_speaking("end", 0.0)

    def shutdown(self):
        self.stop()

    def _ensure_worker(self):
        if self.worker and self.worker.is_alive(): return
        self.stop_flag.clear()
        self.worker = threading.Thread(target=self._worker, daemon=True)
        self.worker.start()

    def _worker(self):
        while not self.stop_flag.is_set():
            try:
                text = self.queue.get(timeout=0.3)
            except queue.Empty:
                self._close_run_if_done()
                continue
            self.busy.set()
            with self.current_text_lock: self.current_text = text
            self._open_run()
            try:
                self._speak_sync(text)
            except Exception as e:
                print(f"[TTS] worker speak error: {e}")
            with self.current_text_lock: self.current_text = ""
            self.busy.clear()
            self._close_run_if_done()

    # ---- one stretch of speech -----------------------------------------
    def _run_is_open(self):
        with self._run_lock:
            return self._run_open

    def reply_in_progress(self):
        """True while a multi-fragment reply still has speech to play.

        The microphone guard asks this, so a sentence that ends while the
        next one is still being made or played does not open the mic.
        """
        with self._run_lock:
            if not self._run_open:
                return False
            return self._parts_open or self.busy.is_set() or not self.queue.empty()

    def _open_run(self):
        """Start speaking: the speaking state opens once for the whole reply."""
        with self._run_lock:
            if self._run_open:
                return
            self._run_open = True
            hook = self.on_start
        # One reply-level event, before the first sentence is even
        # synthesised: the microphone is already shut when audio begins, and
        # it stays shut through the gaps between sentences. Per-sentence
        # 'start'/'end' still fire for lip-sync timing.
        self._fire_speaking("reply_start", 0.0,
                            time.time() + self.audio_latency_offset)
        if hook:
            try: hook()
            except Exception as e: print(f"[TTS] on_start error: {e}")

    def _close_run_if_done(self):
        """End the run when nothing is playing, queued or still expected."""
        with self._run_lock:
            if not self._run_open:
                return
            if self.busy.is_set() or not self.queue.empty():
                return
            if self._parts_open:
                if time.time() - self._last_part_at < self.part_grace_s:
                    return
                print("[TTS] speech run closed without finish_parts", flush=True)
                self._parts_open = False
            self._run_open = False
            hook = self.on_end
            self.on_start = None
            self.on_end = None
        # One reply-level end, after the last sentence has finished playing:
        # the microphone and the echo buffer restart from here, not from
        # every sentence.
        self._fire_speaking("reply_end", 0.0)
        if hook:
            try: hook()
            except Exception as e: print(f"[TTS] on_end error: {e}")

    def _peek(self):
        """The next queued fragment, without taking it off the queue."""
        try:
            with self.queue.mutex:
                return self.queue.queue[0] if self.queue.queue else None
        except Exception:
            return None

    def _prefetch_next(self, wait_s=0.0):
        """Make the next fragment's audio while this one plays.

        Without this, each sentence of a streamed reply is followed by a
        synthesis pause, which sounds worse than waiting for the whole reply.
        `wait_s` lets the worker wait for a fragment that is still arriving.
        """
        nxt = self._peek()
        if nxt is None and wait_s:
            def later():
                deadline = time.time() + max(1.0, float(wait_s)) + 1.0
                while time.time() < deadline and not self.stop_flag.is_set():
                    if self._peek() is not None:
                        self._prefetch_next()
                        return
                    time.sleep(0.05)
            threading.Thread(target=later, daemon=True).start()
            return
        if not nxt:
            return
        with self._run_lock:
            if self._ready_audio and self._ready_audio[0] == nxt:
                return
        def run():
            try:
                audio = self._generate_audio(nxt)
            except Exception as e:
                print(f"[TTS] prefetch failed: {e}")
                return
            # Make sure the boundary table has this text's word timings.
            try:
                self.viseme_track(nxt, audio[1] if audio else 0.0)
            except Exception:
                pass
            if not audio or not audio[0]:
                return
            with self._run_lock:
                self._ready_audio = (nxt, audio)
        threading.Thread(target=run, daemon=True).start()

    def _take_ready(self, text):
        with self._run_lock:
            ready = self._ready_audio
            if ready and ready[0] == text:
                self._ready_audio = None
                return ready[1]
        return None

    def viseme_track(self, text, duration_seconds=0.0):
        """(viseme, ms) mouth track for one utterance.

        Uses the TTS engine's real word offsets when they were captured
        for this text, so the lips follow the audio's own word clock. Falls
        back to the text-derived track fitted to the clip length.
        """
        try:
            target_ms = (float(duration_seconds) * 1000.0
                         if duration_seconds and duration_seconds > 0
                         else None)
        except (TypeError, ValueError):
            target_ms = None
        with self._boundary_lock:
            words = list(self._word_boundaries.get(text) or [])
        if words:
            track = visemes_from_word_boundaries(words, target_ms)
            if track:
                return track
        return text_to_viseme_sequence(text, target_ms)

    def _generate_audio(self, text):
        backend = self._active_backend
        if backend == "pico2wave":
            wav_file = self._generate_wav_pico(text)
            if wav_file:
                dur = get_audio_duration(wav_file) or 0.0
                return wav_file, dur
            return None, 0.0
        mp3_file = self._generate_mp3(text)
        if not mp3_file:
            return None, 0.0
        dur = get_audio_duration(mp3_file) or 0.0
        # edge-tts hands back MP3, which paplay and aplay cannot decode.
        # Convert for those players so playback works whichever one
        # _select_backend happened to pick.
        if backend in ("aplay", "paplay", "pico2wave"):
            wav_file = self._mp3_to_wav(mp3_file)
            if wav_file:
                try: os.unlink(mp3_file)
                except: pass
                dur = get_audio_duration(wav_file) or dur
                return wav_file, dur
            return None, 0.0
        return mp3_file, dur

    def _get_play_cmd(self, audio_file):
        backend = self._active_backend
        if backend == "paplay": return ["paplay", audio_file]
        elif backend == "mpg123": return ["mpg123", "-q", audio_file]
        elif backend == "ffplay": return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", audio_file]
        elif backend == "aplay": return ["aplay", "-q", audio_file]
        elif backend == "play": return ["play", "-q", audio_file]
        elif backend == "cvlc": return ["cvlc", "--intf", "dummy", "--play-and-exit", audio_file]
        elif backend == "pico2wave": return ["aplay", "-q", audio_file]
        return ["paplay", audio_file]

    def _speak_sync(self, text):
        import time
        t0 = time.time()
        ready = self._take_ready(text)
        if ready:
            audio_file, duration = ready
        else:
            audio_file, duration = self._generate_audio(text)
        if not audio_file:
            # Silent return: the reply is dropped with nothing in any
            # log. With a backend that can fail quietly -- edge-tts did
            # exactly that while it was 403ing -- 'he didn't say
            # anything' is the only symptom it leaves behind.
            print(f"[TTS] NO AUDIO GENERATED (backend="
                  f"{self._active_backend}) for len={len(text)} — "
                  f"not speaking", flush=True)
            return
        print(f"[TTS] Audio generated in {time.time()-t0:.2f}s. File: {audio_file}", flush=True)
        try:
            self._current_viseme_track = self.viseme_track(text, duration)
        except Exception:
            self._current_viseme_track = None
        
        playback_start = time.time() + self.audio_latency_offset
        # Inside a reply run the speaking state is run-level: it opens with
        # the first sentence and closes with the last, so the microphone is
        # never handed back during the gaps between sentences. A one-off
        # utterance (a blocking test, a direct call) still brackets itself.
        print(f"[TTS] Firing 'start' event at {playback_start:.2f} (with offset {self.audio_latency_offset:.3f})", flush=True)
        self._fire_speaking("start", duration, playback_start)
        # The next sentence is usually already queued by now; make its audio
        # during this one instead of after it.
        self._prefetch_next(wait_s=duration)

        cmd = self._get_play_cmd(audio_file)
        print(f"[TTS] Launching playback subprocess: {cmd} at {time.time():.2f}", flush=True)
        self._play_subprocess(cmd)
        
        print(f"[TTS] Playback subprocess returned at {time.time():.2f}", flush=True)
        self._fire_speaking("end", duration)
        self._current_viseme_track = None
        try: os.unlink(audio_file)
        except: pass

    def stop(self):
        self.stop_flag.set()

    def _play_subprocess(self, cmd):
        try:
            self.stop_flag.clear()
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            while proc.poll() is None:
                if self.stop_flag.is_set():
                    proc.terminate()
                    print("[TTS] Playback terminated by stop_flag", flush=True)
                    break
                time.sleep(0.05)
                if self.stop_flag.is_set():
                    try: proc.terminate()
                    except: pass
                    try: proc.wait(timeout=0.5)
                    except: pass
                    break
                time.sleep(0.05)
        except Exception as e:
            print(f"[TTS] play error: {e}")

    def _generate_mp3(self, text):
        if EDGE_TTS_AVAILABLE:
            mp3_file = None
            try:
                prosody = self._mood_prosody() or {}
                if prosody and self.debug:
                    print(f"[TTS] Mood prosody: {prosody}", flush=True)

                # Microsoft's service often drops the socket before the
                # first audio chunk (close code 1006). edge-tts 7.4.x
                # detects and retries that; 4 retries cover the bursts
                # seen on en-GB-RyanNeural. The kwargs only exist in
                # 7.4.1+, so an older install still gets plain speech.
                retry = {}
                try:
                    import inspect
                    params = inspect.signature(edge_tts.Communicate).parameters
                    if "max_retries" in params:
                        retry = {"max_retries": 4, "retry_delay": 1.0}
                    if "boundary" in params:
                        retry["boundary"] = "WordBoundary"
                except Exception:
                    pass
                boundary_on = retry.get("boundary") == "WordBoundary"
                communicate = edge_tts.Communicate(text[:3000], self.voice,
                                                  **prosody, **retry)
                mp3_file = tempfile.mktemp(suffix=".mp3")
                words = []

                async def _stream():
                    with open(mp3_file, "wb") as fh:
                        async for chunk in communicate.stream():
                            kind = chunk.get("type")
                            if kind == "audio":
                                fh.write(chunk.get("data") or b"")
                            elif kind == "WordBoundary":
                                # offsets are in 100-nanosecond ticks
                                words.append((
                                    int(chunk.get("offset") or 0) / 10000.0,
                                    int(chunk.get("duration") or 0) / 10000.0,
                                    str(chunk.get("text") or "")))
                loop = asyncio.new_event_loop()
                try:
                    asyncio.set_event_loop(loop)
                    if boundary_on and hasattr(communicate, "stream"):
                        loop.run_until_complete(_stream())
                    else:
                        loop.run_until_complete(communicate.save(mp3_file))
                finally:
                    try: loop.close()
                    except: pass
                if not os.path.exists(mp3_file) or os.path.getsize(mp3_file) <= 0:
                    return None
                with self._boundary_lock:
                    if words:
                        self._word_boundaries[text] = list(words)
                        while len(self._word_boundaries) > 32:
                            self._word_boundaries.pop(
                                next(iter(self._word_boundaries)))
                    else:
                        self._word_boundaries.pop(text, None)
                return mp3_file
            except Exception as e:
                print(f"[TTS] edge-tts error: {e}", flush=True)
                if mp3_file:
                    try: os.unlink(mp3_file)
                    except Exception: pass
        # Fallback: local espeak-ng, for when edge-tts is missing or the
        # handshake fails again.
        with self._boundary_lock:
            self._word_boundaries.pop(text, None)
        return self._generate_wav_espeak(text)

    def _generate_wav_espeak(self, text):
        import shutil
        if not shutil.which("espeak-ng"): return None
        txt_file = None
        try:
            wav_file = tempfile.mktemp(suffix=".wav")
            # espeak-ng reads a UTF-8 text file with -f and has no
            # practical input-size limit that way. The old code passed the
            # text as a command-line *argument*, which forced a
            # text[:1000] cap. edge-tts spent a while 403ing here (fixed
            # by upgrading to 7.3.1, but a future handshake change would
            # put espeak back in charge), and any reply longer than a few
            # sentences was cut off mid-thought.
            with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", delete=False,
                    encoding="utf-8") as tf:
                tf.write(text)
                txt_file = tf.name
            # Synthesis costs roughly 0.3 ms/char (~1s for a 3300-char
            # reply), so scale the timeout with length instead of the old
            # flat 10s that could kill a long reply mid-generation.
            result = subprocess.run(
                ["espeak-ng", "-v", "en-gb", "-f", txt_file, "-w", wav_file],
                capture_output=True, timeout=max(30, len(text) // 100))
            if result.returncode == 0 and os.path.exists(wav_file): return wav_file
        except Exception: return None
        finally:
            if txt_file:
                try: os.unlink(txt_file)
                except: pass
        return None

    def _generate_wav_pico(self, text):
        if "pico2wave" in self._tools:
            try:
                wav_file = tempfile.mktemp(suffix=".wav")
                result = subprocess.run(["pico2wave", "-w", wav_file, "-l", "en-GB", text[:1000]],
                                        capture_output=True, timeout=10)
                if result.returncode == 0 and os.path.exists(wav_file): return wav_file
            except Exception: pass
        # Fallback: local espeak-ng
        return self._generate_wav_espeak(text)

    def _mp3_to_wav(self, mp3_file):
        if "ffmpeg" not in _audio_tools: return None
        try:
            wav_file = tempfile.mktemp(suffix=".wav")
            result = subprocess.run(["ffmpeg", "-y", "-i", mp3_file, "-ar", "16000", "-ac", "1", wav_file],
                                    capture_output=True, timeout=30)
            if result.returncode == 0 and os.path.exists(wav_file): return wav_file
        except Exception: return None

# ---------------------------------------------------------------------------
# Wake-word cue
# ---------------------------------------------------------------------------
# Notes are (frequency_hz, duration_ms). Written by hand instead of going
# through the TTS backend: the cue has to be ready in milliseconds and must
# not depend on a network call that can be slow or blocked.
_WAKE_TONES = {
    "chime": [(880, 80), (1318, 110)],
    "soft": [(660, 70), (988, 90)],
    "bright": [(1047, 70), (1568, 70), (2093, 95)],
}


def _wake_tone_seconds(style):
    notes = _WAKE_TONES.get(style) or _WAKE_TONES["chime"]
    return (sum(ms for _f, ms in notes) + 15 * len(notes)) / 1000.0


def wake_tone_wav(style="chime", volume=60):
    """Build (once, then cached) the WAV played when the name is heard."""
    style = str(style or "chime").strip().lower()
    if style not in _WAKE_TONES:
        style = "chime"
    try:
        vol = max(0, min(100, int(float(volume))))
    except (TypeError, ValueError):
        vol = 60
    path = os.path.join(tempfile.gettempdir(), f"sepian_wake_{style}_{vol}.wav")
    if os.path.exists(path) and os.path.getsize(path) > 1000:
        return path
    rate = 44100
    amp = (vol / 100.0) * 0.35
    pcm = bytearray()
    for freq, ms in _WAKE_TONES[style]:
        n = int(rate * ms / 1000.0)
        fade = max(1, int(rate * 0.008))
        for i in range(n):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i > n - fade:
                env = max(0.0, (n - i) / fade)
            pcm += struct.pack("<h", int(32767 * amp * env *
                                         math.sin(2 * math.pi * freq * i / rate)))
        pcm += b"\x00\x00" * int(rate * 0.015)
    try:
        import wave
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(bytes(pcm))
        return path
    except Exception as e:
        print(f"[VOICE] wake tone build failed: {e}", flush=True)
        return None


def play_wake_tone(style="chime", volume=60):
    """Play the wake cue and return its length in seconds (0 on failure).

    Blocking on purpose: the cue has to be finished before COMMAND_RECORD
    starts, otherwise the microphone records the chime and Whisper hands it
    back as the user's command.

    paplay/aplay/play are preferred over ffplay because ffplay needs the
    better part of a second just to open the file -- long enough that the
    first word of the command is lost while it is still starting up. The
    volume is baked into the WAV, so no player gets a volume flag.
    """
    path = wake_tone_wav(style, volume)
    if not path:
        return 0.0
    candidates = []
    if "paplay" in _audio_tools:
        candidates.append(["paplay", path])
    if "aplay" in _audio_tools:
        candidates.append(["aplay", "-q", path])
    if "play" in _audio_tools:
        candidates.append(["play", "-q", path])
    if "ffplay" in _audio_tools:
        candidates.append(["ffplay", "-nodisp", "-autoexit", "-loglevel",
                           "quiet", path])
    for cmd in candidates:
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5)
            return _wake_tone_seconds(style)
        except Exception:
            continue
    return 0.0


class VoiceManager:
    WAKE_VARIANTS = {
        "adam": ["atom", "atam", "addam", "adams", "aiden", "admin", "atm"],
        "jarvis": ["travis", "service", "jarvus", "jarves"],
        "computer": ["compter", "computor", "compute"],
    }

    WAKE_LOOP = "WAKE_LOOP"
    COMMAND_RECORD = "COMMAND_RECORD"
    ACTIVE_LISTEN = "ACTIVE_LISTEN"
    MUTED = "MUTED"

    # What a detected wake word is allowed to mean:
    #   acknowledge  - chime and stay idle; no command is recorded
    #   command      - chime, take one command, then wait for the name again
    #   conversation - chime and listen continuously (the old behaviour)
    WAKE_MODES = ("acknowledge", "command", "conversation")

    def __init__(self, config, callbacks):
        self.config = config
        self.callbacks = callbacks
        self.running = False
        self.mode = self.WAKE_LOOP
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self.whisper_model = None
        self.initialized = False
        self._sample_rate = int(config.get("sample_rate", 16000))
        self._channels = int(config.get("channels", 1))
        self._chunk = int(config.get("audio_chunk_size", 1024))
        self._mic_device = config.get("mic_device", "pulse")
        self._arecord_proc = None
        self._current_frames = []
        self._frames_lock = threading.Lock()
        self._reader_thread = None
        self._reader_stop = threading.Event()
        # A dead arecord child used to leave the wake loop running with no
        # audio at all. Track the restart delay so a missing device cannot
        # turn into a tight spawn loop.
        self._capture_restart_delay = 0.0
        self._tts_active = threading.Event()
        self._post_tts_until = 0.0
        self._playback_start_time = 0.0
        self._playback_start_time = 0.0
        self._echo_buffer_seconds = float(config.get("echo_buffer_seconds", 2.5))
        self._echo_suppression = bool(config.get("echo_suppression", True))
        self._barge_in_enabled = bool(config.get("barge_in_enabled", False))
        # Voice-side mirror of the app-level Barge Mode toggle. The app
        # pushes this on toggle; not persisted from here.
        self.barge_mode = bool(config.get("barge_mode", True))
        self._wake_check_interval = float(config.get("wake_check_interval", 1.0))
        self._phrase_time_limit_cmd = int(config.get("phrase_time_limit_cmd", 20))
        self._pause_threshold = float(config.get("pause_threshold", 2.0))
        self._energy_threshold = int(config.get("energy_threshold", 300))
        self._active_idle_start = None
        self._active_idle_timeout = 300.0
        # Last result from optional local speaker identification. It is
        # consumed by the app's _on_command handler for the current turn.
        self.last_speaker = None
        self._speaker_identifier = None
        self._speaker_id_error = ""

    # Class-level default so the flag is readable even on an instance that
    # never ran __init__ (tests build VoiceManager with __new__).
    _in_call = False

    def set_in_call(self, active):
        """Mark a live video call, so ACTIVE_LISTEN is not timed out.

        During a call the caller IS the conversation. The normal 300s
        idle timeout would drop Adam back to WAKE_LOOP partway through,
        and from then on he would demand the wake word before every
        reply — which reads exactly as 'he stopped responding'. Entering
        a call also switches to ACTIVE_LISTEN so the caller never has to
        say the wake word at all.
        """
        active = bool(active)
        self._in_call = active
        if active:
            self.set_mode(self.ACTIVE_LISTEN)
            self._active_idle_start = time.time()
        elif self.get_mode() == self.ACTIVE_LISTEN:
            self.set_mode(self.WAKE_LOOP)
            self._active_idle_start = None
        print(f"[Voice] call mode {'ON' if active else 'OFF'} -> "
              f"{self.get_mode()}", flush=True)

    def set_mode(self, mode):
        with self._lock: self.mode = mode

    def get_mode(self):
        with self._lock: return self.mode

    def _call(self, name, *args):
        cb = self.callbacks.get(name)
        if cb:
            try: cb(*args)
            except: pass

    def _dispatch_command(self, cmd_text, direct=True):
        """Ship a transcript with the speaker result captured with it.

        The app schedules ``_on_command`` on the Tk thread. Reading
        ``last_speaker`` there races the next capture, whose first action
        is to clear it; that is how a matched Alex became "speaker
        unavailable". Capture the result now and pass it by value.
        """
        if not cmd_text:
            return
        self._call("on_command", cmd_text.strip(), self.last_speaker or {},
                   bool(direct))

    def on_tts_event(self, event, duration=0.0, playback_start_time=None):
        if event in ("start", "reply_start"):
            # 'start' is per sentence, 'reply_start' once per reply. The
            # microphone guard is the same either way: shut now, and stay
            # shut until the reply is over.
            first = not self._tts_active.is_set()
            self._tts_active.set()
            with self._frames_lock: self._current_frames = []
            if first:
                self.set_mode(self.MUTED)
            self._playback_start_time = playback_start_time if playback_start_time is not None else time.time()
        elif event in ("end", "reply_end"):
            # A sentence ending mid-reply is not the reply ending. Other
            # playback paths (the AEC wrapper) still send per-utterance
            # events, and honouring those would open the microphone in the
            # gap between two sentences, where Adam hears himself.
            if event == "end":
                tts = getattr(self, "tts", None)
                if tts is not None and getattr(tts, "reply_in_progress", None):
                    try:
                        if tts.reply_in_progress():
                            return
                    except Exception:
                        pass
            self._tts_active.clear()
            if self._playback_start_time is not None:
                expected_end = self._playback_start_time + duration
            else:
                expected_end = time.time()
            # Keep the configured echo buffer after playback actually ends;
            # the playback estimate alone can expire before acoustic echo does.
            safety_margin = max(0.75, self._echo_buffer_seconds)
            self._post_tts_until = max(
                expected_end + safety_margin,
                time.time() + safety_margin,
            )
            with self._frames_lock: self._current_frames = []
            if self._in_call or self._wake_mode() == "conversation":
                # Conversation mode (and live calls) keep the 300s window:
                # every turn resets the idle timer, so follow-ups need no name.
                self.set_mode(self.ACTIVE_LISTEN)
                self._active_idle_start = time.time()
            else:
                # Command/acknowledge are one turn only. Parking in
                # ACTIVE_LISTEN after each reply transcribed the room for
                # five minutes no matter what wake_mode said.
                self.set_mode(self.WAKE_LOOP)
                self._active_idle_start = None
                self._call("on_status",
                           f"Say '{self.config.get('wake_word', 'adam')}'...")
    def initialize_hardware(self):
        # Two independent subsystems: microphone capture (arecord) and
        # offline speech recognition (Whisper). They used to be coupled,
        # which meant a Whisper load failure (e.g. PyTorch/CUDA mismatch,
        # missing model weights, or no GPU) took the entire voice path
        # down. Decoupled: the mic initializes if arecord works; Whisper
        # is best-effort and its failure is surfaced as a status message,
        # not a fatal init error.
        if "arecord" not in _audio_tools:
            return False, "arecord not found (install alsa-utils)"

        # --- 1. Test the microphone hardware ---
        try:
            test_proc = subprocess.Popen(
                ["arecord", "-D", self._mic_device, "-f", "S16_LE", "-r", str(self._sample_rate),
                 "-c", str(self._channels), "-d", "1", "-q", "/tmp/sepiantest.wav"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            test_proc.wait(timeout=3)
            if test_proc.returncode != 0:
                err = test_proc.stderr.read().decode("utf-8", errors="replace").strip()
                return False, f"Microphone test failed (device={self._mic_device}): {err}"
        except Exception as e:
            return False, f"Microphone test failed: {e}"

        # --- 1b. Capture gain: a deaf mic passes the test above --------
        # The hardware test only checks arecord's EXIT CODE, so a source
        # turned almost all the way down still reports "Microphone ready".
        # Nothing in this app ever sets the gain, so it drifts with the
        # desktop mixer — and when it drifts DOWN the failure is silent:
        # the wake loop gates on RMS and simply never fires, so Adam stops
        # answering without a single error anywhere. Measured live: the
        # C920 had fallen to 20% (-41.7 dB) and a 3s capture came back at
        # peak=4, pure digital silence, while the mic test returned ok.
        self._ensure_mic_gain()

        # --- 2. Best-effort Whisper load (do NOT abort mic init on failure) ---
        whisper_msg = "loaded"
        if (
            os.environ.get("SEPIAN_DISABLE_WHISPER") != "1"
            and WHISPER_AVAILABLE
            and whisper is not None
        ):
            model_name = self.config.get("whisper_model", "tiny")
            self._call("on_status", f"Loading whisper '{model_name}'...")
            try:
                whisper_device = self.config.get("whisper_device", "auto")
                self.whisper_model, whisper_device = load_whisper_model(
                    model_name, whisper_device)
                whisper_msg = f"loaded '{model_name}' on {whisper_device}"
            except Exception as e:
                # Log loudly so the user knows why wake-word / STT is disabled.
                print(f"[Voice] Whisper load failed; mic will work but wake-word "
                      f"detection is disabled: {e}", flush=True)
                self.whisper_model = None
                whisper_msg = f"disabled ({type(e).__name__}: {str(e)[:80]})"
        else:
            whisper_msg = "not installed (optional)"
            self.whisper_model = None

        self.vad = NeuralVAD(sample_rate=self._sample_rate, threshold=0.3)
        self.initialized = True
        # Report the VAD's REAL state. It used to claim "VAD active"
        # unconditionally, which sent diagnosis down the wrong path:
        # without onnxruntime the model is never loaded and is_speech()
        # answers False to everything.
        vad_msg = ("VAD active"
                   if getattr(self.vad, "model", None) is not None
                   else "VAD off (no onnxruntime; RMS gate)")
        msg = (f"Microphone ready (device={self._mic_device}; "
               f"whisper {whisper_msg}; {vad_msg})")
        return True, msg

    def _ensure_mic_gain(self):
        """Raise the Pulse default source's gain if it has drifted low.

        Runtime-only by design: it is applied to the live audio server on
        every start and never written to config, so the desktop mixer
        stays authoritative and nothing persists across a reboot.

        A gain of 0 in config disables this entirely (for a user who wants
        to drive the level from their own mixer).
        """
        want = float(self.config.get("mic_gain", 75) or 0)
        if want <= 0:
            return None
        if not _pactl_available():
            return None
        try:
            src = subprocess.run(
                ["pactl", "get-default-source"],
                capture_output=True, text=True, timeout=4).stdout.strip()
        except Exception:
            return None
        if not src or src.startswith("@"):
            # "@DEFAULT_SOURCE@" is what pactl ECHOES back when it has no
            # server to resolve against — not a real source name.
            return None
        try:
            out = subprocess.run(
                ["pactl", "get-source-volume", src],
                capture_output=True, text=True, timeout=4).stdout
        except Exception:
            return None
        cur = parse_source_volume(out)
        if cur is None or cur >= want:
            return None          # already adequate, or unreadable: leave alone
        try:
            subprocess.run(["pactl", "set-source-volume", src, f"{want:.0f}%"],
                           capture_output=True, timeout=4)
            subprocess.run(["pactl", "set-source-mute", src, "0"],
                           capture_output=True, timeout=4)
        except Exception:
            return None
        print(f"[Voice] mic gain was {cur}% on {src}; raised to {want:.0f}% "
              f"(at {cur}% Adam is effectively deaf: the wake loop's RMS "
              f"gate never fires)", flush=True)
        return (f"mic gain was {cur}% on {src}, raised to {want:.0f}%")

    def start(self):
        if self.running: return
        if not self.initialized:
            ok, msg = self.initialize_hardware()
            if not ok:
                self._call("on_error", msg)
                return
        self.running = True
        self._stop_event.clear()
        self._reader_stop.clear()
        self._capture_restart_delay = 0.0
        self._start_recorder()
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.running = False
        self._stop_event.set()
        self._reader_stop.set()
        self._stop_recorder()

    def _start_recorder(self):
        if not self.running or self._reader_stop.is_set():
            return
        try:
            cmd = ["arecord", "-D", self._mic_device, "-f", "S16_LE", "-r", str(self._sample_rate), "-c", str(self._channels), "-q"]
            self._arecord_proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self._reader_thread = threading.Thread(target=self._read_audio, daemon=True)
            self._reader_thread.start()
        except Exception as e:
            print(f"[Voice] arecord start error: {e}")

    def _stop_recorder(self):
        proc = self._arecord_proc
        self._arecord_proc = None
        if proc:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1)
            except Exception:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass

    def _read_audio(self):
        proc = self._arecord_proc
        if proc is None or proc.stdout is None:
            return
        chunk_bytes = self._chunk * self._channels * 2
        try:
            while (not self._reader_stop.is_set()
                   and proc is self._arecord_proc
                   and proc.poll() is None):
                data = proc.stdout.read(chunk_bytes)
                if not data: break

                # A working pipe resets the backoff, so a one-off device
                # reconnect does not make the next retry unnecessarily slow.
                self._capture_restart_delay = 0.0

                # Barge-in detection: Even if muted (AI speaking), check for user speech
                if self._echo_suppression and self._is_muted():
                    if (self._barge_in_enabled and self.barge_mode
                            and self._tts_active.is_set()):
                        try:
                            samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                            # Check a few windows for speech
                            window_size = 320
                            for i in range(0, len(samples) - window_size, window_size):
                                if self.vad.is_speech(samples[i:i+window_size]):
                                    print("[Voice] Barge-in detected! Stopping TTS...", flush=True)
                                    self.tts.stop()
                                    with self._frames_lock: self._current_frames = []
                                    self._post_tts_until = time.time() + self._echo_buffer_seconds
                                    break
                        except Exception as e:
                            pass
                    continue

                with self._frames_lock:
                    self._current_frames.append(data)
                    max_frames = int(self._sample_rate / self._chunk * 30)
                    if len(self._current_frames) > max_frames:
                        self._current_frames = self._current_frames[-max_frames:]
        except Exception as e:
            print(f"[Voice] read error: {e}")
        finally:
            # arecord can exit on its own when PipeWire re-routes the default
            # source (for example while the camera initialises). Without
            # this, the wake loop keeps running and Adam is silently deaf.
            # Restart only while the listener is meant to be running; a
            # deliberate stop must not resurrect the capture process.
            if (proc is self._arecord_proc and self.running
                    and not self._reader_stop.is_set()):
                try:
                    code = proc.wait(timeout=2)
                except Exception:
                    code = proc.poll()
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                delay = min(8.0, max(1.0, self._capture_restart_delay * 2))
                self._capture_restart_delay = delay
                print(f"[Voice] arecord exited (code={code}); restarting "
                      f"in {delay:.0f}s", flush=True)
                time.sleep(delay)
                if self.running and not self._reader_stop.is_set():
                    self._start_recorder()

    def _is_muted(self):
        return self._tts_active.is_set() or time.time() < self._post_tts_until

    def _drain_frames(self):
        with self._frames_lock:
            frames = self._current_frames
            self._current_frames = []
        return list(frames)

    def _fuzzy_match(self, a, b):
        if not a or not b: return False
        if abs(len(a) - len(b)) > 2: return False
        threshold = 0.65 + (0.25 * self.config.get("wake_sensitivity", 0.5))
        return SequenceMatcher(None, a, b).ratio() >= threshold

    def _contains_wake(self, text):
        """Is the wake word anywhere in this transcript?

        Three measured defects in the old version, on a 22-line corpus it
        scored precision 0.69:
          * substring test -> "madam"/"adamant" contain "adam", so those
            sentences woke him;
          * per-word ratio -> "dam" scores 0.857 against "adam", so
            "a dam" woke him;
          * while "adum" (Whisper's usual one-letter rendering) scored
            0.75 against the 0.775 floor and was REJECTED.
        Matching is now word-boundary based, tokens of 4+ letters may be
        one edit out, shorter tokens must be exact or a listed variant,
        and a multi-word wake word ("hey adam") is matched as n-grams.
        """
        if not text:
            return False
        wake = str(self.config.get("wake_word", "adam") or "").strip().lower()
        if not wake:
            return False
        lowered = text.lower()
        # \b keeps "madam"/"adamant" out (no boundary before the "adam"
        # inside them) while still matching "Adam," and "'adam'".
        if re.search(r"\b%s\b" % re.escape(wake), lowered):
            return True
        words = re.findall(r"[a-z']+", lowered)
        if not words:
            return False
        variants = self.WAKE_VARIANTS.get(wake, [])
        # A phrase variant ("a dam", if ever listed) matches on the raw
        # text; single-word variants match per token below.
        for v in variants:
            if " " in v and re.search(r"\b%s\b" % re.escape(v), lowered):
                return True
        span = max(1, len(wake.split()))
        target = wake.replace(" ", "")
        for i in range(0, len(words) - span + 1):
            gram = " ".join(words[i:i + span])
            compact = gram.replace(" ", "")
            if gram in variants or compact == target:
                return True
            if self._wake_close(compact, target):
                return True
        return False

    def _wake_close(self, a, b):
        """Is candidate token `a` close enough to wake word `b`?

        The historical ratio test alone cannot judge short wake words: at
        the default sensitivity the floor is 0.775 and "adum"/"adam" is
        0.75, so the commonest mis-hearing was missed. One edit is
        therefore allowed for 4+ letter tokens that keep the first letter,
        3-letter tokens are rejected outright instead of matching at 0.857
        ("dam"), and "madam" is rejected because its edit is a leading
        insertion (see the rule below).
        """
        if not a or not b:
            return False
        if a == b:
            return True
        if abs(len(a) - len(b)) > 2:
            return False
        if b in a:
            # A longer word with the wake word merely BURIED in it is a
            # different word: "madam" scores 0.889 against "adam" purely
            # because it contains it, and "adamant" would too. The \b rule
            # in _contains_wake says the same thing for whole phrases.
            # Plurals/possessives that should wake him ("adams") are
            # listed in WAKE_VARIANTS, which is checked first.
            return False
        if len(b) < 4:
            # A wake word this short cannot be judged by edits; keep the
            # historical behaviour of ratio-only matching for it.
            return SequenceMatcher(None, a, b).ratio() >= self._wake_ratio_min()
        if len(a) < 4:
            return False
        # One edit is only allowed when the opening sound survives:
        # Whisper's renderings keep it ("adum", "atam", "addam", and every
        # listed variant start with "a"), whereas "madam" is literally one
        # inserted letter away from "adam" and must not wake him. Changes
        # to the initial phoneme belong in WAKE_VARIANTS, where they can
        # be listed deliberately.
        if a[0] == b[0] and self._one_edit_apart(a, b):
            return True
        return SequenceMatcher(None, a, b).ratio() >= self._wake_ratio_min()

    def _wake_ratio_min(self):
        try:
            sens = float(self.config.get("wake_sensitivity", 0.5))
        except Exception:
            sens = 0.5
        sens = max(0.0, min(1.0, sens))
        return 0.65 + 0.25 * sens

    def _one_edit_apart(self, a, b):
        """Levenshtein distance <= 1 (substitution or one insertion)."""
        if a == b:
            return True
        la, lb = len(a), len(b)
        if abs(la - lb) > 1:
            return False
        if la == lb:
            return sum(1 for x, y in zip(a, b) if x != y) <= 1
        if la > lb:
            a, b, la, lb = b, a, lb, la
        i = j = edits = 0
        while i < la and j < lb:
            if a[i] == b[j]:
                i += 1
                j += 1
            else:
                edits += 1
                j += 1
                if edits > 1:
                    return False
        return True

    def _barge_is_wake(self, text):
        """Strict wake-word test for barge-in.

        Deliberately stricter than _contains_wake. The microphone hears the
        node's own tts (AEC gives almost no suppression here), so a loose
        match lets Whisper's transcription of the assistant trigger a stop,
        or worse, be treated as a fresh user command. A real interruption
        is short and leads with the name — "Adam, stop", "hey Adam".
        """
        if not text:
            return False
        words = re.findall(r"[a-z']+", text.lower())
        if not words:
            return False
        max_words = int(self.config.get("barge_max_words", 6))
        if max_words and len(words) > max_words:
            return False
        lead = int(self.config.get("barge_wake_lead_words", 2))
        wake = str(self.config.get("wake_word", "adam") or "").strip().lower()
        if not wake:
            return False
        variants = self.WAKE_VARIANTS.get(wake, [])
        lead_words = words[:lead] if lead else words
        # Same corrected matcher as _contains_wake, but only over the
        # leading words: boundary regex first (so "madam" cannot stop
        # him), then variants and the one-edit test.
        joined = " ".join(lead_words)
        if re.search(r"\b%s\b" % re.escape(wake), joined):
            return True
        for w in lead_words:
            if w in variants or self._wake_close(w, wake):
                return True
        return False

    def _wake_window(self, frames, carry=None):
        """Merge the previous window's tail with this one, and return
        (merged, new_tail).

        The wake loop used to consume each 1s window and throw it away,
        so a name spoken across a window seam was transcribed as two
        sub-word halves and never matched. Keeping the tail means every
        utterance is seen whole at least once.
        """
        merged = list(carry or []) + list(frames)
        return merged, self._tail_frames(merged)

    def _tail_frames(self, frames, seconds=None):
        """The last `seconds` of audio from `frames` (default
        config.wake_overlap_s, 0.5s)."""
        if seconds is None:
            seconds = float(self.config.get("wake_overlap_s", 0.5) or 0.0)
        if seconds <= 0 or not frames:
            return []
        want = int(seconds * self._sample_rate) * 2 * self._channels
        tail, size = [], 0
        for f in reversed(frames):
            if size >= want:
                break
            tail.append(f)
            size += len(f)
        tail.reverse()
        return tail

    def _wake_has_speech(self, frames, rms_values=None):
        """Should this wake window be spent on Whisper?

        Two reasons this matters more than it looks. (1) Whisper tiny on
        a NON-speech window is the false-wake factory: it hallucinates,
        and the hallucination can contain the wake word — each window
        also costs roughly 5x its length in CPU on this box, which is
        what starves transcription during calls. (2) The obvious fix,
        "use the VAD", silently does not work here: onnxruntime is not
        installed, so vad.model is None, is_speech() returns False for
        EVERYTHING, and believing it would mean the wake word is never
        heard at all. No model therefore means "RMS gate", not "silence".
        """
        if not frames:
            return False
        if rms_values is None:
            rms_values = [self._calc_rms(f) for f in frames]
        if not rms_values:
            return False
        vad = getattr(self, "vad", None)
        if vad is not None and getattr(vad, "model", None) is not None:
            try:
                for f in frames:
                    samples = np.frombuffer(f, dtype=np.int16).astype(np.float32) / 32768.0
                    for i in range(0, len(samples) - 511, 512):
                        if vad.is_speech(samples[i:i + 512]):
                            return True
                return False
            except Exception:
                pass        # broken VAD must not deafen him: RMS below
        peak = max(rms_values)
        ordered = sorted(rms_values)
        level = float(ordered[len(ordered) // 2])
        floor = getattr(self, "_wake_noise_floor", None)
        if floor is None:
            floor = level
        min_gate = int(self.config.get(
            "wake_rms_threshold", max(300, self._energy_threshold // 2)))
        try:
            factor = float(self.config.get("wake_gate_factor", 1.6))
        except Exception:
            factor = 1.6
        gate = max(min_gate, int(float(floor) * factor))
        if peak >= gate:
            return True
        # Quiet window: this IS the ambient level, so let it steer the
        # gate. Only quiet windows touch the floor — speech must never
        # drag the threshold upwards and lock the wake word out.
        self._wake_noise_floor = float(floor) * 0.9 + level * 0.1
        now = time.time()
        if now - getattr(self, "_wake_gate_log_at", 0) > 60:
            self._wake_gate_log_at = now
            print(f"[VOICE] wake window skipped as noise "
                  f"(peak {peak} < gate {gate}, floor "
                  f"{self._wake_noise_floor:.0f}) — lower "
                  f"wake_gate_factor if a quiet call is missed", flush=True)
        return False

    def _wake_mode(self):
        """What detection means. Unknown values fall back to 'command'."""
        mode = str(self.config.get("wake_mode", "command") or "").strip().lower()
        return mode if mode in self.WAKE_MODES else "command"

    def _ack_wake(self):
        """Chime that the name landed, and throw away the echo it makes.

        Played BEFORE the command is recorded so it cannot be transcribed
        as speech; the frames the microphone picks up during the chime are
        drained for the same reason.
        """
        style = str(self.config.get("wake_ack_tone", "chime") or "").strip().lower()
        if style in ("off", "none", "0", "false", ""):
            return 0.0
        try:
            duration = play_wake_tone(style, self.config.get("wake_ack_volume", 60))
        except Exception as e:
            print(f"[VOICE] wake tone failed: {e}", flush=True)
            return 0.0
        print(f"[VOICE] wake cue: {style} ({duration:.2f}s)", flush=True)
        # play_wake_tone blocks until the chime is done, so anything the
        # microphone heard while it played is dropped here and can never
        # turn into the command.
        self._drain_frames()
        return duration

    def _after_wake(self):
        """Move the loop into whatever the wake mode asks for."""
        mode = self._wake_mode()
        if mode == "acknowledge":
            # Heard you, and that is all: stay in the wake loop, so the next
            # thing he reacts to is the name again rather than a command.
            self._call("on_status",
                       f"Say '{self.config.get('wake_word', 'adam')}'...")
            return mode
        if mode == "conversation":
            self._active_idle_start = time.time()
            self.set_mode(self.ACTIVE_LISTEN)
            return mode
        self.set_mode(self.COMMAND_RECORD)
        return mode

    def _frames_to_wav(self, frames):
        if not frames: return None
        wav_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                wav_path = tf.name
            import wave
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(self._channels)
                wf.setsampwidth(2)
                wf.setframerate(self._sample_rate)
                wf.writeframes(b"".join(frames))
        except Exception: return None
        return wav_path

    def identify_wav(self, wav_path):
        """Identify one WAV with the shared, lazily loaded speaker model.

        Returns None when speaker ID is disabled; otherwise the result from
        SpeakerIdentifier (which may be an unavailable/no-profile result).
        """
        if not bool(self.config.get("voice_id_enabled", True)):
            return None
        if self._speaker_identifier is None:
            from sepian_speaker import SpeakerIdentifier
            self._speaker_identifier = SpeakerIdentifier(self.config)
        return self._speaker_identifier.identify(wav_path)

    def known_speaker_names(self):
        """Return enrolled profile names without loading the model."""
        if not bool(self.config.get("voice_id_enabled", True)):
            return []
        if self._speaker_identifier is None:
            from sepian_speaker import SpeakerIdentifier
            self._speaker_identifier = SpeakerIdentifier(self.config)
        try:
            return list(self._speaker_identifier.list_profiles())
        except Exception:
            return []

    def _identify_speaker(self, frames):
        """Best-effort known-voice lookup for one captured utterance.

        This must never stop speech recognition: missing model weights,
        pyannote import errors, and an unenrolled profile store all degrade
        to no speaker label. The audio is written only long enough for the
        embedding model and deleted immediately afterwards.
        """
        self.last_speaker = None
        if not frames or not bool(self.config.get("voice_id_enabled", True)):
            return
        if sum(len(f) for f in frames) < self._sample_rate * 2 * 0.8:
            return
        try:
            wav_path = self._frames_to_wav(frames)
            if not wav_path:
                return
            try:
                result = self.identify_wav(wav_path)
            finally:
                try:
                    os.unlink(wav_path)
                except OSError:
                    pass
            if result is None:
                return
            self.last_speaker = result
            score = float(result.get("score") or 0)
            second = float(result.get("second_score") or 0)
            margin = float(result.get("margin") or 0)
            if result.get("name"):
                print(f"[VOICE] speaker: {result['name']} "
                      f"(score={score:.2f}, second={second:.2f} "
                      f"{result.get('second_name') or 'none'}, margin={margin:.2f}, "
                      f"confidence={result.get('confidence') or 'unknown'}, "
                      f"low={bool(result.get('low_confidence'))})",
                      flush=True)
            elif result.get("available"):
                print(f"[VOICE] speaker: unknown "
                      f"(best={score:.2f} {result.get('best_name') or '?'}, "
                      f"second={second:.2f} {result.get('second_name') or 'none'}, "
                      f"margin={margin:.2f}, "
                      f"threshold={float(result.get('threshold') or 0):.2f})",
                      flush=True)
        except Exception as e:
            if not self._speaker_id_error:
                self._speaker_id_error = str(e)
                print(f"[VOICE] speaker ID unavailable: {e}", flush=True)

    def _transcribe_frames(self, frames):
        if not frames:
            return None
        # Reject empty or too-short audio. A frame list of zero-length
        # chunks is truthy, so the check above passes and Whisper then
        # fails on a 0-sample waveform with a confusing reshape error.
        if sum(len(f) for f in frames) < self._sample_rate * 2 * 0.2:
            return None
        # A GPU node can do this in a fraction of the time this CPU needs.
        # Only a None answer (endpoint down, refused, timed out) falls
        # through to the local model; "" is a real "no speech" result.
        try:
            import remote_stt
        except Exception:
            remote_stt = None
        use_remote = bool(remote_stt and remote_stt.enabled(self.config))
        if not self.whisper_model and not use_remote:
            return None
        wav_path = self._frames_to_wav(frames)
        if not wav_path:
            print("[STT] Failed to create wav path")
            return None
        try:
            if use_remote:
                text = remote_stt.transcribe(wav_path, self.config)
                if text is not None:
                    import stt_utils
                    return stt_utils.clean_stt_text(text)
                if not self.whisper_model:
                    print("[STT] remote unavailable and no local model")
                    return None
            result = self.whisper_model.transcribe(
                wav_path, fp16=whisper_fp16(self.whisper_model), language="en",
                # Each wake window is an isolated utterance. Letting tiny
                # condition on the previous window is the classic
                # short-clip hallucination loop: it repeats itself, and a
                # repeated junk line is exactly how noise produced a
                # phantom wake word.
                condition_on_previous_text=False,
                # greedy (beam 1) dropped or mangled the WAKE WORD itself
                # on clean audio: "Adam, what time is it" came back as
                # "And what time is it?". Measured over 4 clips, beam 5
                # rendered the name correctly in all of them (greedy 3/4),
                # so the one accuracy lever that actually matters for the
                # wake word is search depth, not prompting -- an
                # initial_prompt was tried and HURT ("Adam" disappeared).
                beam_size=5,
            )
            import stt_utils
            text = stt_utils.clean_stt_text(result.get("text", "").strip())
            return text
        except Exception as e:
            print("[STT] Transcribe error: " + str(e))
            return None
        finally:
            try:
                os.unlink(wav_path)
            except:
                pass
    def _calc_rms(self, data_bytes):
        if not data_bytes: return 0
        count = len(data_bytes) // 2
        if count == 0: return 0
        try:
            samples = struct.unpack(f"<{count}h", data_bytes)
            sum_squares = sum(s * s for s in samples)
            return int(math.sqrt(sum_squares / count))
        except Exception: return 0

    def _chunk_has_speech(self, chunk_data, rms_threshold):
        """Is this mic chunk speech?

        Neural VAD when its model is actually loaded, the RMS threshold
        otherwise. The original only reached the RMS test from an
        `except` — but a VAD constructed without onnxruntime raises
        nothing, it just answers False for every window. So speech was
        never confirmed, the pause_threshold break became unreachable,
        and _record_one_command recorded the whole
        phrase_time_limit_cmd (20s) before Whisper was called at all:
        replies arrived ~20s after he stopped talking, into a buffer
        that is mostly noise (which is also what tiny hallucinates on).
        """
        vad = getattr(self, "vad", None)
        if vad is not None and getattr(vad, "model", None) is not None:
            try:
                samples = np.frombuffer(chunk_data,
                                        dtype=np.int16).astype(np.float32) / 32768.0
                for i in range(0, len(samples) // 512 * 512, 512):
                    if vad.is_speech(samples[i:i + 512]):
                        return True
                return False            # VAD loaded and says "not speech"
            except Exception:
                pass                    # raising VAD falls through to RMS
        return self._calc_rms(chunk_data) > rms_threshold

    def _record_one_command(self):
        self.last_speaker = None
        # A command capture can already be running when a reply starts
        # playing. The shared frame reader goes quiet during TTS, but the
        # local buffer still holds audio captured before/at playback start;
        # returning it makes the node answer its own first words and cuts
        # the reply off when the new query stops TTS. Drop the capture.
        if self._tts_active.is_set():
            self._drain_frames()
            return None
        chunks_per_second = self._sample_rate / self._chunk
        rms_threshold = max(300, self._energy_threshold // 2)
        silence_chunks_needed = int(self._pause_threshold * chunks_per_second)
        
        # Robust VAD: require minimum speech before allowing silence to end phrase
        min_speech_chunks = int(0.5 * chunks_per_second)  # 0.5s minimum speech
        speech_confirm_chunks = int(0.3 * chunks_per_second)  # 0.3s to confirm speech started
        
        speech_chunks = 0
        speech_confirmed = False
        first_speech_i = -1
        last_speech_i = -1

        self._call("on_status", "Listening...")
        self._drain_frames()

        # Wait for first audio
        speech_started = False
        for _ in range(int(5 * chunks_per_second)):
            if self._stop_event.is_set(): return None
            with self._frames_lock:
                if self._current_frames:
                    speech_started = True
                    break
            time.sleep(0.02)
        if not speech_started:
            return None

        # Keep the first audio chunks in the pending queue instead of
        # ignoring them for the speech test: when the user starts with
        # "Adam, ..." right as capture begins, those chunks hold the name.
        # The trimming below must see them, or the first word is cut off.
        pending = list(self._drain_frames())
        frames_buffer = []
        silent_chunks = 0
        start_time = time.time()

        while not self._stop_event.is_set():
            # TTS may start after this capture began. Its first word can
            # already be in frames_buffer; do not transcribe a fragment of
            # our own reply as a user command.
            if self._tts_active.is_set():
                self._drain_frames()
                return None

            with self._frames_lock:
                if pending:
                    chunk_data = pending.pop(0)
                else:
                    chunk_data = (self._current_frames.pop(0)
                                  if self._current_frames else None)

            if chunk_data is None:
                time.sleep(0.02)
                if time.time() - start_time > self._phrase_time_limit_cmd: break
                continue

            frames_buffer.append(chunk_data)
            # VAD when the model is loaded, RMS otherwise. See
            # _chunk_has_speech for why the old except-only fallback
            # never fired and every command waited out the full limit.
            is_speech = self._chunk_has_speech(chunk_data, rms_threshold)

            if is_speech:
                silent_chunks = 0
                speech_chunks += 1
                last_speech_i = len(frames_buffer) - 1
                if first_speech_i < 0:
                    first_speech_i = last_speech_i
                if not speech_confirmed and speech_chunks >= speech_confirm_chunks:
                    speech_confirmed = True
            else:
                # Only count silence AFTER speech confirmed
                if speech_confirmed:
                    silent_chunks += 1
                    if silent_chunks >= silence_chunks_needed and speech_chunks >= min_speech_chunks:
                        break
            if time.time() - start_time > self._phrase_time_limit_cmd: break

        if self._tts_active.is_set():
            self._drain_frames()
            return None
        # A window where speech was never confirmed is room noise, not a
        # command. Transcribing it costs seconds of CPU on this box and tiny
        # answers with hallucinated filler ("Oh. Oh. Oh."), which then burns a
        # Supervisor call too. Keep listening instead.
        if not speech_confirmed or speech_chunks < min_speech_chunks:
            return None
        # Trim the leading and trailing silence so Whisper decodes only the
        # words actually spoken. A 20 s window of mostly room tone was why a
        # reply took half a minute to appear.
        if first_speech_i >= 0:
            pad = max(1, int(0.3 * chunks_per_second))
            tail = max(1, int(0.5 * chunks_per_second))
            frames_buffer = frames_buffer[max(0, first_speech_i - pad):
                                          last_speech_i + tail + 1]
        self._identify_speaker(frames_buffer)
        return self._transcribe_frames(frames_buffer)

    def _run(self):
        sample_rate = self._sample_rate
        print("[VOICE] _run thread started", flush=True)
        chunk = self._chunk
        chunks_per_second = sample_rate / chunk

        rms_threshold = max(300, self._energy_threshold // 2)

        wake = self.config.get("wake_word", "adam")
        self._call("on_status", f"Say '{wake}' to wake me up...")

        wake_carry = []          # tail kept between wake windows
        while not self._stop_event.is_set():
            print(f"[VOICE] loop mode={self.get_mode()} tts_active={self._tts_active.is_set()} post_tts_until={time.time() < self._post_tts_until} in_call={self._in_call}", flush=True)
            mode = self.get_mode()
            if mode != self.WAKE_LOOP:
                wake_carry = []   # stale pre-command audio must not linger
            try:
                if (self._barge_in_enabled
                        and (self._tts_active.is_set() or time.time() < self._post_tts_until)):
                    # Wake-word barge-in is owned entirely by
                    # AecVadPlugin, which buffers the raw mic during TTS and
                    # compares any transcript against the text we are
                    # speaking so our own echo can never trigger a stop.
                    #
                    # This loop must not do a second, independent wake check.
                    # It used to, and the two paths disagreed: it saw
                    # echo-contaminated audio, matched loosely, and
                    # dispatched a command — which made the node answer
                    # itself and double every reply.
                    #
                    # So: discard the TTS-era audio and wait. Once playback
                    # stops, the normal ACTIVE_LISTEN / COMMAND_RECORD path
                    # below picks up what the user actually says.
                    self._drain_frames()
                    wake_carry = []
                    time.sleep(0.1)
                    continue

                if mode == self.WAKE_LOOP:
                    target_chunks = max(1, int(self._wake_check_interval * chunks_per_second))
                    self._wait_for_frames(target_chunks, timeout=self._wake_check_interval + 1)
                    frames = self._drain_frames()
                    if not frames: continue
                    # Merge the previous window's tail: without it a name
                    # spoken across the seam arrives as two sub-word
                    # halves and never matches (see _wake_window).
                    frames, wake_carry = self._wake_window(frames, wake_carry)

                    rms_values = [self._calc_rms(f) for f in frames]
                    if not self._wake_has_speech(frames, rms_values): continue

                    text = self._transcribe_frames(frames)
                    if text and self._contains_wake(text):
                        self._ack_wake()
                        self._call("on_wake_word", text)
                        self._after_wake()

                elif mode == self.COMMAND_RECORD:
                    cmd_text = self._record_one_command()
                    if cmd_text:
                        self._dispatch_command(cmd_text)
                    self.set_mode(self.WAKE_LOOP)
                    self._call("on_status", f"Say '{wake}'...")

                elif mode == self.ACTIVE_LISTEN:
                    if self._active_idle_start is None:
                        self._active_idle_start = time.time()

                    cmd_text = self._record_one_command()

                    if self._stop_event.is_set():
                        break

                    if cmd_text:
                        # A live call keeps every turn direct. Ordinary
                        # conversation mode is ambient: the Supervisor decides
                        # whether Adam was addressed before he answers.
                        self._dispatch_command(cmd_text, direct=self._in_call)
                        self._active_idle_start = time.time()
                    else:
                        # While a video call is live the caller is the
                        # conversation: dropping to WAKE_LOOP mid-call
                        # would demand the wake word before every single
                        # reply, so the idle timeout is held off until the
                        # call ends (see set_in_call).
                        if (not self._in_call) and self._active_idle_start and \
                           (time.time() - self._active_idle_start) > self._active_idle_timeout:
                            print("[Voice] ACTIVE_LISTEN idle timeout -> WAKE_LOOP", flush=True)
                            self.set_mode(self.WAKE_LOOP)
                            self._active_idle_start = None
                            self._call("on_status", f"Say '{wake}'...")

                elif mode == self.MUTED:
                    time.sleep(0.1)
                    if not self._tts_active.is_set() and time.time() >= self._post_tts_until:
                        self.set_mode(self.WAKE_LOOP)

            except Exception as e:
                print(f"[Voice] loop error: {e}")
                time.sleep(1)

    def _wait_for_frames(self, n, timeout=5):
        start = time.time()
        while time.time() - start < timeout:
            with self._frames_lock:
                if len(self._current_frames) >= n: return True
            if self._stop_event.is_set(): return False
            time.sleep(0.05)
        return False


def contains_wake_word(text, config=None):
    """True when the wake word is in text, using the VoiceManager rules."""
    try:
        vm = VoiceManager.__new__(VoiceManager)
        vm.config = config if isinstance(config, dict) else {}
        return bool(vm._contains_wake(text))
    except Exception:
        return False
