#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_boundary.py -- the Boundary Layer must refuse correctly, and must
never refuse David by accident.

Run:  ./venv/bin/python tests/test_boundary.py
No Tk, no model, no network: everything here is the pure decision logic
from boundary.py plus the face provider's failure behaviour.
"""

import json
import os
import random
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from boundary import (BoundaryLayer, DEFAULT_SCORE, NOISE_FLOOR, STABILITY_FRICTION,
                      THRESHOLD)

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def fresh(cfg=None, rng=None, emotion=None, store=None):
    d = tempfile.mkdtemp()
    path = store or os.path.join(d, "social_affinity.json")
    cfg = dict(cfg or {})
    cfg.setdefault("boundary_user", "david")
    return BoundaryLayer(path, cfg=cfg, emotion_engine=emotion, rng=rng), path


class FakeEngine:
    def __init__(self, stability=1.0):
        self.state = {"stability": stability}
        self.updates = []

    def update_emotion(self, vector, value):
        self.updates.append((vector, value))
        self.state[vector] = value


print("Boundary Layer: identity is required")

# --- identity ------------------------------------------------------------
b, _ = fresh(cfg={"boundary_user": "", "boundary_require_identity": True})
status, msg = b.gate("hello")
check(status == "IDENTITY_REQUIRED", "unnamed speaker is asked who they are", status)
check("/whoami" in msg, "the prompt tells them how to name themselves", msg)

b.identify("David")
check(b.current_user() == "David", "/whoami sets the speaker", b.current_user())
status, _ = b.gate("hello")
check(status == "PROCEED", "named speaker is answered", status)

b2, _ = fresh(cfg={"boundary_user": "", "boundary_require_identity": False})
status, _ = b2.gate("hello")
check(status == "PROCEED", "require_identity=False lets anyone through", status)

b3, _ = fresh(cfg={"boundary_user": ""})
b3.identify("   ")
check(b3.current_user() == "", "a blank name is not an identity", repr(b3.current_user()))

# identity survives to disk via cfg (the app saves cfg itself)
b4, _ = fresh(cfg={"boundary_user": ""})
check(b4.identify("david") == "david" and b4.cfg["boundary_user"] == "david",
      "identify() writes back to cfg for persistence")

print("Boundary Layer: an unmatched voice does not become David")

b, _ = fresh(cfg={"boundary_user": "david", "boundary_enabled": True,
                  "boundary_require_identity": True})
b.for_unknown_speaker()
check(b.resolve_speaker() == "",
      "an explicit voice miss does not fall back to the configured user")
check(b.identity_state() == ("voice_unknown", ""),
      "identity_state reports the voice miss")
status, _ = b.gate("hello")
check(status == "IDENTITY_REQUIRED",
      "an unmatched voice does not inherit David's identity", status)
b.face_provider = lambda: "Eva"
check(b.identity_state() == ("face", "Eva"),
      "a recognized face still outranks a voice miss")
b.face_provider = None
b.clear_speaker()
check(b.identity_state() == ("named", "david"),
      "clearing a voice miss restores the typed identity")
b.for_unknown_speaker()
b.for_user("David")
check(b.identity_state() == ("turn", "David"),
      "a voice match replaces the miss")

print("Boundary Layer: the refusal itself")

# NOTE: a refusal is sticky for the day by design, so every probe below
# clears it first -- otherwise sample #2 is ALREADY_REFUSED and the
# histogram measures the wrong thing. Each block also gets its OWN store:
# sharing one would let an earlier block's writes change the trust score
# a later block is trying to measure.


def hostile_store(trust=0.1):
    path = os.path.join(tempfile.mkdtemp(), "aff.json")
    json.dump({"ai_will_i": {"trust_score": trust, "affinity": -0.8,
                             "interaction_count": 12,
                             "last_interaction": "2026-09-15"}}, open(path, "w"))
    return path


def sample_refusals(trust, stability, n=200):
    """Count REJECTION_TRIGGERED over n independent probes."""
    b, _ = fresh(cfg={"boundary_user": "ai_will_i"},
                 rng=random.Random(0), store=hostile_store(trust))
    hits = 0
    for _ in range(n):
        b.clear_refusals()          # reset the same-day guard
        if b.pre_flight_boundary_check("ai_will_i", stability)[0] \
                == "REJECTION_TRIGGERED":
            hits += 1
    return hits

# stability 1.0 (calm) -> probability = 0 + (0.3-0.1) = 0.2
hits = sample_refusals(trust=0.1, stability=1.0)
check(20 < hits < 60, f"calm+hostile refuses ~20% of the time (got {hits}/200)")

# stability 0.3 (rattled) -> probability = 0.7 + 0.2 = 0.9
hits = sample_refusals(trust=0.1, stability=0.3)
check(160 < hits < 200, f"rattled+hostile refuses ~90% of the time (got {hits}/200)")

# a trusted, calm speaker can never be refused
path = os.path.join(tempfile.mkdtemp(), "aff.json")
json.dump({"david": {"trust_score": 1.0, "affinity": 1.0,
                     "interaction_count": 100, "last_interaction": None}},
          open(path, "w"))
b, _ = fresh(cfg={"boundary_user": "david"}, rng=random.Random(0), store=path)
hits = sum(b.pre_flight_boundary_check("david", 1.0)[0] == "REJECTION_TRIGGERED"
           for _ in range(200))
check(hits == 0, f"a trusted calm speaker is never refused (got {hits}/200)")

# negative probability: stability 1.0 + score 1.0 = 0.0 + (0.3-1.0) = -0.7
b, _ = fresh(cfg={"boundary_user": "david"}, rng=random.Random(0))
check(b.adam_internal_decision("david", 1.0, 1.0) == "ENGAGE",
      "probability below zero can never fire REJECT")

# a refusal sticks for the day; a second attempt is ignored silently.
# Stability 0.0 makes REJECT certain (probability = 1.0 + gap > 1), so
# this test is not at the mercy of the dice.
b, _ = fresh(cfg={"boundary_user": "ai_will_i"}, rng=random.Random(0),
             store=hostile_store(trust=0.01))
st1, refusal_msg = b.pre_flight_boundary_check("ai_will_i", 0.0)
st2 = b.pre_flight_boundary_check("ai_will_i", 0.0)[0]
check(st1 == "REJECTION_TRIGGERED", "first attempt is refused", st1)
check("[" not in refusal_msg and "boundary" not in refusal_msg.lower()
      and "trust" not in refusal_msg.lower(),
      "the refusal text has no internal state to leak into chat", refusal_msg)
check(st2 == "ALREADY_REFUSED", "second attempt the same day is ignored", st2)
b.clear_refusals("ai_will_i")
st3 = b.pre_flight_boundary_check("ai_will_i", 0.0)[0]
check(st3 == "REJECTION_TRIGGERED", "/pardon lifts the same-day refusal", st3)

print("Boundary Layer: stability cost + context noise")

eng = FakeEngine(stability=0.5)
b, _ = fresh(cfg={"boundary_user": "ai_will_i"}, rng=random.Random(0),
             emotion=eng, store=hostile_store(trust=0.1))
new_stab = b.apply_interaction_cost("ai_will_i", 0.5)
expect = 0.5 - STABILITY_FRICTION * (THRESHOLD - 0.1)
check(abs(new_stab - expect) < 1e-9,
      f"engaging a 0.1-trust person costs {STABILITY_FRICTION * (THRESHOLD - 0.1):.2f} stability",
      f"{new_stab} != {expect}")
check(("stability", new_stab) in eng.updates,
      "the cost reaches the emotion engine")

# trusted people are free
eng2 = FakeEngine(stability=0.5)
b2, _ = fresh(cfg={"boundary_user": "david"}, emotion=eng2)
check(abs(b2.apply_interaction_cost("david", 0.5) - 0.5) < 1e-9,
      "a trusted person costs no stability")
check(not eng2.updates, "and leaves the emotion engine untouched")

# below the noise floor, the glitch fires
eng3 = FakeEngine(stability=0.5)
seen = []
b3, _ = fresh(cfg={"boundary_user": "ai_will_i"}, emotion=eng3, store=hostile_store(trust=0.1))
b3.noise_hook = seen.append
b3.apply_interaction_cost("ai_will_i", NOISE_FLOOR - 0.01)
check(len(seen) == 1, f"stability below {NOISE_FLOOR} injects context noise", seen)
check(b3.pending_context_noise == "",
      "a hook that returns None queues no glitch text",
      b3.pending_context_noise)

b3b, _ = fresh(cfg={"boundary_user": "ai_will_i"},
               emotion=FakeEngine(stability=0.5),
               store=hostile_store(trust=0.1))
b3b.noise_hook = lambda noise: f" 0000000 {noise} 0000000 "
b3b.apply_interaction_cost("ai_will_i", NOISE_FLOOR - 0.01)
check("0000000" in b3b.pending_context_noise,
      "the injector's glitch text is kept for the next mood write",
      b3b.pending_context_noise)

eng4 = FakeEngine(stability=0.9)
seen4 = []
b4, _ = fresh(cfg={"boundary_user": "ai_will_i"}, emotion=eng4, store=hostile_store(trust=0.1))
b4.noise_hook = seen4.append
b4.apply_interaction_cost("ai_will_i", 0.9)
check(not seen4, "a calm head stays glitch-free")

# a noise hook that explodes must not take the turn with it
eng5 = FakeEngine(stability=0.5)
b5, _ = fresh(cfg={"boundary_user": "ai_will_i"}, emotion=eng5, store=hostile_store(trust=0.1))
b5.noise_hook = lambda noise: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    b5.apply_interaction_cost("ai_will_i", NOISE_FLOOR - 0.01)
    check(True, "a broken noise hook is swallowed")
except Exception as e:
    check(False, "a broken noise hook is swallowed", e)

print("Boundary Layer: sentiment moves trust (roadmap phase 1)")

b, _ = fresh(cfg={"boundary_user": "david"})
for _ in range(30):
    b.record_interaction("david", valence=0.9)
rec = b.load_social_affinity("david")
check(rec["trust_score"] > DEFAULT_SCORE, "warm exchanges build trust", rec)
check(rec["interaction_count"] == 30, "every turn is counted", rec)
check(rec["last_interaction"] is not None, "the last turn is dated", rec)

b, _ = fresh(cfg={"boundary_user": "noise"})
for _ in range(100):
    b.record_interaction("noise", valence=0.5)
rec = b.load_social_affinity("noise")
check(abs(rec["trust_score"] - DEFAULT_SCORE) < 1e-9,
      "neutral/misspelled turns do not move trust", rec)
check(rec["interaction_count"] == 100,
      "neutral turns are still counted", rec)

b, _ = fresh(cfg={"boundary_user": "mild"})
for _ in range(30):
    b.record_interaction("mild", valence=0.3)
rec = b.load_social_affinity("mild")
check(rec["trust_score"] > THRESHOLD,
      "30 mildly cold turns stay above the threshold", rec)

b, _ = fresh(cfg={"boundary_user": "rude"}, rng=random.Random(0))
for _ in range(30):
    b.record_interaction("rude", valence=0.05)
rec = b.load_social_affinity("rude")
check(rec["trust_score"] > THRESHOLD,
      "30 hostile turns no longer push a neutral person into distrust", rec)
for _ in range(50):
    b.record_interaction("rude", valence=0.05)
rec = b.load_social_affinity("rude")
check(rec["trust_score"] < THRESHOLD,
      "80 cold exchanges do put someone in the danger zone", rec)
# stability 0.0 makes rejection certain for anyone below threshold
# (probability = 1.0 + gap), so this is not another coin-flip assertion.
status, _ = b.pre_flight_boundary_check("rude", 0.0)
check(status in ("REJECTION_TRIGGERED", "ALREADY_REFUSED"),
      "and then the gate actually refuses them", status)

# one bad day does not erase a long friendship
b, _ = fresh(cfg={"boundary_user": "old_friend"})
for _ in range(50):
    b.record_interaction("old_friend", valence=0.95)
before = b.load_social_affinity("old_friend")["trust_score"]
b.record_interaction("old_friend", valence=0.0)
after = b.load_social_affinity("old_friend")["trust_score"]
check(after > 0.5, f"one rude message dents, does not destroy ({before:.2f} -> {after:.2f})")

# An unidentified speaker never creates a phantom "" record
b, _ = fresh(cfg={"boundary_user": ""})
check(b.record_interaction("", valence=0.9) is None, "no identity, no record")
check(b.known_users() == [], "and nothing is persisted for them", b.known_users())

# vectors in, valence out
b, _ = fresh(cfg={"boundary_user": "david"})
check(b.record_interaction("david", vectors={"valence": 0.8}) is not None,
      "the classifier's full vector dict is accepted")

# disabled layer records nothing
b, _ = fresh(cfg={"boundary_user": "david", "boundary_enabled": False})
check(b.record_interaction("david", valence=0.9) is None,
      "boundary_enabled=False records nothing")
check(b.gate("hi")[0] == "PROCEED", "boundary_enabled=False always proceeds")

print("Boundary Layer: file safety")

b, path = fresh(cfg={"boundary_user": "david"})
b.record_interaction("david", valence=0.8)
check(os.path.exists(path), "the affinity map is written to disk")
data = json.load(open(path))
check("david" in data, "and it is valid JSON keyed by person", data)

# a corrupt map must not crash the gate
open(path, "w").write("{ not json at all")
b._store = None
try:
    status, _ = b.gate("hello")
    check(status == "PROCEED", "a corrupt affinity map falls back to neutral", status)
except Exception as e:
    check(False, "a corrupt affinity map falls back to neutral", e)

# concurrent writers must not tear the file
b, path = fresh(cfg={"boundary_user": "david"})
def hammer(n):
    for _ in range(20):
        b.record_interaction(f"user{n}", valence=0.6)
ts = [threading.Thread(target=hammer, args=(i,)) for i in range(4)]
[t.start() for t in ts]
[t.join() for t in ts]
try:
    json.load(open(path))
    check(True, "4 concurrent writers leave a parseable file")
except Exception as e:
    check(False, "4 concurrent writers leave a parseable file", e)

print("Boundary Layer: face recognition hook (the Xeon, later)")

from face_identity import (FaceIdentityProvider, LocalFaceSignalProvider,
                           provider_from_config)

p = FaceIdentityProvider(url="")
check(p() is None and not p.enabled, "no URL -> provider is off, returns None")

p = FaceIdentityProvider(url="http://10.0.0.9:9")   # nothing listens there
t0 = time.time()
check(p() is None, "an unreachable recognizer returns None, never raises")
first = time.time() - t0
t0 = time.time()
p()                                              # should be circuit-broken
second = time.time() - t0
check(second < first, f"failures back off instead of re-hitting the socket ({first:.2f}s -> {second:.4f}s)")

local = provider_from_config({})
check(isinstance(local, LocalFaceSignalProvider),
      "no remote URL -> local detector provider")
check(provider_from_config({"boundary_face_url": ""}) is not None,
      "empty remote URL still enables the local provider")
check(provider_from_config({"boundary_local_face_enabled": False}) is None,
      "local provider can be disabled")
local_cfg = provider_from_config({"boundary_face_signal_file": "/tmp/signal",
                                  "boundary_face_max_age_s": 1.5})
check(local_cfg.path == "/tmp/signal" and local_cfg.max_age == 1.5,
      "local signal path and freshness are read from cfg")
check(provider_from_config({"boundary_face_url": "http://x",
                            "boundary_face_camera": 2}).camera == 2,
      "camera index is read from cfg")

print("Boundary Layer: voice and face corroborate without merging")


class _Witness:
    def __init__(self, name, confidence=0.8, age_s=0.4):
        self.observation = ({"name": name, "confidence": confidence,
                             "age_s": age_s} if name else None)
        self.window = None

    def recent(self, max_age_s=10.0):
        self.window = max_age_s
        return self.observation

    def __call__(self):
        return self.observation["name"] if self.observation else None


witness = _Witness("David")
b, _ = fresh(cfg={"boundary_user": "david", "boundary_face_witness_s": 10})
b.face_provider = witness
b.for_user("David", confidence="tentative")
evidence = b.speaker_evidence()
check(b.speaker_confidence() == "high",
      "matching face upgrades a tentative voice to high")
check(evidence.get("agreement") == "match"
      and evidence.get("corroborated") is True
      and evidence.get("face", {}).get("name") == "David",
      "voice/face agreement is recorded as evidence", evidence)
check(b.identity_state() == ("turn", "David"),
      "the voice remains the speaker source")

b, _ = fresh(cfg={"boundary_user": "david"})
b.face_provider = _Witness("Alex")
b.for_user("David", confidence="tentative")
evidence = b.speaker_evidence()
check(b.speaker_confidence() == "tentative",
      "a mismatching face does not raise voice confidence")
check(evidence.get("agreement") == "mismatch"
      and evidence.get("corroborated") is False
      and evidence.get("face", {}).get("name") == "Alex",
      "a mismatch is recorded without transferring identity", evidence)
check(b.resolve_speaker() == "David" and b.identity_state() == ("turn", "David"),
      "a mismatching face never overrides the recognized voice")

b, _ = fresh(cfg={"boundary_user": "david"})
b.face_provider = _Witness(None)
b.for_user("David", confidence="tentative")
check(b.speaker_confidence() == "tentative"
      and b.speaker_evidence() == {},
      "no face means no corroboration")
b.clear_speaker()
check(b.speaker_evidence() == {}, "clearing a turn clears face evidence")

witness = _Witness("David")
b, _ = fresh(cfg={"boundary_user": "david", "boundary_face_witness_s": 4})
b.face_provider = witness
b.for_user("David", confidence="tentative")
check(witness.window == 4.0,
      "the witness window is configurable", witness.window)

# a recognized face outranks the typed name
b, _ = fresh(cfg={"boundary_user": "david"})
b.face_provider = lambda: "Eva"
check(b.resolve_speaker() == "Eva", "a recognized face wins over the typed name")
source, name = b.identity_state()
check((source, name) == ("face", "Eva"), "identity_state() reports where it came from", (source, name))

# a face provider that explodes must not lock anyone out
b, _ = fresh(cfg={"boundary_user": "david"})
def boom():
    raise RuntimeError("camera on fire")
b.face_provider = boom
check(b.resolve_speaker() == "david", "a broken face provider falls back to the typed name")

print("Boundary Layer: Adam is told about his own refusals")

b, _ = fresh(cfg={"boundary_user": "david"})
check(b.context_note() == "", "no boundary note when nothing happened",
      repr(b.context_note()))
b, _ = fresh(cfg={"boundary_user": "david"}, rng=random.Random(0),
             store=hostile_store(trust=0.1))
status, _ = b.pre_flight_boundary_check("ai_will_i", 0.0)
check(status == "REJECTION_TRIGGERED", "hostile speaker is refused first", status)
check(b.refused_today("ai_will_i") is True,
      "refused_today() knows who was refused")
check(b.refused_today() == ["ai_will_i"],
      "and lists them", b.refused_today())
note = b.context_note()
check("BOUNDARY STATE" in note and "ai_will_i" in note,
      "the prompt note tells Adam he refused this person", note)
b.clear_refusals("ai_will_i")
check(b.refused_today("ai_will_i") is False,
      "a pardon clears the refusal state")
check(b.context_note() == "",
      "and the note disappears once the refusal is pardoned",
      repr(b.context_note()))
check("refused today" not in b.context_note().lower(),
      "and the note no longer says he refused them", b.context_note())

b, _ = fresh(cfg={"boundary_user": "david", "boundary_enabled": False})
check(b.context_note() == "", "disabled boundary adds no prompt note")

print("Boundary Layer: snapshot is readable")

b, _ = fresh(cfg={"boundary_user": "david"})
b.record_interaction("david", valence=0.9)
snap = b.snapshot()
check("david" in snap and "trust=" in snap, "the map names each person", snap)

b, _ = fresh(cfg={"boundary_user": "", "boundary_require_identity": True})
check("nobody identified" in b.snapshot().lower(),
      "an unidentified box says so in the snapshot", b.snapshot())

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for f in FAILURES:
        print("  -", f)
    sys.exit(1)
print("ALL PASS")
