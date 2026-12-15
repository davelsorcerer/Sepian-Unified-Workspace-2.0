#!/usr/bin/env python3
"""End-to-end test of the Sepian cent store against Stripe TEST mode.

It refuses a live key. With a test key it starts the town server on a spare
port with a throwaway roster, makes a real Stripe Checkout session for a
throwaway character, prints the URL, waits for the payment, then collects the
cents and checks that collecting twice pays once.

    set -a; . ./.store.env.test; set +a
    ./venv/bin/python plugins/store_smoke.py

Keep the test key OUT of .store.env: the launcher would open the public store
with it, and anyone could then buy cents with a free test card. The launcher
never reads .store.env.test, so that file is only for this smoke test.

Pay the printed link with card 4242 4242 4242 4242, any future expiry, any
CVC, any email. When Stripe says the session is paid the script finishes by
itself and prints the balance before and after.

Useful flags:
    --pack d5          which bundle (d1, d5 or d10; default d1)
    --timeout 600      how long to wait for the payment
    --session cs_...   resume collecting an already-paid session

The key is only ever read from the environment and sent to Stripe in the
Authorization header: it is not printed, and not written to the temp roster.
Do not put a test key in .store.env — the launcher would open the public
store with it, and a test card would buy real cents for free.
"""

import argparse
import json
import os
import random
import string
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gary_presence_server as server   # noqa: E402


def fail(message, code=1):
    print("FAIL: " + message)
    sys.exit(code)


def post(url, payload):
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body,
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def get(url):
    with urllib.request.urlopen(url, timeout=20) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pack", default="d1", choices=[p["id"] for p in server.STORE_PACKS])
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--session", default="")
    parser.add_argument("--port", type=int, default=46197)
    args = parser.parse_args()

    key = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    if not key:
        fail("STRIPE_SECRET_KEY is not set. Put a test key in .store.env.test "
             "and source it first: set -a; . ./.store.env.test; set +a", 2)
    if not key.startswith("sk_test_") and not key.startswith("rk_test_"):
        fail("this is not a TEST key. The smoke test refuses to charge a live "
             "account; use the sk_test_… key from the Stripe dashboard.", 2)
    pack = next(p for p in server.STORE_PACKS if p["id"] == args.pack)

    roster = os.path.join(tempfile.mkdtemp(prefix="store-smoke-"), "roster.json")

    def purge():
        for path in (roster, roster + ".tmp"):
            try:
                os.remove(path)
            except OSError:
                pass

    env = dict(os.environ,
               GARY_ROSTER_FILE=roster,
               GARY_APP_ORIGIN="http://127.0.0.1:%d" % args.port)
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "gary_presence_server.py"),
                             str(args.port), HERE],
                            env=env)   # its log stays on this terminal
    base = "http://127.0.0.1:%d" % args.port
    try:
        for _ in range(60):
            try:
                if get(base + "/store")["open"]:
                    break
            except OSError:
                pass
            time.sleep(0.25)
        else:
            fail("the town server did not come up on " + base)

        print("town: %s (throwaway roster, port %d)" % (base, args.port))
        quote = get(base + "/store")
        print("store: open, %d cents per dollar, %s"
              % (quote["rate"], ", ".join("$%d=%d¢" % (p["dollars"], p["cents"])
                                          for p in quote["packs"])))

        name = "Store Test"
        proof = "".join(random.choice(string.hexdigits.lower()) for _ in range(48))
        player = {"name": name, "x": 0, "z": 0, "facing": 3.14,
                  "body": 0, "accent": 0, "eye": 0, "hair": 0,
                  "hairColor": 0, "outfit": 0, "outfitColor": 0,
                  "proof": proof}
        post(base + "/roster", {"players": [player]})

        if args.session:
            session_id = args.session
            url = ""
            print("collecting an existing session: " + session_id)
        else:
            out = post(base + "/store/buy", {"name": name, "pack": pack["id"],
                                             "proof": proof})
            if not out.get("ok"):
                fail("the checkout was not created: " + str(out.get("error"))
                     + "\n(the server's own line above says what Stripe answered)")
            session_id, url = out["id"], out["url"]
            print("\nPay this test checkout:\n  " + url + "\n")
            print("Card 4242 4242 4242 4242, any future expiry, any CVC, any email.")

        before = get(base + "/roster")["players"]
        before = next((p.get("cents", 0) for p in before if p["name"] == name), 0)
        print("purse before: %d ¢" % before)

        deadline = time.time() + args.timeout
        paid = False
        while time.time() < deadline:
            session = server.stripe_api("GET", "/checkout/sessions/" + session_id)
            if session.get("payment_status") == "paid":
                paid = True
                break
            time.sleep(3)
        if not paid:
            print("\nNot paid within %d seconds. The checkout stays open here:\n  %s"
                  % (args.timeout, url))
            print("Resume with: ./venv/bin/python plugins/store_smoke.py --session " + session_id)
            sys.exit(3)

        print("stripe: paid")
        credit = post(base + "/store/credit", {"id": session_id, "name": name,
                                               "proof": proof})
        if not credit.get("ok"):
            fail("the paid session was not credited: " + str(credit.get("error")))
        after = credit["balance"]
        print("credited: +%d ¢ -> purse %d ¢" % (credit["cents"], after))
        if after != before + pack["cents"]:
            fail("the purse moved by %d, not %d" % (after - before, pack["cents"]))

        again = post(base + "/store/credit", {"id": session_id, "name": name,
                                              "proof": proof})
        if not again.get("ok") or not again.get("again"):
            fail("the second collection was not recognised as already paid")
        if again["balance"] != after:
            fail("collecting twice moved the purse again (%d -> %d)"
                 % (after, again["balance"]))
        print("collecting twice: no change (still %d ¢)" % again["balance"])

        secret = (os.environ.get("STRIPE_WEBHOOK_SECRET") or "").strip()
        if secret:
            import hashlib as _hashlib
            import hmac as _hmac
            body = json.dumps({
                "type": "checkout.session.completed",
                "data": {"object": {"id": session_id, "payment_status": "paid",
                                    "metadata": {"key": name.lower(),
                                                 "cents": str(pack["cents"])}}},
            }).encode("utf-8")
            stamp = int(time.time())
            signature = _hmac.new(secret.encode("utf-8"),
                                  str(stamp).encode() + b"." + body,
                                  _hashlib.sha256).hexdigest()
            request = urllib.request.Request(
                base + "/stripe/webhook", data=body, method="POST",
                headers={"Content-Type": "application/json",
                         "Stripe-Signature": "t=%d,v1=%s" % (stamp, signature)})
            with urllib.request.urlopen(request, timeout=20) as response:
                hook = json.loads(response.read().decode("utf-8") or "{}")
            if not hook.get("ok") or not hook.get("again"):
                fail("a correctly signed repeat webhook was not treated as already paid: "
                     + json.dumps(hook))
            print("webhook: signature accepted, no second credit")
        else:
            print("webhook: skipped (no STRIPE_WEBHOOK_SECRET in the environment)")

        print("\nPASS: a real test-mode payment bought %d Sepian cents once."
              % pack["cents"])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        purge()


if __name__ == "__main__":
    main()
