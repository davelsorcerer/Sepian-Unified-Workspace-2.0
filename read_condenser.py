#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""read_condenser.py - fold file reads out of Adam's context on a cadence.

File reads are the biggest thing in his context: one `read_file` of a
2,400-line document is ~150 KB, and three in a row can fill the whole window
on their own. This module folds them down as he goes instead of waiting for
the history to overflow.

A sweep runs after every `every` read_file results (3 by default,
`read_condense_every`). On a sweep:

* every file body still in the live conversation is replaced by a digest -
  path, size, the opening lines and the top-level classes and functions -
  except the newest read, which stays whole until the next sweep because the
  current turn is usually working from it. Adam still knows what each file
  holds and can re-read a precise range for the exact text;
* each file's digest is appended to ``docs/knowledge.md`` (what he knows
  about the file) and listed in ``docs/project_state.md`` (what he has been
  reading, and when), so the knowledge outlives the context. A file is
  recorded once per session; re-reads add context, not duplicate sections.

The digest is deterministic: no extra model call, no network, no cost. A
prose summariser can be injected later through ``summarise``.
"""

import json
import re
from datetime import datetime
from pathlib import Path

READ_FILE_COMMANDS = ("read_file",)

KNOWLEDGE_FILE = Path("docs/knowledge.md")
STATE_FILE = Path("docs/project_state.md")

DIGEST_MAX_CHARS = 1400
DIGEST_MAX_SYMBOLS = 18
STATE_MAX_READS = 20

STATE_HEADER = """# Project state

What Adam has been reading, newest last. The condenser keeps the list
current; everything else in this file is his to write.
"""

KNOWLEDGE_HEADER = """# Knowledge

What Adam has learned from the files he read, one section per file. The
condenser appends here whenever it folds a read out of his context; a re-read
adds a fresh section with the newest view.
"""

_READS_START = "<!-- reads:start -->"
_READS_END = "<!-- reads:end -->"

_SYMBOL_RE = re.compile(r"^(?:class|def|async def)\s+([A-Za-z_]\w*)")
_INLINE_RE = re.compile(r'(<tool_result name="[^"]*">\n)(.*?)(\n</tool_result>)',
                        re.S)


def payload_from_result(content):
    """Return the read_file payload inside a raw tool result, or None.

    Only a successful result that actually carries a path and a body counts:
    an error, a `search_code` hit list or a shell transcript is not a read.
    """
    if not isinstance(content, str) or not content:
        return None
    try:
        obj = json.loads(content)
    except Exception:
        return None
    if not isinstance(obj, dict) or not obj.get("ok", True):
        return None
    if not isinstance(obj.get("path"), str):
        return None
    if not isinstance(obj.get("content"), str):
        return None
    return obj


def _opening_lines(body, limit=300):
    """The first meaningful lines of a file: its shebang/comment/docstring."""
    picked = []
    total = 0
    for line in body.splitlines()[:40]:
        text = line.strip()
        if not text:
            if picked:
                break
            continue
        picked.append(text)
        total += len(text)
        if total > limit:
            break
    return picked[:6]


def symbols(body, limit=DIGEST_MAX_SYMBOLS):
    """Top-level classes and functions, in file order, without duplicates."""
    found = []
    for line in body.splitlines():
        match = _SYMBOL_RE.match(line)
        if match and match.group(1) not in found:
            found.append(match.group(1))
            if len(found) >= limit:
                break
    return found


def digest(path, body, total_lines=None, max_chars=DIGEST_MAX_CHARS):
    """A compact stand-in for one file's text."""
    if not isinstance(body, str):
        body = ""
    lines = total_lines or len(body.splitlines())
    parts = [f"{path} ({lines} lines)"]
    opening = _opening_lines(body)
    if opening:
        parts.append(" ".join(opening)[:300])
    names = symbols(body)
    if names:
        parts.append("symbols: " + ", ".join(names))
    return "\n".join(parts)[:max_chars]


def compact_payload(payload, digest_text=None):
    """The small version of a read_file result that stays in context."""
    body = payload.get("content") or ""
    path = payload.get("path") or ""
    return {
        "ok": True,
        "path": path,
        "total_lines": payload.get("total_lines") or len(body.splitlines()),
        "condensed": True,
        "digest": digest_text or digest(path, body, payload.get("total_lines")),
        "note": ("the full text was read earlier and condensed to keep the "
                 "context small; read a line range again for the exact text"),
    }


