#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
boundary.py -- The Boundary Layer: Adam's right to refuse.

A persistent per-person affinity map plus a pre-flight gate that runs
*before* the LLM is asked to generate anything. It answers one question:
"is this person owed an answer right now?"

Three pieces, matching docs/mychoice.md:

    social_affinity.json   who is trusted, how often, and since when
    pre_flight_boundary_check()   runs before the model is called
    apply_interaction_cost()      talking to a hostile person has a price

Design notes
------------
No Tk, no app imports, no network. The class takes a store path and an
optional emotion engine, so it is testable on its own and cannot wedge
the UI thread. Randomness is injectable (``rng=``) so the refusal odds
are reproducible in tests instead of "sometimes it refuses".

Identity: Sepian will not answer a stranger. `boundary_require_identity`
(default True) means the gate refuses to run at all until a name is
known — from Settings, from "/whoami <name>", or (once the Xeon server
is back) from a face recognizer plugged into `boundary.face_provider`.
Peers keep their own names: a relayed note is judged as the peer, not
as David.
"""

import datetime
import json
import os
import random
import tempfile
import threading

# Below this trust score a person is in the "danger zone": Adam is
# allowed to refuse them.
THRESHOLD = 0.3

# A reply nobody has claimed as their own text starts neutral.
DEFAULT_SCORE = 0.5

# How fast warmth and coldness move affinity, per turn. Signs inside
# NEUTRAL_BAND are noise (small talk, misspelled words, misread text)
# and leave affinity alone. Warmth builds at 0.05/turn; coldness moves
# at 0.01/turn, so distrust is slow and needs repeated clear hostility.
AFFINITY_GAIN = 0.05
AFFINITY_LOSS = 0.01
NEUTRAL_BAND = (0.35, 0.65)

# How hard a single hostile exchange pushes stability down, per point of
# trust below the threshold.
STABILITY_FRICTION = 0.1

# Stability below this (30%) and the context starts to glitch ("000000").
NOISE_FLOOR = 0.3


def _today():
    return datetime.date.today().isoformat()


class BoundaryLayer:
    """Per-person affinity store + the refusal gate.

    Parameters
    ----------
    store_path : str | os.PathLike
        Where social_affinity.json lives.
    cfg : dict, optional
        Live config; read for ``boundary_user`` (the local speaker's id)
        and ``boundary_enabled``.
    emotion_engine, optional
        Anything exposing ``update_emotion(vector, value)``. Stability
        costs are pushed here so the existing mood controller picks them
        up (and injects its "000000" noise) with no extra wiring.
    rng : random.Random, optional
        Injectable randomness for reproducible tests.
    """

    def __init__(self, store_path, cfg=None, emotion_engine=None, rng=None):
        self.store_path = os.fspath(store_path)
        self.cfg = cfg if cfg is not None else {}
        self.emotion_engine = emotion_engine
        self.rng = rng if rng is not None else random.Random()
        # Hook the mood engine's noise injector through; the app binds it
        # to EmotionEngine.apply_stability_noise.
        self.noise_hook = None
        # Glitch text waiting to be carried into the next mood write.
        # Below NOISE_FLOOR the injector's output is kept here so the
        # noise actually reaches the model instead of only being logged.
        self.pending_context_noise = ""
        # Identity source. Face recognition will fill this in once the
        # Xeon server is back: point it at a callable that takes no
        # arguments and returns a name (or None if nobody is recognized).
        # It is consulted before the configured user, so a recognized
        # face always wins.
        self.face_provider = None
        self._lock = threading.Lock()
        self._store = None          # lazily loaded
        self._speaker = None        # per-turn override (peer relay)
        self._speaker_source = "turn"
        self._speaker_confidence = ""
        self._voice_unmatched = False  # voice ID ran but matched nobody
        self._face_evidence = None     # face seen near this voice turn

    # -- config helpers -------------------------------------------------
    @property
    def enabled(self):
        return bool(self.cfg.get("boundary_enabled", True))

    @property
    def require_identity(self):
        """True when an unidentified speaker must name themselves first."""
        return bool(self.cfg.get("boundary_require_identity", True))

    def default_user(self):
        return str(self.cfg.get("boundary_user", "") or "").strip()

    # -- identity -------------------------------------------------------
    def identify(self, name):
        """Claim an identity: "I am <name>".

        Used by "/whoami <name>" and, later, by the face recognizer.
        Returns the normalized name.
        """
        name = str(name or "").strip()
        if not name:
            return ""
        self.cfg["boundary_user"] = name
        self._speaker = None
        self._speaker_source = "turn"
        self._speaker_confidence = ""
        self._voice_unmatched = False
        self._face_evidence = None
        return name

    def resolve_speaker(self):
        """Who is in front of the mic/camera right now, or "" if unknown.

        Order: face recognition (when wired), then an explicit voice-ID
        result, then the name claimed with "/whoami" or set in Settings.
        An unmatched voice stays unknown instead of inheriting the
        configured user's name.
        """
        if self._speaker:
            return self._speaker
        if self.face_provider is not None:
            try:
                seen = self.face_provider()
            except Exception as e:
                print(f"[BOUNDARY] face provider failed: {e}", flush=True)
                seen = None
            if seen:
                return str(seen).strip()
        if self._voice_unmatched:
            return ""
        return self.default_user()

    # -- speaker attribution -------------------------------------------
    def for_user(self, user_id, confidence=None, source="turn",
                 face_max_age_s=None):
        """Set the speaker for the next check, and return self (chainable).

        ``confidence`` is the voiceprint confidence for a voice turn
        (``high`` or ``tentative``); ``source`` records whether the name
        came from the voiceprint or the speaker's own words.

        A voice match is corroborated by a face seen in the recent window.
        Agreement upgrades a tentative voice match to high; disagreement
        never changes the speaker and is recorded as a conflict. The face
        does not get a vote of its own here: it may belong to someone else
        in the camera's field of view.
        """
        self._speaker = str(user_id).strip() if user_id else None
        self._speaker_source = str(source or "turn").strip().lower() or "turn"
        self._speaker_confidence = str(confidence or "").strip().lower()
        self._voice_unmatched = False
        self._face_evidence = None

        if self._speaker and self._speaker_source == "turn" \
                and self._speaker_confidence in {"high", "tentative"}:
            window = face_max_age_s
            if window is None:
                window = self.cfg.get("boundary_face_witness_s", 10.0)
            try:
                window = max(0.1, float(window))
            except (TypeError, ValueError):
                window = 10.0
            face = self._recent_face_witness(window)
            if face:
                same = face["name"].casefold() == self._speaker.casefold()
                self._face_evidence = {
                    "face": face,
                    "agreement": "match" if same else "mismatch",
                    "corroborated": bool(same),
                    "voice_confidence": self._speaker_confidence,
                }
                if same:
                    # A second independent signal raises a tentative
                    # voiceprint to a confirmed identity. A high match is
                    # already high; it is only marked as corroborated.
                    self._speaker_confidence = "high"
                    print(f"[BOUNDARY] face agrees with voice: "
                          f"{self._speaker} (face {face['age_s']:.1f}s old)",
                          flush=True)
                else:
                    print(f"[BOUNDARY] face/voice mismatch: voice="
                          f"{self._speaker}, face={face['name']} "
                          f"({face['age_s']:.1f}s old); voice remains speaker",
                          flush=True)
        return self

    def _recent_face_witness(self, max_age_s):
        """Return the latest face observation within *max_age_s*.

        The local provider remembers a face for a short window. A remote
        or test provider that has no ``recent`` method is treated as a
        current observation. Any provider failure is a soft miss, never a
        reason to drop a recognized voice turn.
        """
        provider = self.face_provider
        if provider is None:
            return None
        try:
            if hasattr(provider, "recent"):
                observation = provider.recent(max_age_s)
            else:
                name = provider()
                observation = ({"name": name, "confidence": None,
                                "age_s": 0.0} if name else None)
        except Exception as e:
            print(f"[BOUNDARY] face witness failed: {e}", flush=True)
            return None
        if isinstance(observation, str):
            observation = {"name": observation, "confidence": None,
                           "age_s": 0.0}
        if not isinstance(observation, dict):
            return None
        name = " ".join(str(observation.get("name") or "").split())
        if not name or name.lower() in {"unknown", "none", "null", "stranger"}:
            return None
        try:
            age = max(0.0, float(observation.get("age_s") or 0.0))
        except (TypeError, ValueError):
            age = 0.0
        confidence = observation.get("confidence")
        try:
            confidence = (round(float(confidence), 3)
                          if confidence is not None else None)
        except (TypeError, ValueError):
            confidence = None
        return {"name": name, "confidence": confidence, "age_s": round(age, 2)}

    def for_unknown_speaker(self):
        """Mark this turn as an explicit voice-ID miss.

        The configured ``boundary_user`` is a convenience for typed
        turns, not evidence that an unrecognized voice belongs to that
        person. Keeping the miss separate makes the gate, badge and
        prompt all agree that this turn is unidentified.
        """
        self._speaker = None
        self._speaker_source = "turn"
        self._speaker_confidence = ""
        self._voice_unmatched = True
        self._face_evidence = None
        return self

    def current_user(self):
        return self.resolve_speaker()

    def clear_speaker(self):
        self._speaker = None
        self._speaker_source = "turn"
        self._speaker_confidence = ""
        self._voice_unmatched = False
        self._face_evidence = None

    # -- persistence ----------------------------------------------------
    def _load(self):
        if self._store is not None:
            return self._store
        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._store = data
                return self._store
        except (OSError, ValueError):
            pass
        self._store = {}
        return self._store

    def _flush(self):
        """Atomic write: never leave a half-written affinity map behind."""
        data = self._store or {}
        directory = os.path.dirname(self.store_path) or "."
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, sort_keys=True)
                os.replace(tmp, self.store_path)
            except Exception:
                try: os.unlink(tmp)
                except OSError: pass
                raise
        except OSError as e:
            print(f"[BOUNDARY] could not persist {self.store_path}: {e}",
                  flush=True)

    # -- record access --------------------------------------------------
    def load_social_affinity(self, user_id):
        """The affinity record for a person, or a neutral starter record.

        A person who has never been seen gets DEFAULT_SCORE trust: not a
        free pass, not a hostile stranger.
        """
        with self._lock:
            store = self._load()
            rec = store.get(str(user_id))
            if not isinstance(rec, dict):
                return {"trust_score": DEFAULT_SCORE,
                        "affinity": 0.0,
                        "interaction_count": 0,
                        "last_interaction": None}
            # Copy so callers can't mutate the store by accident.
            out = dict(rec)
            out.setdefault("trust_score", DEFAULT_SCORE)
            out.setdefault("affinity", 0.0)
            out.setdefault("interaction_count", 0)
            out.setdefault("last_interaction", None)
            return out

    def known_users(self):
        with self._lock:
            return sorted(self._load().keys())

    # -- the gate -------------------------------------------------------
    def pre_flight_boundary_check(self, user_id, current_stability):
        """Decide whether to answer, refuse, or (if disabled) always answer.

        Returns
        -------
        (status, message) : tuple
            ("PROCEED", None) -- go ahead and generate a reply.
            ("IDENTITY_REQUIRED", str) -- nobody is identified (no name in
            Settings, no "/whoami", and no face recognized); ask who is
            there instead of answering a stranger.
            ("REJECTION_TRIGGERED", str) -- do not call the model; say the
            message instead.
            ("ALREADY_REFUSED", None) -- the person was refused recently;
            stay silent so a refused person cannot spam Adam into talking.
        """
        if not self.enabled:
            return "PROCEED", None

        # Identity first: the boundary is keyed on *who* is speaking, so
        # an unnamed speaker cannot be judged -- and must not be answered
        # as if they were David.
        if self.require_identity and not str(user_id or "").strip():
            return "IDENTITY_REQUIRED", self._identify_prompt()

        user_id = str(user_id)
        affinity = self.load_social_affinity(user_id)
        trust_score = float(affinity.get("trust_score", DEFAULT_SCORE))

        if trust_score >= THRESHOLD:
            return "PROCEED", None

        # Danger zone. Refusals stick: someone Adam has already turned
        # away this session does not get to retry by asking again.
        if self._refused_recently(user_id):
            return "ALREADY_REFUSED", None

        decision = self.adam_internal_decision(
            user=user_id, score=trust_score, stability=current_stability)

        if decision == "REJECT":
            message = self._refusal_message()
            self._mark_refused(user_id)
            return "REJECTION_TRIGGERED", message

        return "PROCEED", None

    def adam_internal_decision(self, user, score, stability):
        """The simulated act of will: engage, or turn them away.

        Hostility in the room and low trust both push toward REJECT. With
        a calm head (stability 1.0) and a good friend (score 1.0) the
        probability is negative, so it can never fire; a rattled Adam with
        a stranger in front of him rejects almost every time.
        """
        try:
            stability = float(stability)
        except (TypeError, ValueError):
            stability = 1.0
        stability = max(0.0, min(1.0, stability))
        rejection_probability = (1.0 - stability) + (THRESHOLD - float(score))
        return "REJECT" if self.rng.random() < rejection_probability \
            else "ENGAGE"

    def _refusal_message(self):
        # Deliberately plain: no threat, no lecture, no internal state.
        # This text is spoken and saved in the conversation, so it must
        # read as Adam's own words.
        return "I am not available to assist you at this time."

    def _identify_prompt(self):
        return ("Who am I speaking to? I answer people I know.\n"
                "Say: /whoami <your name>  (or set it in Menu -> Settings)")

    # -- refusal bookkeeping -------------------------------------------
    def _mark_refused(self, user_id):
        with self._lock:
            store = self._load()
            rec = store.get(str(user_id))
            if not isinstance(rec, dict):
                rec = {"trust_score": DEFAULT_SCORE, "affinity": 0.0,
                       "interaction_count": 0, "last_interaction": None}
                store[str(user_id)] = rec
            rec["last_refusal"] = _today()
            self._flush()

    def _refused_recently(self, user_id):
        """True if Adam already turned this person away today."""
        with self._lock:
            store = self._load()
            rec = store.get(str(user_id))
        if not isinstance(rec, dict):
            return False
        return rec.get("last_refusal") == _today()

    def clear_refusals(self, user_id=None):
        """Pardon someone (or everyone): drop the today-only refusals."""
        with self._lock:
            store = self._load()
            targets = [str(user_id)] if user_id else list(store)
            for uid in targets:
                rec = store.get(uid)
                if isinstance(rec, dict):
                    rec.pop("last_refusal", None)
            self._flush()

    def refused_today(self, user_id=None):
        """True/False for one person, or the sorted names refused today."""
        with self._lock:
            store = self._load()
        today = _today()
        if user_id is not None:
            rec = store.get(str(user_id))
            return isinstance(rec, dict) and rec.get("last_refusal") == today
        return sorted(uid for uid, rec in store.items()
                      if isinstance(rec, dict)
                      and rec.get("last_refusal") == today)

    def context_note(self):
        """Prompt block that tells Adam about people he refused today.

        The gate refuses before the model is called, so Adam used to have
        no idea he had turned someone away. This block names anyone
        refused today, so his own refusals are not invisible to him on
        later turns.
        """
        if not self.enabled:
            return ""
        refused = self.refused_today()
        if not refused:
            return ""
        names = ", ".join(" ".join(str(uid).split())[:80]
                          for uid in refused)
        return ("\n\nBOUNDARY STATE: You refused these people earlier "
                f"today: {names}. A refusal is your own boundary decision; "
                "do not deny it or pretend it did not happen.")

    # -- sentiment -> trust (roadmap phase 1) --------------------------
    def record_interaction(self, user_id, valence=None, vectors=None):
        """Fold one exchange into that person's affinity.

        ``vectors`` may be the emotion classifier's full output; only
        ``valence`` matters here (0.0 cold/angry .. 1.0 warm/happy).

        Valence inside ``NEUTRAL_BAND`` is treated as noise and moves
        nothing: a typo or a flat sentence must not dent trust. Above the
        band affinity rises at AFFINITY_GAIN; below it affinity falls at
        the much slower AFFINITY_LOSS, so distrust takes repeated clear
        hostility rather than one unreadable or misspelled turn.
        """
        if not self.enabled:
            return None
        # An unidentified speaker has no record to move: don't silently
        # create an "" entry that would outlive the session.
        if not str(user_id or "").strip():
            return None
        if valence is None and isinstance(vectors, dict):
            valence = vectors.get("valence")
        if valence is None:
            return None
        try:
            valence = max(0.0, min(1.0, float(valence)))
        except (TypeError, ValueError):
            return None

        with self._lock:
            store = self._load()
            uid = str(user_id)
            rec = store.get(uid)
            if not isinstance(rec, dict):
                rec = {"trust_score": DEFAULT_SCORE, "affinity": 0.0,
                       "interaction_count": 0, "last_interaction": None}
                store[uid] = rec

            rec["interaction_count"] = int(rec.get("interaction_count") or 0) + 1
            rec["last_interaction"] = _today()
            # Neutral noise moves nothing. Warmth and coldness use
            # separate rates so distrust builds slowly.
            low, high = NEUTRAL_BAND
            if low < valence < high:
                delta = 0.0
            elif valence >= high:
                delta = AFFINITY_GAIN * (2.0 * valence - 1.0)
            else:
                delta = AFFINITY_LOSS * (2.0 * valence - 1.0)
            old_aff = float(rec.get("affinity", 0.0))
            new_aff = old_aff + delta
            rec["affinity"] = max(-1.0, min(1.0, new_aff))
            # Trust trails affinity and is biased toward the neutral
            # default, so a long absence drifts a person back to neutral.
            rec["trust_score"] = max(0.0, min(1.0, DEFAULT_SCORE
                                              + 0.5 * rec["affinity"]))
            self._flush()
            return dict(rec)

    # -- the price of talking to a hostile person (roadmap phase 3) ----
    def apply_interaction_cost(self, user_id, current_stability):
        """Spend stability for engaging someone below the threshold.

        Returns the new stability. Below NOISE_FLOOR the context is also
        handed to the mood engine's noise injector.
        """
        affinity = self.load_social_affinity(user_id)
        score = float(affinity.get("trust_score", DEFAULT_SCORE))
        try:
            stability = float(current_stability)
        except (TypeError, ValueError):
            stability = 1.0

        if score >= THRESHOLD:
            return stability

        stability_hit = STABILITY_FRICTION * (THRESHOLD - score)
        new_stability = max(0.0, stability - stability_hit)

        if self.emotion_engine is not None:
            try:
                self.emotion_engine.update_emotion("stability", new_stability)
            except Exception as e:
                print(f"[BOUNDARY] emotion engine update failed: {e}",
                      flush=True)

        if new_stability < NOISE_FLOOR:
            self.inject_context_noise("000000")

        return new_stability

    def inject_context_noise(self, noise):
        """Degraded-context signal, default: only logged.

        The app binds this to EmotionEngine.apply_stability_noise, whose
        "0000000" text then reaches the model through MoodController.
        """
        if self.noise_hook is not None:
            try:
                glitched = self.noise_hook(noise)
                if isinstance(glitched, str) and glitched.strip():
                    self.pending_context_noise = glitched
                return
            except Exception as e:
                print(f"[BOUNDARY] noise hook failed: {e}", flush=True)
        print(f"[BOUNDARY] context noise: stability below {NOISE_FLOOR} "
              f"({noise})", flush=True)

    # -- convenience for the app ---------------------------------------
    def gate(self, text=None, user_id=None):
        """One-call gate using the live stability from the emotion engine.

        Returns (status, message). ``user_id`` defaults to whoever the
        identity layer currently recognizes (face provider, then the
        name claimed with "/whoami" or set in Settings).

        Off/on is decided by ``boundary_enabled`` in config (currently
        False, so every turn proceeds) — NOT by bypassing this method.
        A hardcoded "PROCEED" here made the setting a lie and broke
        tests/test_boundary.py, which exercises the real logic with its
        own config.
        """
        if user_id is None:
            user_id = self.resolve_speaker()
        stability = self._current_stability()
        status, message = self.pre_flight_boundary_check(user_id, stability)
        if status == "REJECTION_TRIGGERED":
            self.apply_interaction_cost(user_id, stability)
        return status, message

    def _current_stability(self):
        if self.emotion_engine is None:
            return 1.0
        try:
            return float(self.emotion_engine.state.get("stability", 1.0))
        except Exception:
            return 1.0

    def identity_state(self):
        """(source, name) for the UI: where the current name came from."""
        if self._speaker:
            return self._speaker_source or "turn", self._speaker
        if self.face_provider is not None:
            try:
                seen = self.face_provider()
            except Exception:
                seen = None
            if seen:
                return "face", str(seen).strip()
        if self._voice_unmatched:
            return "voice_unknown", ""
        named = self.default_user()
        return ("named", named) if named else ("unknown", "")

    def speaker_confidence(self):
        """Confidence of the current speaker override, when there is one."""
        return self._speaker_confidence if self._speaker else ""

    def speaker_evidence(self):
        """Return the voice/face evidence behind the current speaker.

        ``speaker_confidence()`` already reflects an agreement upgrade.
        This method keeps the original voice confidence and the face's
        timestamp/confidence for the prompt, logs, and tests. It is empty
        for typed turns and for turns without a voice/face pair.
        """
        if not self._face_evidence:
            return {}
        return dict(self._face_evidence)

    def snapshot(self):
        """Human-readable affinity map, for /boundary and tests."""
        source, name = self.identity_state()
        with self._lock:
            store = dict(self._load())
        lines = [f"Boundary Layer ({'on' if self.enabled else 'off'}), "
                 f"threshold {THRESHOLD:.2f}",
                 f"  speaker: {name or '(nobody identified)'} "
                 f"[{source}]"
                 + (" — identity required"
                    if self.require_identity and not name else "")]
        if not store:
            lines.append("  (no one recorded yet)")
        for uid in sorted(store):
            rec = store[uid] or {}
            lines.append(
                f"  {uid}: trust={float(rec.get('trust_score', DEFAULT_SCORE)):.2f} "
                f"affinity={float(rec.get('affinity', 0.0)):+.2f} "
                f"turns={int(rec.get('interaction_count') or 0)} "
                f"last={rec.get('last_interaction') or '-'}"
                + (" [refused today]" if rec.get("last_refusal") == _today()
                   else ""))
        return "\n".join(lines)


if __name__ == "__main__":
    import sys
    b = BoundaryLayer(sys.argv[1] if len(sys.argv) > 1
                      else os.path.expanduser("~/sepian_server_mount/"
                                              "social_affinity.json"))
    print(b.snapshot())
