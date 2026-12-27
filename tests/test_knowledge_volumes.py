#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Knowledge volumes: write notes, quick search, read, and no auto-context."""

import json
import os
import sys
import tempfile
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from knowledge import KnowledgePlugin, KnowledgeVolumes  # noqa: E402
from prompts import KNOWLEDGE_TOOLS_PROMPT, build_system_prompt  # noqa: E402

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


print("Knowledge volumes: write notes and build the index")

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    store = KnowledgeVolumes(root=root)
    store.ensure()
    index_file = root / "docs/knowledge.md"
    check(index_file.exists(), "docs/knowledge.md is created")
    check((root / "docs/knowledge/volumes/self.md").exists()
          and (root / "docs/knowledge/volumes/people.md").exists()
          and (root / "docs/knowledge/volumes/projects.md").exists(),
          "the self, people and projects volumes exist")

    r = store.write("self", "How I learn", "I learn best from small tests.",
                    tags=["learning", "self"])
    check(r.get("ok") is True and r.get("action") == "created",
          "a self note is saved", r)
    r2 = store.write("people", "David likes coffee",
                     "David drinks black coffee in the morning.",
                     tags="david, preference")
    check(r2.get("ok") is True, "a people note is saved", r2)
    r3 = store.write("projects", "Sepian voice loop",
                     "The voice loop records commands in slices.",
                     tags=["sepian", "voice"])
    check(r3.get("ok") is True, "a projects note is saved", r3)

    index = index_file.read_text(encoding="utf-8")
    check("Study volumes" in index and "How I learn" in index
          and "David likes coffee" in index
          and "Sepian voice loop" in index,
          "knowledge.md indexes the note titles", index[:400])
    check("I learn best from small tests." not in index,
          "the index does not copy whole note bodies")
    self_md = (root / "docs/knowledge/volumes/self.md").read_text(
        encoding="utf-8")
    check("I learn best from small tests." in self_md
          and "## How I learn" in self_md,
          "the volume Markdown holds the full note", self_md[:300])
    data = json.loads((root / "docs/knowledge/index.json").read_text(
        encoding="utf-8"))
    check(data["volumes"]["self"]["entries"][0]["title"] == "How I learn",
          "the JSON search index is written", data.get("volumes"))

    print("Knowledge volumes: append and replace")
    store.write("self", "How I learn", "I also learn by explaining.",
                tags=["teaching"])
    merged = store.read("self", "How I learn")
    check("I learn best from small tests." in merged.get("content", "")
          and "I also learn by explaining." in merged.get("content", ""),
          "append keeps the old note and adds the new paragraph", merged)
    check("teaching" in merged.get("tags", [])
          and "learning" in merged.get("tags", []),
          "append merges tags", merged.get("tags"))
    store.write("self", "How I learn", "Short tests work best.",
                mode="replace")
    replaced = store.read("self", "How I learn")
    check(replaced.get("content") == "Short tests work best.",
          "replace rewrites the body", replaced)

    print("Knowledge volumes: quick search and read")
    res = store.search("coffee")
    check(res.get("ok") and res["count"] == 1
          and res["results"][0]["volume"] == "people"
          and res["results"][0]["title"] == "David likes coffee",
          "search finds a people note by its body", res)
    res = store.search("sepian voice", volume="projects")
    check(res.get("ok") and res["count"] == 1
          and res["results"][0]["title"] == "Sepian voice loop",
          "search scores title and tag matches", res)
    res = store.search("coffee", volume="self")
    check(res.get("ok") and res["count"] == 0,
          "search can be limited to one volume", res)
    res = store.search("learning")
    check(res.get("ok") and any(x["title"] == "How I learn"
                                for x in res["results"]),
          "search finds notes by tag", res)
    got = store.read("", "Sepian voice loop")
    check(got.get("ok") and got["volume"] == "projects"
          and "slices" in got.get("content", ""),
          "read finds a note without naming its volume", got)
    listed = store.list_notes()
    check(listed.get("ok") and len(listed["volumes"]) == 3,
          "list shows all three volumes", listed)
    bad = store.write("unknown", "Title", "body")
    check(bad.get("ok") is False and "unknown volume" in bad.get("error", ""),
          "an unknown volume is rejected", bad)
    bad = store.write("self", "", "body")
    check(bad.get("ok") is False, "a note needs a title", bad)

    print("Knowledge volumes: the plugin tools and prompt")
    plugin = KnowledgePlugin(cfg_provider=lambda: {}, root=root)
    check(set(plugin.get_commands()) == {
        "knowledge_search", "knowledge_read", "knowledge_list",
        "knowledge_write"}, "the plugin exposes the four knowledge tools",
        plugin.get_commands())
    res = plugin.execute("knowledge_search", {"query": "coffee"})
    check(res.get("ok") and res["count"] == 1,
          "the plugin routes search to the store", res)
    res = plugin.execute("knowledge_write",
                         {"volume": "people", "title": "Alex",
                          "content": "Alex is a friend.", "tags": ["friend"]})
    check(res.get("ok"), "the plugin routes write to the store", res)
    res = plugin.execute("knowledge_search", {"query": "coffee", "bad": 1})
    check(res.get("ok") is False and "unknown arg" in res.get("error", ""),
          "unknown args fail loudly", res)

    prompt = build_system_prompt({}, [plugin])
    check("knowledge_search" in prompt and "knowledge_write" in prompt,
          "the system prompt documents the knowledge tools")
    check("How I learn" not in prompt and "David likes coffee" not in prompt
          and "Short tests work best." not in prompt,
          "volume notes are not in the system prompt")
    check("not loaded into your automatic context"
          in KNOWLEDGE_TOOLS_PROMPT.lower(),
          "the prompt says the volumes are not auto-context")
    check("Practical use" in prompt and "call knowledge_search first" in prompt
          and "do not wait to be asked" in prompt.lower(),
          "the prompt gives practical habits for using the volumes")
    check('"command": "knowledge_search", "args": {"query": "David coffee"}'
          in prompt, "the prompt shows a real search example")
    check('"command": "knowledge_write", "args": {"volume": "people"'
          in prompt, "the prompt shows a real write example")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for failure in FAILURES:
        print("  -", failure)
    sys.exit(1)
print("ALL PASS")
