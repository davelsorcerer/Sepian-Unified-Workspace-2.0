#!/usr/bin/env python3
"""Serve Shelburne Falls the videogame and keep the town's population.

Two small services live here:

  /presence  how many browsers are open right now (each pings with its id).
  /roster    every player's name, kept on disk so any visitor sees the whole
             population and not just the names made in their own browser.
  /wheel     the side-street wheel: the first signed spin of the day names
             the lane after that player, and the name is kept on disk until
             the day turns over.
  /garden    the three flowers each player plants on the Bridge of Flowers
             for the day: which spot and which bloom, kept on disk and back
             to bare soil after midnight.
  /gift      Sepian cents: a character receives 4 the first time it signs in
             each day, and a signed player can gift any of theirs to another
             name. The server holds the purse and moves it only when the
             sender presents the same ownership proof the roster uses.
  /arcade    the cabinets on Wheel Lane: one Sepian cent a game, taken from
             the purse under the same proof before the machine starts.
  /bowling   the lanes next door: one Sepian cent for a ten-frame game, taken
             from the purse the same way before the first ball.
  /rent      the stand by the Ferris wheel: one Sepian cent for a car, a horse
             and buggy or a tank, taken the same way before the key is handed
             over.

Polling rather than a long-lived event stream, because tunnels buffer streamed
responses until they finish, which never happens for a live counter.

Pass the folder to serve so the rest of this directory is not published:

    python3 gary_presence_server.py 46080 /tmp/gary-web
"""

import base64
import hashlib
import hmac
import json
import math
import os
import re
import sys
import time
import threading
import urllib.error
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlencode, urlparse

GAME = "/gary_the_crystal_grabber.html"
# Browsers ping every 5s, and a hidden tab is throttled to about one tick a
# minute only after five minutes in the background, so this is long enough to
# keep parked tabs counted and short enough that a closed one drops out.
WINDOW = 25.0
SEEN = {}
LOCK = threading.Lock()

# The public roster: login key -> { name, x, z, facing, body, accent, eye, at }.
# It is the whole town, not one browser's copy, so every visitor can read it.
ROSTER = {}
# Who owns each name: login key -> SHA-256 of the proof the browser derived from
# the password, so every device signed in with that password presents the same
# one and a name follows its owner from browser to browser. Only that hash is
# kept, so the proof itself is never stored, and a name is claimed by the first
# proof that presents it. Every later publish, spin and purchase has to present
# the same one, which is why nobody can take a name off its owner.
OWNERS = {}
# Proofs from before ownership became portable: login key -> SHA-256 of the
# proof that browser derived with its own salt. Kept so a device that never
# signs in again is not locked out when the name moves to a portable proof, and
# dropped from use as soon as it is upgraded.
LEGACY = {}
# Names whose owner hash has been proven with the password-derived proof. A
# name in here is held by its password, and no other proof can take it.
PORTABLE = set()
# login key -> when a password login last took a name over from an old
# per-device proof. A taken name stays reclaimable for a while: the server
# never saw the password behind an old proof, so it cannot tell the real owner
# from a passer-by, and the owner who comes back has to be able to take the
# name again before it settles on whoever is holding it.
TAKEN = {}
TAKEOVER_GRACE = 7 * 24 * 60 * 60
ROSTER_LOCK = threading.RLock()
# Sepian cents: login key -> {"balance": int, "day": "YYYY-MM-DD"}. A name is
# paid DAILY_CENTS the first time it signs in that day; a name nobody signs in
# as earns nothing, because reading the town is not a login. Gifts move cents
# from one purse to another and both sides are kept on disk.
DAILY_CENTS = 4
CENTS = {}
PURSE_CAP = 10 ** 6
ROSTER_FILE = os.environ.get("GARY_ROSTER_FILE", os.path.expanduser("~/.shelburne-roster.json"))
ROSTER_CAP = 2000

# The Shelburne walkers: the character made at the title screen, kept under the
# name and password that own it. A separate book from the Gary roster: the two
# games share a server, not a character sheet, and neither can spend the other's
# name. Only a salted hash of the password is ever written down.
WALKERS = {}
WALKERS_FILE = os.environ.get("SHELBURNE_WALKERS_FILE",
                              os.path.expanduser("~/.shelburne-walkers.json"))
WALKERS_LOCK = threading.RLock()
WALKERS_CAP = 5000
WALKER_ROUNDS = 120000
WALKER_BUILDS = ("boy", "girl")
WALKER_FACES = ("round", "oval", "square", "long", "heart", "diamond")
WALKER_HAIRS = ("crop", "bob", "pony", "curls")
WALKER_OUTFITS = ("parka", "hoodie", "cardigan")
WALKER_SKIN = 12
WALKER_EYE_TONES = 8
WALKER_HAIR_TONES = 6
WALKER_CLOTH_TONES = 6
# The town: signed-out walkers keep strolling the span on the server, so every
# client sees the same character in the same place. A player who is signed in
# but whose browser has stopped reporting is treated as signed out after this
# many seconds. The nearest walkers are all a client needs to draw.
WALKER_TOWN_CAP = 16
WALKER_STALE = 45.0
WALKER_ROAM_SPEED = 0.8
WALKER_ROAM_LIMIT = 58.0
# Two sides of the span. A walker belongs to one, returns to that end when it
# signs in, and both ends' population boards count the whole book.
WALKER_TEAMS = ("buckland", "shelburne")
WALKER_TEAM_SPAWNS = {
    "buckland": (-46.0, 0.2, round(math.pi / 2, 3)),
    "shelburne": (46.0, -0.2, round(-math.pi / 2, 3)),
}
# The five town-history plaques. A walker banks each one once; the team keeps
# five points for every visit by one of its own walkers across all five sites.
WALKER_HISTORY = ("public_buildings", "library", "town_halls", "village", "postal")
WALKER_HISTORY_POINTS = 10
WALKER_HISTORY_TEAM_POINTS = 5
# The side street's name for today: {"day": "YYYY-MM-DD", "name": "..."}.
# Only the first signed spin of a day writes it; every later spin reads it back.
WHEEL = {"day": "", "name": ""}
WHEEL_LOCK = threading.RLock()
DEFAULT_STREET = "Wheel Lane"
# The bridge garden: login key -> {name, day, flowers: [[bed, slot, kind]], at}.
# Each player holds at most three blooms, and only for the day they planted.
GARDENS = {}
GARDEN_LOCK = threading.Lock()
GARDEN_CAP = 400
GARDEN_KINDS = 6
# What each player is carrying today: login key -> {name, day, kind, color}.
# One Sepian cent buys a flower or a balloon in a colour of their choosing, and
# it stays in their hand until the day turns over.
CARRY = {}
CARRY_CAP = 800
CARRY_KINDS = ("flower", "balloon", "photo")
CARRY_COLORS = 8
# The souvenir tee: login key -> {"name": ..., "at": ...}. Fifty Sepian cents at
# the stand at the head of the bridge, worn from then on. Kept apart from the
# published character so repainting a look never buys a second shirt.
SHIRTS = {}
SHIRT_PRICE = 50
SHIRT_CAP = 2000
# Advertising enquiries written from the board in the road between the wheel and
# the market: one row per note, kept on disk for the creators to read back.
ADVERTISE = []
ADVERTISE_CAP = 500
ADVERTISE_LOCK = threading.Lock()
# What each player has rented from the stand today: login key -> {"day": ...,
# "vehicles": set}. One Sepian cent buys a vehicle for the whole day, so getting
# out and climbing back in costs nothing and a reloaded page keeps the keys.
RENTALS = {}
RENTALS_CAP = 600
# The Pedal Pedal: the Sunday bicycle race's purse. login key -> {"week": ...,
# "at": ..., "time": ...}, where week is the date of the Sunday whose purse has
# been won. Five Sepian cents to the winner, one purse per Sunday.
PEDAL = {}
PEDAL_CAP = 2000
PEDAL_PRIZE = 5
PEDAL_LAPS = 3
PEDAL_FLOOR = 120.0            # seconds: no honest three-lap run beats this
PEDAL_CEILING = 3600.0
# Video calls: a tiny store-and-forward box. Each name has a queue of offers,
# answers and hangups that only its owner can collect, proof in hand. Messages
# are dropped once read and expire after two minutes, so an unanswered call
# does not ring forever. The video itself never touches this server: the two
# browsers connect straight to each other with WebRTC.
SIGNALS = {}
SIGNAL_LOCK = threading.Lock()
SIGNAL_TTL = 120.0
SIGNAL_CAP = 60
SIGNAL_KINDS = ("offer", "answer", "hangup", "decline", "candidate")
# Town chat: a text message from one player to another. Unlike a call signal it
# is not dropped when read: each name keeps a short queue of what is waiting, and
# a browser asks for everything newer than the last id it saw. The transcript
# lives in the two browsers; this box is only the walk between them.
CHAT = {}
CHAT_LOCK = threading.Lock()
CHAT_SEQ = {"n": 0}
CHAT_TTL = 6 * 60 * 60
CHAT_CAP = 200
CHAT_TEXT = 400
CHAT_NAMES = 800

# The Sepian cent store: 10 Sepian cents for one US dollar, paid through Stripe
# Checkout. The secret key never reaches the page: a browser asks this server for
# a checkout link, and the cents are added only after Stripe says the session is
# paid. STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET come from .store.env beside
# the launcher, so they are never written into the game or the roster file.
STORE_RATE = 10                     # Sepian cents bought by one US dollar
STORE_CURRENCY = "usd"
STORE_PACKS = (
    {"id": "d1", "dollars": 1, "cents": 10},
    {"id": "d5", "dollars": 5, "cents": 50},
    {"id": "d10", "dollars": 10, "cents": 100},
)
# Managed Payments sells a saved Price, not an ad-hoc price_data line item, and
# still answers on Stripe's preview version: every store call that makes a
# product or opens a checkout says so in its Stripe-Version header. The tax code
# is what lets Stripe work out the sales tax, VAT or GST on a digital sale.
STORE_API_VERSION = "2026-02-25.preview"
STORE_TAX_CODE = "txcd_10103100"
# Checkout session id -> {key, cents, at}. A session is credited once, no matter
# whether the browser came back or only the webhook did. A receipt is kept for
# longer than any plausible replay of a ?bought= link, and even when the table
# is trimmed a receipt younger than a month is never dropped: forgetting one
# would let its link buy the same cents a second time.
PURCHASES = {}
PURCHASE_CAP = 20000
PURCHASE_KEEP = 400 * 24 * 60 * 60
PURCHASE_GRACE = 30 * 24 * 60 * 60
# One checkout at a time per name: a signed-in page cannot spin the owner's
# Stripe dashboard full of sessions.
STORE_LAST = {}
STORE_EVERY = 3.0
# Bundle id -> {mode, product, price, at}: the Stripe objects a bundle is sold
# through. Kept in the roster so a restart or a dozen visits reuse them instead
# of filling the owner's dashboard with a product per checkout. mode separates a
# live price from a test one, so a test checkout can never sell a live price.
PRICES = {}
# Where a buyer comes back to when the request's Host is not a known one. The
# public name is fixed, so a spoofed Host cannot redirect a checkout to another
# site.
PUBLIC_ORIGIN = "https://shelburne.sepian6.com"
STRIPE_API = "https://api.stripe.com/v1"
STRIPE_TIMEOUT = 20.0

