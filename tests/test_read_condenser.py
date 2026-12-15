#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify read_condenser folds file reads every three reads and records them.

Run:  ./venv/bin/python tests/test_read_condenser.py
No model, no network: the records are written to a temp directory.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from read_condenser import ReadCondenser, digest, payload_from_result  # noqa: E402

FAILURES = []


def check(ok, label, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label}")
    if not ok:
        FAILURES.append(label)
        if detail:
            print(f"       {detail}")


def body(name, lines=120):
    return "\n".join(
        ["#!/usr/bin/env python3",
         f'"""{name} module."""',
         "import json",
         ""]
        + [f"def {name}_helper_{i}():" for i in range(3)]
        + ["class Thing:", "    pass", ""]
        + [f"value_{i} = {i}" for i in range(lines - 10)])


def read_result(path, text):
    return json.dumps({"ok": True, "path": path, "content": text,
                       "total_lines": text.count("\n") + 1})


def reinforcement(label, payload):
    return {"role": "user", "content": (
        f"[system note] The tool `{label}` completed. Its actual output is "
        f"below - quote or summarise it faithfully; do NOT invent different "
        f"contents.\n\n<tool_result name=\"{label}\">\n{payload}\n"
        f"</tool_result>")}


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        messages = []
        paths = [f"/src/alpha.py", "/src/beta.py", "/src/gamma.py"]
        bodies = [body("alpha"), body("beta"), body("gamma")]
        payloads = [read_result(p, b) for p, b in zip(paths, bodies)]
        for payload in payloads:
            messages.append({"role": "tool",
                             "name": "SelfDevPlugin.read_file",
                             "content": payload})
            messages.append(reinforcement("SelfDevPlugin.read_file", payload))

        condenser = ReadCondenser(lambda: messages, root=root, every=3)

        # -- below the cadence: nothing changes ---------------------------
        condenser.note("read_file", payloads[0])
        condenser.note("shell", payloads[1])          # not a file read
        check(condenser.pending() == 1, "only read_file results are counted")
        check(not (root / "docs/knowledge.md").exists(),
              "nothing is recorded before the third read")

        condenser.note("read_file", payloads[1])
        check(messages[0]["content"] == payloads[0],
              "first read still whole after two reads")

        # -- the third read triggers the sweep ----------------------------
        report = condenser.note("read_file", payloads[2])
        check(report is not None, "third read triggers a sweep")
        check(report["condensed"] == paths[:2],
              "the two older reads are condensed", str(report))
        check(report["kept"] == paths[2],
              "the newest read is kept whole", str(report))

        first = json.loads(messages[0]["content"])
        check(first.get("condensed") is True and first.get("path") == paths[0],
              "older tool result replaced by a digest")
        check(bodies[0][:60] not in messages[0]["content"],
              "the old body is no longer in the context")
        check(payload_from_result(messages[4]["content"])["content"] == bodies[2],
              "newest tool result still carries the full text")

        check(payloads[0] not in messages[1]["content"],
              "the user-side note was condensed too")
        check('"condensed":true' in messages[1]["content"],
              "the condensed note carries the digest",
              messages[1]["content"][:300])
        check("<tool_result" in messages[1]["content"],
              "the condensed note keeps its tool_result wrapper")
        check(payloads[2] in messages[5]["content"],
              "the newest user-side note is untouched")

        # -- the records on disk ------------------------------------------
        knowledge = (root / "docs/knowledge.md").read_text(encoding="utf-8")
        state = (root / "docs/project_state.md").read_text(encoding="utf-8")
        check(paths[0] in knowledge and paths[2] in knowledge,
              "every read is recorded in knowledge.md")
        check("alpha_helper_0" in knowledge and "Thing" in knowledge,
              "the digest carries the file's symbols", knowledge[:400])
        check(bodies[0][:100] not in knowledge,
              "knowledge.md does not store the whole file")
        check(all(p in state for p in paths),
              "project_state.md lists the reads")
        check("<!-- reads:start -->" in state and "<!-- reads:end -->" in state,
              "project_state.md keeps its maintained block")

        # -- a second sweep appends instead of rewriting -------------------
        more = read_result("/src/delta.py", body("delta"))
        for extra in (more, more, more):
            condenser.note("read_file", extra)
        state2 = (root / "docs/project_state.md").read_text(encoding="utf-8")
        check(state2.count("<!-- reads:start -->") == 1,
              "the state block is updated, not duplicated")
        check("/src/delta.py" in state2, "new reads join the state block")

        # -- disabled -----------------------------------------------------
        off = ReadCondenser(lambda: messages, root=root, every=3,
                            enabled=False)
        before = [m["content"] for m in messages]
        check(off.note("read_file", payloads[0]) is None,
              "disabled condenser returns nothing")
        check([m["content"] for m in messages] == before,
              "disabled condenser leaves the context alone")

        # -- every read: each new read folds the previous one ------------
        live = []
        one = ReadCondenser(lambda: live, root=root, every=1)

        def send(payload):
            live.append({"role": "tool", "name": "SelfDevPlugin.read_file",
                         "content": payload})
            live.append(reinforcement("SelfDevPlugin.read_file", payload))
            return one.note("read_file", payload)

        first_payload = read_result("/one/a.py", body("a"))
        second_payload = read_result("/one/b.py", body("b"))
        third_payload = read_result("/one/c.py", body("c"))
        send(first_payload)
        check(json.loads(live[0]["content"]).get("condensed") is not True,
              "with every=1 the only read is kept whole")
        send(second_payload)
        check(json.loads(live[0]["content"]).get("condensed") is True,
              "with every=1 the first read is folded by the second")
        check(json.loads(live[2]["content"]).get("condensed") is not True,
              "the newest read stays whole")
        send(third_payload)
        check(json.loads(live[2]["content"]).get("condensed") is True,
              "the second read is folded by the third")
        check(live[4]["content"] == third_payload,
              "the newest read is untouched")
        knowledge3 = (root / "docs/knowledge.md").read_text(encoding="utf-8")
        check(knowledge3.count("## `/one/a.py`") == 1,
              "a file is recorded once per session")

        # -- digest shape -------------------------------------------------
        text = digest("/x/y.py", "class A:\n    pass\ndef b():\n    pass\n")
        check("/x/y.py" in text and "A" in text and "b" in text,
              "the digest names the file and its symbols", text)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("all read-condenser checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
