#!/usr/bin/env python3
"""Checks for the Sepian cent store, without a network or a real card.

Stripe is stood in for, so these cover what the town owns: the rate, the
checkout the browser is sent to, the credit once Stripe says the session is
paid, the refusal of a session that is not, the once-only receipt, the closed
store, and the webhook signature.

    ./venv/bin/python plugins/test_cent_store.py
"""

import hashlib
import hmac
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

fails = []


def check(label, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + label + ((" — " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(label)


ROSTER = os.path.join(tempfile.mkdtemp(prefix="cent-store-"), "roster.json")
os.environ["GARY_ROSTER_FILE"] = ROSTER
os.environ["STRIPE_SECRET_KEY"] = "sk_test_not_a_real_key"
os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_test"

import gary_presence_server as server   # noqa: E402  (needs the env above)

PROOF = "a" * 32
OWNER = hashlib.sha256(PROOF.encode("ascii")).hexdigest()
name = "Alice"
key = name.lower()
with server.ROSTER_LOCK:
    server.OWNERS[key] = OWNER
    server.ROSTER[key] = {"name": name, "x": 0, "z": 0, "at": time.time()}
    server.CENTS[key] = {"balance": 0, "day": server.today()}
    server.PURCHASES.clear()


REAL_STRIPE_API = server.stripe_api


def ownership(proof=None):
    return {"name": name, "proof": PROOF if proof is None else proof}


def fake_stripe(reply):
    calls = []

    def call(method, path, params=None, api_version=None):
        calls.append({"method": method, "path": path, "params": params or {},
                      "api_version": api_version})
        return reply(method, path) if callable(reply) else reply

    server.stripe_api = call
    return calls


def stripe_for(session_id, url):
    """A stand-in Stripe that makes the bundle's product, then a checkout."""
    def answer(method, path):
        if path.endswith("/products"):
            return {"id": "prod_" + session_id,
                    "default_price": "price_" + session_id}
        return {"id": session_id, "url": url}
    return answer


print("the quote")
view = server.store_view()
check("the store says it is open with a key", view["open"] is True)
check("the rate is 10 cents per dollar", view["rate"] == 10, view["rate"])
check("there are three bundles", len(view["packs"]) == 3)
check("a dollar buys ten", view["packs"][0] == {"id": "d1", "dollars": 1, "cents": 10})
check("nothing secret is in the quote", "sk_test" not in json.dumps(view)),
check("the bundle ids are what the page sends", [p["id"] for p in view["packs"]] == ["d1", "d5", "d10"])

print("\nopening a checkout")
calls = fake_stripe(stripe_for("cs_test_1", "https://checkout.stripe.com/c/pay/cs_test_1"))
out = server.store_buy(dict(ownership(proof="b" * 32), pack="d1"), "https://shelburne.sepian6.com")
check("a wrong proof cannot buy", out["ok"] is False, out)
out = server.store_buy(dict(ownership(), pack="zz"), "https://shelburne.sepian6.com")
check("an unknown bundle is refused", out["ok"] is False, out)
out = server.store_buy(dict(ownership(), pack="d1"), "https://shelburne.sepian6.com")
check("a proven name gets a checkout link", out["ok"] and out["url"].startswith("https://"), out)
check("the bundle says how many cents arrive", out.get("cents") == 10, out)
made = next(c for c in calls if c["path"].endswith("/products"))
check("the bundle becomes a saved product", made["method"] == "POST", made["path"])
check("$1 is charged as 100 US cents",
      made["params"]["default_price_data[unit_amount]"] == 100,
      made["params"].get("default_price_data[unit_amount]"))
check("the price is in US dollars",
      made["params"]["default_price_data[currency]"] == "usd",
      made["params"].get("default_price_data[currency]"))
check("the product carries a digital tax code",
      made["params"]["tax_code"] == "txcd_10103100", made["params"].get("tax_code"))
check("the product names the game",
      "Shelburne Falls" in made["params"]["name"], made["params"].get("name"))
check("the product is made on the managed payments version",
      made["api_version"] == "2026-02-25.preview", made["api_version"])
params = calls[-1]["params"]
check("the checkout sells that product's price",
      params["line_items[0][price]"] == "price_cs_test_1",
      params.get("line_items[0][price]"))
check("one bundle per checkout", params["line_items[0][quantity]"] == 1,
      params.get("line_items[0][quantity]"))
check("managed payments are on", params["managed_payments[enabled]"] == "true",
      params.get("managed_payments[enabled]"))
check("no ad-hoc price rides along",
      not any("price_data" in name for name in params), sorted(params))
check("the character travels on the session", params["metadata[key]"] == key)
check("cents travel on the session", params["metadata[cents]"] == 10)
check("the return carries the session id",
      params["success_url"] == "https://shelburne.sepian6.com/?bought={CHECKOUT_SESSION_ID}",
      params.get("success_url"))
check("cancelling comes back to the town",
      params["cancel_url"] == "https://shelburne.sepian6.com/?store=cancelled",
      params.get("cancel_url"))
check("the checkout is opened on the managed payments version",
      calls[-1]["api_version"] == "2026-02-25.preview", calls[-1]["api_version"])
check("the price is remembered for next time",
      (server.PRICES.get("d1") or {}).get("price") == "price_cs_test_1",
      server.PRICES.get("d1"))

server.STORE_LAST.clear()
calls = fake_stripe(stripe_for("cs_test_2", "https://checkout.stripe.com/c/pay/cs_test_2"))
out = server.store_buy(dict(ownership(), pack="d5"), "https://shelburne.sepian6.com")
made = next(c for c in calls if c["path"].endswith("/products"))
check("$5 is charged as 500 US cents",
      made["params"]["default_price_data[unit_amount]"] == 500,
      made["params"].get("default_price_data[unit_amount]"))
check("a five-dollar bundle buys fifty", out.get("cents") == 50, out)

server.STORE_LAST.clear()
calls = fake_stripe(stripe_for("cs_test_3", "https://checkout.stripe.com/c/pay/cs_test_3"))
server.store_buy(dict(ownership(), pack="d5"), "https://shelburne.sepian6.com")
check("a bundle already sold reuses its price",
      not any(c["path"].endswith("/products") for c in calls),
      [c["path"] for c in calls])

print("\none checkout at a time")
out = server.store_buy(dict(ownership(), pack="d1"), "https://shelburne.sepian6.com")
check("a second checkout that fast is refused",
      out["ok"] is False and "one checkout" in out.get("error", "").lower(), out)
server.STORE_LAST.clear()

print("\ncollecting a paid checkout")
fake_stripe({"id": "cs_test_1", "payment_status": "paid",
             "metadata": {"key": key, "cents": "10"}})
before = server.CENTS[key]["balance"]
out = server.store_credit(dict(ownership(), id="cs_test_1"))
check("a paid session credits the purse", out["ok"] is True, out)
check("ten cents were added", out["balance"] == before + 10, out)
check("the receipt is kept", "cs_test_1" in server.PURCHASES)
again = server.store_credit(dict(ownership(), id="cs_test_1"))
check("the same session cannot pay twice",
      again["ok"] and again.get("again") and again["balance"] == out["balance"], again)

fake_stripe({"id": "cs_test_9", "payment_status": "unpaid",
             "metadata": {"key": key, "cents": "10"}})
out = server.store_credit(dict(ownership(), id="cs_test_9"))
check("an unpaid session adds nothing", out["ok"] is False, out)

fake_stripe({"id": "cs_test_8", "payment_status": "paid",
             "metadata": {"key": "someone-else", "cents": "10"}})
out = server.store_credit(dict(ownership(), id="cs_test_8"))
check("another character's session cannot be collected", out["ok"] is False, out)

out = server.store_credit(dict(ownership(proof="c" * 32), id="cs_test_1"))
check("a wrong proof cannot collect", out["ok"] is False, out)

print("\nthe webhook")
body = json.dumps({
    "type": "checkout.session.completed",
    "data": {"object": {"id": "cs_test_w", "payment_status": "paid",
                        "metadata": {"key": key, "cents": "20"}}},
}).encode("utf-8")
stamp = int(time.time())
signature = hmac.new(b"whsec_test", str(stamp).encode() + b"." + body,
                     hashlib.sha256).hexdigest()
header = "t=%d,v1=%s" % (stamp, signature)
check("a correct signature is accepted",
      server.stripe_signature_ok(body, header, "whsec_test") is True)
check("a tampered signature is refused",
      server.stripe_signature_ok(body, "t=%d,v1=%s" % (stamp, "0" * 64), "whsec_test") is False)
check("an old signature is refused",
      server.stripe_signature_ok(body, header, "whsec_test", now=stamp + 3600) is False)
before = server.CENTS[key]["balance"]
out = server.stripe_webhook(body, header)
check("the webhook credits the paid bundle", out["ok"] and out["cents"] == 20, out)
check("the purse grew by twenty", out["balance"] == before + 20, out)
out = server.stripe_webhook(body, header)
check("a repeated webhook is not paid again", out["ok"] and out.get("again"), out)
check("an unsigned webhook is ignored",
      server.stripe_webhook(body, "t=%d,v1=bad" % stamp)["ok"] is False)

late = json.dumps({
    "type": "checkout.session.async_payment_succeeded",
    "data": {"object": {"id": "cs_test_late", "payment_status": "paid",
                        "metadata": {"key": key, "cents": "10"}}},
}).encode("utf-8")
late_stamp = int(time.time())
late_sig = hmac.new(b"whsec_test", str(late_stamp).encode() + b"." + late,
                    hashlib.sha256).hexdigest()
late_out = server.stripe_webhook(late, "t=%d,v1=%s" % (late_stamp, late_sig))
check("a delayed payment is credited too",
      late_out.get("ok") and late_out.get("cents") == 10, late_out)

print("\nwhere a buyer comes back to")


class FakeHandler:
    def __init__(self, host, proto=None):
        self.headers = {"Host": host}
        if proto is not None:
            self.headers["X-Forwarded-Proto"] = proto


check("the tunnel host comes back as itself",
      server.origin_of(FakeHandler("shelburne.sepian6.com", "https")) == "https://shelburne.sepian6.com")
check("a local checkout comes back to loopback",
      server.origin_of(FakeHandler("127.0.0.1:46080")) == "http://127.0.0.1:46080")
check("a spoofed Host is not believed",
      server.origin_of(FakeHandler("evil.example", "https")) == server.PUBLIC_ORIGIN)
check("a malformed Host is not believed",
      server.origin_of(FakeHandler("evil.example/x", "https")) == server.PUBLIC_ORIGIN)

print("\nwhat a visitor is told when Stripe refuses")


def broken(method, path, params=None, api_version=None):
    raise RuntimeError("acct_123 has no card_payments capability")


server.stripe_api = broken
server.STORE_LAST.clear()
out = server.store_buy(dict(ownership(), pack="d1"), "https://shelburne.sepian6.com")
check("the checkout is refused", out["ok"] is False, out)
check("Stripe's account detail stays out of the page", "acct_123" not in out["error"], out)
check("the page still gets a reason it can show", "server log" in out["error"], out)

print("\nreceipts survive a busy store")
server.PURCHASES.clear()
server.PURCHASE_CAP = 1
fake_stripe({"id": "cs_cap_1", "payment_status": "paid",
             "metadata": {"key": key, "cents": "10"}})
server.store_credit(dict(ownership(), id="cs_cap_1"))
fake_stripe({"id": "cs_cap_2", "payment_status": "paid",
             "metadata": {"key": key, "cents": "10"}})
server.store_credit(dict(ownership(), id="cs_cap_2"))
again = server.store_credit(dict(ownership(), id="cs_cap_1"))
check("an old link cannot buy twice, even under pressure",
      again["ok"] and again.get("again"), again)
server.PURCHASE_CAP = 20000
fake_stripe({"id": "cs_other_1", "payment_status": "paid",
             "metadata": {"key": key, "cents": "10"}})
server.store_credit(dict(ownership(), id="cs_other_1"))
out = server.credit_purchase("cs_other_1", "someone-else", 10)
check("another character's receipt credits nobody", out["ok"] is False, out)
server.PURCHASES.clear()

print("\nover the wire to Stripe")


class FakeStripe(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8")
        self.server.auth = self.headers.get("Authorization")
        self.server.version = self.headers.get("Stripe-Version")
        self.server.params = dict(urllib.parse.parse_qsl(body))
        if self.path.endswith("/products"):
            return self.reply(200, {"id": "prod_http", "default_price": "price_http"})
        self.reply(200, {"id": "cs_http_1",
                         "url": "https://checkout.stripe.com/c/pay/cs_http_1"})

    def do_GET(self):
        self.reply(200, {"id": "cs_http_1", "payment_status": "paid",
                         "metadata": {"key": key, "cents": "10"}})

    def reply(self, code, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server.stripe_api = REAL_STRIPE_API
fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeStripe)
fake.daemon_threads = True
threading.Thread(target=fake.serve_forever, daemon=True).start()
server.STRIPE_API = "http://127.0.0.1:%d/v1" % fake.server_address[1]
server.PRICES.clear()
server.STORE_LAST.clear()
out = server.store_buy(dict(ownership(), pack="d1"), "http://127.0.0.1:46080")
check("a real HTTP call opens the checkout", out["ok"] is True, out)
check("the key rides in the header only",
      fake.auth == "Bearer sk_test_not_a_real_key"
      and "sk_test" not in json.dumps(fake.params))
check("the form body carries the bundle", fake.params.get("metadata[cents]") == "10")
check("the product stripe made is the price sold",
      fake.params.get("line_items[0][price]") == "price_http",
      fake.params.get("line_items[0][price]"))
check("the managed payments version goes over the wire",
      fake.version == "2026-02-25.preview", fake.version)
out = server.store_credit(dict(ownership(), id="cs_http_1"))
check("a real HTTP retrieval credits the purse", out["ok"] is True, out)
fake.shutdown()
fake.server_close()

print("\nreceipts survive a restart")
server.PURCHASES.clear()
server.PURCHASES["cs_persist"] = {"key": key, "cents": 10, "at": time.time()}
server.save_roster()
server.PURCHASES.clear()
remembered = {k: dict(v) for k, v in server.PRICES.items()}
server.PRICES.clear()
server.load_roster()
check("a receipt is still there after a reload", "cs_persist" in server.PURCHASES)
check("the saved receipt still knows its character",
      (server.PURCHASES.get("cs_persist") or {}).get("key") == key)
check("a bundle's saved price survives a reload",
      (server.PRICES.get("d1") or {}).get("price") == remembered["d1"]["price"],
      server.PRICES.get("d1"))

print("\ntelling a live key from a test one")
os.environ["STRIPE_SECRET_KEY"] = "rk_live_not_a_real_key"
check("a restricted live key counts as live",
      server.store_mode() == "live", server.store_mode())
os.environ["STRIPE_SECRET_KEY"] = "rk_test_not_a_real_key"
check("a restricted test key counts as test",
      server.store_mode() == "test", server.store_mode())
os.environ["STRIPE_SECRET_KEY"] = "sk_test_not_a_real_key"

print("\na closed store")
os.environ.pop("STRIPE_SECRET_KEY", None)
check("the quote says closed", server.store_view()["open"] is False)
out = server.store_buy(dict(ownership(), pack="d1"), "https://shelburne.sepian6.com")
check("no key, no checkout", out["ok"] is False, out)
check("the refusal says why", "not open" in out.get("error", ""), out)

print("\na save never writes an empty town")
# Once, a tool imported the module, saved without reading, and replaced the
# whole roster with the empty dicts it started with. A save must read first.
server.ROSTER.clear()
server.OWNERS.clear()
server.CENTS.clear()
with open(ROSTER, "w", encoding="utf-8") as fh:
    json.dump({"players": {"someone": {"name": "Someone", "x": 0, "z": 0, "at": 1}},
               "owners": {"someone": "b" * 64}}, fh)
server.LOADED["roster"] = False
server.save_roster()
kept = json.load(open(ROSTER, encoding="utf-8"))
check("a save with nothing read first keeps the town",
      "someone" in (kept.get("players") or {}), sorted(kept.get("players") or {}))
check("the ownership record is kept too",
      (kept.get("owners") or {}).get("someone") == "b" * 64,
      sorted(kept.get("owners") or {}))

print("")
if fails:
    print("%d check(s) failed" % len(fails))
    sys.exit(1)
print("all cent store checks passed")