# The browsers ask /ice for the addresses they may use. STUN is enough when the
# two networks allow a direct path; a TURN relay is what gets calls through
# mobile carriers and strict firewalls. Put GARY_TURN_URL, GARY_TURN_USER and
# GARY_TURN_PASS in the environment (or .turn.env beside the launcher) to offer
# one; they are never written into the page, so only /ice hands them out.
ICE_CACHE = {"at": 0.0, "servers": None}
ICE_TTL = 60.0
CF_ICE = {"expires": 0.0, "servers": None}
CF_ICE_WARNED = {"at": 0.0}


def today():
    return time.strftime("%Y-%m-%d", time.localtime())


def sunday():
    """The date of the Sunday whose Pedal Pedal purse is open this week."""
    now = time.localtime()
    back = 0 if now.tm_wday == 6 else now.tm_wday + 1
    noon = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 12, 0, 0, 0, 0, -1))
    return time.strftime("%Y-%m-%d", time.localtime(noon - back * 86400))


def wheel_name():
    """Today's winning name, or "" when the lane is still Wheel Lane."""
    with WHEEL_LOCK:
        if WHEEL.get("day") == today():
            return WHEEL.get("name") or ""
        return ""


def wheel_view():
    return {"day": today(), "name": wheel_name(), "street": DEFAULT_STREET}


def count(who):
    """Record this browser (if named) and return how many are around."""
    now = time.time()
    with LOCK:
        if who:
            SEEN[who] = now
        for key, when in list(SEEN.items()):
            if now - when > WINDOW:
                del SEEN[key]
        return len(SEEN)


def forget(who):
    with LOCK:
        SEEN.pop(who, None)


# Whether this process has looked at the roster file yet. A tool that imports
# this module to change one thing holds empty dicts until it reads; saving from
# that state once erased the whole town, so save_roster reads first.
LOADED = {"roster": False}


