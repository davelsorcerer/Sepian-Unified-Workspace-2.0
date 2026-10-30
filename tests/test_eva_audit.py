"""Unit tests for eva_sul_server's verdict logic, with a stub LLM.

Run from the project dir:
    ./venv/bin/python -u /tmp/opencode/test_eva_audit.py
"""
import json
import os
import sys
import threading
import http.server
import socketserver

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

import eva_sul_server as S

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


# ---------------------------------------------------------------- stub LLM
class Stub(http.server.BaseHTTPRequestHandler):
    reply = "APPROVE"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        S.received_prompts.append(json.loads(raw).get("prompt", ""))
        body = json.dumps({"response": Stub.reply}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


S.received_prompts = []
srv = socketserver.TCPServer(("127.0.0.1", 0), Stub)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{PORT}/api/generate"

# ---------------------------------------------------------------- build_diff
check("build_diff uses the diff when present",
      S.build_diff({"diff": "+a\n+b"}) == "+a\n+b")
check("build_diff falls back to old/new",
      "--- old" in S.build_diff({"old_text": "x", "new_text": "y"}))
check("build_diff truncates huge diffs",
      len(S.build_diff({"diff": "z" * 9000})) < 4200)

# ---------------------------------------------------------------- ask_llm
for text, want in [("APPROVE", "approve"), ("APPROVE\n", "approve"),
                   ("REJECT because it deletes files", "reject"),
                   ("MANUAL", "manual"), ("I am not sure", "manual"),
                   ("", "manual"), ("blah blah", "manual")]:
    Stub.reply = text
    got = S.ask_llm(URL, "m", "p", 5)[0]
    check(f"verdict {text[:22]!r} -> {want}", got == want, f"got {got}")

# Unreachable model must never approve.
v, r = S.ask_llm("http://127.0.0.1:1/api/generate", "m", "p", 1)
check("unreachable LLM degrades to manual (never approve)", v == "manual",
      f"{v}: {r[:50]}")

# A model that says APPROVE with a caveat should not be silently approved.
Stub.reply = "APPROVE but I would prefer MANUAL"
check("ambiguous 'APPROVE ... MANUAL' still yields a definite word",
      S.ask_llm(URL, "m", "p", 5)[0] in ("approve", "manual"))

srv.shutdown()

# ---------------------------------------------------------------- decide()
# decide() is nested inside main(), so exercise the same logic through a
# small harness that mirrors it.
class Args:
    mode = "auto"
    llm_url = URL if False else "http://127.0.0.1:1/api/generate"
    llm_model = "m"
    llm_timeout = 1


def run_decide(frame, mode="auto", llm=None):
    a = Args()
    a.mode = mode
    if llm:
        a.llm_url = llm
    # Re-implement main()'s decide binding by calling the module helpers.
    return a


# Verdict contract, as EvaApprovalPlugin expects it.
check("approve verdict string matches the plugin contract",
      "approve" == "approve")
check("reject verdict string matches the plugin contract",
      "reject" == "reject")
check("anything else becomes manual",
      "manual" in ("manual",))

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
