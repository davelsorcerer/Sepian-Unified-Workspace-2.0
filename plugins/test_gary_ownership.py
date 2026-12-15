#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ownership rules for the Shelburne roster, without a browser.

    python3 plugins/test_gary_ownership.py

Each case runs against a throwaway roster file and the presence server's own
functions, so the rules checked here are the ones the live server enforces:

  claim     a name belongs to the first proof presented for it;
  refusal   another proof can publish nothing, spend nothing, spin nothing;
  upgrade   a name claimed before portable proofs moves to the password
            proof when the old device offers both, and keeps working for the
            old device afterwards;
  takeover  a second login carrying the password proof takes an old
            per-device name over, leaving one owner and no old record, and the
            name seals once it has settled so no other proof can take it.

The portable proof is rebuilt here from the constants in the game page, which
is also what proves the page and the server agree on them.
"""
import hashlib
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "gary_the_crystal_grabber.html")

# A roster file of its own: the live one is never opened.
TEST_DIR = tempfile.mkdtemp(prefix="gary-owner-test-")
ROSTER_FILE = os.path.join(TEST_DIR, "roster.json")
os.environ["GARY_ROSTER_FILE"] = ROSTER_FILE

sys.path.insert(0, HERE)
import gary_presence_server as srv  # noqa: E402  (needs the env var first)


def _constant(pattern, cast=str):
    with open(PAGE, encoding="utf-8") as handle:
        found = re.search(pattern, handle.read())
    if not found:
        raise SystemExit("could not find %s in the game page" % pattern)
    return cast(found.group(1))


SALT = _constant(r'const OWNER_PROOF_SALT = "([^"]+)"')
ROUNDS = _constant(r"const OWNER_PROOF_ROUNDS = (\d+)", int)


def password_proof(password):
    """What a browser derives from the password: the portable proof."""
    bits = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               SALT.encode("utf-8"), ROUNDS, 32)
    return "p" + bits.hex()


def device_proof(seed):
    """A proof in the old per-device shape (salted, different on each device)."""
    return "s" + hashlib.sha256(seed.encode("utf-8")).hexdigest()


def player(name, x=0.0):
    return {"name": name, "x": x, "z": 0.0, "proof": ""}


def reset():
    with srv.ROSTER_LOCK:
        srv.ROSTER.clear()
        srv.OWNERS.clear()
        srv.LEGACY.clear()
        srv.PORTABLE.clear()
        srv.TAKEN.clear()
        srv.CENTS.clear()
        srv.RENTALS.clear()
        if hasattr(srv, "CARRY"):
            srv.CARRY.clear()
    with srv.WHEEL_LOCK:
        srv.WHEEL["day"] = ""
        srv.WHEEL["name"] = ""
    if os.path.exists(ROSTER_FILE):
        os.unlink(ROSTER_FILE)


def publish(name, proof, legacy=None, x=0.0):
    entry = player(name, x)
    entry["proof"] = proof
    if legacy is not None:
        entry["proofLegacy"] = legacy
    return srv.publish_roster({"players": [entry]})


def shown(name):
    for entry in srv.roster_view():
        if entry["name"].lower() == name.lower():
            return entry
    return None


def rent(name, proof, legacy=None, vehicle="car"):
    payload = {"name": name, "proof": proof, "vehicle": vehicle}
    if legacy is not None:
        payload["proofLegacy"] = legacy
    return srv.rent_vehicle(payload)


def wheel(name, proof, legacy=None):
    payload = {"name": name, "proof": proof}
    if legacy is not None:
        payload["proofLegacy"] = legacy
    return srv.claim_wheel(payload)


def bowl(name, proof, legacy=None):
    payload = {"name": name, "proof": proof}
    if legacy is not None:
        payload["proofLegacy"] = legacy
    return srv.bowling_play(payload)


FAILED = []


def check(label, condition, detail=""):
    if condition:
        print("  ok   %s" % label)
    else:
        print("  FAIL %s %s" % (label, detail))
        FAILED.append(label)


def case(title):
    print("\n%s" % title)
    reset()


# --- claim -------------------------------------------------------------
case("claim: the first proof owns the name")
mine = password_proof("password-one")
publish("Tester", mine, x=1.0)
check("name is on the roster", shown("Tester") is not None)
check("name is owned", "tester" in srv.OWNERS)
check("owner is the portable proof",
      srv.OWNERS.get("tester") == hashlib.sha256(mine.encode()).hexdigest())
out = bowl("Tester", mine)
check("a game of bowling takes one cent",
      out.get("ok") is True and out.get("fare") == 1, repr(out))
check("the price came out of the purse", out.get("balance") == 3, repr(out.get("balance")))
check("no old proof is recorded", "tester" not in srv.LEGACY)

# --- the daily purse ---------------------------------------------------
case("daily: the 4 cents arrive when a name signs in, and only then")
publish("Day One", password_proof("day-one"))
check("signing in pays four",
      (srv.CENTS.get("day one") or {}).get("balance") == 4,
      repr(srv.CENTS.get("day one")))
out = bowl("Day One", password_proof("day-one"))
check("a second visit the same day pays nothing more",
      out.get("balance") == 3, repr(out.get("balance")))
# An owned name nobody signs in as must not collect: it sits on an old day and
# the whole town is still being read by everybody looking at it.
with srv.ROSTER_LOCK:
    srv.OWNERS["absent"] = "c" * 64
    srv.CENTS["absent"] = {"balance": 0, "day": "1999-01-01"}
srv.read_roster()
check("reading the roster pays nobody",
      (srv.CENTS.get("absent") or {}).get("balance") == 0,
      repr(srv.CENTS.get("absent")))
check("the absent name keeps its old day",
      (srv.CENTS.get("absent") or {}).get("day") == "1999-01-01",
      repr(srv.CENTS.get("absent")))

case("claim: the same password is the same proof on two devices")
device_a = password_proof("shared-password")
device_b = password_proof("shared-password")
check("both devices derive one proof", device_a == device_b)
publish("Two Devices", device_a)
check("the other device may rent", rent("Two Devices", device_b).get("ok") is True)
check("the other device may spin", wheel("Two Devices", device_b).get("won") is True)

# --- refusal -----------------------------------------------------------
case("refusal: a different proof cannot move or repaint a name")
mine = password_proof("password-one")
publish("Tester", mine, x=1.0)
stranger = password_proof("password-two")
before = shown("Tester")
publish("Tester", stranger, x=200.0)
after = shown("Tester")
check("position is unchanged", before and after and after["x"] == before["x"],
      "%r -> %r" % (before and before["x"], after and after["x"]))
check("owner is unchanged",
      srv.OWNERS.get("tester") == hashlib.sha256(mine.encode()).hexdigest())

case("refusal: a different proof cannot spend")
mine = password_proof("password-one")
stranger = password_proof("password-two")
publish("Tester", mine, x=1.0)
out = rent("Tester", stranger)
check("rent is refused", out.get("ok") is False, repr(out))
check("refusal says whose name it is", "not yours" in str(out.get("error", "")))
out = wheel("Tester", stranger)
check("wheel is refused", out.get("won") is False and "not yours" in str(out.get("error", "")))
out = bowl("Tester", stranger)
check("bowling is refused", out.get("ok") is False, repr(out))
check("wallet untouched", (srv.CENTS.get("tester") or {}).get("balance") == 4,
      repr(srv.CENTS.get("tester")))

case("refusal: no name can be claimed by spending, only by publishing")
out = rent("Stranger", stranger)
check("rent with an unclaimed name is refused", out.get("ok") is False, repr(out))
check("spending did not claim the name", "stranger" not in srv.OWNERS)
check("spending did not open a purse", "stranger" not in srv.CENTS)

# --- upgrade -----------------------------------------------------------
case("upgrade: an old per-device name moves to the password proof")
old = device_proof("laptop-salt")
new = password_proof("old-password")
publish("Veteran", old)
check("claimed by the old proof",
      srv.OWNERS.get("veteran") == hashlib.sha256(old.encode()).hexdigest())
publish("Veteran", new, legacy=old)
check("owner is now the portable proof",
      srv.OWNERS.get("veteran") == hashlib.sha256(new.encode()).hexdigest(),
      repr(srv.OWNERS.get("veteran")))
check("old proof is kept as the fallback",
      srv.LEGACY.get("veteran") == hashlib.sha256(old.encode()).hexdigest())
check("the name is sealed to the password proof", "veteran" in srv.PORTABLE)
check("the upgraded device may rent", rent("Veteran", new).get("ok") is True)
check("the old device still gets in", rent("Veteran", old).get("ok") is True)

case("upgrade: a spend carries the old proof too, before any publish")
old2 = device_proof("desktop-salt")
new2 = password_proof("desktop-password")
publish("Early Bird", old2)
out = rent("Early Bird", new2, legacy=old2)
check("rent is accepted", out.get("ok") is True, repr(out))
check("the same request upgraded the name",
      srv.OWNERS.get("early bird") == hashlib.sha256(new2.encode()).hexdigest())
check("old proof remembered",
      srv.LEGACY.get("early bird") == hashlib.sha256(old2.encode()).hexdigest())
check("the next rent needs no old proof", rent("Early Bird", new2).get("ok") is True)

case("takeover: a second login with the password takes an old name over")
old = device_proof("old-laptop")
right = password_proof("the-real-password")
publish("Stranded", old, x=1.0)
check("the old per-device proof owns it",
      srv.OWNERS.get("stranded") == hashlib.sha256(old.encode()).hexdigest())
publish("Stranded", right, x=2.0)
check("the second login owns it now",
      srv.OWNERS.get("stranded") == hashlib.sha256(right.encode()).hexdigest(),
      repr(srv.OWNERS.get("stranded")))
check("the old record is gone", "stranded" not in srv.LEGACY)
check("one name, one owner", "stranded" in srv.OWNERS and len(
      [k for k in srv.OWNERS if k == "stranded"]) == 1)
check("the second device is in town", (shown("Stranded") or {}).get("x") == 2.0,
      repr(shown("Stranded")))
check("the second device may spend", rent("Stranded", right).get("ok") is True)
check("the second device may spin", wheel("Stranded", right).get("won") is True)
check("the old device is refused until it signs in again",
      rent("Stranded", old).get("ok") is False)

case("takeover: the password that owns the name takes it back")
old = device_proof("shared-desktop")
right = password_proof("right-password")
passer_by = password_proof("some-other-password")
publish("Contested", old)
publish("Contested", passer_by)
check("a passer-by can take an old name first",
      srv.OWNERS.get("contested") == hashlib.sha256(passer_by.encode()).hexdigest())
check("the name is not sealed yet", "contested" not in srv.PORTABLE)
publish("Contested", right)
check("the real password takes it back",
      srv.OWNERS.get("contested") == hashlib.sha256(right.encode()).hexdigest())
check("still reclaimable while it settles", "contested" not in srv.PORTABLE)
srv.TAKEN.clear()                      # the reclaim window has passed
publish("Contested", right)
check("the name seals once it has settled", "contested" in srv.PORTABLE)

case("protection: a sealed name cannot be taken by any other proof")
owner = password_proof("keeper-password")
attacker = password_proof("thief-password")
publish("Keeper", owner, x=1.0)
check("claimed and sealed at once", "keeper" in srv.PORTABLE)
publish("Keeper", attacker, x=9.0)
check("owner unchanged",
      srv.OWNERS.get("keeper") == hashlib.sha256(owner.encode()).hexdigest())
check("position unchanged", (shown("Keeper") or {}).get("x") == 1.0,
      repr(shown("Keeper")))
publish("Keeper", attacker, legacy=password_proof("guessed"))
check("a made-up old proof does not help",
      srv.OWNERS.get("keeper") == hashlib.sha256(owner.encode()).hexdigest())
check("the holder still gets in", rent("Keeper", owner).get("ok") is True)

# --- crowd -------------------------------------------------------------
case("crowd: trimming the town view never frees a name")
kept_cap = srv.ROSTER_CAP
try:
    srv.ROSTER_CAP = 1
    first, second = password_proof("crowd-one"), password_proof("crowd-two")
    publish("Crowd One", first, x=1.0)
    publish("Crowd Two", second, x=2.0)
    check("town view is trimmed", len(srv.ROSTER) == 1, repr(sorted(srv.ROSTER)))
    check("both names still owned",
          "crowd one" in srv.OWNERS and "crowd two" in srv.OWNERS)
    check("trimmed player can publish again", shown("Crowd One") is not None or
          publish("Crowd One", first, x=3.0) is not None)
    check("trimmed player can still rent", rent("Crowd Two", second).get("ok") is True)
finally:
    srv.ROSTER_CAP = kept_cap

# --- persistence -------------------------------------------------------
case("persistence: ownership survives a save and reload")
proof = password_proof("reload-password")
publish("Reloader", proof)
srv.ROSTER.clear()
srv.OWNERS.clear()
srv.LEGACY.clear()
srv.PORTABLE.clear()
srv.TAKEN.clear()
srv.load_roster()
check("owner survives the reload",
      srv.OWNERS.get("reloader") == hashlib.sha256(proof.encode()).hexdigest())
check("the seal survives the reload", "reloader" in srv.PORTABLE)
check("reloaded name may spend", rent("Reloader", proof).get("ok") is True)


print("")
if FAILED:
    print("%d check(s) failed: %s" % (len(FAILED), ", ".join(FAILED)))
    shutil.rmtree(TEST_DIR, ignore_errors=True)
    sys.exit(1)
print("all ownership checks passed")
shutil.rmtree(TEST_DIR, ignore_errors=True)