def load_roster():
    # Whatever happens below, this process has now looked at the file: a later
    # save must not be treated as "the town was never read".
    LOADED["roster"] = True
    try:
        with open(ROSTER_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    if isinstance(data.get("players"), dict) or isinstance(data.get("owners"), dict):
        players, owners = data.get("players"), data.get("owners")
    else:
        players, owners = data, {}      # a roster written before ownership
    if isinstance(players, dict):
        ROSTER.update({k: v for k, v in players.items() if isinstance(v, dict)})
    if isinstance(owners, dict):
        OWNERS.update({k: v for k, v in owners.items() if isinstance(v, str)})
    old = data.get("legacy") if isinstance(data, dict) else None
    if isinstance(old, dict):
        LEGACY.update({k: v for k, v in old.items() if isinstance(v, str)})
    sealed = data.get("portable") if isinstance(data, dict) else None
    if isinstance(sealed, list):
        PORTABLE.update(str(k) for k in sealed if isinstance(k, str))
    taken = data.get("taken") if isinstance(data, dict) else None
    if isinstance(taken, dict):
        for key, at in taken.items():
            TAKEN[str(key)] = number(at, 0, 0, 10 ** 12)
    wallets = data.get("cents") if isinstance(data, dict) else None
    if isinstance(wallets, dict):
        for key, value in wallets.items():
            if not isinstance(value, dict):
                continue
            try:
                balance = int(value.get("balance") or 0)
            except (TypeError, ValueError):
                balance = 0
            CENTS[str(key)] = {
                "balance": max(0, min(PURSE_CAP, balance)),
                "day": str(value.get("day") or "")[:10],
            }
    held = data.get("rentals") if isinstance(data, dict) else None
    if isinstance(held, dict):
        for key, value in held.items():
            if not isinstance(value, dict):
                continue
            vehicles = {str(v) for v in (value.get("vehicles") or [])
                        if str(v) in RENT_VEHICLES}
            if vehicles:
                RENTALS[str(key)] = {"day": str(value.get("day") or "")[:10],
                                     "vehicles": vehicles}
    raced = data.get("pedal") if isinstance(data, dict) else None
    if isinstance(raced, dict):
        for key, value in raced.items():
            if not isinstance(value, dict):
                continue
            PEDAL[str(key)] = {"week": str(value.get("week") or "")[:10],
                               "at": number(value.get("at"), 0, 0, 10 ** 12),
                               "time": number(value.get("time"), 0, 0, 10 ** 6)}
    saved = data.get("wheel") if isinstance(data, dict) else None
    if isinstance(saved, dict):
        WHEEL["day"] = str(saved.get("day") or "")[:10]
        WHEEL["name"] = " ".join(str(saved.get("name") or "").split())[:18]
    plantings = data.get("gardens") if isinstance(data, dict) else None
    if isinstance(plantings, dict):
        for key, value in plantings.items():
            if not isinstance(value, dict):
                continue
            name = " ".join(str(value.get("name") or "").split())[:18]
            if not name:
                continue
            GARDENS[key] = {
                "name": name,
                "day": str(value.get("day") or "")[:10],
                "flowers": clean_flowers(value.get("flowers")),
                "at": number(value.get("at"), 0, 0, 10 ** 12),
            }
    carried = data.get("carry") if isinstance(data, dict) else None
    if isinstance(carried, dict):
        for key, value in carried.items():
            item = clean_carry(value)
            if not item:
                continue
            name = " ".join(str(value.get("name") or "").split())[:18] or str(key)
            CARRY[str(key)] = dict(item, name=name,
                                   day=str(value.get("day") or "")[:10],
                                   at=number(value.get("at"), 0, 0, 10 ** 12))
    adverts = data.get("advertise") if isinstance(data, dict) else None
    if isinstance(adverts, list):
        for value in adverts[-ADVERTISE_CAP:]:
            if not isinstance(value, dict):
                continue
            ADVERTISE.append({
                "name": " ".join(str(value.get("name") or "").split())[:18],
                "contact": str(value.get("contact") or "")[:120],
                "note": str(value.get("note") or "")[:600],
                "at": number(value.get("at"), 0, 0, 10 ** 12),
            })
    worn = data.get("shirts") if isinstance(data, dict) else None
    if isinstance(worn, dict):
        for key, value in worn.items():
            if not isinstance(value, dict):
                continue
            name = " ".join(str(value.get("name") or "").split())[:18] or str(key)
            SHIRTS[str(key)] = {"name": name,
                                "at": number(value.get("at"), 0, 0, 10 ** 12)}
    bought = data.get("purchases") if isinstance(data, dict) else None
    if isinstance(bought, dict):
        for session_id, value in bought.items():
            if not isinstance(value, dict):
                continue
            try:
                cents = int(value.get("cents") or 0)
            except (TypeError, ValueError):
                cents = 0
            if cents <= 0:
                continue
            PURCHASES[str(session_id)[:120]] = {
                "key": str(value.get("key") or "")[:18],
                "cents": cents,
                "at": number(value.get("at"), 0, 0, 10 ** 12),
            }
    quoted = data.get("prices") if isinstance(data, dict) else None
    if isinstance(quoted, dict):
        for pack_id, value in quoted.items():
            if not isinstance(value, dict):
                continue
            price = str(value.get("price") or "")
            if not price:
                continue
            PRICES[str(pack_id)] = {
                "mode": "live" if str(value.get("mode") or "") == "live" else "test",
                "product": str(value.get("product") or ""),
                "price": price,
                "at": number(value.get("at"), 0, 0, 10 ** 12),
            }

    # A name with no recorded owner was written before ownership existed. It is
    # not proven, so it is not public: the browser that plays it claims it again
    # on its next sign-in, proof in hand.
    for key in [k for k in ROSTER if k not in OWNERS]:
        del ROSTER[key]


def save_roster():
    # Never write a town that was not read: a process that imported this module
    # and saved straight away would otherwise replace every name, purse and
    # ownership record with the empty dicts it started with.
    if not LOADED["roster"]:
        load_roster()
    # Copies, because a publish can be merging another player while this runs.
    data = {"players": dict(ROSTER), "owners": dict(OWNERS), "legacy": dict(LEGACY),
            "portable": sorted(PORTABLE),
            "taken": {k: round(v, 1) for k, v in TAKEN.items()},
            "wheel": dict(WHEEL),
            "gardens": {k: dict(v) for k, v in dict(GARDENS).items()},
            "carry": {k: dict(v) for k, v in dict(CARRY).items()},
            # A tee once bought is worn for good, so the receipt lives on disk.
            "shirts": {k: dict(v) for k, v in dict(SHIRTS).items()},
            # Notes written at the advertising board, so a restart keeps them.
            "advertise": [dict(v) for v in ADVERTISE[-ADVERTISE_CAP:]],
            "cents": {k: dict(v) for k, v in dict(CENTS).items()},
            # A paid checkout is credited once, so the receipt has to outlive the
            # process: a reload after paying must not buy the cents twice either.
            "purchases": {k: dict(v) for k, v in dict(PURCHASES).items()},
            # The stripe product and price behind each bundle: made once, kept,
            # and never remade just because the town was restarted.
            "prices": {k: dict(v) for k, v in dict(PRICES).items()},
            # A day's rental is paid for: a restart must not hand the car back
            # to the stand or charge for it twice.
            "rentals": {k: {"day": v.get("day"), "vehicles": sorted(v.get("vehicles") or [])}
                        for k, v in dict(RENTALS).items()},
            # The Sunday purse a name has already won, so a restart does not
            # hand the same week's five cents out twice.
            "pedal": {k: dict(v) for k, v in dict(PEDAL).items()}}
    try:
        with open(ROSTER_FILE + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(ROSTER_FILE + ".tmp", ROSTER_FILE)
    except OSError:
        pass


def clean_walker_name(raw):
    """The name a walker is kept under: two to eighteen visible characters."""
    name = " ".join(str(raw or "").split())[:18]
    return name if len(name) >= 2 else ""


def clean_walker_team(raw, fallback="buckland"):
    """A walker's side: Buckland west of mid-span, or Shelburne east of it."""
    team = str(raw or "").strip().lower()
    return team if team in WALKER_TEAMS else fallback


def clean_walker_history(raw):
    """The history plaques this walker has already found, each one once."""
    if not isinstance(raw, list):
        return []
    found = []
    for value in raw:
        site = str(value or "").strip().lower()
        if site in WALKER_HISTORY and site not in found:
            found.append(site)
    return found


def clean_walker_look(raw):
    """The customizer's whole sheet, checked down to the choices it offers."""
    raw = raw if isinstance(raw, dict) else {}

    def pick(field, values, fallback):
        value = str(raw.get(field) or "")
        return value if value in values else fallback

    def pick_index(field, count):
        try:
            value = int(raw.get(field))
        except (TypeError, ValueError):
            return 0
        return max(0, min(count - 1, value))

    return {
        "build": pick("build", WALKER_BUILDS, "boy"),
        "face": pick("face", WALKER_FACES, "oval"),
        "skin": pick_index("skin", WALKER_SKIN),
        "eye": pick_index("eye", WALKER_EYE_TONES),
        "hairStyle": pick("hairStyle", WALKER_HAIRS, "crop"),
        "hair": pick_index("hair", WALKER_HAIR_TONES),
        "outfit": pick("outfit", WALKER_OUTFITS, "parka"),
        "jacket": pick_index("jacket", WALKER_CLOTH_TONES),
    }


def load_walkers():
    """Read the walker book, dropping only entries that could never sign in."""
    try:
        with open(WALKERS_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    walkers = data.get("walkers") if isinstance(data, dict) else None
    if not isinstance(walkers, dict):
        return
    for key, entry in walkers.items():
        if not isinstance(entry, dict):
            continue
        name = clean_walker_name(entry.get("name"))
        salt = str(entry.get("salt") or "").lower()
        digest = str(entry.get("hash") or "").lower()
        if not name or len(salt) != 32 or len(digest) != 64:
            continue
        try:
            bytes.fromhex(salt)
        except ValueError:
            continue
        if any(c not in "0123456789abcdef" for c in digest):
            continue
        x = number(entry.get("x"), -40.0, -400.0, 400.0)
        WALKERS[name.lower()] = {
            "name": name,
            "salt": salt,
            "hash": digest,
            "look": clean_walker_look(entry.get("look")),
            "team": clean_walker_team(entry.get("team"),
                                      "buckland" if x < 0 else "shelburne"),
            "history": clean_walker_history(entry.get("history")),
            "at": number(entry.get("at"), 0, 0, 10 ** 12),
            "x": x,
            "z": number(entry.get("z"), 0.0, -400.0, 400.0),
            "heading": number(entry.get("heading"), math.pi / 2, -7.0, 7.0),
            "dir": 1 if number(entry.get("dir"), 1, -1, 1) >= 0 else -1,
            # Sessions do not survive a restart: everybody is signed out and
            # their walker picks up the stroll where the book last left it.
            "online": False,
            "token": "",
            "seen": 0.0,
            "tick": time.time(),
        }


def save_walkers():
    """Write the walker book atomically, so a restart cannot truncate it."""
    with WALKERS_LOCK:
        data = {"walkers": {
            k: {"name": v["name"], "salt": v["salt"], "hash": v["hash"],
                "look": dict(v["look"]),
                "team": clean_walker_team(v.get("team"),
                                          "buckland" if number(v.get("x"), -40.0, -400.0, 400.0) < 0 else "shelburne"),
                "history": clean_walker_history(v.get("history")),
                "x": round(number(v.get("x"), -40.0, -400.0, 400.0), 2),
                "z": round(number(v.get("z"), 0.0, -400.0, 400.0), 2),
                "heading": round(number(v.get("heading"), math.pi / 2, -7.0, 7.0), 3),
                "dir": 1 if number(v.get("dir"), 1, -1, 1) >= 0 else -1,
                "at": number(v.get("at"), 0, 0, 10 ** 12)}
            for k, v in WALKERS.items()}}
    try:
        with open(WALKERS_FILE + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(WALKERS_FILE + ".tmp", WALKERS_FILE)
    except OSError:
        pass


def walker_roam_z(key, x):
    """A gentle side-to-side path, stable for each name and the same on restart."""
    phase = (sum(key.encode("utf-8")) % 97) / 21.0
    return round(0.42 * math.sin(x * 0.09 + phase), 2)


def walker_tick(now=None):
    """Advance every unsigned walker along the span.

    Signed-in walkers stand where their browser last reported them. A walker
    whose hole in the presence window has gone cold, or who signed out, strolls
    from that spot by itself. This runs when the town is read, so a quiet server
    does no work and a returning client sees the time that passed.
    """
    now = time.time() if now is None else now
    released = False
    with WALKERS_LOCK:
        for key, entry in WALKERS.items():
            if entry.get("online"):
                if now - entry.get("seen", 0) <= WALKER_STALE:
                    entry["tick"] = now
                    continue
                entry["online"] = False
                entry["token"] = ""
                entry["tick"] = now
                released = True
            last = number(entry.get("tick"), now, 0, now)
            step = max(0.0, min(30.0, now - last))
            entry["tick"] = now
            if step <= 0:
                continue
            direction = 1 if entry.get("dir", 1) >= 0 else -1
            x = number(entry.get("x"), -40.0, -400.0, 400.0) + direction * WALKER_ROAM_SPEED * step
            if x >= WALKER_ROAM_LIMIT:
                x = WALKER_ROAM_LIMIT
                direction = -1
            elif x <= -WALKER_ROAM_LIMIT:
                x = -WALKER_ROAM_LIMIT
                direction = 1
            entry["x"] = round(x, 2)
            entry["z"] = walker_roam_z(key, x)
            entry["heading"] = round(math.pi / 2 * direction, 3)
            entry["dir"] = direction
    if released:
        save_walkers()


def walker_public(entry):
    """What another client may know: the look and place, never the password."""
    return {
        "name": entry["name"],
        "look": dict(entry["look"]),
        "team": clean_walker_team(entry.get("team")),
        "x": round(number(entry.get("x"), -40.0, -400.0, 400.0), 2),
        "z": round(number(entry.get("z"), 0.0, -400.0, 400.0), 2),
        "heading": round(number(entry.get("heading"), math.pi / 2, -7.0, 7.0), 3),
        "online": bool(entry.get("online")),
    }


def walker_population():
    """How many walkers live on each side, and the whole town together."""
    with WALKERS_LOCK:
        counts = {team: 0 for team in WALKER_TEAMS}
        for entry in WALKERS.values():
            counts[clean_walker_team(entry.get("team"))] += 1
    counts["total"] = counts["buckland"] + counts["shelburne"]
    return counts


def walker_scores():
    """The team score: five points for each plaque found by each teammate."""
    with WALKERS_LOCK:
        scores = {team: 0 for team in WALKER_TEAMS}
        for entry in WALKERS.values():
            team = clean_walker_team(entry.get("team"))
            scores[team] += WALKER_HISTORY_TEAM_POINTS * len(clean_walker_history(entry.get("history")))
    return scores


def walker_team_score(team):
    return walker_scores().get(clean_walker_team(team), 0)


def walker_enter(payload):
    """Create a walker, or sign back into one with its password.

    A new name is created with the sheet on screen. An existing name is opened
    only by the password that made it, and the sheet comes from the server, not
    from whatever the browser happened to be showing, so a walker looks the same
    on every visit and every device. The returned token is this visit's key to
    reporting a place and to signing out.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = clean_walker_name(payload.get("name"))
    password = str(payload.get("password") or "")
    if not name:
        return {"ok": False, "error": "Choose a name of at least two letters."}
    if not 4 <= len(password) <= 128:
        return {"ok": False, "error": "Use a password of four to 128 characters."}
    now = time.time()
    walker_tick(now)
    key = name.lower()
    with WALKERS_LOCK:
        entry = WALKERS.get(key)
        token = os.urandom(24).hex()
        if entry is not None:
            salt = bytes.fromhex(entry["salt"])
            digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                         salt, WALKER_ROUNDS).hex()
            if not hmac.compare_digest(digest, entry["hash"]):
                return {"ok": False, "error": "That password does not match this name."}
            team = clean_walker_team(entry.get("team"),
                                     "buckland" if number(entry.get("x"), -40.0, -400.0, 400.0) < 0 else "shelburne")
            spawn_x, spawn_z, spawn_heading = WALKER_TEAM_SPAWNS[team]
            entry["team"] = team
            entry["x"] = round(spawn_x, 2)
            entry["z"] = round(spawn_z, 2)
            entry["heading"] = spawn_heading
            entry["dir"] = 1 if spawn_heading > 0 else -1
            entry["token"] = hashlib.sha256(token.encode()).hexdigest()
            entry["online"] = True
            entry["seen"] = now
            entry["tick"] = now
            entry["at"] = round(now, 1)
            save_walkers()
            return {"ok": True, "created": False, "name": entry["name"],
                    "look": dict(entry["look"]), "team": team, "token": token,
                    "x": entry["x"], "z": entry["z"],
                    "heading": entry["heading"], "population": walker_population(),
                    "history": list(entry["history"]),
                    "points": WALKER_HISTORY_POINTS * len(entry["history"]),
                    "teamPoints": walker_team_score(team)}
        team = str(payload.get("team") or "").strip().lower()
        if team not in WALKER_TEAMS:
            return {"ok": False, "error": "Choose Team Buckland or Team Shelburne."}
        salt = os.urandom(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                     salt, WALKER_ROUNDS).hex()
        look = clean_walker_look(payload.get("look"))
        spawn_x, spawn_z, spawn_heading = WALKER_TEAM_SPAWNS[team]
        x = round(spawn_x, 2)
        entry = {"name": name, "salt": salt.hex(), "hash": digest,
                 "look": look, "team": team, "history": [], "at": round(now, 1), "x": x,
                 "z": round(spawn_z, 2), "heading": spawn_heading,
                 "dir": 1 if spawn_heading > 0 else -1, "online": True,
                 "token": hashlib.sha256(token.encode()).hexdigest(),
                 "seen": now, "tick": now}
        WALKERS[key] = entry
        if len(WALKERS) > WALKERS_CAP:
            old = sorted(WALKERS, key=lambda k: WALKERS[k].get("at", 0))
            for gone in old[:len(WALKERS) - WALKERS_CAP]:
                del WALKERS[gone]
        save_walkers()
        return {"ok": True, "created": True, "name": name, "look": look,
                "team": team, "token": token, "x": x, "z": entry["z"],
                "heading": entry["heading"], "population": walker_population(),
                "history": [], "points": 0, "teamPoints": walker_team_score(team)}


def walker_state(payload):
    """Take one signed-in walker's place, proving the token from its login."""
    payload = payload if isinstance(payload, dict) else {}
    name = clean_walker_name(payload.get("name"))
    token = str(payload.get("token") or "")
    if not name or len(token) < 16:
        return {"ok": False, "error": "Sign in to report a place."}
    stamp = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    with WALKERS_LOCK:
        entry = WALKERS.get(name.lower())
        if entry is None or not hmac.compare_digest(entry.get("token", ""), stamp):
            return {"ok": False, "error": "That walker is signed out."}
        entry["x"] = round(number(payload.get("x"), entry.get("x", -40.0), -400.0, 400.0), 2)
        entry["z"] = round(number(payload.get("z"), entry.get("z", 0.0), -400.0, 400.0), 2)
        entry["heading"] = round(number(payload.get("heading"), entry.get("heading", math.pi / 2), -7.0, 7.0), 3)
        entry["online"] = True
        entry["seen"] = now
        entry["tick"] = now
    return {"ok": True}


def walker_visit(payload):
    """Read one town-history plaque and bank its once-per-walker reward."""
    payload = payload if isinstance(payload, dict) else {}
    name = clean_walker_name(payload.get("name"))
    token = str(payload.get("token") or "")
    site = str(payload.get("site") or "").strip().lower()
    if not name or len(token) < 16:
        return {"ok": False, "error": "Sign in to read the town history."}
    if site not in WALKER_HISTORY:
        return {"ok": False, "error": "That history plaque is not part of the town walk."}
    stamp = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    with WALKERS_LOCK:
        entry = WALKERS.get(name.lower())
        if entry is None or not hmac.compare_digest(entry.get("token", ""), stamp):
            return {"ok": False, "error": "That walker is signed out."}
        history = clean_walker_history(entry.get("history"))
        awarded = site not in history
        if awarded:
            history.append(site)
            entry["history"] = history
            save_walkers()
        entry["online"] = True
        entry["seen"] = now
        entry["tick"] = now
        team = clean_walker_team(entry.get("team"))
        return {"ok": True, "site": site, "awarded": awarded,
                "history": list(history),
                "points": WALKER_HISTORY_POINTS * len(history),
                "teamPoints": walker_team_score(team), "team": team}


def walker_leave(payload):
    """Sign out: the walker stops reporting and starts its own stroll."""
    payload = payload if isinstance(payload, dict) else {}
    name = clean_walker_name(payload.get("name"))
    token = str(payload.get("token") or "")
    if not name or len(token) < 16:
        return {"ok": False, "error": "No walker to sign out."}
    stamp = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    with WALKERS_LOCK:
        entry = WALKERS.get(name.lower())
        if entry is None or not hmac.compare_digest(entry.get("token", ""), stamp):
            return {"ok": False, "error": "That walker is signed out."}
        entry["online"] = False
        entry["token"] = ""
        entry["seen"] = 0.0
        entry["tick"] = now
        save_walkers()
    return {"ok": True}


def walker_town(x=0.0, z=0.0):
    """The nearest walkers, signed in or strolling by themselves."""
    walker_tick()
    with WALKERS_LOCK:
        folks = [walker_public(entry) for entry in WALKERS.values()]
    folks.sort(key=lambda p: (p["x"] - x) ** 2 + (p["z"] - z) ** 2)
    return folks[:WALKER_TOWN_CAP]


def number(value, fallback, low, high):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return fallback
    if value != value or value in (float("inf"), float("-inf")):
        return fallback
    return max(low, min(high, value))


def tint(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 0
    return value if 0 <= value <= 15 else 0


def clean_player(raw):
    """One published character, or None when it has no usable name."""
    if not isinstance(raw, dict):
        return None
    name = " ".join(str(raw.get("name") or "").split())[:18]
    if not name:
        return None
    return name.lower(), {
        "name": name,
        "x": round(number(raw.get("x"), 0.0, -400.0, 400.0), 2),
        "z": round(number(raw.get("z"), -2.0, -400.0, 400.0), 2),
        "facing": round(number(raw.get("facing"), 3.14, -7.0, 7.0), 3),
        "body": tint(raw.get("body")),
        "accent": tint(raw.get("accent")),
        "eye": tint(raw.get("eye")),
        "hair": tint(raw.get("hair")),
        "hairColor": tint(raw.get("hairColor")),
        "outfit": tint(raw.get("outfit")),
        "outfitColor": tint(raw.get("outfitColor")),
        "at": round(time.time(), 1),
    }


def clean_flowers(raw):
    """At most three [bed, slot, kind] placements, each inside the garden."""
    out = []
    if not isinstance(raw, list):
        return out
    for item in raw[:6]:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            continue
        try:
            bed, slot, kind = (int(v) for v in item)
        except (TypeError, ValueError):
            continue
        if not (0 <= bed <= 2 and 0 <= slot <= 2 and 0 <= kind < GARDEN_KINDS):
            continue
        if any(f[0] == bed and f[1] == slot for f in out):
            continue
        out.append([bed, slot, kind])
    return out[:3]


def clean_proof(raw, field="proof"):
    """The hashed ownership secret from a request, or ""."""
    proof = raw.get(field) if isinstance(raw, dict) else None
    if not isinstance(proof, str):
        return ""
    proof = proof.strip()
    if not 16 <= len(proof) <= 256 or not proof.isascii():
        return ""
    return hashlib.sha256(proof.encode("ascii")).hexdigest()


PASSWORD_PROOF = re.compile(r"p[0-9a-f]{64}\Z")


def password_proof(raw, field="proof"):
    """True when the request carries a proof derived from the password itself.

    The page derives it with PBKDF2 from the password alone, so the same
    password gives the same proof on every device. A proof from before that was
    salted per device and has a different shape, which is how the server tells
    a login that can travel between devices from one that cannot.
    """
    proof = raw.get(field) if isinstance(raw, dict) else None
    if not isinstance(proof, str):
        return False
    return bool(PASSWORD_PROOF.match(proof.strip()))


def seal(key, portable):
    """Record that a name is held by its password proof, once it has settled.

    A name taken over from an old per-device proof is left open for a while so
    the person who really knows its password can take it back; after that the
    next proven visit seals it, and no other proof can take it again.
    """
    if not portable:
        return
    if time.time() - TAKEN.get(key, 0) < TAKEOVER_GRACE:
        return
    PORTABLE.add(key)


def proven(key, proof, legacy=""):
    """True when this request may spend from or publish as the name.

    A name is owned by one portable proof derived from its password, so every
    device that knows the password presents the same one. Names claimed before
    that existed also keep their old per-device proof, and a browser offering
    both upgrades the name to the portable proof without being locked out.
    """
    owner = OWNERS.get(key)
    if owner is None:
        return False
    if proof and hmac.compare_digest(owner, proof):
        return True
    old = LEGACY.get(key) or ""
    if old and proof and hmac.compare_digest(old, proof):
        return True
    if legacy and hmac.compare_digest(owner, legacy):
        if proof and not hmac.compare_digest(owner, proof):
            LEGACY[key] = owner
            OWNERS[key] = proof
        return True
    if legacy and old and hmac.compare_digest(old, legacy):
        return True
    return False


def publish_roster(payload):
    """Merge only the names a browser proves it owns into the town roster.

    A name belongs to the first proof presented for it, and every later
    position or colour has to come with the same proof. Without it a publish
    is refused, so one visitor cannot move or repaint another player. The one
    exception is a name still held by an old per-device proof, which a second
    login carrying the password proof takes over instead of being refused.
    """
    players = payload.get("players") if isinstance(payload, dict) else None
    if not isinstance(players, list):
        players = []
    rejected = 0
    with ROSTER_LOCK:
        for raw in players[:64]:
            proof = clean_proof(raw)
            legacy = clean_proof(raw, "proofLegacy")
            portable = password_proof(raw)
            cleaned = clean_player(raw) if proof else None
            if not cleaned:
                rejected += 1
                continue
            key, entry = cleaned
            if OWNERS.get(key) is None:
                OWNERS[key] = proof           # the first proof claims the name
                LEGACY.pop(key, None)
                TAKEN.pop(key, None)
                if portable:
                    PORTABLE.add(key)
            elif proven(key, proof, legacy):
                seal(key, portable)
            elif portable and key not in PORTABLE:
                # The name is still held by an old per-device proof, which no
                # second device can reproduce. A login carrying the password
                # proof takes the name over instead of being locked out, and
                # the record it could not match goes, so one name has one
                # owner again.
                OWNERS[key] = proof
                LEGACY.pop(key, None)
                TAKEN[key] = time.time()
            else:
                rejected += 1                 # someone else's name: ignored
                continue
            ROSTER[key] = entry
            # Showing up is what earns the day's cents, so only this name is paid.
            grant_daily_cents(key)
        if len(ROSTER) > ROSTER_CAP:
            # Only the town view is trimmed. Ownership, the old proof and the
            # purse stay: a crowd of names must never be able to push somebody
            # out of ownership and leave their name free to take.
            old = sorted(ROSTER, key=lambda k: ROSTER[k].get("at", 0))
            for key in old[:len(ROSTER) - ROSTER_CAP]:
                del ROSTER[key]
        save_roster()
    return roster_view()


def grant_daily_cents(key):
    """Pay one name the 4 cents for the first time it is in town that day.

    Only the name that actually signed in is paid: a character nobody logs in
    as must not quietly collect a purse in absentia, and merely reading the
    roster is not a login.
    """
    key = str(key or "").strip().lower()
    if not key:
        return
    day = today()
    with ROSTER_LOCK:
        wallet = CENTS.setdefault(key, {"balance": 0, "day": ""})
        if wallet.get("day") == day:
            return
        wallet["balance"] = min(PURSE_CAP, int(wallet.get("balance") or 0) + DAILY_CENTS)
        wallet["day"] = day
        save_roster()


def roster_view():
    day = today()
    with ROSTER_LOCK:
        players = []
        for key in sorted(ROSTER):
            entry = dict(ROSTER[key],
                         cents=int((CENTS.get(key) or {}).get("balance") or 0))
            if key in SHIRTS:
                entry["shirt"] = True
            item = CARRY.get(key)
            if item and item.get("day") == day:
                entry["carry"] = {"kind": item.get("kind"), "color": item.get("color")}
            held = RENTALS.get(key)
            if held and held.get("day") == day and held.get("vehicles"):
                entry["rent"] = sorted(held["vehicles"])
            players.append(entry)
        return players


def read_roster():
    return roster_view()


def gift_cents(payload):
    """Move cents from one owned name to another, proof in hand."""
    payload = payload if isinstance(payload, dict) else {}
    sender = " ".join(str(payload.get("from") or "").split())[:18]
    recipient = " ".join(str(payload.get("to") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not sender or not recipient or not proof:
        return {"ok": False, "error": "Sign in before sending Sepian cents."}
    try:
        amount = int(payload.get("amount"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "A gift needs a whole number of cents."}
    if amount < 1:
        return {"ok": False, "error": "Gifts are at least one cent."}
    from_key, to_key = sender.lower(), recipient.lower()
    if from_key == to_key:
        return {"ok": False, "error": "You cannot gift yourself."}
    with ROSTER_LOCK:
        if not proven(from_key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        if to_key not in OWNERS and to_key not in ROSTER:
            return {"ok": False, "error": "Nobody in town has that name."}
        grant_daily_cents(from_key)
        wallet = CENTS.setdefault(from_key, {"balance": 0, "day": today()})
        if amount > int(wallet.get("balance") or 0):
            return {"ok": False, "balance": int(wallet.get("balance") or 0),
                    "error": "Not enough Sepian cents."}
        wallet["balance"] = int(wallet.get("balance") or 0) - amount
        target = CENTS.setdefault(to_key, {"balance": 0, "day": today()})
        target["balance"] = min(PURSE_CAP, int(target.get("balance") or 0) + amount)
        target_name = (ROSTER.get(to_key) or {}).get("name") or recipient
        save_roster()
        return {"ok": True, "amount": amount, "to": target_name,
                "balance": wallet["balance"], "players": roster_view()}


def ride_ferris(payload):
    """Take one Sepian cent for a turn on the entrance wheel.

    The fare is checked against the same ownership proof the roster uses, so
    nobody can spend another player's purse or buy a ride with a stale page.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before buying a ride."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        if balance < 1:
            return {"ok": False, "balance": balance,
                    "error": "The Ferris wheel takes one Sepian cent."}
        wallet["balance"] = balance - 1
        save_roster()
        return {"ok": True, "fare": 1, "balance": wallet["balance"],
                "players": roster_view()}


def coaster_ride(payload):
    """Take two Sepian cents for a lap of the coaster.

    The fare is checked against the same ownership proof the roster uses, so
    nobody can spend another player's purse or ride on a stale page.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before buying a ride."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        if balance < 2:
            return {"ok": False, "balance": balance,
                    "error": "The coaster takes two Sepian cents."}
        wallet["balance"] = balance - 2
        save_roster()
        return {"ok": True, "fare": 2, "balance": wallet["balance"],
                "players": roster_view()}


def buy_snapshot(payload):
    """Sell a snapshot of the ride for one Sepian cent, kept in the hand.

    The photograph is one of the things a character can carry, so it comes back
    in the roster with the flowers and balloons and is still in hand tomorrow
    only if the purse buys another. The cent is checked against the same
    ownership proof the rest of the purse uses.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before buying a snapshot."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        if balance < 1:
            return {"ok": False, "balance": balance,
                    "error": "A snapshot takes one Sepian cent."}
        wallet["balance"] = balance - 1
        CARRY[key] = {"name": name, "day": today(), "kind": "photo", "color": 0,
                      "at": round(time.time(), 1)}
        if len(CARRY) > CARRY_CAP:
            old = sorted(CARRY, key=lambda k: CARRY[k].get("at", 0))
            for gone in old[:len(CARRY) - CARRY_CAP]:
                del CARRY[gone]
        save_roster()
        return {"ok": True, "fare": 1, "balance": wallet["balance"],
                "carry": {"kind": "photo", "color": 0},
                "players": roster_view()}


def buy_tshirt(payload):
    """Sell the souvenir tee for fifty Sepian cents and keep it worn.

    The money is checked against the same ownership proof the rest of the purse
    uses, so a stale tab or a borrowed name cannot buy on somebody else's cents,
    and a tee already bought is never charged for twice.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before buying a shirt."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        if key in SHIRTS:
            return {"ok": True, "fare": 0, "balance": balance, "shirt": True,
                    "already": True, "players": roster_view()}
        if balance < SHIRT_PRICE:
            return {"ok": False, "balance": balance,
                    "error": "A tee is %d Sepian cents." % SHIRT_PRICE}
        wallet["balance"] = balance - SHIRT_PRICE
        SHIRTS[key] = {"name": name, "at": round(time.time(), 1)}
        if len(SHIRTS) > SHIRT_CAP:
            old = sorted(SHIRTS, key=lambda k: SHIRTS[k].get("at", 0))
            for gone in old[:len(SHIRTS) - SHIRT_CAP]:
                del SHIRTS[gone]
        save_roster()
        return {"ok": True, "fare": SHIRT_PRICE, "balance": wallet["balance"],
                "shirt": True, "players": roster_view()}


def advertise_request(payload):
    """Take a note from the board in the road and keep it for the creators.

    Nobody is charged and no name is required: an advertiser may be a shop that
    has not made a character yet. The note is stored with the town and printed
    once to the service log, so it is readable either way.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    contact = str(payload.get("contact") or "").strip()[:120]
    note = str(payload.get("note") or "").strip()[:600]
    if not contact and not note:
        return {"ok": False,
                "error": "Leave a way to reach you, or a note about what you would advertise."}
    row = {"name": name, "contact": contact, "note": note,
           "at": round(time.time(), 1)}
    with ADVERTISE_LOCK:
        ADVERTISE.append(row)
        if len(ADVERTISE) > ADVERTISE_CAP:
            del ADVERTISE[:len(ADVERTISE) - ADVERTISE_CAP]
    save_roster()
    print("[ADVERTISE] from %s | reach %s | %s"
          % (name or "(no character)", contact or "(none)", note[:200]), flush=True)
    return {"ok": True, "at": row["at"], "count": len(ADVERTISE)}


ARCADE_MACHINES = ("mole", "skee", "pinball")


def arcade_play(payload):
    """Take one Sepian cent for a turn at an arcade cabinet.

    The fare is checked against the same ownership proof the roster uses, so a
    reloaded page, a borrowed name or a stale tab cannot play on somebody
    else's purse.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    machine = str(payload.get("machine") or "")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before playing."}
    if machine not in ARCADE_MACHINES:
        return {"ok": False, "error": "There is no such machine in the arcade."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        if balance < 1:
            return {"ok": False, "balance": balance,
                    "error": "Every machine in the arcade takes one Sepian cent."}
        wallet["balance"] = balance - 1
        save_roster()
        return {"ok": True, "machine": machine, "fare": 1,
                "balance": wallet["balance"], "players": roster_view()}


BOWLING_FRAMES = 10


def bowling_play(payload):
    """Take one Sepian cent for a ten-frame game on the lanes.

    The fare is checked against the same ownership proof the roster uses, so a
    reloaded page, a borrowed name or a stale tab cannot bowl on somebody
    else's purse.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before bowling."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        if balance < 1:
            return {"ok": False, "balance": balance,
                    "error": "A game of bowling takes one Sepian cent."}
        wallet["balance"] = balance - 1
        save_roster()
        return {"ok": True, "fare": 1, "frames": BOWLING_FRAMES,
                "balance": wallet["balance"], "players": roster_view()}


RENT_VEHICLES = ("car", "buggy", "tank")


def rent_vehicle(payload):
    """Take one Sepian cent for a whole day's rental from the stand.

    Same ownership proof as the rest of the purse, so a reloaded page or a
    borrowed name cannot drive off on somebody else's cents. The rental is kept
    for the day, so asking for the same vehicle again costs nothing; the day
    turning over is what ends it.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    vehicle = str(payload.get("vehicle") or "")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before renting a car."}
    if vehicle not in RENT_VEHICLES:
        return {"ok": False, "error": "The stand has no such vehicle."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        day = today()
        held = RENTALS.get(key)
        if not held or held.get("day") != day:
            held = {"day": day, "vehicles": set()}
            RENTALS[key] = held
        if len(RENTALS) > RENTALS_CAP:
            for stale in [k for k, v in RENTALS.items() if v.get("day") != day]:
                RENTALS.pop(stale, None)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": day})
        balance = int(wallet.get("balance") or 0)
        already = vehicle in held["vehicles"]
        if not already:
            if balance < 1:
                return {"ok": False, "balance": balance,
                        "error": "A day's rental takes one Sepian cent."}
            wallet["balance"] = balance - 1
            held["vehicles"].add(vehicle)
            save_roster()
        return {"ok": True, "vehicle": vehicle, "charged": not already,
                "fare": 0 if already else 1, "day": day,
                "rented": sorted(held["vehicles"]),
                "balance": wallet["balance"], "players": roster_view()}


def pedal_race(payload):
    """Pay the Pedal Pedal purse: five Sepian cents, one purse a Sunday.

    The town cannot watch the race itself, so the run is taken on its word as
    far as it can be: three laps, and a clock no bicycle beats. What is checked
    for real is the purse \u2014 the same ownership proof as the rest of the
    cents, and only one purse per Sunday, so a reloaded page cannot bank the
    five cents twice and nobody else can bank them for you.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before racing the Pedal Pedal."}
    try:
        laps = int(payload.get("laps"))
        elapsed = float(payload.get("time"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "That race did not finish."}
    if laps < PEDAL_LAPS or not PEDAL_FLOOR <= elapsed <= PEDAL_CEILING:
        return {"ok": False, "error": "Three laps, and the clock has to agree."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to race under."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        week = sunday()
        if (PEDAL.get(key) or {}).get("week") == week:
            return {"ok": True, "paid": False, "prize": PEDAL_PRIZE,
                    "balance": balance, "week": week,
                    "note": "This Sunday's purse is already yours.",
                    "players": roster_view()}
        wallet["balance"] = min(PURSE_CAP, balance + PEDAL_PRIZE)
        PEDAL[key] = {"week": week, "at": round(time.time(), 1),
                      "time": round(elapsed, 1)}
        if len(PEDAL) > PEDAL_CAP:
            old = sorted(PEDAL, key=lambda k: PEDAL[k].get("at", 0))
            for gone in old[:len(PEDAL) - PEDAL_CAP]:
                del PEDAL[gone]
        save_roster()
        return {"ok": True, "paid": True, "prize": PEDAL_PRIZE,
                "balance": wallet["balance"], "week": week,
                "players": roster_view()}


def clean_carry(raw):
    """One carried flower or balloon, or None when it is neither."""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "")
    if kind not in CARRY_KINDS:
        return None
    try:
        color = int(raw.get("color"))
    except (TypeError, ValueError):
        return None
    if not 0 <= color < CARRY_COLORS:
        return None
    return {"kind": kind, "color": color}


def buy_carry(payload):
    """Sell a flower or a balloon, in the buyer's colour, for one Sepian cent.

    The cent is checked against the same ownership proof the roster uses, so
    nobody can spend another player's purse, and the item is kept for the day.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    kind = str(payload.get("kind") or "")
    if not name or not proof:
        return {"ok": False, "error": "Sign in before buying something to carry."}
    if kind not in CARRY_KINDS:
        return {"ok": False, "error": "A flower or a balloon, nothing else."}
    try:
        color = int(payload.get("color"))
    except (TypeError, ValueError):
        color = -1
    if not 0 <= color < CARRY_COLORS:
        return {"ok": False, "error": "Pick one of the colours on the cart."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to spend from."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        balance = int(wallet.get("balance") or 0)
        if balance < 1:
            return {"ok": False, "balance": balance,
                    "error": "A flower or a balloon takes one Sepian cent."}
        wallet["balance"] = balance - 1
        CARRY[key] = {"name": name, "day": today(), "kind": kind, "color": color,
                      "at": round(time.time(), 1)}
        if len(CARRY) > CARRY_CAP:
            old = sorted(CARRY, key=lambda k: CARRY[k].get("at", 0))
            for gone in old[:len(CARRY) - CARRY_CAP]:
                del CARRY[gone]
        save_roster()
        return {"ok": True, "fare": 1, "balance": wallet["balance"],
                "carry": {"kind": kind, "color": color}, "players": roster_view()}


def owns_name(name, proof, legacy="", portable=False):
    """True when this proof may write under this name, claiming it if new."""
    key = name.lower()
    with ROSTER_LOCK:
        if OWNERS.get(key) is None:
            if not proof:
                return False
            OWNERS[key] = proof           # the first proof claims the name
            LEGACY.pop(key, None)
            TAKEN.pop(key, None)
            if portable:
                PORTABLE.add(key)
            return True
        if proven(key, proof, legacy):
            seal(key, portable)
            return True
        return False


def claim_wheel(payload):
    """Name the side street for the day, once, for the first signed spinner.

    The name arrives with the same ownership proof the roster uses, so one
    visitor cannot put somebody else's name on the sign. Every later spin gets
    the day's name back with won=False, and after midnight the lane is Wheel
    Lane again until the new day's first spin.
    """
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    day = today()
    if not name or not proof:
        return {"won": False, "day": day, "name": wheel_name(),
                "error": "Sign in before spinning the wheel."}
    if not owns_name(name, proof, legacy, password_proof(payload)):
        # Say so plainly: a wheel that lands on nothing all day with no reason
        # reads as a broken wheel, not as an unproven name.
        return {"won": False, "day": day, "name": wheel_name(),
                "error": "That name is not yours to spin with."}
    with WHEEL_LOCK:
        current = wheel_name()
        if WHEEL.get("day") == day and current:
            return {"won": False, "day": day, "name": current}
        WHEEL["day"] = day
        WHEEL["name"] = name
        save_roster()
        return {"won": True, "day": day, "name": name}


def garden_view():
    """Today's plantings, everyone's, oldest first."""
    day = today()
    with GARDEN_LOCK:
        for key in [k for k, v in GARDENS.items() if v.get("day") != day]:
            del GARDENS[key]
        gardens = [{"name": GARDENS[k]["name"], "flowers": GARDENS[k]["flowers"]}
                   for k in sorted(GARDENS)]
    return {"day": day, "gardens": gardens}


def publish_garden(payload):
    """Replace one player's three flowers for the day, proof in hand."""
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof or not owns_name(name, proof, legacy, password_proof(payload)):
        return garden_view()
    flowers = clean_flowers(payload.get("flowers"))
    with GARDEN_LOCK:
        GARDENS[name.lower()] = {"name": name, "day": today(),
                                 "flowers": flowers, "at": round(time.time(), 1)}
        if len(GARDENS) > GARDEN_CAP:
            old = sorted(GARDENS, key=lambda k: GARDENS[k].get("at", 0))
            for key in old[:len(GARDENS) - GARDEN_CAP]:
                del GARDENS[key]
        save_roster()
    return garden_view()


def static_turn():
    """A relay whose fixed username and password were put in the environment."""
    url = (os.environ.get("GARY_TURN_URL") or "").strip()
    user = (os.environ.get("GARY_TURN_USER") or "").strip()
    secret = (os.environ.get("GARY_TURN_PASS") or "").strip()
    if not (url and user and secret):
        return []
    out = []
    for line in url.split(","):
        line = line.strip()
        if line:
            out.append({"urls": line, "username": user, "credential": secret})
    return out


def coturn_rest():
    """Time-limited credentials for a coturn relay using its shared secret.

    coturn is started with use-auth-secret/static-auth-secret; browsers get a
    username that is an expiry stamp and a credential that is its HMAC, so the
    secret itself never leaves this machine.
    """
    urls = [u.strip() for u in (os.environ.get("GARY_TURN_URL") or "").split(",") if u.strip()]
    secret = (os.environ.get("GARY_TURN_SECRET") or "").strip()
    if not urls or not secret:
        return []
    try:
        ttl = int(os.environ.get("GARY_TURN_TTL") or 43200)
    except ValueError:
        ttl = 43200
    ttl = max(300, min(ttl, 172800))
    username = str(int(time.time()) + ttl)
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    credential = base64.b64encode(digest).decode()
    return [{"urls": urls, "username": username, "credential": credential}]


def cloudflare_turn():
    """Short-lived relay credentials minted from a Cloudflare TURN key.

    The TURN key ID and its API token stay on this machine; browsers only ever
    receive the temporary username/credential, which expires by itself.
    """
    now = time.time()
    if CF_ICE["servers"] and now < CF_ICE["expires"]:
        return CF_ICE["servers"]
    key = (os.environ.get("GARY_CF_TURN_KEY") or "").strip()
    token = (os.environ.get("GARY_CF_TURN_TOKEN") or "").strip()
    if not key or not token:
        return None
    try:
        ttl = int(os.environ.get("GARY_CF_TURN_TTL") or 86400)
    except ValueError:
        ttl = 86400
    ttl = max(300, min(ttl, 172800))          # Cloudflare allows 1 second .. 48 hours
    base = (os.environ.get("GARY_CF_TURN_API") or "https://rtc.live.cloudflare.com").rstrip("/")
    url = f"{base}/v1/turn/keys/{quote(key, safe='')}/credentials/generate-ice-servers"
    request = urllib.request.Request(
        url,
        data=json.dumps({"ttl": ttl}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.loads(response.read().decode("utf-8") or "{}")
        servers = data.get("iceServers")
        if not isinstance(servers, list) or not servers:
            raise ValueError("no iceServers in the reply")
        cleaned = []
        for server in servers:
            if not isinstance(server, dict):
                continue
            urls = server.get("urls")
            if isinstance(urls, str):
                urls = [urls]
            if not isinstance(urls, list):
                continue
            # Port 53 is refused by some browsers, so it is not offered.
            urls = [u for u in urls if isinstance(u, str) and ":53" not in u]
            if not urls:
                continue
            item = {"urls": urls}
            if server.get("username"):
                item["username"] = server["username"]
            if server.get("credential"):
                item["credential"] = server["credential"]
            cleaned.append(item)
        if not cleaned:
            raise ValueError("no usable relay addresses")
        CF_ICE["servers"] = cleaned
        CF_ICE["expires"] = now + max(60, ttl - 600)
        return cleaned
    except Exception as err:                  # a relay is optional, never fatal
        if now - CF_ICE_WARNED["at"] > 300:
            CF_ICE_WARNED["at"] = now
            print(f"video: Cloudflare TURN credentials unavailable ({err})", flush=True)
        return CF_ICE["servers"]              # an older set, if it is still valid


def ice_servers():
    """STUN by default, plus a relay when one has been configured."""
    servers = [
        {"urls": ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"]},
        {"urls": "stun:stun.cloudflare.com:3478"},
    ]
    rest = coturn_rest()
    if rest:
        # Short-lived coturn credentials win over a fixed username/password for
        # the same relay, so a browser is never handed two conflicting sets.
        servers.extend(rest)
    else:
        servers.extend(static_turn())
    relay = cloudflare_turn()
    if relay:
        servers.extend(relay)
    return servers


def relay_label():
    if ((os.environ.get("GARY_CF_TURN_KEY") or "").strip() and
            (os.environ.get("GARY_CF_TURN_TOKEN") or "").strip()):
        return "with a Cloudflare TURN relay"
    if coturn_rest():
        return "with a coturn relay (short-lived credentials)"
    if static_turn():
        return "with a static TURN relay"
    return "STUN only (no TURN relay configured)"


def ice_view():
    now = time.time()
    if ICE_CACHE["servers"] is None or now - ICE_CACHE["at"] > ICE_TTL:
        ICE_CACHE["servers"] = ice_servers()
        ICE_CACHE["at"] = now
    return {"iceServers": ICE_CACHE["servers"]}


def _fresh_signals(queue, now):
    return [m for m in queue if now - m.get("at", 0) < SIGNAL_TTL]


def send_signal(payload):
    """Leave one call message for another name, proof in hand."""
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    target = " ".join(str(payload.get("to") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    kind = str(payload.get("kind") or "")
    if kind not in SIGNAL_KINDS:
        return {"ok": False, "error": "Unknown call signal."}
    if not name or not target or not proof:
        return {"ok": False, "error": "Sign in before calling."}
    if target.lower() == name.lower():
        return {"ok": False, "error": "You cannot call yourself."}
    if not owns_name(name, proof, legacy, password_proof(payload)):
        return {"ok": False, "error": "That name is not yours to call from."}
    sdp = payload.get("sdp")
    if kind in ("offer", "answer", "candidate"):
        if not isinstance(sdp, str) or not sdp:
            return {"ok": False, "error": "That call had no description."}
        if len(sdp) > (30000 if kind in ("offer", "answer") else 2000):
            return {"ok": False, "error": "That call description was too large."}
    item = {"from": name, "kind": kind, "at": round(time.time(), 1)}
    if isinstance(sdp, str) and kind in ("offer", "answer", "candidate"):
        item["sdp"] = sdp
    now = time.time()
    with SIGNAL_LOCK:
        for key in list(SIGNALS):
            SIGNALS[key] = _fresh_signals(SIGNALS[key], now)
            if not SIGNALS[key]:
                del SIGNALS[key]
        queue = SIGNALS.setdefault(target.lower(), [])
        queue.append(item)
        if len(queue) > SIGNAL_CAP:
            del queue[:len(queue) - SIGNAL_CAP]
    return {"ok": True, "to": target}


def read_signals(payload):
    """Take the messages waiting for this name; reading them clears them."""
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    if not name or not proof:
        return {"ok": False, "error": "That name is not yours.", "messages": []}
    # Reading never claims a name: only the proof already on record may collect
    # its calls, so a stranger cannot squat an unclaimed name through this door.
    with ROSTER_LOCK:
        if not proven(name.lower(), proof, legacy):
            return {"ok": False, "error": "That name is not yours.", "messages": []}
    now = time.time()
    with SIGNAL_LOCK:
        queue = SIGNALS.pop(name.lower(), [])
        messages = _fresh_signals(queue, now)
    return {"ok": True, "messages": messages}


def _fresh_chat(queue, now):
    return [m for m in queue if now - m.get("at", 0) < CHAT_TTL]


def send_chat(payload):
    """Leave one text message for another name, proof in hand."""
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    target = " ".join(str(payload.get("to") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    text = " ".join(str(payload.get("text") or "").split())[:CHAT_TEXT]
    if not name or not target or not proof:
        return {"ok": False, "error": "Sign in before chatting."}
    if target.lower() == name.lower():
        return {"ok": False, "error": "You cannot message yourself."}
    if not owns_name(name, proof, legacy, password_proof(payload)):
        return {"ok": False, "error": "That name is not yours to chat from."}
    if not text:
        return {"ok": False, "error": "Write something first."}
    now = time.time()
    with CHAT_LOCK:
        CHAT_SEQ["n"] += 1
        item = {"id": CHAT_SEQ["n"], "from": name, "to": target,
                "text": text, "at": round(now, 1)}
        queue = CHAT.setdefault(target.lower(), [])
        queue.append(item)
        del queue[:-CHAT_CAP]
        # Names that stopped playing should not leave queues behind forever.
        for key in list(CHAT):
            CHAT[key] = _fresh_chat(CHAT[key], now)
            if not CHAT[key]:
                del CHAT[key]
        if len(CHAT) > CHAT_NAMES:
            for key in list(CHAT)[:len(CHAT) - CHAT_NAMES]:
                del CHAT[key]
    return {"ok": True, "to": target, "id": item["id"]}


def read_chat(payload):
    """Hand back the messages for this name newer than the last id it saw."""
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    since = number(payload.get("since"), 0, 0, 10 ** 12)
    if not name or not proof:
        return {"ok": False, "error": "That name is not yours.", "messages": []}
    # Only the proof already on record may collect its messages, so a stranger
    # cannot read a name through this door.
    with ROSTER_LOCK:
        if not proven(name.lower(), proof, legacy):
            return {"ok": False, "error": "That name is not yours.", "messages": []}
    now = time.time()
    messages = []
    with CHAT_LOCK:
        for key in list(CHAT):
            fresh = _fresh_chat(CHAT[key], now)
            if key == name.lower():
                messages = [m for m in fresh if m.get("id", 0) > since]
            if fresh:
                CHAT[key] = fresh[-CHAT_CAP:]
            else:
                del CHAT[key]
    return {"ok": True, "messages": messages}


def store_key():
    return (os.environ.get("STRIPE_SECRET_KEY") or "").strip()


def store_view():
    """What the page needs to draw the store, and nothing that is secret."""
    return {"open": bool(store_key()), "rate": STORE_RATE,
            "currency": STORE_CURRENCY,
            "packs": [dict(pack) for pack in STORE_PACKS]}


def stripe_api(method, path, params=None, api_version=None):
    """One call to Stripe's REST API with the owner's secret key.

    Kept in one place so the key is read from the environment and never written
    into a page, a log line or the roster file, and so the store can be tested
    without a network. api_version pins one call to the preview version that
    carries managed payments; every other call uses the account's default.
    """
    key = store_key()
    if not key:
        raise RuntimeError("the store is not open")
    data = None
    headers = {"Authorization": "Bearer " + key}
    if api_version:
        headers["Stripe-Version"] = api_version
    if method == "POST":
        data = urlencode(params or {}, doseq=True).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = urllib.request.Request(STRIPE_API + path, data=data,
                                     headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=STRIPE_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as err:
        # Stripe puts a readable reason in the body and never echoes the key.
        try:
            detail = json.loads(err.read().decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            detail = {}
        message = ((detail.get("error") or {}).get("message") or "").strip()
        raise RuntimeError(message or ("Stripe answered %s" % err.code))


def origin_of(handler):
    """The public address to come back to after paying.

    Behind the tunnel the browser's Host is the public hostname and Cloudflare
    says the request was https. GARY_APP_ORIGIN pins it when the two differ.
    Any other Host is not believed: a checkout must never be sent back to a
    site that merely asked nicely.
    """
    fixed = (os.environ.get("GARY_APP_ORIGIN") or "").strip().rstrip("/")
    if fixed.startswith("http://") or fixed.startswith("https://"):
        return fixed
    host = (handler.headers.get("Host") or "").strip()
    if not re.match(r"^[A-Za-z0-9.\-]+(:[0-9]{1,5})?$", host):
        return PUBLIC_ORIGIN
    hostname = host.split(":")[0].lower()
    local = hostname in ("127.0.0.1", "localhost")
    if local:
        return "http://" + host
    if hostname != PUBLIC_ORIGIN.split("://", 1)[1]:
        return PUBLIC_ORIGIN
    proto = (handler.headers.get("X-Forwarded-Proto") or "").strip().lower()
    if proto not in ("http", "https"):
        proto = "https"
    return proto + "://" + host


def store_problem(where, err):
    """A friendly refusal for the page, the real reason in the server log.

    Stripe's message can mention the account, a price or a key prefix, which is
    useful to the owner in the log and not something to hand to a visitor.
    """
    print("store: %s: %s" % (where, err), flush=True)
    return "The store could not finish that just now. Its owner can see why in the server log."


def store_mode():
    """Whether the configured key charges real money or test money.

    A restricted key (rk_…) is as real as a secret one, and only the two test
    prefixes are test: anything else is treated as live, because the cost of
    guessing wrong is a live price sold for test money.
    """
    key = store_key()
    return "test" if key.startswith(("sk_test_", "rk_test_")) else "live"


def store_price(pack):
    """The Stripe Price a bundle is sold at, making its product once.

    Managed Payments sells a saved Price carrying an eligible tax code rather
    than an ad-hoc price_data line item, so each bundle is one product whose
    default price is the bundle's dollars. The ids are remembered in the roster
    so a restart or a second visit reuses them, and a live price is never reused
    by a test checkout.
    """
    mode = store_mode()
    known = PRICES.get(pack["id"]) or {}
    if known.get("price") and known.get("mode") == mode:
        return str(known["price"])
    unit = "%d Sepian cent%s" % (pack["cents"],
                                 "" if pack["cents"] == 1 else "s")
    params = {
        "name": unit + " - Shelburne Falls",
        "description": "%s for $%d, spendable in Shelburne Falls."
                       % (unit, pack["dollars"]),
        "tax_code": STORE_TAX_CODE,
        "default_price_data[currency]": STORE_CURRENCY,
        "default_price_data[unit_amount]": pack["dollars"] * 100,
    }
    product = stripe_api("POST", "/products", params,
                         api_version=STORE_API_VERSION)
    if not isinstance(product, dict):
        raise RuntimeError("Stripe made no product for the %s bundle" % pack["id"])
    price = product.get("default_price")
    if isinstance(price, dict):        # expanded by a newer API, plain id here
        price = price.get("id")
    if not isinstance(price, str) or not price:
        raise RuntimeError("Stripe made no price for the %s bundle" % pack["id"])
    with ROSTER_LOCK:
        PRICES[pack["id"]] = {"mode": mode,
                              "product": str(product.get("id") or ""),
                              "price": price, "at": round(time.time(), 1)}
        save_roster()
    return price


def store_buy(payload, origin):
    """Open a Stripe Checkout for one bundle, for the name that asked."""
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    pack = str(payload.get("pack") or "")
    chosen = next((item for item in STORE_PACKS if item["id"] == pack), None)
    if not name or not proof:
        return {"ok": False, "error": "Sign in before buying Sepian cents."}
    if chosen is None:
        return {"ok": False, "error": "There is no such bundle in the store."}
    if not store_key():
        return {"ok": False, "error": "The Sepian cent store is not open yet."}
    key = name.lower()
    now = time.time()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to buy for."}
        if now - STORE_LAST.get(key, 0) < STORE_EVERY:
            return {"ok": False, "error": "One checkout at a time, please."}
        STORE_LAST[key] = now
    # The bundle's saved price has to exist before the checkout that sells it.
    try:
        price = store_price(chosen)
    except RuntimeError as err:
        return {"ok": False, "error": store_problem("price", err)}
    except OSError:
        return {"ok": False, "error": "The store could not be reached. Try again in a moment."}
    # The name the purchase belongs to travels in the session's metadata, so a
    # checkout link that leaks can only ever top up its own character.
    params = {
        "mode": "payment",
        "success_url": origin + "/?bought={CHECKOUT_SESSION_ID}",
        "cancel_url": origin + "/?store=cancelled",
        "client_reference_id": key,
        "metadata[key]": key,
        "metadata[name]": name,
        "metadata[cents]": chosen["cents"],
        # Managed Payments: Stripe handles the tax on the sale, the fraud
        # checks and the buyer support, and keeps its fee out of the price.
        "managed_payments[enabled]": "true",
        "line_items[0][price]": price,
        "line_items[0][quantity]": 1,
    }
    try:
        session = stripe_api("POST", "/checkout/sessions", params,
                             api_version=STORE_API_VERSION)
    except RuntimeError as err:
        return {"ok": False, "error": store_problem("checkout", err)}
    except OSError:
        return {"ok": False, "error": "The store could not be reached. Try again in a moment."}
    url = session.get("url") if isinstance(session, dict) else None
    if not session.get("id") or not isinstance(url, str) or not url.startswith("https://"):
        return {"ok": False, "error": "Stripe did not send a checkout link."}
    return {"ok": True, "id": session["id"], "url": url, "cents": chosen["cents"]}


def credit_purchase(session_id, key, cents):
    """Add one paid bundle to its owner's purse, once per checkout session."""
    session_id = str(session_id or "").strip()[:120]
    key = str(key or "").strip().lower()[:18]
    try:
        cents = int(cents)
    except (TypeError, ValueError):
        cents = 0
    if not session_id or not key or cents <= 0 or cents > 10 ** 6:
        return {"ok": False, "error": "That purchase has no cents to credit."}
    with ROSTER_LOCK:
        done = PURCHASES.get(session_id)
        if done:
            # A receipt belongs to the character it was bought for; presenting
            # somebody else's link neither credits nor names their purse.
            if str(done.get("key") or "") != key:
                return {"ok": False, "error": "That purchase was made for another character."}
            wallet = CENTS.get(key) or {}
            return {"ok": True, "cents": int(done.get("cents") or 0), "again": True,
                    "balance": int(wallet.get("balance") or 0), "players": roster_view()}
        if key not in OWNERS:
            return {"ok": False, "error": "That character is no longer in town."}
        grant_daily_cents(key)
        wallet = CENTS.setdefault(key, {"balance": 0, "day": today()})
        wallet["balance"] = min(PURSE_CAP, int(wallet.get("balance") or 0) + cents)
        now = time.time()
        PURCHASES[session_id] = {"key": key, "cents": cents,
                                 "at": round(now, 1)}
        for gone in [k for k, v in PURCHASES.items()
                     if now - float(v.get("at") or 0) > PURCHASE_KEEP]:
            del PURCHASES[gone]
        if len(PURCHASES) > PURCHASE_CAP:
            # Only a receipt older than the grace period may ever be dropped.
            old = sorted(PURCHASES, key=lambda k: PURCHASES[k].get("at", 0))
            for gone in old[:len(PURCHASES) - PURCHASE_CAP]:
                if now - float(PURCHASES[gone].get("at") or 0) > PURCHASE_GRACE:
                    del PURCHASES[gone]
        save_roster()
        return {"ok": True, "cents": cents, "again": False,
                "balance": wallet["balance"], "players": roster_view()}


def store_credit(payload):
    """Credit a finished checkout, after asking Stripe whether it was paid."""
    payload = payload if isinstance(payload, dict) else {}
    name = " ".join(str(payload.get("name") or "").split())[:18]
    proof = clean_proof(payload)
    legacy = clean_proof(payload, "proofLegacy")
    session_id = str(payload.get("id") or "").strip()[:120]
    if not store_key():
        return {"ok": False, "error": "The Sepian cent store is not open yet."}
    if not name or not proof or not session_id:
        return {"ok": False, "error": "That purchase could not be checked."}
    key = name.lower()
    with ROSTER_LOCK:
        if not proven(key, proof, legacy):
            return {"ok": False, "error": "That name is not yours to collect."}
    try:
        session = stripe_api("GET", "/checkout/sessions/" + quote(session_id, safe=""))
    except RuntimeError as err:
        return {"ok": False, "error": store_problem("confirm", err)}
    except OSError:
        return {"ok": False, "error": "Stripe could not be reached. Try again in a moment."}
    if str(session.get("payment_status") or "") != "paid":
        return {"ok": False, "error": "That checkout has not been paid yet."}
    meta = session.get("metadata") or {}
    owner = str(meta.get("key") or session.get("client_reference_id") or "").lower()
    if owner != key:
        return {"ok": False, "error": "That purchase was made for another character."}
    return credit_purchase(session_id, key, meta.get("cents"))


def stripe_signature_ok(body, header, secret, now=None):
    """Stripe's signature: v1 is HMAC-SHA256 of "<timestamp>.<payload>"."""
    if not secret or not header:
        return False
    stamp = ""
    given = []
    for part in str(header).split(","):
        field, _, value = part.partition("=")
        if field.strip() == "t":
            stamp = value.strip()
        elif field.strip() == "v1":
            given.append(value.strip())
    if not stamp or not given:
        return False
    try:
        at = int(stamp)
    except ValueError:
        return False
    if abs((time.time() if now is None else now) - at) > 300:
        return False
    signed = stamp.encode("ascii", "ignore") + b"." + body
    want = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(want, item) for item in given)


def stripe_webhook(body, header):
    """Credit a paid checkout even when no tab came back to collect it."""
    secret = (os.environ.get("STRIPE_WEBHOOK_SECRET") or "").strip()
    if not secret:
        return {"ok": False, "error": "no webhook secret"}
    if not stripe_signature_ok(body, header, secret):
        return {"ok": False, "error": "bad signature"}
    try:
        event = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError):
        return {"ok": False, "error": "bad payload"}
    # A card clears in checkout.session.completed; some wallets and bank methods
    # only confirm later, and Stripe says so with its own event.
    if event.get("type") not in ("checkout.session.completed",
                                 "checkout.session.async_payment_succeeded"):
        return {"ok": True, "ignored": True}
    session = (event.get("data") or {}).get("object") or {}
    if str(session.get("payment_status") or "") != "paid":
        return {"ok": True, "ignored": True}
    meta = session.get("metadata") or {}
    key = str(meta.get("key") or session.get("client_reference_id") or "").lower()
    return credit_purchase(session.get("id"), key, meta.get("cents"))


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/presence":
            return self.presence(id_of(url))
        if url.path == "/leave":
            forget(id_of(url))
            return self.reply({"ok": True})
        if url.path == "/roster":
            return self.reply({"players": read_roster()})
        if url.path == "/walker/town":
            query = parse_qs(url.query)
            x = number((query.get("x") or [0.0])[0], 0.0, -400.0, 400.0)
            z = number((query.get("z") or [0.0])[0], 0.0, -400.0, 400.0)
            return self.reply({"walkers": walker_town(x, z),
                               "population": walker_population(),
                               "scores": walker_scores()})
        if url.path == "/wheel":
            return self.reply(wheel_view())
        if url.path == "/garden":
            return self.reply(garden_view())
        if url.path == "/ice":
            return self.reply(ice_view())
        if url.path == "/store":
            return self.reply(store_view())
        if url.path == "/":
            self.path = GAME
        return super().do_GET()

    def do_POST(self):
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""   # sendBeacon carries one
        if url.path == "/roster":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply({"players": publish_roster(payload)})
        if url.path == "/walker":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(walker_enter(payload))
        if url.path in ("/walker/state", "/walker/leave", "/walker/visit"):
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            if url.path.endswith("/state"):
                return self.reply(walker_state(payload))
            if url.path.endswith("/visit"):
                return self.reply(walker_visit(payload))
            return self.reply(walker_leave(payload))
        if url.path == "/wheel":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(claim_wheel(payload))
        if url.path == "/garden":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(publish_garden(payload))
        if url.path == "/gift":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(gift_cents(payload))
        if url.path == "/ride":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(ride_ferris(payload))
        if url.path == "/coaster":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(coaster_ride(payload))
        if url.path == "/snapshot":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(buy_snapshot(payload))
        if url.path == "/tshirt":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(buy_tshirt(payload))
        if url.path == "/advertise":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(advertise_request(payload))
        if url.path == "/rent":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(rent_vehicle(payload))
        if url.path == "/pedal":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(pedal_race(payload))
        if url.path == "/arcade":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(arcade_play(payload))
        if url.path == "/bowling":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(bowling_play(payload))
        if url.path == "/carry":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(buy_carry(payload))
        if url.path == "/signal":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(send_signal(payload))
        if url.path == "/signal/poll":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(read_signals(payload))
        if url.path == "/chat":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(send_chat(payload))
        if url.path == "/chat/poll":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(read_chat(payload))
        if url.path == "/store/buy":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(store_buy(payload, origin_of(self)))
        if url.path == "/store/credit":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return self.send_error(400)
            return self.reply(store_credit(payload))
        if url.path == "/stripe/webhook":
            # Stripe signs the raw body, so this one is never parsed first.
            return self.reply(stripe_webhook(body, self.headers.get("Stripe-Signature") or ""))
        if url.path == "/leave":
            forget(id_of(url))
            return self.reply({"ok": True})
        if url.path == "/presence":
            return self.presence(id_of(url))
        self.send_error(404)

    def presence(self, who):
        self.reply({"count": count(who)})

    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def id_of(url):
    return (parse_qs(url.query).get("id") or [""])[0][:64]


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 46080
    root = sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(os.path.abspath(__file__))
    load_roster()
    load_walkers()
    # Loopback by default; GARY_BIND lets the server sit on a machine's LAN
    # address instead (e.g. GARY_BIND=10.0.0.245 when it serves the whole house).
    bind = (os.environ.get("GARY_BIND") or "").strip() or "127.0.0.1"
    server = ThreadingHTTPServer((bind, port), partial(Handler, directory=root))
    server.daemon_threads = True
    relay = relay_label()
    print(f"serving {GAME[1:]} with /presence, /roster, /walker, /walker/town, /wheel, /garden, /gift, /ride, /coaster, /snapshot, /rent, /arcade, /carry, /signal, /chat, /store"
          f" and /ice on http://{bind}:{port} ({len(ROSTER)} names on the roster,"
          f" {len(WALKERS)} walkers, file {ROSTER_FILE})", flush=True)
    print(f"video: {relay}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