class ReadCondenser:
    """Counts file reads and, every `every` of them, folds the old ones down."""

    def __init__(self, messages, root=None, every=3, enabled=True,
                 knowledge_path=None, state_path=None, summarise=None,
                 log=print):
        """`messages` is the live list, or a callable returning it.

        The callable form matters because the app replaces `self.messages`
        wholesale when it loads a saved conversation.
        """
        self._messages = messages
        self.root = Path(root) if root else Path(__file__).resolve().parent
        try:
            self.every = max(1, int(every or 3))
        except (TypeError, ValueError):
            self.every = 3
        if not enabled:
            self.every = 0
        self.knowledge_path = (Path(knowledge_path) if knowledge_path
                               else self.root / KNOWLEDGE_FILE)
        self.state_path = (Path(state_path) if state_path
                           else self.root / STATE_FILE)
        self.summarise = summarise or digest
        self.log = log
        self._pending = []          # reads since the last sweep
        self._recorded = []         # paths already written to the records
        self.condensed_paths = []

    # -- counting ---------------------------------------------------------
    @property
    def enabled(self):
        return self.every > 0

    def messages(self):
        current = self._messages() if callable(self._messages) else self._messages
        return current or []

    def pending(self):
        return len(self._pending)

    def note(self, command, content):
        """Record one tool result; sweep once the cadence is reached.

        Returns the sweep report on the read that triggered it, else None.
        """
        if not self.enabled or command not in READ_FILE_COMMANDS:
            return None
        payload = payload_from_result(content)
        if payload is None:
            return None
        self._pending.append(payload)
        if len(self._pending) < self.every:
            return None
        return self.sweep()

    def sweep(self):
        """Fold every read in the live context except the newest one."""
        batch, self._pending = self._pending, []
        candidates = self._uncondensed_reads()
        if not candidates and not batch:
            return None
        entries = {}
        for _, payload in candidates:
            entries.setdefault(payload["path"], self._entry(payload))
        for payload in batch:
            entries.setdefault(payload["path"], self._entry(payload))

        newest_index = candidates[-1][0] if candidates else None
        condensed = {}
        for index, payload in candidates:
            if index == newest_index:
                continue
            entry = entries.get(payload["path"])
            if entry is not None:
                condensed[index] = entry
        rewritten = self._condense_messages(condensed)

        fresh = [entry for path, entry in entries.items()
                 if path not in self._recorded]
        self._record(fresh)
        self._recorded.extend(entry["path"] for entry in fresh)
        paths = list(condensed.values())
        for entry in paths:
            if entry["path"] not in self.condensed_paths:
                self.condensed_paths.append(entry["path"])
        kept = candidates[-1][1]["path"] if candidates else ""
        report = {
            "condensed": [entry["path"] for entry in paths],
            "kept": kept,
            "rewritten": rewritten,
            "recorded": [entry["path"] for entry in fresh],
        }
        if paths:
            self.log(f"[Read] condensed {len(paths)} file read(s) "
                     f"out of context ({rewritten} message(s)); "
                     f"kept {kept or 'none'} whole", flush=True)
        return report

    def _uncondensed_reads(self):
        """[(index, payload)] for every read body still whole in the live list."""
        found = []
        for index, message in enumerate(self.messages()):
            if not isinstance(message, dict) or message.get("role") != "tool":
                continue
            payload = payload_from_result(message.get("content"))
            if payload is not None and not payload.get("condensed"):
                found.append((index, payload))
        return found

    def _entry(self, payload):
        body = payload.get("content") or ""
        path = payload.get("path") or ""
        return {
            "path": path,
            "lines": payload.get("total_lines") or len(body.splitlines()),
            "digest": self.summarise(path, body, payload.get("total_lines")),
        }

    # -- the live conversation --------------------------------------------
    def _condense_messages(self, condensed):
        """Replace the folded bodies; `condensed` maps message index -> entry."""
        if not condensed:
            return 0
        messages = self.messages()
        rewritten = 0
        for index, entry in condensed.items():
            if index >= len(messages):
                continue
            message = messages[index]
            if not isinstance(message, dict):
                continue
            payload = payload_from_result(message.get("content"))
            if payload is None:
                continue
            message["content"] = json.dumps(
                compact_payload(payload, entry["digest"]))
            rewritten += 1
            note = messages[index + 1] if index + 1 < len(messages) else None
            if (isinstance(note, dict) and note.get("role") == "user"
                    and "<tool_result" in (note.get("content") or "")):
                new_content = self._condense_inline(
                    note["content"], {entry["path"]: entry})
                if new_content != note["content"]:
                    note["content"] = new_content
                    rewritten += 1
        return rewritten

    def _condense_inline(self, content, condensed):
        """Replace the JSON inside each <tool_result> note with its digest."""

        def replace(match):
            inner = match.group(2)
            payload = payload_from_result(inner)
            if payload is None or payload.get("path") not in condensed:
                return match.group(0)
            entry = condensed[payload["path"]]
            small = json.dumps(compact_payload(payload, entry["digest"]),
                               separators=(",", ":"))
            return match.group(1) + small + match.group(3)

        return _INLINE_RE.sub(replace, content)

    # -- the records on disk ----------------------------------------------
    def _record(self, entries):
        for entry in entries:
            try:
                self._append_knowledge(entry)
            except OSError as exc:
                self.log(f"[Read] could not append knowledge: {exc}", flush=True)
        if not entries:
            return
        try:
            self._update_state(entries)
        except OSError as exc:
            self.log(f"[Read] could not update project state: {exc}",
                     flush=True)

    def _append_knowledge(self, entry):
        path = self.knowledge_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(KNOWLEDGE_HEADER, encoding="utf-8")
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        section = (
            f"\n## `{entry['path']}`\n\n"
            f"_read {stamp} · {entry['lines']} lines_\n\n"
            f"```\n{entry['digest']}\n```\n"
        )
        with path.open("a", encoding="utf-8") as handle:
            handle.write(section)

    def _update_state(self, entries):
        path = self.state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            text = path.read_text(encoding="utf-8")
        else:
            text = STATE_HEADER
        start = text.find(_READS_START)
        end = text.find(_READS_END)
        if start == -1 or end == -1 or end < start:
            text = text.rstrip() + "\n\n" + _READS_START + "\n" + _READS_END + "\n"
            start = text.find(_READS_START)
            end = text.find(_READS_END)
        previous = [line.strip() for line in
                    text[start + len(_READS_START):end].splitlines()
                    if line.strip()]
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        fresh = [f"- {stamp} · `{entry['path']}` ({entry['lines']} lines)"
                 for entry in entries]
        lines = (previous + fresh)[-STATE_MAX_READS:]
        text = (text[:start] + _READS_START + "\n" + "\n".join(lines) + "\n"
                + _READS_END + text[end + len(_READS_END):])
        path.write_text(text, encoding="utf-8")
