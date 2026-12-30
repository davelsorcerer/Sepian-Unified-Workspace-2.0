#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_phone.py -- the telephone line without a telephone.

Run:  ./venv/bin/python tests/test_phone.py

No Twilio account, no model and no network: a temporary phone home holds
the env file and clips, the model is a lambda, and every TwiML document is
parsed as XML.  The signature test uses a fixed golden value so a change
to the signing algorithm cannot pass unnoticed.
"""

import os
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["SEPIAN_PHONE_HOME"] = tempfile.mkdtemp(prefix="sepian-phone-test-")

import sepian_phone as phone  # noqa: E402

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def setup_config(**extra):
    values = {
        phone.SID: "AC" + "0" * 32,
        phone.TOKEN: "test-token-12345",
        phone.NUMBER: "+15195550123",
        phone.PUBLIC: "https://phone.test",
        phone.OWNER: "+15195550000",
        phone.OWNER_NAME: "David",
    }
    values.update(extra)
    phone.save_config(values)


def new_bridge(no_audio=True):
    bridge = phone.PhoneBridge()
    if no_audio:
        bridge.ensure_clip = lambda text: ""
    return bridge


def xml_root(text):
    return ET.fromstring(text)


print("Phone numbers")
check(phone.normalize_number("519-555-0123") == "+15195550123",
      "ten digits become E.164")
check(phone.normalize_number("+1 (519) 555-0123") == "+15195550123",
      "a formatted number is cleaned")
check(phone.normalize_number("tel:+15195550123") == "+15195550123",
      "a tel: link is accepted")
try:
    phone.normalize_number("hello")
    check(False, "letters are refused")
except ValueError:
    check(True, "letters are refused")
check(phone.pretty_number("+15195550123") == "+1 (519) 555-0123",
      "the pretty form is readable")

print("Twilio signatures")
url = "https://mycompany.com/myapp.php?foo=1&bar=2"
params = {"CallSid": "CA1234567890ABCDE", "Caller": "+12349013030",
          "Digits": "1234", "From": "+12349013030",
          "To": "+18005551212"}
GOLDEN = "0/KCTR6DLpKmkAf8muzZqo1nDgQ="
check(phone.twilio_signature("12345", url, params) == GOLDEN,
      "the documented example signs correctly",
      phone.twilio_signature("12345", url, params))
check(phone.signature_matches("12345", url, params, GOLDEN),
      "a correct signature is accepted")
check(not phone.signature_matches("54321", url, params, GOLDEN),
      "a wrong token is refused")
changed = dict(params, Digits="9999")
check(not phone.signature_matches("12345", url, changed, GOLDEN),
      "a changed parameter is refused")

print("Configuration")
setup_config()
cfg = phone.load_config()
check(phone.configured(cfg), "keys and number mean ready")
check(phone.public_base(cfg) == "https://phone.test", "the public base is used")
check(phone.configured({}) is False, "an empty config is not ready")

bridge = new_bridge()
state = bridge.state()
check(state["configured"] and state["number_pretty"] == "+1 (519) 555-0123",
      "state reports the number")
check(state["voice_url"] == "https://phone.test/phone/voice",
      "state reports the webhook")

print("Inbound TwiML")
sid = "CA" + "a" * 32
greeting = bridge.greeting_twiml(sid, "+15195550000")
root = xml_root(greeting)
gather = root.find("Gather")
check(gather is not None, "the greeting gathers speech")
check(gather is not None and "phone.test/phone/turn?c=" in gather.get("action", ""),
      "the action comes back to this server",
      gather.get("action", "") if gather is not None else "no Gather")
check("input=\"speech\"" in greeting, "speech is the input")
check("Hey David" in greeting, "the owner is greeted by name")
session = bridge._session(sid)
check(session["history"] and "Adam" in session["history"][0]["content"],
      "the greeting is in the call history")

print("One spoken turn")
phone.FIRST_WAIT_S = 0.05
phone.NEXT_WAIT_S = 0.05
sid2 = "CA" + "b" * 32
bridge._ask_model = lambda session, text: "Hello David, it is good to hear you."
turn = bridge.handle_turn(sid2, "+15195550000", "Hi Adam, can you hear me?", "0.94")
check("Hello David" in turn, "Adam's reply is spoken", turn[:200])
check("<Gather" in turn, "the line listens again after a reply")
check(bridge._session(sid2)["turns"] == 1, "the turn is counted")
check(bridge._session(sid2)["history"][-1]["content"].startswith("Hello David"),
      "the reply is kept in the call history")

print("Duplicate turns")
sid10 = "CA" + "1" * 32
seen = []
gate = threading.Event()


def slow(session, text):
    seen.append(text)
    gate.wait(0.5)
    return "Only one answer."


bridge._ask_model = slow
bridge.handle_turn(sid10, "+15195550000", "First words", "")
bridge.handle_turn(sid10, "+15195550000", "Second words", "")
check(len(seen) == 1, "a duplicate turn does not call the model twice", repr(seen))
gate.set()

print("Empty speech and voicemail")
sid3 = "CA" + "c" * 32
first = bridge.handle_turn(sid3, "+15195551212", "", "")
check("didn't catch" in first, "a missed utterance is repeated")
second = bridge.handle_turn(sid3, "+15195551212", "", "")
check("<Record" in second and "leave a message" in second,
      "the second miss offers voicemail")
record = xml_root(second).find("Record")
check(record is not None and "https://phone.test/phone/voicemail?c=" in record.get("action", ""),
      "the recording returns to the voicemail route")

print("Goodbye and limits")
sid4 = "CA" + "d" * 32
called = []
bridge._ask_model = lambda session, text: called.append(text) or "should not happen"
bye = bridge.handle_turn(sid4, "+15195550000", "Okay, goodbye Adam", "")
check("<Hangup" in bye and "Goodbye" in bye, "goodbye ends the call")
check(not called, "goodbye does not call the model")
sid5 = "CA" + "e" * 32
limit_session = bridge._session(sid5, "+15195550000")
limit_session["turns"] = 20
limited = bridge.handle_turn(sid5, "+15195550000", "One more thing", "")
check("let you go" in limited and "<Hangup" in limited,
      "the turn limit ends a very long call")
sid8 = "CA" + "8" * 32
long_session = bridge._session(sid8, "+15195550000")
long_session["started"] = time.time() - (phone.MAX_CALL_SECONDS + 5)
long_call = bridge.handle_turn(sid8, "+15195550000", "Are you still there?", "")
check("on the line a long time" in long_call and "<Hangup" in long_call,
      "the twenty-minute limit ends the call")

print("Reply clean-up")
clean = phone.PhoneBridge.sanitize_reply(
    "<tool_call>{\"x\": 1}</tool_call> Hi **there**, see https://x.y/z <internal>no</internal>")
check(clean == "Hi there, see a link", "markup, tools and URLs are removed", repr(clean))
long = phone.PhoneBridge.sanitize_reply("word " * 300)
check(len(long) <= 601 and long.endswith("."), "a long reply is shortened")
check(phone.PhoneBridge.sanitize_reply("") == "", "an empty reply stays empty")

print("Outbound")
sid6 = "out-test" + "f" * 8
message_key = phone.PhoneBridge().ensure_clip("Testing, one two three.")
bridge.ensure_clip = lambda text: ""
out = bridge.outbound_twiml(sid6, "+15195550000", message_key)
check("Hi, this is Adam calling" in out, "outbound starts with Adam's name")
check("<Say" in out and "<Gather" in out, "the message plays and the line listens")
check("Testing, one two three." in bridge._session(sid6)["history"][0]["content"],
      "the outbound message is in the history")
bridge.ensure_clip = lambda text: ""
check(bridge.place_call("+15195559999")["ok"] is False,
      "a number off the allow-list is refused")
check("allow-list" in bridge.place_call("+15195559999")["error"],
      "the refusal says why")

print("Contacts")
setup_config()
added = bridge.add_contact("Alex", "519 555 1212")
check(added["ok"] and any(
        p["name"] == "Alex" for p in added["contacts"]["contacts"]),
      "a contact can be added")
check((phone.contacts_path().stat().st_mode & 0o777) == 0o600,
      "the contact list is private")
check(bridge.contact_name("+15195551212") == "Alex", "the caller is named")
bridge.remove_contact("+15195551212")
check(not any(p["name"] == "Alex" for p in bridge.contacts()["contacts"]),
      "a contact can be removed")

print("Call log and status")
finished = "CA" + "9" * 32
bridge._session(finished, "+15195550000")
bridge.call_status({"CallSid": finished, "CallStatus": "completed",
                    "From": "+15195550000", "To": "+15195550123",
                    "Direction": "inbound", "CallDuration": "12"})
recent = bridge.recent_calls(5)
check(recent and recent[0]["duration"] == "12", "a finished call is logged")
check((phone.log_path().stat().st_mode & 0o777) == 0o600,
      "the call log is private")
check(not any(call["sid"] == finished for call in bridge.active_calls()),
      "a finished call is not active")

print("Audio and contacts card")
setup_config()
real = phone.PhoneBridge()
if real.ensure_clip("Testing the phone voice."):
    key = real.ensure_clip("Testing the phone voice.")
    check(real.clip_path(key) is not None, "the WAV clip exists")
    check((real.clip_path(key).stat().st_mode & 0o777) == 0o600,
          "the WAV clip is private")
    check(real.state()["vcf_url"].startswith("/api/phone/contact.vcf?t="),
          "the contact link carries a token")
    url = phone.audio_url(key, phone.load_config())
    check("/phone/audio/" + key + ".wav" in url and "h=" in url,
          "the clip URL is signed")
    check(phone.audio_token(key) == phone.audio_token(key, phone.load_config()),
          "a URL built without a config still uses the saved token")
    check(phone.safe_audio_path("../../etc/passwd") is None,
          "a path trick cannot escape the clip folder")
    check(phone.safe_audio_path(key) is not None, "a real key is accepted")
else:
    check(True, "espeak-ng is not installed; audio is skipped")

card = real.vcard()
check("BEGIN:VCARD" in card and "TEL;TYPE=CELL,VOICE:+15195550123" in card,
      "the Android contact card has the number")
check(card.endswith("\r\n"), "the contact card ends cleanly")

print("Texts through the Android phone")
setup_config()
check(phone.pending_phone_text() is None, "no text is waiting at first")
check(phone.phone_seen() is False, "the phone is not seen at first")
answered = []


def phone_worker(answer_ok=True, error=""):
    deadline = time.time() + 2.0
    while time.time() < deadline:
        req = phone.pending_phone_text()
        if req:
            answered.append(req)
            phone.acknowledge_phone_text(req["id"], answer_ok, error)
            return
        time.sleep(0.01)


worker = threading.Thread(target=phone_worker, daemon=True)
worker.start()
res = bridge.send_text("+15195550000", "Hello from the phone", "phone")
worker.join(2)
check(res.get("ok") is True and res.get("via") == "phone",
      "a text goes through the phone when it answers", repr(res))
check(answered and answered[0]["body"] == "Hello from the phone"
      and answered[0]["to"] == "+15195550000",
      "the phone gets the number and the message")
check(phone.pending_phone_text() is None, "a sent text is cleared from the queue")

answered.clear()
worker = threading.Thread(target=phone_worker, daemon=True,
                          kwargs={"answer_ok": False,
                                  "error": "SMS permission is not allowed"})
worker.start()
res = bridge.send_text("+15195550000", "No permission", "phone")
worker.join(2)
check(res.get("ok") is False and "permission" in res.get("error", ""),
      "a phone refusal is reported", repr(res))

old_wait = phone.PHONE_TEXT_WAIT_S
phone.PHONE_TEXT_WAIT_S = 0.1
res = bridge.send_text("+15195550000", "Nobody answers", "phone")
phone.PHONE_TEXT_WAIT_S = old_wait
check(res.get("ok") is False and "did not answer" in res.get("error", ""),
      "an app that does not answer is reported", repr(res))
check(phone.pending_phone_text() is None, "a timed-out text is cleared")

res = bridge.send_text("+15195559999", "Hi", "phone")
check(res.get("ok") is False and "allow-list" in res.get("error", ""),
      "a number off the allow-list is refused for phone texts, too")
res = bridge.send_text("+15195550000", "Hi", "carrier pigeon")
check(res.get("ok") is False and "unknown text route" in res.get("error", ""),
      "an unknown text route is refused")

phone.note_phone_seen()
check(phone.phone_seen() is True, "a visit marks the phone as connected")
setup_config()

print("Model instructions")
import prompts  # noqa: E402


class FakePhonePlugin:
    name = "PhonePlugin"

    @staticmethod
    def get_commands():
        return ["call", "status", "hangup", "contacts"]


built = prompts.build_system_prompt({}, [FakePhonePlugin()])
check("TELEPHONE LINE (PhonePlugin)" in built,
      "the model is told what the telephone line can do")
check("PhonePlugin: call, status, hangup" in built,
      "the phone commands are in the model's command list")

print("Webhook verification")
body = {"CallSid": sid, "From": "+15195550000"}
signature = phone.twilio_signature(
    phone.load_config()[phone.TOKEN], "https://phone.test/phone/voice", body)
check(real.verify("/phone/voice", body, signature), "a valid webhook passes")
check(not real.verify("/phone/turn?c=" + sid, body, signature),
      "a signature does not cover another URL")
check(not real.verify("/phone/voice", body, ""), "a missing signature is refused")

print()
if FAILURES:
    print(f"{len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("All phone checks passed.")
