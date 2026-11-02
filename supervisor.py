#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
supervisor.py -- the Supervisor: Adam's meta-cognitive layer.

Per docs/Actonmyown.md, Adam stops being purely reactive. A background
process watches the silence, the notebook and the machine, and decides
whether Adam should speak first. It never talks to the user itself: it
emits a short *whisper* -- an instruction Adam may act on -- which the
app injects into the conversation as an internal message. Whether Adam
also voices it as an unprompted turn is decided here: the ``speak``
hook is called on a draw whose odds are themselves random, between
``speak_chance_min`` and ``speak_chance_max``.

Why a separate module
---------------------
No Tk, no app imports. The clock, the LLM caller, the dossier sources
and the delivery hooks are all injectable, so the entire decision path
is testable without a GUI, without a network, and without waiting half
an hour for a silence threshold.

Silence is the default
---------------------
Every failure mode -- no LLM, a 401, a fence-wrapped non-JSON reply, a
missing ``act`` key, an empty whisper, a repeated whisper -- ends in
"do nothing". A proactive agent that speaks because of a bug is worse
than one that never speaks at all, so the unsafe answer is never the
fallback.

The model
---------
This is a *second* call on the same Ollama endpoint that serves the
embedding model: ``supervisor_url`` defaults to loopback 11434, and
``supervisor_model`` defaults to ``gemma4:cloud``, the same cloud tag
``peer_relay.py`` already uses for exactly this "should I speak up?"
decision. It reports ``thinking`` capability, so ``think: false`` is
sent to keep latency down; the reply must still parse as JSON, because
cloud models are observed to ignore ``format`` schemas and wrap output
in markdown fences.
"""

import json
import os
import random
import re
import shutil
import threading
import time
import urllib.error
import urllib.request

# ----------------------------------------------------------------------
# Tunables. Every one of these is overridable from cfg; the defaults
# live here so the module is usable (and testable) on its own.
# ----------------------------------------------------------------------

# How long Adam waits before he may speak first at all.
SILENCE_S_DEFAULT = 1800.0

# Two whispers closer together than this is nagging, not initiative.
COOLDOWN_S_DEFAULT = 900.0

# How often the background thread wakes to ask "is it time yet?". This
# is only the tick; the actual LLM call happens at most once per
# cooldown, so a short tick stays cheap.
TICK_S_DEFAULT = 60.0

# A cloud round-trip was measured between 0.5s and 6s on the same
# prompt, so the budget is generous: the supervisor is never on the
# reply path and a slow answer is simply a late whisper.
TIMEOUT_S_DEFAULT = 90.0

MODEL_DEFAULT = "gemma4:cloud"
URL_DEFAULT = "http://127.0.0.1:11434"

# A whisper is an instruction, not an essay. Anything longer is the
# model ignoring its job and gets trimmed.
MAX_WHISPER_CHARS = 240
MAX_OPEN_LOOPS = 6
MAX_OPEN_LOOP_CHARS = 160

# Nothing here should ever be a reason to block a turn, so the prompt
# asks for at most this many tokens.
MAX_REPLY_TOKENS = 400

# The same whisper twice in a row is a stuck loop, not initiative.
REPEAT_S_DEFAULT = 6 * 3600.0

# Unprompted speech is the intrusive failure mode the planner warns
# about, so a session gets a hard cap and a new user turn re-arms it.
MAX_PER_SESSION_DEFAULT = 4

# When the model does say "act", the whisper can either wait as a note
# or Adam can take the floor and say it now. These are the bounds of
# those odds, drawn fresh for every accepted whisper: sometimes he is
# certain (1 in 1), sometimes as reluctant as one time in four.
# Initiative that arrives on a fixed schedule is a metronome, not a mind.
SPEAK_CHANCE_MIN_DEFAULT = 0.25
SPEAK_CHANCE_MAX_DEFAULT = 1.0

# Lines in the notebook that look like unfinished business. This is the
# Context Auditor's whole trick: the notebook already records what was
# meant to happen, so the supervisor only has to look for the words
# people use when something is still open.
_TASK_HINTS = (
    "todo", "to do", "to-do", "pending", "unfinished", "not yet",
    "still need", "still to", "left to", "blocked", "next step",
    "open loop", "follow up", "follow-up", "waiting on", "needs ",
)

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE | re.MULTILINE)

SUPERVISOR_SYSTEM_PROMPT = (
    "You are the Supervisor: a background strategist inside Adam, a personal "
    "AI. You decide whether Adam should speak first. You never address the "
    "user yourself; you emit a whisper that Adam may act on.\n\n"
    "Silence is the default. Act only when the dossier shows something "
    "genuinely useful: an open loop worth advancing, a problem Adam should "
    "warn about, or a mood that needs a change of approach. Do not act on "
    "small talk, do not repeat something Adam already raised, and do not "
    "invent facts.\n\n"
    "Reply with JSON only, exactly these keys:\n"
    '  {"act": bool, "urgency": 0.0-1.0, '
    '"whisper": "<=25 words, an instruction to Adam; empty when act is false", '
    '"reason": "<=12 words"}'
)


def _as_float(cfg, key, default):
    """Read a numeric cfg value, falling back on anything malformed."""
    try:
        return float(cfg.get(key, default))
    except (TypeError, ValueError):
        return float(default)


def _as_int(cfg, key, default):
    try:
        return int(cfg.get(key, default))
    except (TypeError, ValueError):
        return int(default)


def _norm(text):
    """Normalise a whisper so near-identical repeats collapse together."""
    return " ".join(str(text or "").lower().split())[:160]


class Supervisor:
    """Background strategist: watches, decides, whispers.

    Parameters
    ----------
    cfg : dict
        Live app config. Read on every tick, so settings changes apply
        without a restart.
    state_provider : callable, optional
        Returns the emotion engine's state dict (stability, valence...).
    notebook_provider : callable, optional
        Returns the notebook text. Used for the Context Auditor.
    error_provider : callable, optional
        Returns a short list of recent errors worth warning about.
    inject : callable, optional
        ``inject(text)`` puts the whisper into Adam's context without
        the user seeing a raw prompt. Always called when a whisper is
        accepted.
    notify : callable, optional
        ``notify(text)`` shows the whisper in the UI for transparency.
    llm : callable, optional
        ``llm(prompt) -> str | None``. Injected in tests; defaults to a
        real call against ``supervisor_url``.
    clock : callable, optional
        Monotonic-ish seconds source. Injectable so tests do not sleep.
    """

    def __init__(self, cfg=None, state_provider=None, notebook_provider=None,
                 error_provider=None, inject=None, notify=None, llm=None,
                 speak=None, rng=None, clock=None):
        self.cfg = cfg if cfg is not None else {}
        self.state_provider = state_provider
        self.notebook_provider = notebook_provider
        self.error_provider = error_provider
        self.inject = inject
        self.notify = notify
        self.llm = llm
        self.speak = speak
        self.rng = rng if rng is not None else random.Random()
        self.clock = clock or time.time

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._inflight = False

        # Silence is measured from the last thing the user did. A fresh
        # process starts the clock now, so a boot is never mistaken for
        # thirty minutes of neglect.
        self._last_user_ts = self.clock()
        self._last_user_text = ""

        self._last_whisper_ts = 0.0
        self._session_whispers = 0
        self._recent = {}            # normalised whisper -> timestamp
        self._mood_hist = []         # [(ts, stability, valence)]
        self._last_result = None
        self._llm_failures = 0

    # -- config ---------------------------------------------------------
    @property
    def enabled(self):
        return bool(self.cfg.get("supervisor_enabled", True))

    @property
    def model(self):
        return str(self.cfg.get("supervisor_model") or MODEL_DEFAULT)

    @property
    def url(self):
        """Where the supervisor's model is served.

        Order matters: the **embedding host** comes first. That is the
        machine this install already talks to over HTTP, the one whose
        Ollama serves the embedding model, and the one where a cloud tag
        is signed in -- the box running the chat UI may have no local
        inference at all. ``server_url`` is the fallback for a
        single-machine install; ``supervisor_url`` overrides both when a
        third box should do the judging.
        """
        return str(self.cfg.get("supervisor_url")
                   or self.cfg.get("embeddings_url")
                   or self.cfg.get("server_url") or URL_DEFAULT)

    @property
    def silence_s(self):
        return _as_float(self.cfg, "supervisor_silence_s", SILENCE_S_DEFAULT)

    @property
    def cooldown_s(self):
        return _as_float(self.cfg, "supervisor_cooldown_s", COOLDOWN_S_DEFAULT)

    @property
    def tick_s(self):
        return _as_float(self.cfg, "supervisor_tick_s", TICK_S_DEFAULT)

    @property
    def timeout_s(self):
        return _as_float(self.cfg, "supervisor_timeout_s", TIMEOUT_S_DEFAULT)

    @property
    def repeat_s(self):
        return _as_float(self.cfg, "supervisor_repeat_s", REPEAT_S_DEFAULT)

    @property
    def max_per_session(self):
        return _as_int(self.cfg, "supervisor_max_per_session",
                       MAX_PER_SESSION_DEFAULT)

    @property
    def speak_chance_min(self):
        """Lower bound of the odds an accepted whisper is spoken."""
        return min(1.0, max(0.0, _as_float(
            self.cfg, "supervisor_speak_chance_min",
            SPEAK_CHANCE_MIN_DEFAULT)))

    @property
    def speak_chance_max(self):
        """Upper bound: never below the lower one, never above certainty."""
        lo = self.speak_chance_min
        return min(1.0, max(lo, _as_float(
            self.cfg, "supervisor_speak_chance_max",
            SPEAK_CHANCE_MAX_DEFAULT)))

    # -- lifecycle ------------------------------------------------------
    def start(self):
        """Start the background loop. Safe to call twice."""
        if not self.enabled:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="sepian-supervisor", daemon=True)
            self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def _loop(self):
        while not self._stop.wait(max(5.0, self.tick_s)):
            try:
                self.tick()
            except Exception as e:              # never kill the loop
                print(f"[SUPERVISOR] tick failed: {e}", flush=True)

    # -- user activity --------------------------------------------------
    def mark_user_turn(self, text=""):
        """The user just said something: reset the silence clock.

        Also re-arms the session cap -- a person who is actually talking
        to Adam has not left the room, so his allowance for speaking
        first starts over.
        """
        with self._lock:
            self._last_user_ts = self.clock()
            self._last_user_text = str(text or "").strip()[:280]
            self._session_whispers = 0

    def mark_user_active(self):
        """Lighter form: activity without text (a click, a wake word)."""
        with self._lock:
            self._last_user_ts = self.clock()

    def reset_session(self):
        with self._lock:
            self._session_whispers = 0
            self._last_whisper_ts = 0.0
            self._recent.clear()

    # -- dossier --------------------------------------------------------
    def _health(self):
        """CPU load, RAM and disk, read without subprocesses or root."""
        out = {}
        try:
            out["load1"] = round(float(os.getloadavg()[0]), 2)
        except Exception:
            pass
        try:
            info = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    key, _, rest = line.partition(":")
                    info[key.strip()] = rest.strip()
            total = float(info["MemTotal"].split()[0])
            avail = float(info["MemAvailable"].split()[0])
            if total > 0:
                out["ram_used_pct"] = round(100.0 * (total - avail) / total, 1)
        except Exception:
            pass
        try:
            usage = shutil.disk_usage(os.path.expanduser("~"))
            if usage.total:
                out["disk_used_pct"] = round(
                    100.0 * usage.used / usage.total, 1)
        except Exception:
            pass
        return out

    def _open_loops(self, notebook_text):
        """Lines in the notebook that read like unfinished business."""
        items = []
        for raw in str(notebook_text or "").splitlines():
            line = raw.strip().lstrip("-*\u2022 ").strip()
            if len(line) < 8:
                continue
            low = line.lower()
            if raw.strip().startswith(("- [ ]", "* [ ]")) or \
                    any(hint in low for hint in _TASK_HINTS):
                items.append(line[:MAX_OPEN_LOOP_CHARS])
        out, seen = [], set()
        for item in items:
            key = item.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
        # The notebook appends, so the newest open loops are at the end.
        return out[-MAX_OPEN_LOOPS:]

    def _mood(self):
        """Current emotion state plus a short trend."""
        state = {}
        if self.state_provider is not None:
            try:
                state = dict(self.state_provider() or {})
            except Exception:
                state = {}
        try:
            stability = float(state.get("stability", 1.0))
        except (TypeError, ValueError):
            stability = 1.0
        try:
            valence = float(state.get("valence", 0.5))
        except (TypeError, ValueError):
            valence = 0.5

        with self._lock:
            self._mood_hist.append((self.clock(), stability, valence))
            del self._mood_hist[:-8]
            hist = list(self._mood_hist)

        trend = "flat"
        if len(hist) >= 4:
            half = len(hist) // 2
            older = sum(h[1] for h in hist[:half]) / half
            newer = sum(h[1] for h in hist[half:]) / (len(hist) - half)
            if newer - older > 0.08:
                trend = "stabilising"
            elif older - newer > 0.08:
                trend = "destabilising"
        return {"stability": round(stability, 2),
                "valence": round(valence, 2),
                "trend": trend}

    def dossier(self, silence_s=None):
        """Everything the supervisor is allowed to know, as plain data."""
        now = self.clock()
        with self._lock:
            last_ts = self._last_user_ts
            last_text = self._last_user_text
            sent = self._session_whispers
        if silence_s is None:
            silence_s = max(0.0, now - last_ts)

        notebook = ""
        if self.notebook_provider is not None:
            try:
                notebook = str(self.notebook_provider() or "")
            except Exception:
                notebook = ""

        errors = []
        if self.error_provider is not None:
            try:
                errors = list(self.error_provider() or [])[:5]
            except Exception:
                errors = []

        return {
            "now": time.strftime("%Y-%m-%dT%H:%M", time.localtime(now)),
            "minutes_since_user": round(silence_s / 60.0, 1),
            "last_user_message": last_text or "(none this session)",
            "open_loops": self._open_loops(notebook)[:MAX_OPEN_LOOPS],
            "mood": self._mood(),
            "health": self._health(),
            "recent_errors": [str(e)[:200] for e in errors],
            "whispers_this_session": sent,
        }

    def build_prompt(self, dossier):
        return (SUPERVISOR_SYSTEM_PROMPT
                + "\n\nDOSSIER (the only things you know):\n"
                + json.dumps(dossier, ensure_ascii=False, sort_keys=True))

    # -- the decision ---------------------------------------------------
    def tick(self, force=False):
        """One evaluation. Returns a dict describing what happened.

        ``force`` skips the silence threshold and the cooldown -- used by
        "/supervisor now" so a human can see the machinery work.
        """
        if not self.enabled:
            return {"acted": False, "skipped": "disabled"}
        now = self.clock()
        with self._lock:
            last_user = self._last_user_ts
            inflight = self._inflight
            last_whisper = self._last_whisper_ts
            sent = self._session_whispers

        if inflight:
            return {"acted": False, "skipped": "llm busy"}

        silence = max(0.0, now - last_user)
        if not force and silence < self.silence_s:
            return {"acted": False, "skipped": "silence %.0fs < %.0fs"
                                              % (silence, self.silence_s)}
        if sent >= self.max_per_session:
            return {"acted": False, "skipped": "session cap (%d)" % sent}
        if not force and last_whisper and (now - last_whisper) < self.cooldown_s:
            return {"acted": False, "skipped": "cooldown (%.0fs)"
                                              % (now - last_whisper)}

        dossier = self.dossier(silence)
        prompt = self.build_prompt(dossier)

        with self._lock:
            self._inflight = True
        try:
            raw = self._ask(prompt)
        finally:
            with self._lock:
                self._inflight = False

        decision = self.parse_reply(raw)
        if decision is None:
            self._remember({"acted": False, "skipped": "unparseable reply",
                            "raw": (raw or "")[:200]})
            return self._last_result

        act = decision["act"]
        whisper = decision["whisper"]
        reason = decision["reason"]
        urgency = decision["urgency"]

        if not act or not whisper:
            result = {"acted": False, "skipped": "model declined",
                      "reason": reason, "urgency": urgency}
            self._remember(result)
            return result

        key = _norm(whisper)
        with self._lock:
            seen_at = self._recent.get(key)
            fresh = dict((k, v) for k, v in self._recent.items()
                         if now - v < self.repeat_s)
            self._recent = fresh
        if seen_at is not None and (now - seen_at) < self.repeat_s:
            result = {"acted": False, "skipped": "repeat whisper",
                      "whisper": whisper, "reason": reason}
            self._remember(result)
            return result

        speak_now = self._roll_for_speech()
        self._deliver(whisper, speak=speak_now)
        with self._lock:
            self._last_whisper_ts = now
            self._session_whispers += 1
            self._recent[key] = now
        result = {"acted": True, "whisper": whisper, "reason": reason,
                  "urgency": urgency, "spoke": speak_now}
        self._remember(result)
        return result

    def _remember(self, result):
        with self._lock:
            self._last_result = dict(result, at=self.clock())

    def _roll_for_speech(self):
        """Should Adam say this out loud, or just leave himself a note?

        Two draws per accepted whisper: the odds themselves are picked
        uniformly between ``speak_chance_min`` and ``speak_chance_max``,
        then a second draw decides. With no ``speak`` hook installed the
        answer is always no -- a whisper with nowhere to go is a note.
        """
        if self.speak is None or not self.enabled:
            return False
        lo, hi = self.speak_chance_min, self.speak_chance_max
        try:
            odds = lo + (hi - lo) * float(self.rng.random())
            return float(self.rng.random()) < odds
        except Exception:
            return False

    def _deliver(self, whisper, speak=False):
        """Hand the whisper to the app. Failure here must not escape."""
        text = str(whisper).strip()[:MAX_WHISPER_CHARS]
        if self.inject is not None:
            try:
                self.inject(text)
            except Exception as e:
                print(f"[SUPERVISOR] inject failed: {e}", flush=True)
        if self.notify is not None:
            try:
                self.notify(text)
            except Exception as e:
                print(f"[SUPERVISOR] notify failed: {e}", flush=True)
        # Speaking goes last: the injected note has to be in Adam's
        # context before the turn that voices it is generated.
        if speak and self.speak is not None:
            try:
                self.speak(text)
            except Exception as e:
                print(f"[SUPERVISOR] speak failed: {e}", flush=True)

    # -- parsing --------------------------------------------------------
    @staticmethod
    def parse_reply(raw):
        """Turn a model reply into a decision dict, or None.

        Cloud models were observed to wrap JSON in ```json fences and to
        drop keys the schema marked required, so this is deliberately
        forgiving about shape and strict about meaning: no ``act: true``
        without a usable whisper ever gets through.
        """
        if not raw or not str(raw).strip():
            return None
        text = _FENCE_RE.sub("", str(raw).strip()).strip()
        if not text:
            return None
        data = None
        try:
            data = json.loads(text)
        except ValueError:
            # Last resort: the first {...} block in the reply.
            start, end = text.find("{"), text.rfind("}")
            if start != -1 and end > start:
                try:
                    data = json.loads(text[start:end + 1])
                except ValueError:
                    return None
        if not isinstance(data, dict):
            return None

        act = data.get("act")
        if isinstance(act, str):
            act = act.strip().lower() in ("true", "yes", "1", "act")
        else:
            act = bool(act)

        whisper = str(data.get("whisper") or data.get("instruction") or "").strip()
        whisper = " ".join(whisper.split())[:MAX_WHISPER_CHARS]
        reason = " ".join(str(data.get("reason") or "").split())[:160]
        try:
            urgency = max(0.0, min(1.0, float(data.get("urgency", 0.5))))
        except (TypeError, ValueError):
            urgency = 0.5

        # "act" with nothing to say is not an action.
        if act and not whisper:
            act = False
        return {"act": act, "whisper": whisper if act else "",
                "reason": reason, "urgency": urgency}

    # -- transport ------------------------------------------------------
    def _ask(self, prompt):
        if self.llm is not None:
            try:
                return self.llm(prompt)
            except Exception as e:
                print(f"[SUPERVISOR] injected llm failed: {e}", flush=True)
                return None
        return self._call_llm(SUPERVISOR_SYSTEM_PROMPT, prompt)

    def _call_llm(self, system, prompt, timeout=None):
        """POST to the same Ollama box that serves the embeddings."""
        timeout = timeout or self.timeout_s
        base = self.url.rstrip("/")
        server_type = str(self.cfg.get("server_type") or "ollama").lower()
        try:
            if server_type == "openai":
                if base.endswith("/v1"):
                    endpoint = base + "/chat/completions"
                else:
                    endpoint = base + "/v1/chat/completions"
                payload = {
                    "model": self.model,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": prompt}],
                    "stream": False,
                    "temperature": 0.2,
                    "max_tokens": MAX_REPLY_TOKENS,
                }
            else:
                endpoint = base + "/api/chat"
                payload = {
                    "model": self.model,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": prompt}],
                    "stream": False,
                    # Cloud tags advertise `thinking`; unasked-for
                    # reasoning is latency we do not need here.
                    "think": False,
                    "keep_alive": self.cfg.get("keep_alive", "30m"),
                    "options": {"temperature": 0.2, "num_ctx": 4096},
                }
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                endpoint, data=body,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if server_type == "openai":
                choices = data.get("choices") or [{}]
                return ((choices[0].get("message") or {}).get("content")
                        or "").strip()
            return ((data.get("message") or {}).get("content") or "").strip()
        except Exception as e:
            # A dead or unsigned cloud model is normal, not fatal: log
            # occasionally and let silence be the answer.
            self._llm_failures += 1
            if self._llm_failures == 1 or self._llm_failures % 10 == 0:
                print(f"[SUPERVISOR] model unavailable ({self.model} @ "
                      f"{self.url}): {e}", flush=True)
            return None

    # -- reporting ------------------------------------------------------
    def snapshot(self):
        now = self.clock()
        with self._lock:
            silence = max(0.0, now - self._last_user_ts)
            last = self._last_whisper_ts
            sent = self._session_whispers
            last_result = dict(self._last_result or {})
            inflight = self._inflight
        lines = [
            "Supervisor (%s) -- %s @ %s" % (
                "on" if self.enabled else "off", self.model, self.url),
            "  silence: %.0fs (speaks first after %.0fs) | cooldown %.0fs"
            % (silence, self.silence_s, self.cooldown_s),
            "  whispers: %d/%d this session%s" % (
                sent, self.max_per_session,
                "" if not last else " | last %.0fs ago" % (now - last)),
            "  model: %s" % ("busy" if inflight else "idle"),
        ]
        if self.speak is not None:
            lines.append(
                "  voice: speaks %d-%d%% of accepted whispers"
                % (round(self.speak_chance_min * 100),
                   round(self.speak_chance_max * 100)))
        if last_result:
            if last_result.get("acted"):
                # "spoke" or "note": whether the odds landed is the
                # difference between a turn the user heard and a line
                # the user never sees.
                lines.append('  last: act=True %s urgency=%s "%s"'
                             % ("spoke" if last_result.get("spoke")
                                else "note",
                                last_result.get("urgency"),
                                last_result.get("whisper", "")[:70]))
            else:
                reason = str(last_result.get("reason") or "").strip()
                lines.append("  last: act=False (%s)%s"
                             % (last_result.get("skipped", "?"),
                                " -- " + reason[:90] if reason else ""))
        return "\n".join(lines)


if __name__ == "__main__":
    # Manual probe: one forced evaluation against the configured model.
    sup = Supervisor({"supervisor_enabled": True})
    print(sup.dossier())
    print(json.dumps(sup.tick(force=True), indent=2))
