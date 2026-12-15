#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Create and configure Adam's real telephone number.

    ./venv/bin/python sepian_phone_setup.py --login
    ./venv/bin/python sepian_phone_setup.py --search 519
    ./venv/bin/python sepian_phone_setup.py --buy +15195551234
    ./venv/bin/python sepian_phone_setup.py --owner +15195550000 --name David
    ./venv/bin/python sepian_phone_setup.py --status

The account is Twilio (twilio.com).  A number costs about $1.15 a month
plus per-minute call charges.  Twilio sells a dedicated number only to a
paid account: a trial account gets free units and a shared trial number,
and a trial can call only verified numbers.  The token and number go into
``~/sepian_server_mount/phone.env`` with mode 0600.

This script talks to Twilio's REST API directly, so the project keeps its
short dependency list.  Buying a number is the only step that spends
money, and it always asks for a typed yes first.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from getpass import getpass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sepian_phone as phone


def _request(sid: str, token: str, method: str, url: str,
             params: dict | None = None) -> dict:
    data = urllib.parse.urlencode(params or {}).encode("utf-8") if params else None
    request = urllib.request.Request(
        url, data=data, method=method.upper(),
        headers={
            "Authorization": "Basic " + base64.b64encode(
                f"{sid}:{token}".encode("utf-8")).decode("ascii"),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read().decode("utf-8", "replace")
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            message = json.loads(body).get("message") or body
        except ValueError:
            message = body
        raise SystemExit(f"Twilio said no ({exc.code}): {message[:500]}")
    except urllib.error.URLError as exc:
        raise SystemExit(f"Could not reach Twilio: {exc.reason}")


def _credentials(args) -> tuple[str, str, dict]:
    cfg = phone.load_config()
    sid = (getattr(args, "sid", "") or cfg.get(phone.SID) or "").strip()
    token = os.environ.get(phone.TOKEN, "").strip() or cfg.get(phone.TOKEN, "").strip()
    if not sid or not token:
        raise SystemExit("Run --login first, or set SEPIAN_PHONE_ACCOUNT_SID "
                         "and SEPIAN_PHONE_AUTH_TOKEN.")
    return sid, token, cfg


def _account_url(sid: str, path: str) -> str:
    return f"{phone.CALL_API}/{sid}{path}"


def _account_state(sid: str, token: str) -> dict:
    """Read the account type and the verified caller IDs in one place."""
    account = _request(sid, token, "GET", _account_url(sid, ".json"))
    verified = _request(
        sid, token, "GET",
        _account_url(sid, "/OutgoingCallerIds.json") + "?PageSize=50")
    return {
        "type": str(account.get("type") or "").strip(),
        "status": str(account.get("status") or "").strip(),
        "verified": len(verified.get("outgoing_caller_ids") or []),
    }


def cmd_login(args) -> int:
    cfg = phone.load_config()
    default_sid = cfg.get(phone.SID) or ""
    prompt = f"Twilio Account SID [{default_sid[:6] + '…' if default_sid else 'AC…'}]: "
    sid = input(prompt).strip() or default_sid
    if not sid.startswith("AC") or len(sid) < 20:
        print("That does not look like an Account SID (it starts with AC).")
        return 2
    token = getpass("Twilio Auth Token (hidden): ").strip()
    if not token:
        print("An Auth Token is required.")
        return 2
    data = _request(sid, token, "GET", _account_url(sid, ".json"))
    print(f"Signed in to {data.get('friendly_name') or sid} "
          f"({data.get('status') or 'active'}).")
    updates = {phone.SID: sid, phone.TOKEN: token}
    if getattr(args, "public", ""):
        updates[phone.PUBLIC] = args.public.rstrip("/")
    phone.save_config(updates)
    cfg = phone.load_config()
    print(f"Saved to {phone.config_path()} (mode 0600).")
    if not cfg.get(phone.NUMBER):
        print("Next: find a number with  --search 519  "
              "(or --search 212 --country US).")
    return 0


def cmd_search(args) -> int:
    sid, token, cfg = _credentials(args)
    country = (args.country or "CA").upper()
    area = "".join(ch for ch in str(args.search or "") if ch.isdigit())
    query = {"PageSize": "20", "VoiceEnabled": "true"}
    if area:
        query["AreaCode"] = area[:3]
    url = _account_url(sid, f"/AvailablePhoneNumbers/{country}/Local.json")
    url += "?" + urllib.parse.urlencode(query)
    data = _request(sid, token, "GET", url)
    numbers = data.get("available_phone_numbers") or []
    if not numbers:
        print(f"No {country} numbers found"
              + (f" for area code {area}." if area else "."))
        print("Try another area code, --country US, or a toll-free search "
              "in the Twilio console.")
        return 1
    print(f"{len(numbers)} {country} number(s) available:")
    for item in numbers:
        address = str(item.get("address_requirements") or "none")
        note = "" if address == "none" else f"  [address: {address}]"
        print(f"  {item.get('phone_number')}  {item.get('locality') or ''} "
              f"{item.get('region') or ''}{note}".rstrip())
    if any(str(item.get("address_requirements") or "none") != "none"
           for item in numbers):
        print("\nThese numbers need a postal address on the Twilio account. "
              "Create one in the console and pass --address-sid AD… to --buy. "
              "A US number (--country US) needs no address.")
    print("\nBuy one with:  --buy <the number>")
    return 0


def _find_number(sid: str, token: str, number: str) -> dict | None:
    url = _account_url(sid, "/IncomingPhoneNumbers.json")
    url += "?" + urllib.parse.urlencode({"PhoneNumber": number})
    data = _request(sid, token, "GET", url)
    items = data.get("incoming_phone_numbers") or []
    return items[0] if items else None


def configure_number(sid: str, token: str, number: str,
                     public_url: str) -> dict:
    found = _find_number(sid, token, number)
    if not found:
        raise SystemExit(f"Twilio does not list {number} on this account.")
    base = public_url.rstrip("/")
    result = _request(
        sid, token, "POST",
        _account_url(sid, f"/IncomingPhoneNumbers/{found['sid']}.json"),
        {
            "FriendlyName": "Adam — Sepian",
            "VoiceUrl": base + "/phone/voice",
            "VoiceMethod": "POST",
            "StatusCallback": base + "/phone/status",
            "StatusCallbackMethod": "POST",
            "VoiceReceiveMode": "voice",
        })
    return result


def cmd_buy(args) -> int:
    sid, token, cfg = _credentials(args)
    try:
        number = phone.normalize_number(args.buy)
    except ValueError as exc:
        print(exc)
        return 2
    state = _account_state(sid, token)
    kind = state["type"]
    if state["status"] and state["status"] != "active":
        print(f"This Twilio account is {state['status']}. Fix that first.")
        return 1
    if kind.lower() != "full":
        print(f"{number} is available, but Twilio will not sell it to this "
              "account.")
        if kind:
            print(f"Account type: {kind}.")
        else:
            print("Twilio did not report an account type.")
        print("A trial account gets a shared trial number. It cannot keep it.")
        print("To buy a number of your own, upgrade to a paid account:")
        print("  1. Open https://console.twilio.com/us1/billing/manage-billing/billing-overview")
        print("  2. Add a payment method. Twilio asks for about $20 first.")
        print("  3. Run this command again.")
        return 1
    public_url = (args.public or cfg.get(phone.PUBLIC)
                  or "https://sepian6.com").rstrip("/")
    print(f"Twilio number: {number}")
    print("Cost: about $1.15 a month, plus calls.")
    print(f"Webhook: {public_url}/phone/voice")
    if number.startswith("+1") and not (args.address_sid or args.bundle_sid):
        print("Canada note: if Twilio asks for an address, create one in the "
              "console and pass --address-sid AD… (a US number needs none).")
    if input("Type yes to buy it: ").strip().lower() != "yes":
        print("Nothing was bought.")
        return 1
    buy = {"PhoneNumber": number, "FriendlyName": "Adam — Sepian",
           "VoiceReceiveMode": "voice"}
    if args.address_sid:
        buy["AddressSid"] = args.address_sid
    if args.bundle_sid:
        buy["BundleSid"] = args.bundle_sid
    created = _request(sid, token, "POST",
                       _account_url(sid, "/IncomingPhoneNumbers.json"), buy)
    bought = created.get("phone_number") or number
    phone.save_config({phone.NUMBER: bought, phone.PUBLIC: public_url})
    configure_number(sid, token, bought, public_url)
    print(f"Bought and configured {bought}.")
    print(f"Call it from any phone, or add it to Android contacts at "
          f"{public_url}/phone")
    return 0


def cmd_configure(args) -> int:
    sid, token, cfg = _credentials(args)
    number = args.configure or cfg.get(phone.NUMBER, "")
    if not number:
        raise SystemExit("No number is saved. Use --buy first.")
    public_url = (args.public or cfg.get(phone.PUBLIC)
                  or "https://sepian6.com").rstrip("/")
    phone.save_config({phone.NUMBER: number, phone.PUBLIC: public_url})
    configure_number(sid, token, number, public_url)
    print(f"{phone.pretty_number(number)} now rings "
          f"{public_url}/phone/voice")
    return 0


def cmd_owner(args) -> int:
    try:
        number = phone.normalize_number(args.owner)
    except ValueError as exc:
        print(exc)
        return 2
    name = (args.name or "David").strip()
    phone.save_config({phone.OWNER: number, phone.OWNER_NAME: name})
    bridge = phone.PhoneBridge()
    data = bridge.contacts()
    data["owner"] = {"name": name, "number": number}
    bridge.save_contacts(data)
    print(f"Owner {name} set to {phone.pretty_number(number)}. "
          "Adam will greet this caller by name and may call it back.")
    return 0


def cmd_status(args) -> int:
    cfg = phone.load_config()
    print(f"Config:   {phone.config_path()}")
    if not cfg:
        print("Nothing is set up yet.")
        print("1. Create a Twilio account: https://www.twilio.com/try-twilio")
        print("2. ./venv/bin/python sepian_phone_setup.py --login")
        print("3. ./venv/bin/python sepian_phone_setup.py --search 519")
        print("4. ./venv/bin/python sepian_phone_setup.py --buy <number>")
        return 1
    print(f"Account:  {'set' if cfg.get(phone.SID) else 'missing'} "
          f"({str(cfg.get(phone.SID) or '')[:6] + '…' if cfg.get(phone.SID) else ''})")
    print(f"Token:    {'set' if cfg.get(phone.TOKEN) else 'missing'}")
    print(f"Number:   {phone.pretty_number(cfg.get(phone.NUMBER, '')) or 'missing'}")
    print(f"Webhooks: {phone.public_base(cfg)}/phone/voice")
    print(f"Owner:    {cfg.get(phone.OWNER_NAME, '')} "
          f"{phone.pretty_number(cfg.get(phone.OWNER, ''))}")
    if cfg.get(phone.SID):
        try:
            account = _account_state(cfg[phone.SID], cfg.get(phone.TOKEN, ""))
        except SystemExit as exc:
            print(f"Twilio:   not checked ({exc})")
        else:
            print(f"Twilio:   {account['type'] or 'unknown'} account, "
                  f"{account['status'] or 'unknown'}")
            print(f"Verified caller IDs: {account['verified']}")
            if account["type"].lower() != "full":
                print("Buy:      blocked. Twilio sells a number only to a "
                      "paid account.")
    state = phone.PhoneBridge().state()
    print(f"Ready:    {'yes' if state['configured'] else 'no'}")
    calls = state["calls"][:5]
    if calls:
        print("Recent calls:")
        for call in calls:
            direction = "in " if call.get("direction") != "out" else "out"
            print(f"  {direction} {call.get('name') or call.get('from') or '?'}"
                  f"  {call.get('status') or ''}  {call.get('duration') or ''}s")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Create and configure Adam's real telephone number.")
    parser.add_argument("--login", action="store_true",
                        help="save the Twilio Account SID and Auth Token")
    parser.add_argument("--search", metavar="AREA_CODE",
                        help="list available numbers near this area code")
    parser.add_argument("--country", default="CA",
                        help="CA or US for --search (default CA)")
    parser.add_argument("--buy", metavar="NUMBER",
                        help="buy this number (asks for confirmation)")
    parser.add_argument("--configure", nargs="?", const="",
                        metavar="NUMBER",
                        help="point an existing number at this server")
    parser.add_argument("--owner", metavar="NUMBER",
                        help="the owner's number, greeted by name")
    parser.add_argument("--name", default="David",
                        help="the owner's name (default David)")
    parser.add_argument("--address-sid", default="",
                        help="Twilio AddressSid for a number that needs one")
    parser.add_argument("--bundle-sid", default="",
                        help="Twilio BundleSid for a regulated number")
    parser.add_argument("--public", metavar="URL",
                        help="public base URL (default https://sepian6.com)")
    parser.add_argument("--sid", default="", help=argparse.SUPPRESS)
    parser.add_argument("--status", action="store_true",
                        help="show what is configured")
    args = parser.parse_args(argv)

    if args.login:
        return cmd_login(args)
    if args.search:
        return cmd_search(args)
    if args.buy:
        return cmd_buy(args)
    if args.configure is not None:
        return cmd_configure(args)
    if args.owner:
        return cmd_owner(args)
    return cmd_status(args)


if __name__ == "__main__":
    raise SystemExit(main())
