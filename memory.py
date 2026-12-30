#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
memory.py - Persistent memory tools for Sepian.

Decouples chat history from the LLM context. Provides:

  * append_chat_log() - record-only NDJSON log under docs/chat_log/.
  * A curated Markdown notebook at docs/notebook.md with an optional
    reserved "Don't Forget" section that is always injected into the
    prompt and protected from the main trim.
  * Helper functions for the four tools the AI can call:
    update_notebook, read_notebook, add_dont_forget, grep_log. The
    tools are exposed through the MemoryPlugin class.

The log is read-only from the AI's perspective: the harness is the
only writer, and SelfDevPlugin's deny_paths keeps the existing
read_file / write_file / list_files / search_code tools from touching
docs/chat_log/. The AI reaches log content exclusively through
grep_log.
"""

import hashlib
import json
import os
import re
import textwrap
import threading
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import requests

# ----------------------------------------------------------------------
# Locations
# ----------------------------------------------------------------------

# Workspace root: the project-local docs/ directory next to this file.
# Derive it from __file__ so the module works regardless of the on-disk path.
BASE_DIR = Path(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE_ROOT = BASE_DIR
DOCS_DIR = WORKSPACE_ROOT / "docs"
NOTEBOOK_FILE_DEFAULT = DOCS_DIR / "notebook.md"
CHAT_LOG_DIR_DEFAULT = DOCS_DIR / "chat_log"

# Reserved notebook section header. The plan locks this in as
# "## ⛔ Don't Forget" with the emoji prefix for visual distinction
# in Markdown renderers. The matcher (_section_is_dont_forget) is
# tolerant of the lowercase "Do not Forget" form too, so a notebook
# hand-written with either spelling is recognised as the same section.
DONT_FORGET_HEADER = "## \u26d4 Don't Forget"

# Section for Adam's own quiet reflections, written after a subconscious
# thought. Like Don't Forget it is always injected into his context and
# is protected from the main notebook trim.
MY_THOUGHTS_HEADER = "## My Thoughts"
I_AM_HEADER = "### I am"
I_AM_MAX_WORDS_DEFAULT = 20

# A small, always-injected list of short first-person lessons about himself.
# He can update or replace it with tool_update_personal_thoughts; detailed
# notes belong in the ordinary notebook sections.
PERSONAL_THOUGHTS_HEADER = "## Personal Thoughts"
PERSONAL_THOUGHTS_MAX_CHARS_DEFAULT = 800
PERSONAL_THOUGHTS_MAX_COUNT_DEFAULT = 6
PERSONAL_THOUGHTS_ENTRY_CHARS_DEFAULT = 200

# Dated history of how Adam's self-view changed over time: earlier
# "I am" answers and reflection summaries. Like My Thoughts it is
# always injected and protected from the main notebook trim.
SELF_HISTORY_HEADER = "## Self History"
SELF_HISTORY_MAX_CHARS_DEFAULT = 1200
SELF_HISTORY_ENTRY_CHARS_DEFAULT = 220

# Default caps. Overridable through DEFAULT_CONFIG in sepianai.py.
MAX_NOTEBOOK_CHARS_DEFAULT = 6000
DONT_FORGET_MAX_CHARS_DEFAULT = 2000
MY_THOUGHTS_MAX_CHARS_DEFAULT = 2000
LOG_MAX_DAYS_DEFAULT = 30

# Tiny log-line preview so the JSONL log stays small even for huge
# tool results.
LOG_RESULT_PREVIEW_CHARS = 200

# ----------------------------------------------------------------------
# Embedding-based recall (semantic search over notebook sections)
# ----------------------------------------------------------------------
#
# Embeddings are produced by the local Ollama box using the
# `nomic-embed-text` model. The vectors and a sidecar metadata file
# are stored next to the notebook at docs/notebook_embeddings.npz +
# docs/notebook_embeddings.meta.json. Auto-recall (when enabled) can
# blend these cosine similarities with the existing tag/keyword score
# via `hybrid_recall()` and `auto_recall(mode="hybrid")`.
#
# Embeddings are an *additive* feature. The existing recall() path is
# unchanged; the hybrid blend only kicks in when the npz exists and
# cfg["auto_recall_mode"] == "hybrid". When the npz is missing or the
# Ollama endpoint is unreachable, hybrid_recall() degrades silently
# to the tag/keyword score (the same value recall() would return).

# The embedding model is served by an Ollama host. Loopback by default, so an
# install works without a second machine; override with cfg["embeddings_url"]
# when the model lives elsewhere.
EMBEDDINGS_URL_DEFAULT = "http://127.0.0.1:11434"
EMBEDDINGS_MODEL_DEFAULT = "nomic-embed-text"
EMBEDDINGS_DIM_DEFAULT = 768           # confirmed against /v1/embeddings
EMBEDDINGS_NPZ_DEFAULT = "docs/notebook_embeddings.npz"
EMBEDDINGS_TIMEOUT_S_DEFAULT = 45
EMBEDDINGS_RETRIES_DEFAULT = 2
# Indexing budget (above) vs. recall budget (below). Recall embeds the
# query on the always-on path of EVERY LLM turn, so a dead or hanging
# endpoint must cost a moment, not 30s x 3 attempts (~91s) of frozen
# chat. Worst case here is 6s before hybrid_recall falls back to the
# pure tag/keyword score, which is the behaviour it had anyway.
EMBEDDINGS_RECALL_TIMEOUT_S_DEFAULT = 6
EMBEDDINGS_RECALL_RETRIES_DEFAULT = 0
EMBEDDINGS_BATCH_MAX_DEFAULT = 1       # avoid slow multi-input requests on LAN
EMBEDDINGS_CHUNK_CHARS_DEFAULT = 384
EMBED_WEIGHT_DEFAULT = 0.6             # hybrid: 0.6*semantic + 0.4*tag/keyword

# Controlled tag vocabulary for notebook sections (PLAN.md design
# direction: brain-like memory, 80/20 prototype).
#
# Tags are lowercase, single-token, and curated. The model picks
# from this list when tagging. New tags are added via
# `add_tag_suggestion` (a tool that records a proposal for the user
# to approve) -- they never enter the vocabulary silently. This
# prevents tag pollution (`homeassistant` vs `HomeAssistant` vs
# `home_assistant`) which is the failure mode the design thread
# flagged as the first to bite.
DEFAULT_TAG_VOCABULARY = frozenset({
    "preference",  # user-stated preference or instruction
    "reference",   # factual lookup material
    "person",      # about a specific person
    "project",     # ongoing work
    "idea",        # open thread / unexplored direction
    "todo",        # action item
    "worry",       # concern the user has surfaced
    "decision",    # a locked-in choice with reasoning
    "homeassistant",
    "firetv",
    "mood",        # emotional state / vibe
})

# Tag extraction: matches `<!-- tags: [a, b, c] -->` (with optional
# whitespace) inside a section body. Captures the inner list.
_TAG_COMMENT_RE = re.compile(
    r"<!--\s*tags:\s*\[([^\]]*)\]\s*-->",
    re.IGNORECASE,
)

# Recent-context defaults. Used when cfg keys are absent.
RECENT_CONTEXT_MAX_MESSAGES_DEFAULT = 10
RECENT_CONTEXT_MAX_CHARS_DEFAULT = 3000
RECENT_CONTEXT_REFRESH_SECONDS_DEFAULT = 1800

# Module-level cache for _load_recent_context. Keyed by cfg identity
# (id(cfg)) so different configs get distinct cache slots; the value
# is (built_at_monotonic, body). Cleared on cache miss after the TTL.
_RECENT_CONTEXT_CACHE = {"id": None, "built_at": 0.0, "body": ""}


# ----------------------------------------------------------------------
# Path resolution
# ----------------------------------------------------------------------

def resolve_notebook_path(cfg):
    """Return the notebook path from config, falling back to the
    workspace default."""
    p = (cfg or {}).get("notebook_path") or ""
    if p:
        return Path(p).expanduser()
    return NOTEBOOK_FILE_DEFAULT


def resolve_log_dir(cfg):
    """Return the chat-log directory from config, falling back to the
    workspace default."""
    p = (cfg or {}).get("log_path") or ""
    if p:
        return Path(p).expanduser()
    return CHAT_LOG_DIR_DEFAULT


# ----------------------------------------------------------------------
# Logging
# ----------------------------------------------------------------------

def append_chat_log(cfg, role, content, **extra):
    """Append a single chat-log entry to today's NDJSON file.

    `extra` may include:
      * tool:     str  - tool/command name (role=tool)
      * args:     dict - tool args (role=tool)
      * notebook_updated: bool - true if this turn wrote the notebook
      * result_chars: int  - full tool result size
      * result_truncated: bool
      * result_preview: str - one-line preview (first 200 chars)

    Returns True on success, False on any error (never raises - the log
    is best-effort).
    """
    try:
        if not (cfg or {}).get("log_enabled", True):
            return False
        log_dir = resolve_log_dir(cfg)
        log_dir.mkdir(parents=True, exist_ok=True)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        path = log_dir / ("chat-" + today + ".jsonl")
        entry = {"ts": datetime.now(timezone.utc).strftime(
                      "%Y-%m-%dT%H:%M:%SZ"),
                 "role": role,
                 "content": content or ""}
        # For tool entries, store only a small preview instead of the
        # full result, to keep the log readable across long sessions.
        if role == "tool":
            if "result_preview" not in extra and isinstance(content, str):
                extra["result_preview"] = content[:LOG_RESULT_PREVIEW_CHARS]
            entry["content"] = ""
        # Drop None values for clean JSONL output.
        for k, v in list(extra.items()):
            if v is not None:
                entry[k] = v
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        # Invalidate the recent-context cache so the next build sees
        # the new entry. Cheap (dict update), and avoids the stale-tail
        # surprise where a fresh user turn doesn't appear in the
        # injected context block for up to refresh_seconds.
        try:
            invalidate_recent_context_cache()
        except Exception:
            pass
        return True
    except Exception:
        return False


def startup_prune_logs(cfg):
    """Delete chat-*.jsonl files older than `log_max_days`. Called once
    on app startup. Returns the number of files removed.

    `log_max_days <= 0` means KEEP EVERYTHING. This used to be an
    unconditional `cutoff = now - max_days*86400`, so setting 0 (the
    obvious "don't prune" value) deleted every log on startup. Guarded
    now: 0 = never delete, positive = age cutoff in days."""
    try:
        max_days = int((cfg or {}).get("log_max_days",
                                        LOG_MAX_DAYS_DEFAULT))
        if max_days <= 0:
            return 0          # keep the whole history
        log_dir = resolve_log_dir(cfg)
        if not log_dir.exists():
            return 0
        cutoff = time.time() - (max_days * 86400)
        removed = 0
        for path in log_dir.glob("chat-*.jsonl"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except Exception:
                continue
        return removed
    except Exception:
        return 0


def migrate_legacy_history(cfg, chat_history_path=None):
    """One-shot migration: read the legacy chat_history.json (path
    passed in by the caller to avoid a circular import) and copy its
    messages into dated chat_log entries. Best-effort: the existing
    JSON has no per-message timestamps, so all entries get the file's
    mtime as their date, with monotonically-increasing seconds."""
    try:
        if (cfg or {}).get("migrated_history_v1"):
            return False
        if chat_history_path is None:
            return False
        from pathlib import Path as _P
        chat_history_path = _P(chat_history_path)
        if not chat_history_path.exists():
            return False
        log_dir = resolve_log_dir(cfg)
        log_dir.mkdir(parents=True, exist_ok=True)
        try:
            mtime = chat_history_path.stat().st_mtime
        except Exception:
            mtime = time.time()
        base_dt = datetime.fromtimestamp(mtime, tz=timezone.utc)
        with open(chat_history_path, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
            except Exception:
                data = []
        if not isinstance(data, list):
            return False
        offset = 0
        for m in data:
            role = m.get("role", "user")
            content = m.get("content", "")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False)
            ts = (base_dt.replace(microsecond=0).timestamp() + offset)
            offset += 1
            ts_str = datetime.fromtimestamp(
                ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            entry = {"ts": ts_str, "role": role, "content": content}
            date_str = ts_str[:10]
            path = log_dir / ("chat-" + date_str + ".jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        # Mark migration done in the in-memory cfg (caller is expected
        # to persist this).
        (cfg or {})["migrated_history_v1"] = True
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------
# Notebook helpers
# ----------------------------------------------------------------------

def _atomic_write_text(path, text):
    """Write `text` to `path` atomically: write to a sibling temp file
    in the same directory, then rename. Same-directory rename is
    atomic on POSIX, so a crash mid-write leaves the on-disk file as
    either the old version or the new version -- never a half-written
    one. Embedding-side readers (embed_all / embed_section) can then
    safely re-read the notebook without observing a torn file.

    Used by every notebook-mutating tool (tool_update_notebook,
    tool_add_dont_forget, tool_append_bullet, tool_replace_bullet,
    tool_remove_bullet) so the on-disk write semantics are uniform.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        tmp.replace(path)
    except Exception:
        # Best-effort cleanup of the temp file on a failed write so
        # we don't leak .tmp leftovers on disk.
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def _ensure_header(text, now=None):
    """Ensure the file starts with the canonical header. Returns the
    possibly-modified text and the header line."""
    if now is None:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    header = "# Notebook (last updated " + now + ")"
    if not text:
        return header + "\n\n", header
    lines = text.splitlines()
    if lines and lines[0].startswith("# Notebook (last updated "):
        lines[0] = header
        return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), header
    # No recognised header. Prepend one.
    return header + "\n\n" + text, header


def _split_sections(text):
    """Return (header_line, [(section_name, body_lines)]).

    The first non-blank line is treated as the file header. Sections
    are delimited by lines starting with '## '. Content before the
    first '## ' (after the header) is grouped under a synthetic
    (empty-name) preamble section so it isn't lost on a re-serialize.
    """
    lines = text.splitlines() if text else []
    header = ""
    sections = []
    current_name = None
    current_body = []
    in_header = True
    for ln in lines:
        if in_header:
            if ln.startswith("# Notebook "):
                header = ln
                in_header = False
                continue
            if ln.strip() == "":
                continue
            # Not a recognised header line. Treat as preamble under
            # an empty section name.
            header = ""
            in_header = False
            # fall through to section handling
        if ln.startswith("## "):
            if current_name is not None:
                sections.append((current_name, current_body))
            elif current_body:
                sections.append(("", current_body))
            current_name = ln[3:].strip()
            current_body = []
        else:
            if current_name is None:
                if not sections:
                    sections.append(("", []))
                sections[-1][1].append(ln)
            else:
                current_body.append(ln)
    if current_name is not None:
        sections.append((current_name, current_body))
    elif current_body:
        sections.append(("", current_body))
    # Trim trailing blank lines from each section body. Don't Forget is a
    # compact rule list: drop every blank line so stray whitespace never
    # accumulates there on a read-modify-write cycle.
    out = []
    for name, body in sections:
        while body and body[-1].strip() == "":
            body.pop()
        if _section_is_dont_forget(name):
            body = [ln.rstrip() for ln in body if ln.strip()]
        out.append((name, body))
    if not header:
        header = "# Notebook (last updated " + datetime.now(
            timezone.utc).strftime("%Y-%m-%d") + ")"
    return header, out


def _serialize_notebook(header, sections):
    """Inverse of _split_sections. Returns the full text."""
    parts = [header, ""]
    for name, body in sections:
        if not name:
            if body:
                parts.append("\n".join(body))
                parts.append("")
            continue
        parts.append("## " + name)
        if body:
            parts.append("")
            parts.append("\n".join(body))
            parts.append("")
    out = "\n".join(parts).rstrip() + "\n"
    return out


def _parse_section_tags(body_lines):
    """Extract tags from a section body's leading `<!-- tags: [...] -->`
    comment. Returns (tags_set, body_lines_without_tag_comment).

    The tag comment is optional. If present, it is removed from the
    body so the Markdown render stays clean and the tag lives only
    in structured metadata.
    """
    tags = set()
    new_body = []
    consumed = False
    for ln in body_lines:
        if not consumed:
            m = _TAG_COMMENT_RE.search(ln)
            if m:
                inner = m.group(1)
                for tok in inner.split(","):
                    tok = tok.strip().lower()
                    if tok:
                        tags.add(tok)
                consumed = True
                continue
        new_body.append(ln)
    return tags, new_body


def _section_is_dont_forget(name):
    """True if the section name matches the reserved Don't Forget
    section (tolerant of curly vs straight apostrophe, leading
    emoji/non-word decoration, and the "Do not Forget" spelling)."""
    if not name:
        return False
    # Strip leading non-word decoration (emojis, punctuation, spaces).
    n = name.strip().lower()
    n = re.sub(r"^[^\w]+", "", n)
    n = n.replace("\u2019", "'")
    return n == "don't forget" or n == "do not forget"


def _section_is_my_thoughts(name):
    """True if the section name matches the reserved My Thoughts
    section (ignoring case and leading emoji/punctuation)."""
    if not name:
        return False
    n = re.sub(r"[^\w\s]", "", name).strip().lower()
    return n in ("my thoughts", "my thought")


def _section_is_personal_thoughts(name):
    """True if the section name matches the reserved Personal Thoughts
    section (ignoring case and leading emoji/punctuation)."""
    if not name:
        return False
    n = re.sub(r"[^\w\s]", "", name).strip().lower()
    return n in ("personal thoughts", "personal thought",
                 "person thoughts", "person thought")


def _section_is_self_history(name):
    """True if the section name matches the reserved Self History
    section (ignoring case and leading emoji/punctuation)."""
    if not name:
        return False
    n = re.sub(r"[^\w\s]", "", name).strip().lower()
    return n in ("self history", "selfhistory", "self histories")


def recall(cfg, query, k=5, tag_only=False):
    """Tag-overlap retrieval. PLAN.md 80/20 prototype.

    Score each notebook section by tag overlap with the query, plus
    a small keyword-match bonus on section content. Return the top-k
    non-zero-scoring sections with a short preview.

    Score formula:
        score = (# of query tokens that match a section tag)
              + 0.5 * (# of query tokens that appear in the section
                        body as a substring, case-insensitive)

    Tokens are lowercased, split on whitespace, with a small stopword
    list dropped. Sections with score == 0 are excluded (no signal).

    `tag_only` (default False): when True, skip the body-keyword pass
    entirely. Only sections whose tags overlap with the query are
    returned. Useful for short, ambiguous queries (e.g. "firetv")
    where body-keyword matching pulls up sections that merely *mention*
    the term rather than being primarily *about* it.

    Returns a list of dicts:
        {"section": str, "tags": [str], "score": float,
         "preview": str (first 200 chars of body, single line)}
    Sorted by score desc, then section name asc for stable order.
    """
    try:
        nb = read_notebook(cfg)
        header, sections = _split_sections(nb)
        q_tokens = _tokenise(query)
        if not q_tokens:
            return []
        results = []
        for name, body in sections:
            tags, clean_body = _parse_section_tags(body)
            if not name:
                continue  # skip the preamble
            body_text = "\n".join(clean_body).strip()
            tag_hits = sum(1 for t in q_tokens if t in tags)
            if tag_hits == 0:
                if tag_only:
                    continue
                body_hits = _count_keyword_hits(q_tokens, body_text)
                if body_hits == 0:
                    continue
                score = 0.5 * body_hits
            else:
                if tag_only:
                    score = float(tag_hits)
                else:
                    body_hits = _count_keyword_hits(q_tokens, body_text)
                    score = float(tag_hits) + 0.5 * float(body_hits)
            preview = body_text.replace("\n", " ")
            if len(preview) > 200:
                preview = preview[:200] + "\u2026"
            results.append({
                "section": name,
                "tags": sorted(tags),
                "score": round(score, 2),
                "preview": preview,
            })
        results.sort(key=lambda r: (-r["score"], r["section"]))
        return results[:max(0, int(k))]
    except Exception:
        return []


def auto_recall(cfg, query, k=None, max_chars=None, mode=None):
    """Always-on associative retrieval: run recall() against `query`
    and render the top results as a Markdown block suitable for
    injection as a system message.

    PLAN.md 80/20 auto-fire path. Returns a Markdown string (with
    trailing newline) or "" when there are no matches / the feature
    is disabled / the query is empty. The block is capped to
    cfg["auto_recall_max_chars"] (default 600); oldest entries are
    dropped if over cap.

    `mode` is one of:
      * "tag"     -- pure tag+keyword score (legacy behaviour, default
                     when cfg["auto_recall_mode"] is unset / "tag")
      * "hybrid"  -- blend tag/keyword score with semantic cosine
                     similarity via hybrid_recall(); falls back
                     silently to "tag" when the npz is missing or the
                     embedding call fails. Pulls embed_weight from
                     cfg["embed_weight"] (default 0.6).

    The cap and k are pulled from cfg when not provided, with the
    following defaults:
        auto_recall_k          = 3
        auto_recall_max_chars  = 600
        auto_recall_enabled    = False   (must be True to fire)
        auto_recall_mode       = "tag"   (set to "hybrid" to opt in)
        embed_weight           = 0.6     (hybrid blend ratio)

    Never raises; failures degrade to "".
    """
    try:
        cfg = cfg or {}
        if not cfg.get("auto_recall_enabled", False):
            return ""
        q = (query or "").strip()
        if not q:
            return ""
        if k is None:
            k = int(cfg.get("auto_recall_k", 3))
        if max_chars is None:
            max_chars = int(cfg.get("auto_recall_max_chars", 600))
        if k <= 0 or max_chars <= 0:
            return ""
        if mode is None:
            mode = cfg.get("auto_recall_mode", "tag")
        tag_only = bool(cfg.get("auto_recall_tag_only", False))
        if mode == "hybrid":
            results = hybrid_recall(cfg, q, k=k, tag_only=tag_only)
            # Graceful degrade when hybrid returns nothing (e.g. npz
            # missing AND no tag/keyword hits either).
            if not results:
                results = recall(cfg, q, k=k, tag_only=tag_only)
            score_key = "hybrid_score"
        else:
            results = recall(cfg, q, k=k, tag_only=tag_only)
            score_key = "score"
        if not results:
            return ""
        # Render lines newest-tag-priority order is already set by
        # recall(); we just walk and accumulate until we exceed cap.
        lines = []
        joined_len = 0
        for r in results:
            name = r.get("section", "")
            score = r.get(score_key, 0)
            preview = (r.get("preview", "") or "").replace("\n", " ")
            line = "[score=" + str(score) + "] " + name + ": " + preview
            line_len = len(line) + (1 if lines else 0)
            if joined_len + line_len > max_chars and lines:
                break
            lines.append(line)
            joined_len += line_len
        if not lines:
            return ""
        body = "\n".join(lines)
        # Defensive: hard-truncate if a single huge preview busts cap.
        if len(body) > max_chars:
            body = body[:max_chars]
        return ("### Auto-recall for: \"" + q + "\"\n" + body + "\n")
    except Exception:
        return ""


_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "be", "been",
    "what", "when", "where", "who", "how", "why",
    "i", "you", "we", "they", "my", "your", "our", "their",
    "to", "of", "in", "on", "at", "for", "with", "by",
    "and", "or", "but", "if", "so",
    "do", "does", "did", "have", "has", "had",
    "this", "that", "these", "those",
    "it", "its",
    "about", "any", "some",
})


def _tokenise(query):
    """Lowercase + split + drop stopwords + dedupe. Returns a list."""
    if not query:
        return []
    out = []
    seen = set()
    for tok in re.split(r"\s+", query.lower()):
        tok = tok.strip(".,!?;:\"'`()[]{}").strip()
        if not tok or tok in _STOPWORDS or len(tok) < 2:
            continue
        if tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return out


def _count_keyword_hits(tokens, body_text):
    """Count how many of `tokens` appear as substrings in body_text
    (case-insensitive). Returns the count, capped at len(tokens)."""
    if not tokens or not body_text:
        return 0
    low = body_text.lower()
    return sum(1 for t in tokens if t in low)


# ----------------------------------------------------------------------
# Embedding helpers (nomic-embed-text via Ollama /v1/embeddings)
# ----------------------------------------------------------------------


def resolve_embeddings_path(cfg):
    """Return the npz path from config, falling back to the workspace
    default. Default lives at docs/notebook_embeddings.npz parallel
    to notebook.md so a `git clean`/backup pattern that takes the
    docs dir naturally includes the index."""
    p = (cfg or {}).get("embeddings_path") or ""
    if p:
        return Path(p).expanduser()
    # The default is workspace-relative. resolve_notebook_path uses
    # the same convention via NOTEBOOK_FILE_DEFAULT.
    return DOCS_DIR / "notebook_embeddings.npz"


def _embeddings_endpoint(cfg):
    """Return (url, model, timeout_s, retries, batch_max) from cfg with
    defaults applied. Kept in one place so a model swap (e.g. mxbai-
    embed-large) is a single config change."""
    cfg = cfg or {}
    url = (cfg.get("embeddings_url") or EMBEDDINGS_URL_DEFAULT).rstrip("/")
    model = cfg.get("embeddings_model") or EMBEDDINGS_MODEL_DEFAULT
    try:
        timeout = int(cfg.get("embeddings_timeout_s",
                               EMBEDDINGS_TIMEOUT_S_DEFAULT))
    except Exception:
        timeout = EMBEDDINGS_TIMEOUT_S_DEFAULT
    try:
        retries = int(cfg.get("embeddings_retries",
                                EMBEDDINGS_RETRIES_DEFAULT))
    except Exception:
        retries = EMBEDDINGS_RETRIES_DEFAULT
    try:
        batch_max = int(cfg.get("embeddings_batch_max",
                                  EMBEDDINGS_BATCH_MAX_DEFAULT))
    except Exception:
        batch_max = EMBEDDINGS_BATCH_MAX_DEFAULT
    return url, model, timeout, retries, batch_max


def _recall_embed_limits(cfg):
    """Return (timeout_s, retries) for embedding a *query* during recall.

    Separate from _embeddings_endpoint() on purpose: that one is the
    indexing budget (slow is fine, it's a one-shot rebuild), this is
    the per-turn budget (slow is a bug). Falls back to the short
    defaults when unset or malformed.

    Worst case = timeout_s * (retries + 1) ~= 6s, after which
    hybrid_recall() degrades to tag/keyword scoring exactly as it did
    when semantic search was switched off.
    """
    cfg = cfg or {}
    try:
        timeout = int(cfg.get("embeddings_recall_timeout_s",
                              EMBEDDINGS_RECALL_TIMEOUT_S_DEFAULT))
    except Exception:
        timeout = EMBEDDINGS_RECALL_TIMEOUT_S_DEFAULT
    try:
        retries = int(cfg.get("embeddings_recall_retries",
                              EMBEDDINGS_RECALL_RETRIES_DEFAULT))
    except Exception:
        retries = EMBEDDINGS_RECALL_RETRIES_DEFAULT
    return max(1, timeout), max(0, retries)


# Ollama unloads an idle model after keep_alive (default 5 minutes), so the
# next recall pays a cold load and can blow the 6s recall budget. The service
# should set OLLAMA_KEEP_ALIVE=24h, but that needs root on the embedding box --
# this is the client-side belt: on first use, ask the endpoint to keep the
# model resident for a day. Best effort, fire-and-forget.
_KEEP_ALIVE_HOURS = 24
_keep_alive_lock = threading.Lock()
_keep_alive_pinged = {"done": False}


def _pin_embedding_model(cfg):
    """Ask Ollama to keep the embedding model loaded for 24h.

    Runs at most once per process, from a daemon thread, with a short
    timeout: if the endpoint is slow or dead it fails silently and the
    model simply reverts to the default expiry. Never adds latency to
    the recall path -- the request does not share the caller's budget.
    """
    with _keep_alive_lock:
        if _keep_alive_pinged["done"]:
            return
        _keep_alive_pinged["done"] = True

    def _ping():
        try:
            url, model, _t, _r, _b = _embeddings_endpoint(cfg)
            base = url.rstrip("/")
            if base.endswith("/v1"):
                base = base[:-3].rstrip("/")
            requests.post(
                base + "/api/embed",
                json={"model": model, "input": "keep-alive ping",
                      "keep_alive": "%dh" % _KEEP_ALIVE_HOURS},
                timeout=5,
            )
        except Exception:
            pass

    threading.Thread(target=_ping, daemon=True,
                     name="sepian-embed-keepalive").start()


def _embed(texts, cfg=None, timeout=None, retries=None):
    """POST one batch to the Ollama /v1/embeddings endpoint.

    `texts` is a list of strings (or a single string, which is
    auto-wrapped). Returns a numpy ndarray of shape (N, EMBEDDINGS_DIM)
    with dtype float32. Retries on transient errors with linear
    backoff (0.5s, 1.0s).

    Raises RuntimeError on hard failure (bad shape, network down after
    retries, non-200 response). Callers that want graceful degradation
    should wrap in try/except and fall back to None.

    `timeout`/`retries` override the config-derived indexing budget —
    used by the recall path (see _recall_embed_limits) to keep a dead
    endpoint from stalling every LLM turn. Omit them for indexing.
    """
    if isinstance(texts, str):
        texts = [texts]
    if not texts:
        return np.zeros((0, EMBEDDINGS_DIM_DEFAULT), dtype=np.float32)
    url, model, def_timeout, def_retries, _batch_max = _embeddings_endpoint(cfg)
    _pin_embedding_model(cfg)
    if timeout is None:
        timeout = def_timeout
    if retries is None:
        retries = def_retries
    try:
        timeout = max(1, int(timeout))
    except Exception:
        timeout = def_timeout
    try:
        retries = max(0, int(retries))
    except Exception:
        retries = def_retries
    payload = {"model": model, "input": texts}
    last_err = None
    for attempt in range(retries + 1):
        try:
            r = requests.post(
                url + "/v1/embeddings",
                json=payload,
                timeout=timeout,
            )
            r.raise_for_status()
            data = r.json()
            vecs = [d["embedding"] for d in data.get("data", [])]
            arr = np.asarray(vecs, dtype=np.float32)
            if arr.ndim != 2 or arr.shape[1] != EMBEDDINGS_DIM_DEFAULT:
                raise RuntimeError(
                    "unexpected embedding shape: %s (expected (N, %d))"
                    % (arr.shape, EMBEDDINGS_DIM_DEFAULT))
            if arr.shape[0] != len(texts):
                raise RuntimeError(
                    "unexpected embedding count: %d (expected %d)"
                    % (arr.shape[0], len(texts)))
            return arr
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise RuntimeError(
                "embedding request failed after %d attempts: %s"
                % (retries + 1, last_err))


def _embed_sections(texts, cfg=None):
    """Embed each section in bounded chunks and average its chunk vectors."""
    if not texts:
        return np.zeros((0, EMBEDDINGS_DIM_DEFAULT), dtype=np.float32)

    chunk_size = EMBEDDINGS_CHUNK_CHARS_DEFAULT
    chunks = []
    spans = []
    for text in texts:
        section_chunks = textwrap.wrap(
            text, width=chunk_size, break_long_words=True,
            break_on_hyphens=False)
        if not section_chunks:
            section_chunks = [text]
        start = len(chunks)
        chunks.extend(section_chunks)
        spans.append((start, len(chunks)))

    batch_max = max(1, _embeddings_endpoint(cfg)[4])
    batches = []
    for start in range(0, len(chunks), batch_max):
        batches.append(_embed(chunks[start:start + batch_max], cfg))
    chunk_vectors = np.concatenate(batches, axis=0)
    return np.stack([
        chunk_vectors[start:end].mean(axis=0) for start, end in spans
    ]).astype(np.float32)


def _section_text_for_embedding(name, body_lines):
    """Render a section as the text we'll embed. Combines heading +
    body. The heading is repeated once at the top of the embed input
    because nomic-embed-text is known to weight the opening tokens
    heavily; this gives a slight boost to 'find the right section'
    without changing the underlying content."""
    unique_lines = []
    seen_lines = set()
    for line in body_lines:
        line = line.strip()
        if line and line not in seen_lines:
            unique_lines.append(line)
            seen_lines.add(line)
    body = "\n".join(unique_lines)
    heading = (name or "").strip()
    if heading and body:
        return heading + "\n" + body
    return body or heading


def _split_notebook_for_embedding(cfg):
    """Return [(section_name, body_text)] for every non-empty notebook
    section, ready to embed. Skips:
      * the preamble (empty-name) section because it has no heading
        context;
      * the reserved "Don't Forget" section because it's injected
        verbatim as a load-bearing system message and shouldn't
        compete with regular sections in the semantic-search pool."""
    try:
        nb = read_notebook(cfg)
        _, sections = _split_sections(nb)
    except Exception:
        return []
    out = []
    for name, body in sections:
        if not name:
            continue
        if (_section_is_dont_forget(name) or _section_is_my_thoughts(name)
                or _section_is_personal_thoughts(name)):
            continue
        # Drop the leading tag comment so the model sees clean prose.
        _, clean_body = _parse_section_tags(body)
        text = _section_text_for_embedding(name, clean_body)
        if not text.strip():
            continue
        out.append((name, text))
    return out


def _section_hash(body_text):
    """Short stable hash for incremental reindex detection. 16 hex
    chars of sha256 = 64 bits, plenty to detect content drift while
    keeping the meta.json small."""
    return hashlib.sha256(body_text.encode("utf-8")).hexdigest()[:16]


def save_embeddings(npz_path, sections, vectors, cfg=None,
                    section_hashes=None):
    """Write npz + sidecar meta json. Atomic-ish: write .tmp.npz,
    then .tmp.meta.json, then rename both into place.

    `sections` and `vectors` must align (vectors[i] corresponds to
    sections[i]). The npz holds a single `vectors` array; the section
    names, content hashes, model + dim live in the meta.json so the
    npz itself stays a plain numeric blob (easier to inspect / load
    from other tools).

    `section_hashes` is an optional dict {section_name: hex_hash}
    mapping each section to the hash of its text. When provided, the
    meta sidecar stores those hashes verbatim so future embed_all /
    embed_section runs can detect unchanged sections and skip them.
    When omitted, hashes fall back to hashing the section name (a
    weak default that always matches itself; only useful when the
    caller has no text available).
    """
    if len(sections) != int(vectors.shape[0]):
        raise ValueError(
            "save_embeddings: sections/vectors length mismatch: %d vs %d"
            % (len(sections), int(vectors.shape[0])))
    npz_path = Path(npz_path)
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_npz = npz_path.with_name(npz_path.stem + ".tmp.npz")
    np.savez(tmp_npz, vectors=vectors.astype(np.float32))
    url, model, _t, _r, _b = _embeddings_endpoint(cfg)
    if section_hashes is None:
        section_hashes = {s: _section_hash(s) for s in sections}
    else:
        # Be defensive: drop any hash for a section we don't actually
        # store, and fill in any missing ones with the name-hash
        # fallback so the meta is always complete.
        section_hashes = dict(section_hashes)
        for s in sections:
            section_hashes.setdefault(s, _section_hash(s))
        section_hashes = {s: section_hashes[s] for s in sections}
    meta = {
        "model": model,
        "dim": int(vectors.shape[1]),
        "url": url,
        "created_at": time.time(),
        "count": len(sections),
        "sections": list(sections),
        "section_hashes": section_hashes,
    }
    meta_path = npz_path.with_suffix(npz_path.suffix + ".meta.json")
    meta_tmp = meta_path.with_suffix(meta_path.suffix + ".tmp")
    meta_tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    tmp_npz.replace(npz_path)
    meta_tmp.replace(meta_path)
    return {"ok": True, "path": str(npz_path), "count": len(sections)}


def load_embeddings(npz_path):
    """Return (sections, vectors, meta) or (None, None, None) when the
    npz doesn't exist. Raises when the npz exists but the meta sidecar
    is missing or malformed (those are real corruption signals and
    shouldn't be silently swallowed)."""
    npz_path = Path(npz_path)
    if not npz_path.exists():
        return None, None, None
    meta_path = npz_path.with_suffix(npz_path.suffix + ".meta.json")
    if not meta_path.exists():
        raise RuntimeError(
            "embeddings npz exists but meta missing: %s" % npz_path)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise RuntimeError(
            "embeddings meta unreadable (%s): %s" % (meta_path, e))
    data = np.load(npz_path)
    if "vectors" not in data.files:
        raise RuntimeError("embeddings npz missing 'vectors' key")
    sections = meta.get("sections") or []
    vectors = data["vectors"]
    if len(sections) != int(vectors.shape[0]):
        raise RuntimeError(
            "embeddings meta/vector length mismatch: %d vs %d"
            % (len(sections), int(vectors.shape[0])))
    return sections, vectors, meta


def embed_all(cfg=None, force=False):
    """Walk the notebook, embed every non-empty section, save to npz.

    When `force` is False, existing sections whose text hash matches
    what's stored in the meta sidecar are reused (their old vectors
    are kept). Sections that are new or whose hash changed get re-
    embedded. Deleted sections are dropped from the npz.

    Returns a dict with counts so the caller (or the model) can see
    what happened:
        {"ok": True, "sections": N, "embedded": N_embedded,
         "reused": N_reused, "path": "<npz>", "model": "...", "dim": ...}

    Never raises: failures degrade to {"ok": False, "error": "..."}
    so the MemoryPlugin command path can return cleanly.
    """
    try:
        items = _split_notebook_for_embedding(cfg)
        if not items:
            # Empty notebook: still write an empty npz so downstream
            # callers see a valid file. Useful so the next embed
            # doesn't trip a "missing" check.
            npz_path = resolve_embeddings_path(cfg)
            empty_v = np.zeros((0, EMBEDDINGS_DIM_DEFAULT), dtype=np.float32)
            save_embeddings(npz_path, [], empty_v, cfg)
            return {"ok": True, "sections": 0, "embedded": 0,
                    "reused": 0, "path": str(npz_path),
                    "model": _embeddings_endpoint(cfg)[1],
                    "dim": EMBEDDINGS_DIM_DEFAULT}
        names = [n for n, _t in items]
        texts = [t for _n, t in items]
        hashes = {n: _section_hash(t) for n, t in items}
        npz_path = resolve_embeddings_path(cfg)
        existing_sections, existing_vectors, existing_meta = \
            load_embeddings(npz_path)
        old_hashes = (existing_meta or {}).get("section_hashes") or {}
        # Decide which sections need embedding.
        to_embed_idx = []
        reused_count = 0
        if not force and existing_sections is not None:
            for i, n in enumerate(names):
                if n in existing_sections and old_hashes.get(n) == hashes[n]:
                    reused_count += 1
                else:
                    to_embed_idx.append(i)
        else:
            to_embed_idx = list(range(len(names)))
        # Reassemble final vectors in `names` order.
        final_vectors = None
        if existing_sections is not None and not force and reused_count:
            # Start with the reused vectors in their existing order.
            existing_index = {n: i for i, n in enumerate(existing_sections)}
            reused_vecs = []
            for n in names:
                if n in existing_index and old_hashes.get(n) == hashes.get(n):
                    reused_vecs.append(existing_vectors[existing_index[n]])
            # We'll fill in the rest after embedding; placeholder zeros
            # for now so we can build a correctly-shaped array.
            placeholder = np.zeros(
                (len(names), existing_vectors.shape[1]
                 if existing_vectors.size else EMBEDDINGS_DIM_DEFAULT),
                dtype=np.float32,
            )
            for i, n in enumerate(names):
                if n in existing_index and old_hashes.get(n) == hashes.get(n):
                    placeholder[i] = existing_vectors[existing_index[n]]
            final_vectors = placeholder
        if to_embed_idx:
            new_arr = _embed_sections(
                [texts[i] for i in to_embed_idx], cfg)
            if final_vectors is None:
                final_vectors = np.zeros(
                    (len(names), new_arr.shape[1]
                     if new_arr.size else EMBEDDINGS_DIM_DEFAULT),
                    dtype=np.float32,
                )
            for out_i, src_i in enumerate(to_embed_idx):
                final_vectors[src_i] = new_arr[out_i]
        elif final_vectors is None:
            # Nothing reused and nothing to embed -> empty notebook
            # case already handled above. Belt + braces.
            final_vectors = np.zeros(
                (len(names), EMBEDDINGS_DIM_DEFAULT), dtype=np.float32)
        save_embeddings(npz_path, names, final_vectors, cfg,
                        section_hashes=hashes)
        return {
            "ok": True,
            "sections": len(names),
            "embedded": len(to_embed_idx),
            "reused": reused_count,
            "path": str(npz_path),
            "model": _embeddings_endpoint(cfg)[1],
            "dim": int(final_vectors.shape[1]
                       if final_vectors.size else EMBEDDINGS_DIM_DEFAULT),
        }
    except Exception as e:
        return {"ok": False, "error": "embed_all failed: " + str(e)}


def embed_section(cfg, section_name, force=False):
    """Re-embed one named section and update the npz in place.

    When the section doesn't exist in the npz yet, this is equivalent
    to adding it. When `force` is False and the section's content hash
    is unchanged from what's stored, returns {"ok": True, "skipped":
    True, "reason": "unchanged"} without calling Ollama.

    Returns {"ok": False, "error": "..."} on failure.
    """
    try:
        items = _split_notebook_for_embedding(cfg)
        match = None
        for n, t in items:
            if n == section_name:
                match = (n, t)
                break
        if match is None:
            return {"ok": False,
                    "error": "section not found: " + str(section_name)}
        name, text = match
        h = _section_hash(text)
        npz_path = resolve_embeddings_path(cfg)
        sections, vectors, meta = load_embeddings(npz_path)
        old_hashes = (meta or {}).get("section_hashes") or {}
        if (not force and sections is not None and name in sections
                and old_hashes.get(name) == h):
            return {"ok": True, "skipped": True,
                    "section": name, "reason": "unchanged"}
        new_vec = _embed_sections([text], cfg)  # shape (1, dim)
        if sections is None or vectors is None:
            # Build a new npz from scratch.
            save_embeddings(npz_path, [name], new_vec, cfg,
                            section_hashes={name: h})
            return {"ok": True, "section": name, "embedded": 1,
                    "reused": 0, "path": str(npz_path)}
        # Splice in: replace existing row by name or append.
        idx_map = {n: i for i, n in enumerate(sections)}
        if name in idx_map:
            i = idx_map[name]
            if vectors.shape[1] != new_vec.shape[1]:
                return {"ok": False,
                        "error": ("embedding dim changed (%d -> %d); "
                                  "delete the npz and re-run embed_all"
                                  % (vectors.shape[1], new_vec.shape[1]))}
            new_vectors = vectors.copy()
            new_vectors[i] = new_vec[0]
            new_sections = list(sections)
        else:
            if vectors.size and vectors.shape[1] != new_vec.shape[1]:
                return {"ok": False,
                        "error": ("embedding dim changed (%d -> %d); "
                                  "delete the npz and re-run embed_all"
                                  % (vectors.shape[1], new_vec.shape[1]))}
            new_vectors = (
                np.concatenate([vectors, new_vec], axis=0)
                if vectors.size else new_vec
            )
            new_sections = list(sections) + [name]
        # Persist hashes for every section we now hold. Carry forward
        # the old meta hashes for sections we didn't touch and stamp
        # the freshly computed hash for the section we just (re-)
        # embedded. This is what lets a later embed_all see this row
        # as unchanged.
        new_hashes = dict((meta or {}).get("section_hashes") or {})
        new_hashes[name] = h
        save_embeddings(npz_path, new_sections, new_vectors, cfg,
                        section_hashes=new_hashes)
        return {"ok": True, "section": name, "embedded": 1,
                "path": str(npz_path)}
    except Exception as e:
        return {"ok": False, "error": "embed_section failed: " + str(e)}


def _cosine_similarity(a, b):
    """Cosine similarity between two 1-D float arrays. Returns 0.0 if
    either is the zero vector. Pure-Python / numpy so we don't need
    scipy."""
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0 or nb == 0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _minmax_normalize(arr):
    """Min-max normalize a 1-D array to [0, 1]. Returns zeros when
    all values are equal (so ties stay ties)."""
    arr = np.asarray(arr, dtype=np.float32)
    if arr.size == 0:
        return arr
    lo = float(arr.min())
    hi = float(arr.max())
    if hi <= lo:
        return np.zeros_like(arr)
    return (arr - lo) / (hi - lo)


def _recall_from_npz(cfg, sections, vectors, k):
    """Build a recall()-shaped candidate pool from the npz alone.

    Used by hybrid_recall when the tag/keyword pass comes up empty
    but the embedding index has rows to score. Pulls section names
    from the npz and reads each section's preview from the notebook
    on disk so the returned dicts match recall()'s shape (so callers
    can treat them uniformly). Returns up to `k` rows.
    """
    if not sections:
        return []
    try:
        nb = read_notebook(cfg)
        _, nb_sections = _split_sections(nb)
        previews = {}
        for name, body in nb_sections:
            _, clean = _parse_section_tags(body)
            text = "\n".join(clean).strip()
            if len(text) > 200:
                text = text[:200] + "\u2026"
            previews[name] = text.replace("\n", " ")
    except Exception:
        previews = {}
    out = []
    for name in sections:
        out.append({
            "section": name,
            "tags": [],
            "score": 0.0,
            "preview": previews.get(name, ""),
        })
    return out[:max(0, int(k))]


def hybrid_recall(cfg, query, k=5, tag_only=False, embed_weight=None):
    """Blend tag/keyword score (existing recall()) with semantic
    cosine similarity (npz).

    Scoring:
      1. Run recall() to get the tag/keyword candidate pool.
      2. Embed `query` and compute cosine similarity against every
         section in the npz (returning 0 for sections not present).
      3. Min-max normalize both scores to [0, 1] across the candidate
         pool.
      4. final = (1 - embed_weight) * tag_norm + embed_weight * embed_norm

    `embed_weight` defaults to cfg["embed_weight"] or EMBED_WEIGHT_DEFAULT
    (0.6). Set embed_weight=0.0 to get the same ranking as recall().

    Returns the same dict shape as recall() plus a "hybrid_score"
    field, sorted by hybrid_score desc. Falls back silently to the
    pure tag/keyword ranking when the npz is missing or the embedding
    call fails.

    Sections that exist in the notebook but have no embedding (e.g.
    a new section that hasn't been indexed yet) still appear in the
    results via recall(), with embed_norm=0; their hybrid score is
    purely the tag/keyword contribution scaled by (1 - embed_weight).
    """
    try:
        cfg = cfg or {}
        if embed_weight is None:
            try:
                embed_weight = float(cfg.get("embed_weight",
                                              EMBED_WEIGHT_DEFAULT))
            except Exception:
                embed_weight = EMBED_WEIGHT_DEFAULT
        embed_weight = max(0.0, min(1.0, float(embed_weight)))
        base = recall(cfg, query, k=max(0, int(k)), tag_only=tag_only)
        npz_path = resolve_embeddings_path(cfg)
        sections, vectors, _meta = load_embeddings(npz_path)
        # When the embedding sidecar has indexed sections but the
        # tag/keyword pass produced nothing AND the caller is leaning
        # on the embedding side, fall back to scoring every indexed
        # section. This makes embed_weight=1.0 a true semantic search
        # rather than "tag-search that happens to look at vectors."
        if (not base and embed_weight > 0
                and sections is not None and vectors is not None
                and vectors.size):
            base = _recall_from_npz(cfg, sections, vectors, k)
        if not base:
            return []
        embed_scores = []
        if sections is not None and vectors is not None and vectors.size:
            # Recall-time budget: fail fast and degrade to tag search
            # rather than inheriting the (slow, indexing) endpoint
            # settings and freezing the turn for up to ~91s.
            _r_to, _r_rt = _recall_embed_limits(cfg)
            try:
                q_vec = _embed(query, cfg, timeout=_r_to, retries=_r_rt)[0]
            except Exception:
                q_vec = None
            if q_vec is not None:
                idx = {n: i for i, n in enumerate(sections)}
                for r in base:
                    i = idx.get(r["section"])
                    if i is None:
                        embed_scores.append(0.0)
                    else:
                        embed_scores.append(
                            _cosine_similarity(q_vec, vectors[i]))
            else:
                embed_scores = [0.0] * len(base)
        else:
            embed_scores = [0.0] * len(base)
        tag_arr = np.array([float(r.get("score", 0.0)) for r in base],
                            dtype=np.float32)
        embed_arr = np.array(embed_scores, dtype=np.float32)
        tag_norm = _minmax_normalize(tag_arr)
        embed_norm = _minmax_normalize(embed_arr)
        hybrid = ((1.0 - embed_weight) * tag_norm
                  + embed_weight * embed_norm)
        out = []
        for i, r in enumerate(base):
            row = dict(r)
            row["embed_score"] = round(float(embed_arr[i]), 4)
            row["hybrid_score"] = round(float(hybrid[i]), 4)
            out.append(row)
        out.sort(key=lambda r: (-r["hybrid_score"], r["section"]))
        return out[:max(0, int(k))]
    except Exception:
        return []



# ----------------------------------------------------------------------
# Step 4: free-form synthesis (real_boy.md / Project Real Boy)
# ----------------------------------------------------------------------
#
# Step 4 takes a query, runs hybrid_recall() to get a top-k bundle,
# and decides what to do based on the top section's hybrid_score:
#
#   * top hybrid_score >= threshold  -> deterministic template join
#                                       of the bundle. No LLM call.
#   * top hybrid_score <  threshold  -> local llama3.1:8b synthesis
#                                       over the bundle via Ollama.
#                                       Falls back to a deterministic
#                                       answer on LLM failure.
#   * empty bundle                   -> "no grounded answer". Never
#                                       synthesises from nothing. This
#                                       is load-bearing for Real Boy's
#                                       integrity stance.
#
# Threshold default: 0.6. Override per-call (CLI: --threshold) or per-
# cfg (cfg["step4_threshold"]). k default: 3. Override per-call
# (CLI: --k).
#
# Trust boundary:
#   * Synthesis goes to the on-LAN Ollama box at
#     cfg["synthesis_url"] (default http://127.0.0.1:11434) using
#     cfg["synthesis_model"] (default llama3.1:8b).
#   * The synthesis prompt is built by prompts.synthesis_prompt(),
#     which names the on-LAN rule inline.
#   * MiniMax-M3 is NEVER contacted at runtime. There is no fallback
#     to any hosted service. If Ollama is unreachable, the answer is
#     the deterministic fallback string.
#   * Never raises. All failure modes return a structured dict with
#     outcome="no_ground" | "deterministic" | "synthesized" |
#     "fallback" so the CLI can surface the decision to the user.

STEP4_THRESHOLD_DEFAULT = 0.6
STEP4_K_DEFAULT = 3
STEP4_SYNTHESIS_URL_DEFAULT = "http://127.0.0.1:11434"
STEP4_SYNTHESIS_MODEL_DEFAULT = "llama3.1:8b"
STEP4_SYNTHESIS_TIMEOUT_S_DEFAULT = 60
STEP4_SYNTHESIS_MAX_TOKENS_DEFAULT = 400
STEP4_SYNTHESIS_TEMPERATURE_DEFAULT = 0.2
STEP4_NO_GROUND_ANSWER = "no grounded answer"
# Minimum length of an LLM synthesis response to be considered usable.
# A response shorter than this is almost certainly truncated or junk
# (e.g. a 2-char "hi" or an empty payload) and must NOT be passed
# through as the user's answer. The same floor is enforced both in
# _step4_call_ollama (transport) and _step4_validate_synthesis
# (validator) as defense in depth for the trust boundary.
STEP4_MIN_SYNTHESIS_CHARS = 10
STEP4_FALLBACK_ANSWER = (
    "I don't have enough confidence to answer this reliably. "
    "The Step 3 retriever returned low-confidence matches (top "
    "hybrid_score below the configured threshold) and the local "
    "synthesis model was either unreachable or returned an unusable "
    "response. To unblock this, either (a) improve the retrieval "
    "corpus, or (b) verify the synthesis model is running on the "
    "configured Ollama endpoint."
)


def _step4_resolve(cfg):
    """Return (threshold, k, url, model, timeout, max_tokens, temperature)
    from cfg with defaults applied. Kept in one place so a threshold
    tune or model swap is a single config change."""
    cfg = cfg or {}
    try:
        threshold = float(cfg.get("step4_threshold", STEP4_THRESHOLD_DEFAULT))
    except Exception:
        threshold = STEP4_THRESHOLD_DEFAULT
    try:
        k = int(cfg.get("step4_k", STEP4_K_DEFAULT))
    except Exception:
        k = STEP4_K_DEFAULT
    url = (cfg.get("step4_synthesis_url")
           or STEP4_SYNTHESIS_URL_DEFAULT).rstrip("/")
    model = cfg.get("step4_synthesis_model") or STEP4_SYNTHESIS_MODEL_DEFAULT
    try:
        timeout = int(cfg.get("step4_synthesis_timeout_s",
                                STEP4_SYNTHESIS_TIMEOUT_S_DEFAULT))
    except Exception:
        timeout = STEP4_SYNTHESIS_TIMEOUT_S_DEFAULT
    try:
        max_tokens = int(cfg.get("step4_synthesis_max_tokens",
                                   STEP4_SYNTHESIS_MAX_TOKENS_DEFAULT))
    except Exception:
        max_tokens = STEP4_SYNTHESIS_MAX_TOKENS_DEFAULT
    try:
        temperature = float(cfg.get("step4_synthesis_temperature",
                                       STEP4_SYNTHESIS_TEMPERATURE_DEFAULT))
    except Exception:
        temperature = STEP4_SYNTHESIS_TEMPERATURE_DEFAULT
    return threshold, k, url, model, timeout, max_tokens, temperature


def _step4_format_deterministic(bundle, threshold):
    """Build the high-confidence template answer. One line per
    section, capped at len(bundle) (which the caller has already
    clamped to k). Each line is `[hybrid=X.XX] Heading: preview.`."""
    if not bundle:
        return STEP4_NO_GROUND_ANSWER
    out = []
    for r in bundle:
        score = r.get("hybrid_score", r.get("score", 0.0))
        name = r.get("section", "")
        preview = (r.get("preview", "") or "").replace("\n", " ").strip()
        # First 1-2 sentences: split on '. ' and keep the first two
        # non-empty pieces. Avoids truncating mid-sentence.
        if preview:
            pieces = [p for p in re.split(r"(?<=\.)\s+", preview) if p]
            kept = " ".join(pieces[:2]) if pieces else preview
            if kept and not kept.endswith("."):
                kept = kept + "."
        else:
            kept = "(no preview)"
        out.append(f"[hybrid={score:.2f}] {name}: {kept}")
    header = (f"Grounded answer (deterministic, top hybrid_score >= "
              f"{threshold:.2f}):\n")
    return header + "\n".join(out)


def _step4_call_ollama(prompt, url, model, timeout, max_tokens, temperature):
    """POST a generation request to the on-LAN Ollama /api/generate
    endpoint. Returns the response text on success, or None on any
    failure (network, non-200, malformed body, empty response).

    The on-LAN endpoint is hard-coded by default but overridable via
    cfg; this function does not call out to any hosted service."""
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
        },
    }
    try:
        r = requests.post(
            url + "/api/generate",
            json=payload,
            timeout=timeout,
        )
        r.raise_for_status()
        data = r.json()
    except Exception:
        return None
    text = (data.get("response") or "").strip()
    if len(text) < STEP4_MIN_SYNTHESIS_CHARS:
        return None
    return text


def _step4_validate_synthesis(text):
    """Sanity-check the LLM output. This is the trust-boundary gate
    for synthesized answers; it must reject anything that looks
    fabricated, error-shaped, or too short to be a real answer.

    Defense in depth: the same length floor is enforced inside
    _step4_call_ollama, but keeping the rule here too means a future
    code path that bypasses _step4_call_ollama (cached responses,
    a different transport, a stub in production) still cannot pass
    a too-short or error-shaped payload through to the user."""
    if not text:
        return False
    if len(text) < STEP4_MIN_SYNTHESIS_CHARS:
        return False
    if text.startswith("Error") or text.startswith("{\"error\""):
        return False
    return True


def synthesize_step4(cfg, query, k=None, threshold=None):
    """Project Real Boy Step 4: confidence-gated free-form synthesis.

    Returns a dict:
        {
          "outcome":  "no_ground" | "deterministic" | "synthesized" | "fallback",
          "answer":   <str>,
          "score":    <float|None>,  # top hybrid_score, None if no bundle
          "threshold":<float>,        # the threshold actually used
          "k":        <int>,          # the k actually used
          "model":    <str|None>,     # synthesis model when called, else None
          "fallback_reason": <str|None>,  # set when outcome == "fallback"
          "bundle":   [ ... ]         # the hybrid_recall rows used
        }

    Never raises. All failure modes return a structured dict.
    """
    try:
        cfg = cfg or {}
        configured_threshold, configured_k, url, model, timeout, \
            max_tokens, temperature = _step4_resolve(cfg)
        if threshold is None:
            threshold = configured_threshold
        else:
            try:
                threshold = float(threshold)
            except Exception:
                threshold = configured_threshold
        if k is None:
            k = configured_k
        else:
            try:
                k = int(k)
            except Exception:
                k = configured_k
        k = max(0, k)

        # Lazy import to avoid a hard dependency: prompts.py is the
        # canonical home for the synthesis template, but we want
        # tests of memory.py that don't import prompts to still work.
        try:
            from prompts import synthesis_prompt
        except Exception:
            synthesis_prompt = None

        q = (query or "").strip()
        if not q:
            return {
                "outcome": "no_ground",
                "answer": STEP4_NO_GROUND_ANSWER,
                "score": None,
                "threshold": threshold,
                "k": k,
                "model": None,
                "fallback_reason": None,
                "bundle": [],
            }

        bundle = hybrid_recall(cfg, q, k=k) or []
        if not bundle:
            return {
                "outcome": "no_ground",
                "answer": STEP4_NO_GROUND_ANSWER,
                "score": None,
                "threshold": threshold,
                "k": k,
                "model": None,
                "fallback_reason": None,
                "bundle": [],
            }

        # Tighten the no-ground guard: even if the npz-only fallback
        # in hybrid_recall produced a non-empty bundle, a top-row
        # tag/keyword score of zero means the recall() pass found
        # nothing real -- any hybrid_score above zero is then an
        # artefact of min-max normalising a single embed hit. Don't
        # waste an LLM call on that case, and never claim a "grounded
        # answer" we can't point back to a real notebook match.
        # This honours the "no grounded answer" guarantee from
        # real_boy.md.
        #
        # This also catches two sub-cases that motivated the
        # original guard:
        #   (a) the npz sidecar has stale entries from a notebook
        #       that's been cleared/emptied -- preview == "" and
        #       score == 0 for the top row, but embed_score is
        #       non-zero from min-max normalization. Synthesising
        #       from these would be fabricating answers from
        #       ghost embeddings.
        #   (b) the recall() pass found no tag/keyword match (score
        #       == 0) and only embed normalization produced a
        #       non-zero hybrid. The bundle has content but no
        #       relevance to the query -- treat as no_ground too.
        top_score = float(bundle[0].get("hybrid_score", 0.0) or 0.0)
        top_tag_score = float(bundle[0].get("score", 0.0) or 0.0)
        if top_tag_score <= 0.0:
            return {
                "outcome": "no_ground",
                "answer": STEP4_NO_GROUND_ANSWER,
                "score": 0.0,
                "threshold": threshold,
                "k": k,
                "model": None,
                "fallback_reason": None,
                "bundle": bundle,
            }

        # High confidence: deterministic, no LLM call.
        if top_score >= threshold:
            return {
                "outcome": "deterministic",
                "answer": _step4_format_deterministic(bundle, threshold),
                "score": top_score,
                "threshold": threshold,
                "k": k,
                "model": None,
                "fallback_reason": None,
                "bundle": bundle,
            }

        # Low confidence: try the local LLM.
        context_blocks = [r.get("preview", "") or "" for r in bundle]
        if synthesis_prompt is None:
            # No prompt module available -> deterministic fallback so
            # the user gets a clear "unavailable" message rather than
            # a silent skip.
            return {
                "outcome": "fallback",
                "answer": STEP4_FALLBACK_ANSWER,
                "score": top_score,
                "threshold": threshold,
                "k": k,
                "model": model,
                "fallback_reason": "prompts_unavailable",
                "bundle": bundle,
            }
        prompt = synthesis_prompt(q, context_blocks)
        text = _step4_call_ollama(
            prompt, url, model, timeout, max_tokens, temperature)
        if text and _step4_validate_synthesis(text):
            return {
                "outcome": "synthesized",
                "answer": text,
                "score": top_score,
                "threshold": threshold,
                "k": k,
                "model": model,
                "fallback_reason": None,
                "bundle": bundle,
            }
        # LLM unreachable or unusable: explicit fallback. Record the
        # reason so the user can debug.
        reason = "ollama_unreachable" if not text else "validation_failed"
        return {
            "outcome": "fallback",
            "answer": STEP4_FALLBACK_ANSWER,
            "score": top_score,
            "threshold": threshold,
            "k": k,
            "model": model,
            "fallback_reason": reason,
            "bundle": bundle,
        }
    except Exception:
        return {
            "outcome": "fallback",
            "answer": STEP4_FALLBACK_ANSWER,
            "score": None,
            "threshold": threshold if "threshold" in locals() else STEP4_THRESHOLD_DEFAULT,
            "k": k if "k" in locals() else STEP4_K_DEFAULT,
            "model": None,
            "fallback_reason": "exception",
            "bundle": [],
        }



    """True if `name` matches the reserved Don't Forget section
    (ignoring leading emojis and case)."""
    if not name:
        return False
    norm = re.sub(r"[^\w\s]", "", name).strip().lower()
    return norm in ("dont forget", "do not forget")


def _dont_forget_section(sections):
    """Return (index, name, body_lines) of the Don't Forget section,
    or (None, None, None) if absent."""
    for i, (name, body) in enumerate(sections):
        if _section_is_dont_forget(name):
            return i, name, body
    return None, None, None


def _ensure_dont_forget_section(sections):
    """Make sure the Don't Forget section exists. Always insert it as
    the FIRST named section (after any preamble) so it sits near the
    top of the file. Returns the (possibly updated) list of sections
    and the index of the Don't Forget section."""
    idx, _, _ = _dont_forget_section(sections)
    if idx is not None:
        return sections, idx
    insert_at = 1 if sections and sections[0][0] == "" else 0
    sections.insert(insert_at, (DONT_FORGET_HEADER[len("## "):], []))
    return sections, insert_at


def _my_thoughts_section(sections):
    """Return (index, name, body_lines) of the My Thoughts section,
    or (None, None, None) if absent."""
    for i, (name, body) in enumerate(sections):
        if _section_is_my_thoughts(name):
            return i, name, body
    return None, None, None


def _ensure_my_thoughts_section(sections):
    """Make sure the My Thoughts section exists, as the last section."""
    idx, _, _ = _my_thoughts_section(sections)
    if idx is not None:
        return sections, idx
    sections.append((MY_THOUGHTS_HEADER[len("## "):], []))
    return sections, len(sections) - 1


def _personal_thoughts_section(sections):
    """Return (index, name, body_lines) of Personal Thoughts, or Nones."""
    for i, (name, body) in enumerate(sections):
        if _section_is_personal_thoughts(name):
            return i, name, body
    return None, None, None


def _ensure_personal_thoughts_section(sections):
    """Make sure the Personal Thoughts section exists."""
    idx, _, _ = _personal_thoughts_section(sections)
    if idx is not None:
        return sections, idx
    sections.append((PERSONAL_THOUGHTS_HEADER[len("## "):], []))
    return sections, len(sections) - 1


def _self_history_section(sections):
    """Return (index, name, body_lines) of Self History, or Nones."""
    for i, (name, body) in enumerate(sections):
        if _section_is_self_history(name):
            return i, name, body
    return None, None, None


def _ensure_self_history_section(sections):
    """Make sure the Self History section exists."""
    idx, _, _ = _self_history_section(sections)
    if idx is not None:
        return sections, idx
    sections.append((SELF_HISTORY_HEADER[len("## "):], []))
    return sections, len(sections) - 1


def _record_self_history(cfg, sections, label, text,
                         limit=SELF_HISTORY_ENTRY_CHARS_DEFAULT):
    """Append one dated self-view change to Self History.

    A line is added only when the cleaned text differs from the last
    entry for the same label, so repeated identical reflections do not
    fill the history. Oldest bullets drop first when the section reaches
    its char cap. Returns True when a new line was added.
    """
    cleaned = summarize_thought(text, limit=limit)
    if not cleaned:
        return False
    sections, idx = _ensure_self_history_section(sections)
    name, body = sections[idx]
    last = ""
    marker = "] " + label + ": "
    for ln in body:
        stripped = ln.strip()
        if stripped.startswith(("- ", "* ")) and marker in stripped:
            last = stripped.split(marker, 1)[1].strip()
    if " ".join(last.split()).casefold() == (" ".join(cleaned.split())
                                              .casefold()):
        return False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    body = list(body) + ["- [" + today + "] " + label + ": " + cleaned]
    try:
        cap = int((cfg or {}).get("self_history_max_chars",
                                   SELF_HISTORY_MAX_CHARS_DEFAULT))
    except Exception:
        cap = SELF_HISTORY_MAX_CHARS_DEFAULT
    body = _trim_dont_forget(body, max(100, cap))
    sections[idx] = (name, body)
    return True


def _my_thoughts_summary_text(body_lines):
    """Extract the readable reflection from a My Thoughts body."""
    reflection = ""
    fallback = []
    for ln in body_lines or []:
        s = ln.strip()
        if not s:
            continue
        if s.lower().startswith("my reflection:"):
            reflection = s.split(":", 1)[1].strip()
        elif s.startswith(("- ", "* ")):
            fallback.append(re.sub(
                r"^[-*]\s*(?:\[\d{4}-\d{2}-\d{2}\]\s*)?", "", s))
    return reflection or " ".join(fallback)


def _trim_dont_forget(body, cap):
    """Drop the oldest bullet lines (FIFO) until the section body is
    under `cap` chars. The section is never deleted entirely.

    Blank lines left behind by dropped bullets are also pruned so the
    file doesn't accumulate cosmetic whitespace."""
    text = "\n".join(body)
    if len(text) <= cap:
        return body
    # Always drop blank lines in the reserved list sections; their bodies
    # are plain bullet lines, and blanks only make the section look messy.
    bullets = [i for i, ln in enumerate(body)
               if ln.lstrip().startswith(("- ", "* "))]
    # Drop oldest first; keep at least one bullet so the section
    # always shows something.
    while len("\n".join(b for b in body if b is not None)) > cap and len(bullets) > 1:
        idx = bullets.pop(0)
        body[idx] = None  # mark for compaction
    body = [ln for ln in body if ln is not None]
    # Collapse runs of blank lines down to single blanks so the
    # section stays compact after FIFO drops.
    cleaned = []
    prev_blank = False
    for ln in body:
        is_blank = (ln.strip() == "")
        if is_blank and prev_blank:
            continue
        cleaned.append(ln)
        prev_blank = is_blank
    # Trim leading/trailing blank lines inside the body.
    while cleaned and cleaned[0].strip() == "":
        cleaned.pop(0)
    while cleaned and cleaned[-1].strip() == "":
        cleaned.pop()
    # If still over cap (single giant bullet), truncate it.
    text = "\n".join(cleaned)
    if len(text) > cap:
        text = text[:max(1, cap - 1)] + "\u2026"
        cleaned = text.split("\n")
    return cleaned


def trim_notebook(cfg, text):
    """Drop the oldest sections (in document order) until `text` is
    under `notebook_max_chars` chars. The header line is always
    preserved. The Don't Forget section is NEVER dropped by this pass;
    instead, if it would push the file over the cap, its oldest
    entries are dropped (FIFO) until under cap."""
    cap = int((cfg or {}).get("notebook_max_chars",
                               MAX_NOTEBOOK_CHARS_DEFAULT))
    if len(text) <= cap:
        return text
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, df_idx = _ensure_dont_forget_section(sections)
    df_section = sections[df_idx] if df_idx is not None else None
    # Drop the oldest non-DF section each pass, re-scanning the
    # surviving sections so indices stay consistent after each pop.
    # The Don't Forget section is excluded from the drop list
    # entirely (handled separately below).
    def _first_droppable():
        for i, (name, _) in enumerate(sections):
            if (name != "" and (name, _) != df_section
                    and not _section_is_my_thoughts(name)
                    and not _section_is_personal_thoughts(name)
                    and not _section_is_self_history(name)):
                return i
        return None
    while True:
        ser = _serialize_notebook(header, sections)
        if len(ser) <= cap:
            break
        idx = _first_droppable()
        if idx is None:
            break
        sections.pop(idx)
        if df_idx is not None and idx < df_idx:
            df_idx -= 1
    # If we ran out of droppable sections and are still over cap,
    # FIFO-trim the protected sections (Don't Forget, My Thoughts)
    # as a last resort.
    for _match, _cfg_key, _default_cap in (
            (_section_is_dont_forget, "dont_forget_max_chars",
             DONT_FORGET_MAX_CHARS_DEFAULT),
            (_section_is_my_thoughts, "my_thoughts_max_chars",
             MY_THOUGHTS_MAX_CHARS_DEFAULT),
            (_section_is_personal_thoughts, "personal_thoughts_max_chars",
             PERSONAL_THOUGHTS_MAX_CHARS_DEFAULT),
            (_section_is_self_history, "self_history_max_chars",
             SELF_HISTORY_MAX_CHARS_DEFAULT)):
        if len(_serialize_notebook(header, sections)) <= cap:
            break
        for idx, (name, body) in enumerate(sections):
            if _match(name):
                sec_cap = int((cfg or {}).get(_cfg_key, _default_cap))
                sections[idx] = (name, _trim_dont_forget(body, sec_cap))
                break
    return _serialize_notebook(header, sections)


def read_notebook(cfg):
    """Return the full notebook text (creating an empty one with a
    header if it doesn't exist yet)."""
    path = resolve_notebook_path(cfg)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        text, _ = _ensure_header("")
        path.write_text(text, encoding="utf-8")
        return text
    return path.read_text(encoding="utf-8")


def write_notebook(cfg, text):
    """Write `text` to the notebook path after running the trim pass.
    Ensures the Don't Forget section exists and the header date is
    current. Returns the final text actually written."""
    path = resolve_notebook_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, _ = _ensure_dont_forget_section(sections)
    text = _serialize_notebook(header, sections)
    text = trim_notebook(cfg, text)
    path.write_text(text, encoding="utf-8")
    return text


def _content_to_bullets(content):
    """Normalise free-form `content` into a list of bullet lines.

    If every non-blank line already starts with '- ' or '* ' we keep
    it as-is. Otherwise we wrap the whole content as a single bullet
    so we don't accidentally introduce fake section headings via
    stray '## ' lines.
    """
    if not content:
        return []
    lines = list(content.splitlines())
    non_blank = [ln for ln in lines if ln.strip()]
    if non_blank and all(ln.lstrip().startswith(("- ", "* "))
                         for ln in non_blank):
        return lines
    flat = " ".join(ln.strip() for ln in lines if ln.strip())
    return ["- " + flat]


def _strip_leading_tag_comment(content):
    """If `content` starts with a `<!-- tags: [...] -->` line, peel
    it off and return (tags_list, stripped_content). Otherwise return
    (None, content). Tolerates a leading blank line and any indent
    before the comment. Used by tool_update_notebook to recover tags
    that callers put directly in the body instead of the `tags`
    kwarg, so they don't get baked into a bullet and lost to recall.
    """
    if not content:
        return None, content
    lines = content.splitlines()
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i >= len(lines):
        return None, content
    m = _TAG_COMMENT_RE.search(lines[i])
    if not m:
        return None, content
    inner = m.group(1)
    tags = [t.strip().lower() for t in inner.split(",") if t.strip()]
    new_lines = lines[:i] + lines[i + 1:]
    stripped = "\n".join(new_lines).lstrip("\n")
    return tags, stripped


# ----------------------------------------------------------------------
# Public tool-facing functions
# ----------------------------------------------------------------------

def tool_update_notebook(cfg, section, content, mode="append", tags=None):
    """Append or replace `content` under the section named `section`.

    Special case: if `section` is the Don't Forget section, the call
    is rewritten to add_dont_forget so the protected-section semantics
    always apply.

    `tags` (optional): a list of tag names to attach to the section.
    Tags live in a leading HTML comment in the section body
    (`<!-- tags: [a, b] -->`), parsed by _parse_section_tags() during
    recall(). When `tags` is None, existing tags on the section are
    preserved. When `tags` is [] (empty list), existing tags are
    cleared. When `tags` is a non-empty list, all tags must be in
    DEFAULT_TAG_VOCABULARY; unknown tags cause the call to fail with
    an error (no partial writes -- the section is left untouched).
    """
    if not section:
        return {"ok": False, "error": "section is required"}
    if mode not in ("append", "replace"):
        return {"ok": False, "error": "mode must be 'append' or 'replace'"}
    # Validate tags BEFORE any write so a rejected call can't leave
    # the notebook in a half-written state.
    if tags is not None:
        if not isinstance(tags, list):
            return {"ok": False, "error": "tags must be a list"}
        normalised = []
        for t in tags:
            if not isinstance(t, str):
                return {"ok": False, "error": "tags must be strings"}
            t_norm = t.strip().lower()
            if not t_norm:
                continue
            if t_norm not in DEFAULT_TAG_VOCABULARY:
                return {
                    "ok": False,
                    "error": (
                        "unknown tag '" + t_norm + "'. Allowed tags: "
                        + ", ".join(sorted(DEFAULT_TAG_VOCABULARY))
                    ),
                }
            normalised.append(t_norm)
        # Dedupe while preserving order.
        seen = set()
        tags = [t for t in normalised if not (t in seen or seen.add(t))]
    if _section_is_dont_forget(section):
        facts = [ln for ln in (content or "").splitlines()
                 if ln.strip()]
        if not facts:
            return {"ok": False, "error": "no content provided"}
        results = [tool_add_dont_forget(cfg, fact) for fact in facts]
        return results[-1]
    if _section_is_personal_thoughts(section):
        return tool_update_personal_thoughts(cfg, content, mode=mode)
    text = read_notebook(cfg)
    header, sections = _split_sections(text)
    sections, df_idx = _ensure_dont_forget_section(sections)
    target_idx = None
    for i, (name, body) in enumerate(sections):
        if name == section:
            target_idx = i
            break
    # The plan locks in "newest section at the bottom, trim drops the
    # top." Always append new sections to the END of the sections
    # list, regardless of where the Don't Forget section sits.
    # Recover a leading `<!-- tags: [...] -->` comment from the body
    # when the caller didn't pass `tags=` explicitly. This keeps the
    # tag from being baked into a single bullet where _parse_section_tags
    # would consume it and leave an empty body behind.
    if tags is None:
        embedded_tags, content = _strip_leading_tag_comment(content)
        if embedded_tags is not None:
            tags = embedded_tags
    new_body_lines = _content_to_bullets(content)
    # Handle tag comment for the target section.
    if tags is not None or target_idx is None:
        # Strip any existing tag comment first; we'll re-emit if needed.
        if target_idx is not None:
            existing_name, existing_body = sections[target_idx]
            _, existing_body_no_tags = _parse_section_tags(existing_body)
        else:
            existing_body_no_tags = []
        if tags:
            tag_line = "<!-- tags: [" + ", ".join(tags) + "] -->"
            # Replace means replace. Keeping the old body here made every
            # tagged replace behave as an append, which is how a section
            # written once per turn grew into a ticker tape.
            keep = list(existing_body_no_tags) if mode == "append" else []
            body_for_section = [tag_line] + keep + new_body_lines
        else:
            # tags == []: clear tags, use new body only (or empty body
            # if we're appending into an existing section).
            if mode == "append" and target_idx is not None:
                body_for_section = list(existing_body_no_tags) + new_body_lines
            else:
                body_for_section = new_body_lines
    else:
        # tags is None and section exists: preserve existing tags.
        existing_name, existing_body = sections[target_idx]
        if mode == "append":
            body_for_section = list(existing_body) + new_body_lines
        else:
            # Replace drops the old bullets but keeps the tag comment:
            # tags=None means "leave the tags alone", not "clear them".
            existing_tags, _ = _parse_section_tags(existing_body)
            keep = []
            if existing_tags:
                keep = ["<!-- tags: [" + ", ".join(sorted(existing_tags))
                        + "] -->"]
            body_for_section = keep + new_body_lines
    # Both modes write the assembled body; the difference was decided
    # above, where "replace" now actually discards the old content.
    if target_idx is None:
        sections.append((section, body_for_section))
    else:
        sections[target_idx] = (section, body_for_section)
    new_text = _serialize_notebook(header, sections)
    new_text = trim_notebook(cfg, new_text)
    path = resolve_notebook_path(cfg)
    new_text, _ = _ensure_header(new_text)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(path, new_text)
    return {"ok": True, "chars": len(new_text),
            "sections": sum(1 for n, _ in sections if n),
            "tags": tags if tags is not None else "preserved"}


def summarize_thought(text, limit=300):
    """Condense a private reply into one short notebook line.

    Prefers a sentence boundary inside `limit`, then a word boundary, so
    a long reflection never lands in My Thoughts as a raw essay.
    """
    flat = " ".join(str(text or "").split())
    if not flat:
        return ""
    flat = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", flat).strip()
    if not flat:
        return ""
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    ends = list(re.finditer(r"[.!?](?:\s|$)", cut))
    if ends and ends[-1].end() >= max(60, limit // 2):
        return cut[:ends[-1].end()].strip()
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "\u2026"


def _split_my_thoughts_body(body):
    """Return (summary_lines, i_am_lines) inside a My Thoughts body.

    The `### I am` heading splits the short identity answer from the main
    summary so each can be replaced without deleting the other.
    """
    for i, ln in enumerate(body):
        if re.match(r"^\s*#{1,6}\s*I\s+am\s*$", ln, re.IGNORECASE):
            return list(body[:i]), list(body[i + 1:])
    return list(body), []


def limit_words(text, max_words=I_AM_MAX_WORDS_DEFAULT):
    """Return a single line with at most `max_words` words."""
    flat = " ".join(str(text or "").replace("#", " ").split())
    flat = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", flat).strip()
    words = flat.split()
    if len(words) > max_words:
        flat = " ".join(words[:max_words])
    return flat


def tool_set_i_am(cfg, text, max_words=I_AM_MAX_WORDS_DEFAULT):
    """Replace the `### I am` answer under My Thoughts with <= max_words.

    The subsection always holds one short answer. The code enforces the
    word limit even when the model writes a longer reply.
    """
    answer = limit_words(text, max_words)
    if not answer:
        return {"ok": False, "error": "answer is required"}
    path = resolve_notebook_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = read_notebook(cfg) if path.exists() else ""
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, _ = _ensure_dont_forget_section(sections)
    sections, mt_idx = _ensure_my_thoughts_section(sections)
    name, body = sections[mt_idx]
    summary, old_i_am = _split_my_thoughts_body(body)
    old_answer = " ".join(
        ln.strip() for ln in old_i_am if ln.strip())[:400]
    while summary and summary[-1].strip() == "":
        summary.pop()
    new_body = list(summary)
    if new_body:
        new_body.append("")
    new_body += [I_AM_HEADER, answer]
    sections[mt_idx] = (name, new_body)
    history_added = False
    # Keep a dated record of the self-view changing. Seed the previous
    # answer first so the first record shows both the before and after.
    if old_answer and " ".join(old_answer.split()).casefold() != (
            " ".join(answer.split()).casefold()):
        history_added = _record_self_history(
            cfg, sections, "I am", old_answer) or history_added
    history_added = _record_self_history(
        cfg, sections, "I am", answer) or history_added
    new_text = _serialize_notebook(header, sections)
    new_text = trim_notebook(cfg, new_text)
    new_text, _ = _ensure_header(new_text)
    _atomic_write_text(path, new_text)
    return {"ok": True, "answer": answer, "words": len(answer.split()),
            "history_added": history_added}


def tool_add_my_thought(cfg, thought, whisper=None):
    """Replace the My Thoughts summary with one summarized reflection.

    The section keeps a single summarized answer, not a growing list:
    each new reflection replaces the old one. When `whisper` (what the
    subconscious said to him) is given, it is saved with the reflection so
    Adam can see what his subconscious said to him. Any `### I am`
    subsection is kept; the section is created on first use and, like
    Don't Forget, is always injected into Adam's context and protected
    from the trim.
    """
    summary = summarize_thought(thought)
    if not summary:
        return {"ok": False, "error": "thought is required"}
    path = resolve_notebook_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = read_notebook(cfg) if path.exists() else ""
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, _ = _ensure_dont_forget_section(sections)
    sections, mt_idx = _ensure_my_thoughts_section(sections)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    name, old_body = sections[mt_idx]
    old_summary, i_am_lines = _split_my_thoughts_body(old_body)
    old_reflection = _my_thoughts_summary_text(old_summary)
    said = summarize_thought(whisper, limit=200) if whisper else ""
    if said:
        body = ["- [" + today + "] My subconscious said to me: " + said,
                "  My reflection: " + summary]
    else:
        body = ["- [" + today + "] " + summary]
    while i_am_lines and i_am_lines[-1].strip() == "":
        i_am_lines.pop()
    if i_am_lines:
        body.append("")
        body.append(I_AM_HEADER)
        body += i_am_lines
    sections[mt_idx] = (name, body)
    history_added = False
    if old_reflection and " ".join(old_reflection.split()).casefold() != (
            " ".join(summary.split()).casefold()):
        history_added = _record_self_history(
            cfg, sections, "Reflection", old_reflection) or history_added
    history_added = _record_self_history(
        cfg, sections, "Reflection", summary) or history_added
    new_text = _serialize_notebook(header, sections)
    new_text = trim_notebook(cfg, new_text)
    new_text, _ = _ensure_header(new_text)
    _atomic_write_text(path, new_text)
    return {"ok": True, "summary": summary, "said": said, "entries": 1,
            "history_added": history_added}


def _normalize_personal_thoughts(thoughts):
    """Turn a string or list into short, unique single-line thoughts."""
    if isinstance(thoughts, str):
        raw = [ln.strip() for ln in thoughts.splitlines() if ln.strip()]
    elif isinstance(thoughts, (list, tuple)):
        raw = [str(x).strip() for x in thoughts if str(x).strip()]
    else:
        raw = []
    out = []
    seen = set()
    for item in raw:
        item = re.sub(r"^[-*\u2022]\s*", "", item).strip()
        summary = summarize_thought(
            item, limit=PERSONAL_THOUGHTS_ENTRY_CHARS_DEFAULT)
        if not summary:
            continue
        key = summary.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(summary)
    return out


def tool_update_personal_thoughts(cfg, thoughts, mode="replace"):
    """Replace or extend Adam's small updatable list of thoughts.

    Personal Thoughts stays short: each entry is summarized to one short
    line, duplicates collapse, the newest `personal_thoughts_max_count`
    entries are kept, and the section is capped by
    `personal_thoughts_max_chars`. Detailed notes belong in ordinary
    notebook sections via update_notebook.
    """
    if mode not in ("replace", "append"):
        return {"ok": False,
                "error": "mode must be 'replace' or 'append'"}
    new_thoughts = _normalize_personal_thoughts(thoughts)
    if not new_thoughts:
        return {"ok": False,
                "error": "at least one short thought is required"}
    path = resolve_notebook_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = read_notebook(cfg) if path.exists() else ""
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, _ = _ensure_dont_forget_section(sections)
    sections, pt_idx = _ensure_personal_thoughts_section(sections)
    name, old_body = sections[pt_idx]
    if mode == "append":
        existing = []
        for ln in old_body:
            stripped = ln.strip()
            if stripped.startswith(("- ", "* ")):
                existing.append(stripped[2:].strip())
        entries = existing + new_thoughts
    else:
        entries = list(new_thoughts)
    # Keep the newest copy of any duplicate, preserving order.
    dedup = []
    seen = set()
    for item in reversed(entries):
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        dedup.append(item)
    entries = list(reversed(dedup))
    try:
        max_count = int((cfg or {}).get(
            "personal_thoughts_max_count",
            PERSONAL_THOUGHTS_MAX_COUNT_DEFAULT))
    except Exception:
        max_count = PERSONAL_THOUGHTS_MAX_COUNT_DEFAULT
    max_count = max(1, max_count)
    if len(entries) > max_count:
        entries = entries[-max_count:]
    try:
        sec_cap = int((cfg or {}).get(
            "personal_thoughts_max_chars",
            PERSONAL_THOUGHTS_MAX_CHARS_DEFAULT))
    except Exception:
        sec_cap = PERSONAL_THOUGHTS_MAX_CHARS_DEFAULT
    body = _trim_dont_forget(["- " + x for x in entries], sec_cap)
    sections[pt_idx] = (name, body)
    new_text = _serialize_notebook(header, sections)
    new_text = trim_notebook(cfg, new_text)
    new_text, _ = _ensure_header(new_text)
    _atomic_write_text(path, new_text)
    kept = [ln[2:].strip() for ln in body
            if ln.strip().startswith(("- ", "* "))]
    return {"ok": True, "thoughts": kept, "count": len(kept),
            "chars": sum(len(ln) + 1 for ln in body)}


# Near-duplicate guard for Don't Forget entries --------------------------
_DONT_FORGET_STOPWORDS = frozenset("""
a an the and or but if then else of to in on at by for with from as is are
was were be been being it its this that these those he she they them his her
their our your my me i you we us not no do does did done have has had will
would can could should may might must about into over after before again all
any each few more most other some such only own same so than too very just
also there here what which who whom when where why how
""".split())


def _fact_words(text):
    """Normalized words of a fact (lowercase, punctuation removed)."""
    return re.findall(r"[a-z0-9]+",
                      str(text or "").lower().replace("'", ""))


def _fact_content_words(text):
    """Significant word set of a fact, common stopwords removed."""
    return {w for w in _fact_words(text) if w not in _DONT_FORGET_STOPWORDS}


def _strip_dont_forget_bullet(line):
    """Remove the bullet marker and optional [YYYY-MM-DD] date."""
    return re.sub(r"^[-*]\s*(?:\[\d{4}-\d{2}-\d{2}\]\s*)?", "",
                  str(line or "")).strip()


def _find_near_duplicate_fact(body, fact):
    """Return the existing Don't Forget line that matches `fact`, or None.

    A fact counts as already saved when, ignoring case, punctuation and
    word order of the markers, it is identical to an existing entry, is
    contained in one, or both have at least 8 significant words and at
    least 80% of the smaller word set appears in the other. This blocks
    a reworded repeat of the same fact while short facts that differ in
    one word (for example "blue" vs "green") stay distinct.
    """
    new_words = _fact_words(fact)
    new_norm = " ".join(new_words)
    new_content = _fact_content_words(fact)
    for line in body or []:
        if not line.lstrip().startswith(("- ", "* ")):
            continue
        old = _strip_dont_forget_bullet(line)
        if not old:
            continue
        old_norm = " ".join(_fact_words(old))
        if new_norm and (
            new_norm == old_norm
            or (len(new_norm) >= 24 and new_norm in old_norm)
            or (len(old_norm) >= 24 and old_norm in new_norm)
        ):
            return line
        old_content = _fact_content_words(old)
        if len(new_content) >= 8 and len(old_content) >= 8:
            shared = len(new_content & old_content)
            if shared / min(len(new_content), len(old_content)) >= 0.8:
                return line
    return None


def tool_add_dont_forget(cfg, fact):
    """Append a timestamped bullet to the Don't Forget section. If the
    section exceeds its cap after the append, drop oldest entries
    (FIFO) until under cap. The section is never deleted.

    A fact that is the same as, or nearly the same as, an existing Don't
    Forget entry is not saved again: the call returns ok=True with
    duplicate=True and the matching entry, so the model does not retry.
    """
    if not fact or not fact.strip():
        return {"ok": False, "error": "fact is required"}
    path = resolve_notebook_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = read_notebook(cfg) if path.exists() else ""
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, df_idx = _ensure_dont_forget_section(sections)
    df_cap = int((cfg or {}).get("dont_forget_max_chars",
                                  DONT_FORGET_MAX_CHARS_DEFAULT))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    name, body = sections[df_idx]
    existing = _find_near_duplicate_fact(body, fact)
    if existing is not None:
        section_chars = sum(len(ln) + 1 for ln in body)
        entries = sum(1 for ln in body
                      if ln.lstrip().startswith(("- ", "* ")))
        return {
            "ok": True,
            "duplicate": True,
            "added": False,
            "message": ("Not saved again: a nearly identical fact is "
                        "already in Don't Forget."),
            "matching_entry": _strip_dont_forget_bullet(existing)[:300],
            "section_chars": section_chars,
            "entries": entries,
        }
    body = body + ["- [" + today + "] " + fact.strip()]
    body = _trim_dont_forget(body, df_cap)
    sections[df_idx] = (name, body)
    new_text = _serialize_notebook(header, sections)
    new_text = trim_notebook(cfg, new_text)
    new_text, _ = _ensure_header(new_text)
    _atomic_write_text(path, new_text)
    section_chars = sum(len(ln) + 1 for ln in body)
    entries = sum(1 for ln in body if ln.lstrip().startswith(("- ", "* ")))
    return {"ok": True, "duplicate": False, "added": True,
            "section_chars": section_chars, "entries": entries}


# ----------------------------------------------------------------------
# Append-style notebook edits (MemoryPlugin.append_bullet / replace_bullet
# / remove_bullet / read_dont_forget)
#
# Why these exist alongside tool_update_notebook: the latter replaces
# an entire section in one call, which forces the model to hold the
# full section in context and re-send it on every small change. These
# three commands take a single bullet's worth of intent and apply it
# in place, with exact-match safety on section headings and substring
# matching on bullet text so a wrong write never lands silently.
#
# Embedding interactions: NONE. None of these commands call
# embed_all / embed_section. The embedding index is keyed on the
# section's content hash (sha256[:16]) and is rebuilt on the next
# explicit `reindex_embeddings` call. As long as the on-disk Markdown
# these commands produce parses back through _split_sections /
# _parse_section_tags to the same logical section body, hashes stay
# stable and unchanged sections re-embed with skipped=True.
# ----------------------------------------------------------------------


def _validate_bullet(bullet):
    """Reject empty bullets and multiline bullets. Returns (ok, err).

    Both rejection cases are explicit errors -- silently dropping
    empty bullets is the failure mode the append-style design is
    trying to prevent. Caller turns this into the tool's error dict.
    """
    if bullet is None:
        return False, "bullet is required"
    if not isinstance(bullet, str):
        return False, "bullet must be a string"
    if not bullet.strip():
        return False, "bullet is empty"
    if "\n" in bullet or "\r" in bullet:
        return False, "bullet must be a single line (no newlines)"
    return True, None


def _find_section_index(sections, name):
    """Exact, case-sensitive section-name match. Returns the index
    into `sections` or None. Used by all three append-style commands
    so they share the same matching semantics -- no fuzzy fallbacks,
    no silent section creation on a typo."""
    for i, (n, _b) in enumerate(sections):
        if n == name:
            return i
    return None


def _suggest_similar_section(name, sections, max_n=3):
    """Return up to `max_n` existing section names ranked by simple
    case-insensitive substring similarity to `name`. Used by the
    error path when an exact match fails so the model can self-correct
    rather than guess. Cheap: just `in` checks, no difflib."""
    if not name:
        return []
    needle = name.lower().strip()
    scored = []
    for n, _b in sections:
        if not n:
            continue
        hay = n.lower()
        # Prefer contains-matches (e.g. "state" matches "Project state").
        if needle in hay or hay in needle:
            scored.append((0, n))
            continue
        # Token-overlap fallback for short typos.
        n_tokens = set(needle.split())
        h_tokens = set(hay.split())
        overlap = len(n_tokens & h_tokens)
        if overlap:
            scored.append((-overlap, n))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [n for _, n in scored[:max_n]]


def tool_append_bullet(cfg, section, bullet, tags=None):
    """Append one bullet to an *existing* section named `section`.

    Section lookup is exact and case-sensitive. If the section doesn't
    exist, the call returns an error and lists the closest existing
    headings as suggestions -- we never silently create a section,
    because a typo would otherwise produce a duplicate section with
    very-similar content (bad for the embedding index and bad for
    recall). To bootstrap a new section, call
    update_notebook(mode="replace") first.

    `tags` (optional): when provided, replaces the section's
    `<!-- tags: [...] -->` comment with the new list. When None,
    existing tags are preserved. Same tag-vocabulary validation as
    tool_update_notebook (unknown tags fail loudly; no partial writes).

    Returns the new section body, the section's bullet count, and the
    full notebook char count so callers (and the model) can confirm
    the write landed. Embedding side is intentionally untouched --
    reindex_embeddings runs the hash-based incremental rebuild.
    """
    ok, err = _validate_bullet(bullet)
    if not ok:
        return {"ok": False, "error": err}
    if not section or not isinstance(section, str):
        return {"ok": False, "error": "section is required"}
    if _section_is_dont_forget(section):
        return {"ok": False,
                "error": ("append_bullet targets regular sections; "
                          "use add_dont_forget for the Don't Forget "
                          "section")}
    # Validate tags up front so a bad tag doesn't leave the notebook
    # half-written (same defensive pattern as tool_update_notebook).
    normalised_tags = None
    if tags is not None:
        if not isinstance(tags, list):
            return {"ok": False, "error": "tags must be a list"}
        normalised_tags = []
        for t in tags:
            if not isinstance(t, str):
                return {"ok": False, "error": "tags must be strings"}
            t_norm = t.strip().lower()
            if not t_norm:
                continue
            if t_norm not in DEFAULT_TAG_VOCABULARY:
                return {"ok": False,
                        "error": ("unknown tag '" + t_norm + "'. "
                                  "Allowed: "
                                  + ", ".join(sorted(DEFAULT_TAG_VOCABULARY)))}
            normalised_tags.append(t_norm)
        seen = set()
        normalised_tags = [t for t in normalised_tags
                           if not (t in seen or seen.add(t))]
        if not normalised_tags:
            normalised_tags = []  # explicit "clear tags" signal

    path = resolve_notebook_path(cfg)
    text = read_notebook(cfg) if path.exists() else ""
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, _df = _ensure_dont_forget_section(sections)
    idx = _find_section_index(sections, section)
    if idx is None:
        # Per the plan: never silently create on a typo. Suggest the
        # closest existing heading so the caller can self-correct.
        # For genuinely new sections, call update_notebook(mode="replace")
        # first or use a section name the caller is sure about.
        suggestions = _suggest_similar_section(section, sections)
        msg = "section not found: " + section
        if suggestions:
            msg += ". Did you mean: " + ", ".join(suggestions) + "?"
        return {"ok": False, "error": msg}

    name, body = sections[idx]
    existing_tags, body_no_tag = _parse_section_tags(body)
    # Re-emit tag comment line when (a) caller passed new tags or
    # (b) caller passed tags=[] to explicitly clear, OR (c) the
    # section currently has tags and caller didn't pass tags= (keep
    # them visible by writing them back). The third branch is what
    # keeps the on-disk format stable for the embedding hash.
    if normalised_tags is not None:
        tag_line = ("<!-- tags: [" + ", ".join(normalised_tags) + "] -->")
        if tag_line:
            body_no_tag = [tag_line] + body_no_tag
        # else: caller passed [] -> drop the comment, plain body.
    elif existing_tags:
        tag_line = ("<!-- tags: ["
                    + ", ".join(sorted(existing_tags)) + "] -->")
        body_no_tag = [tag_line] + body_no_tag
    body_no_tag.append("- " + bullet.strip())
    sections[idx] = (name, body_no_tag)
    new_text = _serialize_notebook(header, sections)
    new_text = trim_notebook(cfg, new_text)
    new_text, _ = _ensure_header(new_text)
    _atomic_write_text(path, new_text)

    bullets = [ln for ln in body_no_tag
               if ln.lstrip().startswith(("- ", "* "))]
    return {
        "ok": True,
        "section": section,
        "added_bullet": bullet.strip(),
        "bullet_count": len(bullets),
        "chars": len(new_text),
        "tags": (normalised_tags if normalised_tags is not None
                 else "preserved"),
    }


def tool_replace_bullet(cfg, section, find, new_text):
    """Replace the single bullet in `section` whose text contains
    `find` as an exact substring.

    If zero or more than one bullet matches, returns an error listing
    the matches and does NOT write. This is the safety property --
    no silent ambiguity. Empty `find`, multiline `find`, or a missing
    section all return clean errors.
    """
    if not section or not isinstance(section, str):
        return {"ok": False, "error": "section is required"}
    if not isinstance(find, str) or not find:
        return {"ok": False, "error": "find is required"}
    if "\n" in find or "\r" in find:
        return {"ok": False, "error": "find must be a single line"}
    ok, err = _validate_bullet(new_text)
    if not ok:
        return {"ok": False, "error": "new_text: " + err}
    if _section_is_dont_forget(section):
        return {"ok": False,
                "error": ("replace_bullet targets regular sections; "
                          "use add_dont_forget for the Don't Forget "
                          "section")}

    path = resolve_notebook_path(cfg)
    text = read_notebook(cfg) if path.exists() else ""
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, _df = _ensure_dont_forget_section(sections)
    idx = _find_section_index(sections, section)
    if idx is None:
        suggestions = _suggest_similar_section(section, sections)
        msg = "section not found: " + section
        if suggestions:
            msg += ". Did you mean: " + ", ".join(suggestions) + "?"
        return {"ok": False, "error": msg}

    name, body = sections[idx]
    tags, body_no_tag = _parse_section_tags(body)
    # Identify bullet lines (preserve leading tag comment untouched).
    matches = []
    new_body = []
    for ln in body_no_tag:
        is_bullet = ln.lstrip().startswith(("- ", "* "))
        if is_bullet and find in ln:
            matches.append(ln)
            new_body.append("- " + new_text.strip())
        else:
            new_body.append(ln)
    if not matches:
        return {"ok": False,
                "error": ("no bullet in section '" + section
                          + "' contains: " + find)}
    if len(matches) > 1:
        return {"ok": False,
                "error": ("multiple bullets match in section '"
                          + section + "'. Refine 'find' to be unique. "
                          "Matches:\n  - "
                          + "\n  - ".join(matches))}
    # Re-attach tag comment so the on-disk format stays stable for
    # the embedding hash.
    if tags:
        tag_line = ("<!-- tags: [" + ", ".join(sorted(tags)) + "] -->")
        new_body = [tag_line] + new_body
    sections[idx] = (name, new_body)
    new_notebook = _serialize_notebook(header, sections)
    new_notebook = trim_notebook(cfg, new_notebook)
    new_notebook, _ = _ensure_header(new_notebook)
    _atomic_write_text(path, new_notebook)

    return {
        "ok": True,
        "section": section,
        "replaced_bullet": matches[0],
        "new_bullet": "- " + new_text.strip(),
        "chars": len(new_notebook),
        "tags": "preserved",
    }


def tool_remove_bullet(cfg, section, find):
    """Remove the single bullet in `section` whose text contains
    `find` as an exact substring. Same matching semantics as
    replace_bullet: zero or multiple matches are an error, never a
    silent write. Useful when facts go stale (a project closes, a
    calendar event passes)."""
    if not section or not isinstance(section, str):
        return {"ok": False, "error": "section is required"}
    if not isinstance(find, str) or not find:
        return {"ok": False, "error": "find is required"}
    if "\n" in find or "\r" in find:
        return {"ok": False, "error": "find must be a single line"}
    if _section_is_dont_forget(section):
        return {"ok": False,
                "error": ("remove_bullet targets regular sections; "
                          "use add_dont_forget for the Don't Forget "
                          "section")}

    path = resolve_notebook_path(cfg)
    text = read_notebook(cfg) if path.exists() else ""
    text, _ = _ensure_header(text)
    header, sections = _split_sections(text)
    sections, _df = _ensure_dont_forget_section(sections)
    idx = _find_section_index(sections, section)
    if idx is None:
        suggestions = _suggest_similar_section(section, sections)
        msg = "section not found: " + section
        if suggestions:
            msg += ". Did you mean: " + ", ".join(suggestions) + "?"
        return {"ok": False, "error": msg}

    name, body = sections[idx]
    tags, body_no_tag = _parse_section_tags(body)
    matches = []
    new_body = []
    for ln in body_no_tag:
        is_bullet = ln.lstrip().startswith(("- ", "* "))
        if is_bullet and find in ln:
            matches.append(ln)
        else:
            new_body.append(ln)
    if not matches:
        return {"ok": False,
                "error": ("no bullet in section '" + section
                          + "' contains: " + find)}
    if len(matches) > 1:
        return {"ok": False,
                "error": ("multiple bullets match in section '"
                          + section + "'. Refine 'find' to be unique. "
                          "Matches:\n  - "
                          + "\n  - ".join(matches))}
    if tags:
        tag_line = ("<!-- tags: [" + ", ".join(sorted(tags)) + "] -->")
        new_body = [tag_line] + new_body
    sections[idx] = (name, new_body)
    new_notebook = _serialize_notebook(header, sections)
    new_notebook = trim_notebook(cfg, new_notebook)
    new_notebook, _ = _ensure_header(new_notebook)
    _atomic_write_text(path, new_notebook)

    return {
        "ok": True,
        "section": section,
        "removed_bullet": matches[0],
        "chars": len(new_notebook),
        "tags": "preserved",
    }


def tool_read_dont_forget(cfg):
    """Return the Don't Forget section as a list of bullet strings
    (without the leading "- " prefix and without timestamps). Used by
    the model when the protected list grows past a screen and the
    prepended context block stops showing every rule. The list is
    read-only; modifications go through add_dont_forget."""
    text = read_notebook(cfg)
    if not text:
        return {"ok": True, "bullets": [], "count": 0}
    _, sections = _split_sections(text)
    df_idx = None
    for i, (n, _b) in enumerate(sections):
        if _section_is_dont_forget(n):
            df_idx = i
            break
    if df_idx is None:
        return {"ok": True, "bullets": [], "count": 0}
    _name, body = sections[df_idx]
    _, body_no_tag = _parse_section_tags(body)
    bullets = []
    for ln in body_no_tag:
        s = ln.strip()
        if s.startswith(("- ", "* ")):
            content = s[2:].strip()
            # Don't Forget bullets are timestamped like
            # "[YYYY-MM-DD] fact". Strip the leading date tag so the
            # caller gets just the fact.
            if content.startswith("[") and "]" in content:
                content = content.split("]", 1)[1].strip()
            bullets.append(content)
    return {"ok": True, "bullets": bullets, "count": len(bullets)}


def tool_reindex_embeddings(cfg, force=False, section=""):
    """Plugin-facing wrapper around embed_all / embed_section.

    When `section` is non-empty, re-embed only that section. When
    empty, rebuild the full index. Both paths return a dict shaped
    like {"ok": bool, ...} so the MemoryPlugin dispatch can pass the
    result through unchanged.

    This function was missing prior to this patch -- MemoryPlugin
    routed "reindex_embeddings" to it, so the in-process plugin path
    for refreshing embeddings was broken (CLI path still worked via
    `python sepianai.py --reindex`). Adding it here so the plugin
    dispatch resolves cleanly and the embedding pipeline can be
    refreshed from inside a running Sepian session.
    """
    if section:
        return embed_section(cfg, section, force=bool(force))
    return embed_all(cfg, force=bool(force))


def tool_read_notebook(cfg):
    """Return the full notebook contents."""
    text = read_notebook(cfg)
    return {"ok": True, "content": text, "chars": len(text)}


def tool_grep_log(cfg, pattern="", since="", until="",
                  max_results=20, include_dont_forget=True,
                  date_range=None):
    """Search the chat log + Don't Forget section for `pattern`.

    `pattern` is a case-insensitive regex. Empty returns the most
    recent `max_results` lines.
    `since`/`until` are ISO dates (YYYY-MM-DD); either, both, or
    neither.
    `date_range` is a friendlier alias for a [start, end] pair — each
    element may be "YYYY-MM-DD" or the sentinel "today". Provided so
    the model can ask for "today's log" without having to know the
    exact `since`/`until` field names; if `date_range` is given, it
    overrides any explicit `since`/`until`.
    `include_dont_forget` (default True) prepends matching Don't Forget
    bullets under "### From Don't Forget".

    Returns a Markdown block. Never raises - returns an error dict.
    """
    # Resolve date_range alias into since/until before doing anything
    # else, so the rest of the function stays simple. Accepts a list,
    # a tuple, or a "[a, b]" JSON-ish string (the model sometimes
    # emits the latter). Sentinels: "today" -> today's UTC date.
    if date_range is not None and date_range != "":
        dr = _coerce_date_range(date_range)
        if dr is None:
            return {"ok": False,
                    "error": ("bad date_range: expected [start, end] "
                              "or 'YYYY-MM-DD,YYYY-MM-DD'")}
        s_disp, u_disp = dr
        if s_disp:
            since = s_disp
        if u_disp:
            until = u_disp
    try:
        max_results = int(max_results or 20)
    except Exception:
        max_results = 20
    max_results = max(1, min(max_results, 100))  # hard ceiling 100
    log_dir = resolve_log_dir(cfg)
    matches = []  # list of (sortable_ts, line)
    try:
        rx = re.compile(pattern, re.IGNORECASE) if pattern else None
    except re.error as e:
        return {"ok": False, "error": "bad regex: " + str(e)}
    since_dt = _parse_iso_date(since) if since else None
    until_dt = _parse_iso_date(until, end_of_day=True) if until else None

    # 1. Don't Forget section (always searched regardless of date)
    df_lines = []
    if include_dont_forget:
        try:
            nb = read_notebook(cfg)
            _, sections = _split_sections(nb)
            _, _, body = _dont_forget_section(sections)
            if body:
                for ln in body:
                    if ln.lstrip().startswith(("- ", "* ")):
                        if not rx or rx.search(ln):
                            df_lines.append(ln)
        except Exception:
            pass

    # 2. chat_log/chat-*.jsonl
    if log_dir.exists():
        files = sorted(log_dir.glob("chat-*.jsonl"))
        for path in files:
            try:
                date_str = path.stem.replace("chat-", "")
                file_date = _parse_iso_date(date_str)
                if since_dt and file_date and file_date < since_dt:
                    continue
                if until_dt and file_date and file_date > until_dt:
                    continue
            except Exception:
                file_date = None
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.rstrip("\n")
                        if not line.strip():
                            continue
                        try:
                            entry = json.loads(line)
                        except Exception:
                            continue
                        ts = entry.get("ts", "")
                        try:
                            entry_dt = _parse_iso_ts(ts)
                        except Exception:
                            entry_dt = None
                        if since_dt and entry_dt and entry_dt < since_dt:
                            continue
                        if until_dt and entry_dt and entry_dt > until_dt:
                            continue
                        haystacks = []
                        c = entry.get("content")
                        if isinstance(c, str) and c:
                            haystacks.append(c)
                        if entry.get("tool"):
                            haystacks.append(str(entry.get("tool")))
                        if entry.get("args"):
                            try:
                                haystacks.append(json.dumps(
                                    entry.get("args"), ensure_ascii=False))
                            except Exception:
                                pass
                        if not rx or any(rx.search(h) for h in haystacks):
                            matches.append((ts or "", _format_log_entry(entry)))
                            if len(matches) >= max_results:
                                break
            except Exception:
                continue
            if len(matches) >= max_results:
                break

    if not pattern:
        # Most recent N matches (last in chronological order).
        matches = matches[-max_results:]

    out_lines = []
    if df_lines:
        out_lines.append("### From Don't Forget")
        for ln in df_lines:
            out_lines.append(ln)
        if matches:
            out_lines.append("")
    if matches:
        out_lines.append("### From chat_log")
        for _ts, line in matches:
            out_lines.append(line)
    elif not df_lines:
        out_lines.append("(no matches)")
    return {"ok": True, "content": "\n".join(out_lines),
            "matches": len(matches) + len(df_lines)}


def _parse_iso_date(s, end_of_day=False):
    """Parse YYYY-MM-DD into a datetime (UTC midnight, or 23:59:59 if
    end_of_day=True). Returns None on failure."""
    try:
        dt = datetime.strptime(s.strip(), "%Y-%m-%d").replace(
            tzinfo=timezone.utc)
        if end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59)
        return dt
    except Exception:
        return None


def _coerce_date_range(dr):
    """Coerce a `date_range` arg from the model into a (since, until)
    pair of YYYY-MM-DD strings (either may be '' for open-ended).

    Accepts:
      * list/tuple of two strings: ["2026-08-22", "2026-08-22"]
      * a single string "YYYY-MM-DD,YYYY-MM-DD"
      * a single string "today" (expanded to today's UTC date, both ends)
      * a single string "YYYY-MM-DD" (expanded to a same-day range)
      * the sentinels "today" / "yesterday" inside a list/tuple

    Returns None on malformed input so the caller can return a clear
    error rather than silently ignoring the user's request.
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)
                 ).strftime("%Y-%m-%d")

    def _expand(token):
        if token is None:
            return ""
        t = str(token).strip().strip('"').strip("'")
        if not t:
            return ""
        low = t.lower()
        if low == "today":
            return today
        if low == "yesterday":
            return yesterday
        # Accept "YYYY-MM-DD" only; anything else is malformed and we
        # let the caller surface the error.
        try:
            datetime.strptime(t, "%Y-%m-%d")
            return t
        except Exception:
            return None

    if isinstance(dr, (list, tuple)):
        if len(dr) == 1:
            a = _expand(dr[0])
            return (a, a) if a else None
        if len(dr) >= 2:
            s = _expand(dr[0])
            u = _expand(dr[1])
            if s is None or u is None:
                return None
            return (s, u)
        return None

    if isinstance(dr, str):
        s = dr.strip()
        # Try "YYYY-MM-DD,YYYY-MM-DD" or "[a, b]" form
        if "," in s:
            parts = [p.strip().strip("[]").strip() for p in s.split(",")]
            if len(parts) == 2:
                a = _expand(parts[0])
                b = _expand(parts[1])
                if a is None or b is None:
                    return None
                return (a, b)
        a = _expand(s)
        return (a, a) if a else None

    return None


def _parse_iso_ts(s):
    """Parse an ISO-8601 timestamp (with optional Z) into a UTC
    datetime. Returns None on failure."""
    if not s:
        return None
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1]
    try:
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _format_log_entry(entry):
    """Format a single log entry as a one-line summary."""
    ts = entry.get("ts", "")
    role = entry.get("role", "?")
    if role == "tool":
        tool = entry.get("tool") or ""
        args = entry.get("args") or {}
        arg_str = ""
        if args:
            try:
                flat = []
                for k, v in args.items():
                    s = str(v)
                    if len(s) > 60:
                        s = s[:60] + "\u2026"
                    flat.append(k + "=" + s)
                arg_str = "(" + ", ".join(flat) + ")"
            except Exception:
                arg_str = "(...)"
        chars = entry.get("result_chars")
        prev = entry.get("result_preview") or ""
        if isinstance(prev, str) and len(prev) > 80:
            prev = prev[:80] + "\u2026"
        bits = []
        if chars is not None:
            bits.append(str(chars) + " chars")
        if prev:
            bits.append("preview: " + prev)
        suffix = " -> " + ", ".join(bits) if bits else ""
        return "[" + ts + "] tool: " + tool + arg_str + suffix
    content = entry.get("content") or ""
    if isinstance(content, str) and len(content) > 200:
        content = content[:200] + "\u2026"
    content = content.replace("\n", " ")
    return "[" + ts + "] " + role + ": " + content


# ----------------------------------------------------------------------
# Prompt-fragment helpers (used by sepianai.py to inject the notebook)
# ----------------------------------------------------------------------

def _load_recent_context(cfg):
    """Build a Markdown block of the most recent user/assistant
    exchanges from docs/chat_log/.

    PLAN.md option A3: not persisted to disk, only injected as a
    system message. The block is meant to give the model continuity
    with the trailing conversation without re-loading the full chat
    history into self.messages.

    Behaviour:
      * Walks chat_log/chat-*.jsonl newest-file-first, then reads each
        file bottom-up, so the returned list is in chronological order
        (oldest first, newest last).
      * Filters to role in {"user", "assistant"}. Tool and system
        rows are dropped.
      * Caps to cfg["recent_context_max_messages"] (default 10) and
        trims oldest-first if cfg["recent_context_max_chars"]
        (default 3000) is exceeded.
      * Cached in module scope for cfg["recent_context_refresh_seconds"]
        (default 1800 = 30 min). Cache key is id(cfg) so different
        cfg dicts get distinct slots.
      * Returns "" when no log files exist or no matching rows are
        found. Never raises.
    """
    cfg = cfg or {}
    cfg_id = id(cfg)
    try:
        refresh = int(cfg.get("recent_context_refresh_seconds",
                              RECENT_CONTEXT_REFRESH_SECONDS_DEFAULT))
    except Exception:
        refresh = RECENT_CONTEXT_REFRESH_SECONDS_DEFAULT
    now = time.monotonic()
    if (_RECENT_CONTEXT_CACHE["id"] == cfg_id
            and (now - _RECENT_CONTEXT_CACHE["built_at"]) < refresh):
        return _RECENT_CONTEXT_CACHE["body"]
    body = _build_recent_context(cfg)
    _RECENT_CONTEXT_CACHE.update({
        "id": cfg_id,
        "built_at": now,
        "body": body,
    })
    return body


def invalidate_recent_context_cache():
    """Clear the recent-context cache. Useful from tests and from
    any code path that wants to force a rebuild on the next call."""
    _RECENT_CONTEXT_CACHE.update({"id": None, "built_at": 0.0, "body": ""})


def _build_recent_context(cfg):
    """Inner worker for _load_recent_context. Performs the actual
    file walk and rendering; no caching. Never raises."""
    try:
        log_dir = resolve_log_dir(cfg)
        if not log_dir.exists():
            return ""
        max_msgs = int((cfg or {}).get("recent_context_max_messages", 10))
        max_chars = int((cfg or {}).get("recent_context_max_chars", 3000))
        if max_msgs <= 0 or max_chars <= 0:
            return ""
        # Newest file first. Filenames are chat-YYYY-MM-DD.jsonl so a
        # lexicographic sort gives chronological order.
        files = sorted(
            log_dir.glob("chat-*.jsonl"),
            key=lambda p: p.name,
            reverse=True,
        )
        collected = []  # list of (ts, role, content) in newest->oldest
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except Exception:
                continue
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                role = entry.get("role")
                if role not in ("user", "assistant"):
                    continue
                collected.append((
                    entry.get("ts", ""),
                    role,
                    entry.get("content", "") or "",
                ))
                if len(collected) >= max_msgs:
                    break
            if len(collected) >= max_msgs:
                break
        if not collected:
            return ""
        # collected is in newest->oldest order (because we walked
        # files newest-first and read each file bottom-up). Render in
        # chronological order (oldest first, newest last) so the
        # injected block reads naturally.
        collected.reverse()
        # Render to lines.
        lines = []
        for ts, role, content in collected:
            if isinstance(content, str) and len(content) > 200:
                content = content[:200] + "\u2026"
            content = (content or "").replace("\n", " ")
            line = "[" + ts + "] " + role + ": " + content
            lines.append(line)
        # Cap by chars. "Trim oldest first" matches PLAN.md's
        # FIFO-drop pattern: when the joined body exceeds max_chars,
        # drop the OLDEST entries from the collected set so the
        # newest ones are preserved. Implementation: walk lines
        # newest-to-oldest (i.e. reversed), keep those that fit,
        # then reverse back for chronological output.
        kept_rev = []
        joined_len = 0
        for ln in reversed(lines):
            line_len = len(ln) + (1 if kept_rev else 0)
            if joined_len + line_len > max_chars:
                break
            kept_rev.append(ln)
            joined_len += line_len
        lines = list(reversed(kept_rev))
        if not lines:
            return ""
        body = "\n".join(lines)
        # Defensive: if even after trimming the joined body is still
        # over cap (single huge message), hard-truncate.
        if len(body) > max_chars:
            body = body[-max_chars:]
        return body
    except Exception:
        return ""


REFLECTION_ACTIVITY_HOURS_DEFAULT = 24.0
REFLECTION_ACTIVITY_MAX_MESSAGES_DEFAULT = 12
REFLECTION_ACTIVITY_MAX_TOOLS_DEFAULT = 8
REFLECTION_ACTIVITY_MAX_CHARS_DEFAULT = 2500
_ACTIVITY_SKIP_PREFIXES = (
    "[system note]", "[supervisor", "[subconscious-turn]",
    "[supervisor-turn]", "[location]",
)


def _activity_one_line(value, limit):
    return " ".join(str(value or "").split())[:int(limit)]


def _activity_stamp(value):
    """Parse a chat-log timestamp into an aware UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def recent_activity(cfg, hours=REFLECTION_ACTIVITY_HOURS_DEFAULT,
                    max_messages=REFLECTION_ACTIVITY_MAX_MESSAGES_DEFAULT,
                    max_tools=REFLECTION_ACTIVITY_MAX_TOOLS_DEFAULT,
                    max_chars=REFLECTION_ACTIVITY_MAX_CHARS_DEFAULT):
    """Return a short, grounded record of recent conversation and actions.

    Used as private evidence for Adam's quiet reflections: the last day's
    user/assistant turns and tool calls from the dated chat log, flattened
    and capped so the reflection turn is about what actually happened
    rather than a blank slate. Returns an empty string when there is no
    activity in the window. Never raises.
    """
    try:
        log_dir = resolve_log_dir(cfg)
        if not log_dir.exists():
            return ""
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=float(hours or REFLECTION_ACTIVITY_HOURS_DEFAULT))
        earliest_file = (cutoff.date() - timedelta(days=1)).isoformat()
        max_messages = max(1, int(max_messages))
        max_tools = max(0, int(max_tools))
        max_chars = max(200, int(max_chars))
        messages = []
        tools = []
        paths = sorted(log_dir.glob("chat-*.jsonl"),
                       key=lambda p: p.name, reverse=True)
        for path in paths:
            stem = path.stem
            if stem.startswith("chat-") and stem[5:] < earliest_file:
                break
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except Exception:
                continue
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except Exception:
                    continue
                if not isinstance(item, dict):
                    continue
                stamp = _activity_stamp(item.get("ts"))
                if stamp is None or stamp < cutoff:
                    continue
                role = str(item.get("role") or "").lower()
                if role in ("user", "assistant"):
                    content = item.get("content")
                    if not isinstance(content, str):
                        continue
                    text = _activity_one_line(content, 240)
                    if not text or text.startswith(_ACTIVITY_SKIP_PREFIXES):
                        continue
                    who = "user" if role == "user" else "you"
                    messages.append((stamp, who, text))
                elif role == "tool":
                    label = _activity_one_line(
                        item.get("tool") or item.get("tool_name")
                        or item.get("name") or "tool", 60)
                    args = item.get("args")
                    arg_text = _activity_one_line(
                        json.dumps(args, ensure_ascii=False)
                        if isinstance(args, (dict, list)) else args, 80)
                    preview = _activity_one_line(
                        item.get("result_preview") or item.get("content"),
                        140)
                    tools.append((stamp, label, arg_text, preview))
        if not messages and not tools:
            return ""
        messages.sort(key=lambda item: item[0])
        tools.sort(key=lambda item: item[0])
        messages = messages[-max_messages:]
        if max_tools:
            tools = tools[-max_tools:]
        else:
            tools = []
        msg_lines = [
            "- [%s] %s: %s" % (stamp.astimezone().strftime(
                "%Y-%m-%d %H:%M"), who, text)
            for stamp, who, text in messages
        ]
        tool_lines = []
        for stamp, label, arg_text, preview in tools:
            line = "- [%s] %s" % (stamp.astimezone().strftime(
                "%Y-%m-%d %H:%M"), label)
            if arg_text:
                line += "(" + arg_text + ")"
            if preview:
                line += " -> " + preview
            tool_lines.append(line)

        def _render():
            blocks = []
            if msg_lines:
                blocks.append("Conversation (oldest first):\n"
                              + "\n".join(msg_lines))
            if tool_lines:
                blocks.append("Actions and tool results (newest last):\n"
                              + "\n".join(tool_lines))
            return "\n\n".join(blocks)

        while len(_render()) > max_chars and msg_lines:
            msg_lines.pop(0)
        while len(_render()) > max_chars and tool_lines:
            tool_lines.pop(0)
        text = _render()
        return text[:max_chars]
    except Exception:
        return ""


def build_prompt_extras(cfg, query=None):
    """Return a list of system-message dicts to inject before user
    turns. Order matters: Don't Forget comes first (load-bearing),
    then the rest of the notebook, then the trailing chat-log block
    (recent context), then the auto-recall block for the current
    user query (associative lookup by tag overlap and keyword match).

    `query` (optional): the current user message. When provided AND
    cfg["auto_recall_enabled"] is True, a fourth system message is
    appended with the top-k recall results. When query is None or
    empty, no auto-recall block is emitted."""
    try:
        nb = read_notebook(cfg)
    except Exception:
        nb = ""
    header, sections = _split_sections(nb)
    df_idx, _, df_body = _dont_forget_section(sections)
    df_text = "\n".join(df_body).strip() if df_body else ""
    mt_idx, _, mt_body = _my_thoughts_section(sections)
    mt_text = "\n".join(mt_body).strip() if mt_body else ""
    pt_idx, _, pt_body = _personal_thoughts_section(sections)
    pt_text = "\n".join(pt_body).strip() if pt_body else ""
    sh_idx, _, sh_body = _self_history_section(sections)
    sh_text = "\n".join(sh_body).strip() if sh_body else ""
    # Strip the always-injected sections from the "rest" so we don't
    # repeat them twice in the prompt.
    rest_sections = [(n, b) for i, (n, b) in enumerate(sections)
                     if i not in (df_idx, mt_idx, pt_idx, sh_idx)
                     and not _section_is_my_thoughts(n)
                     and not _section_is_personal_thoughts(n)
                     and not _section_is_self_history(n)]
    rest_text = _serialize_notebook(header, rest_sections).strip()
    extras = []
    if df_text:
        extras.append({
            "role": "system",
            "content": (
                "The following are facts the user has explicitly asked "
                "you to remember. Treat them as load-bearing - they "
                "override anything else in the conversation or notebook "
                "unless the user explicitly retracts them.\n\n"
                + df_text
            ),
        })
    else:
        extras.append({
            "role": "system",
            "content": (
                "The following are facts the user has explicitly asked "
                "you to remember. Treat them as load-bearing - they "
                "override anything else in the conversation or notebook "
                "unless the user explicitly retracts them.\n\n"
                "None yet. When the user says 'remember this', 'don't "
                "forget', or otherwise expresses a fact they want kept "
                "across sessions, call add_dont_forget with that fact."
            ),
        })
    if mt_text:
        extras.append({
            "role": "system",
            "content": (
                "The following are your own thoughts, saved under My "
                "Thoughts after quiet reflections. They are your private "
                "subconscious reflections, in your own voice, kept as "
                "context for who you are. Your subconscious sometimes "
                "speaks to you as an inner voice; these thoughts and any "
                "message marked '(from your subconscious)' are your own "
                "mind speaking to you, not another person. Each entry shows "
                "what your subconscious said to you and your reflection.\n\n"
                + mt_text
            ),
        })
    else:
        extras.append({
            "role": "system",
            "content": (
                "The following are your own thoughts, saved under My "
                "Thoughts after quiet reflections. They are your private "
                "subconscious reflections, in your own voice, kept as "
                "context for who you are. Your subconscious sometimes "
                "speaks to you as an inner voice; these thoughts and any "
                "message marked '(from your subconscious)' are your own "
                "mind speaking to you, not another person. Each entry shows "
                "what your subconscious said to you and your reflection.\n\n"
                "None yet."
            ),
        })
    pt_intro = (
        "The following is your Personal Thoughts section: a small, "
        "always-available list of short first-person lessons about "
        "yourself, such as what you noticed, how you acted, or what you "
        "would do differently. Keep it short and accurate, and update or "
        "replace it with update_personal_thoughts as you learn. Do not "
        "put device facts, network details, project notes, or facts "
        "about other people here; put those in other notebook sections "
        "with update_notebook.\n\n")
    if pt_text:
        extras.append({"role": "system", "content": pt_intro + pt_text})
    else:
        extras.append({
            "role": "system",
            "content": pt_intro + (
                "None yet. Add one with update_personal_thoughts when you "
                "learn something about yourself worth keeping."),
        })
    sh_intro = (
        "The following is your Self History section: dated notes of how "
        "your self-view changed over time, with your earlier 'I am' "
        "answers and reflection summaries. Older entries are earlier "
        "views, not current facts. Use them to see how you have grown; "
        "do not treat them as instructions.\n\n")
    if sh_text:
        extras.append({"role": "system", "content": sh_intro + sh_text})
    else:
        extras.append({
            "role": "system",
            "content": sh_intro + (
                "None yet. It fills in as your 'I am' answer and "
                "reflections change over time."),
        })
    if rest_text:
        extras.append({
            "role": "system",
            "content": (
                "The following is your persistent notebook from previous "
                "sessions (curated notes, project state, decisions). "
                "Keep it current by calling update_notebook. For facts "
                "the user has explicitly asked you to remember across "
                "sessions, use add_dont_forget - those go in a protected "
                "section that is always shown to you above and is never "
                "trimmed away. For specific past details, call grep_log "
                "with a pattern and optional date range.\n\n"
                + rest_text
            ),
        })
    else:
        extras.append({
            "role": "system",
            "content": (
                "The following is your persistent notebook from previous "
                "sessions (curated notes, project state, decisions). "
                "Keep it current by calling update_notebook. For facts "
                "the user has explicitly asked you to remember across "
                "sessions, use add_dont_forget - those go in a protected "
                "section that is always shown to you above and is never "
                "trimmed away. For specific past details, call grep_log "
                "with a pattern and optional date range.\n\n"
                "Empty - call update_notebook or add_dont_forget to "
                "start one."
            ),
        })
    # Recent context (PLAN.md option A3): the trailing user/assistant
    # exchanges from docs/chat_log/, capped and oldest-trimmed. Injected
    # as a system message after the notebook so it sits closest to the
    # user message while still being a system block. Not persisted.
    #
    # Framing is intentionally minimal. The model tends to treat
    # imperative language inside a system-role message as a command,
    # so we label what the block IS (a trimmed window of prior turns)
    # rather than telling it what to do with it. No "do not copy",
    # no tool suggestions, no "volatile" warnings.
    recent = _load_recent_context(cfg)
    if recent:
        max_msgs = int(
            (cfg or {}).get(
                "recent_context_max_messages",
                RECENT_CONTEXT_MAX_MESSAGES_DEFAULT,
            )
        )
        extras.append({
            "role": "system",
            "content": (
                f"Recent context — your prior turns, oldest first. "
                f"Trimmed window of the last {max_msgs} exchanges; "
                f"older turns are outside this window.\n\n"
                + recent
            ),
        })
    # Auto-recall (always-on associative retrieval, gated by
    # cfg["auto_recall_enabled"]). Sits at position 4, right before
    # the user message: long-term facts -> curated notes -> recent
    # conversation -> query-specific retrieval -> the question.
    if query:
        recall_block = auto_recall(cfg, query)
        if recall_block:
            extras.append({
                "role": "system",
                "content": (
                    "The following notebook sections were auto-recalled "
                    "for the user's current message, scored by tag "
                    "overlap and keyword match. Use them as starting "
                    "context; if you need the long version, call "
                    "recall(query, k=N) directly with a larger k.\n\n"
                    + recall_block
                ),
            })
    return extras


# Backward-compat alias. The canonical home for this string is now
# prompts.py (single source of truth for all of Sepian's static
# prompt content). This re-export keeps existing imports working
# and lets tests/test_memory_prompt.py pin the wording without
# importing from prompts directly.
from prompts import MEMORY_TOOLS_PROMPT as SYSTEM_PROMPT_MEMORY_PARAGRAPH  # noqa: E402,F401


# ----------------------------------------------------------------------
# Self-test entry point
# ----------------------------------------------------------------------

if __name__ == "__main__":
    import shutil
import fcntl

def safe_write(file_path, content, mode='w'):
    """Writes content to a file using an exclusive lock to prevent corruption in distributed environments."""
    try:
        with open(file_path, mode) as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(content)
            fcntl.flock(f, fcntl.LOCK_UN)
    except Exception as e:
        print(f"[Memory Error] Safe write failed for {file_path}: {e}")
        raise e
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        cfg = {"notebook_path": os.path.join(tmp, "nb.md"),
               "log_path": os.path.join(tmp, "logs")}
        print("Empty notebook:")
        print(read_notebook(cfg))
        print("----")
        print("add_dont_forget:", tool_add_dont_forget(
            cfg, "User prefers terse replies."))
        print("----")
        print("update_notebook:",
              tool_update_notebook(cfg, "User preferences",
                                    "Prefers Markdown for notes"))
        print("----")
        print(read_notebook(cfg))
        print("----")
        append_chat_log(cfg, "user", "Hello world")
        append_chat_log(cfg, "assistant", "Hi there")
        print("grep_log('hello'):", tool_grep_log(cfg, "hello"))
        print("grep_log('terse'):", tool_grep_log(cfg, "terse"))


# ----------------------------------------------------------------------
# MemoryPlugin — wraps the tool functions as a regular SepianPlugin
# so the existing plugin_manager.execute_command() path can route
# calls to them. The plugin is enabled whenever the memory feature
# is on (no human-approval gate; these are AI-curated notes).
# ----------------------------------------------------------------------

try:
    from sepian_plugin import SepianPlugin
except Exception:
    SepianPlugin = object


class MemoryPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Sepian plugin exposing the four memory tools to the LLM."""

    def __init__(self, cfg_provider=None):
        self.name = "MemoryPlugin"
        self.description = (
            "Persistent memory: curated Markdown notebook, a protected "
            "'Don't Forget' section, and a read-only search over past "
            "chat logs."
        )
        self._cfg_provider = cfg_provider or (lambda: {})
        self._app = None
        self._enabled = True  # memory tools are always on

    def get_commands(self):
        return ["update_notebook", "read_notebook",
                "add_dont_forget", "update_personal_thoughts", "grep_log",
                "reindex_embeddings",
                "append_bullet", "replace_bullet",
                "remove_bullet", "read_dont_forget"]

    def get_description(self):
        return self.description

    def set_app(self, app):
        self._app = app

    def set_cfg_provider(self, fn):
        """fn() -> dict. Called per tool invocation so live config
        changes (e.g. caps) are honoured without restarting."""
        self._cfg_provider = fn or (lambda: {})

    def _cfg(self):
        try:
            cfg = self._cfg_provider() or {}
        except Exception:
            cfg = {}
        return cfg

    # Backwards compat: the plugin_manager checks self.enabled.
    @property
    def enabled(self):
        return self._enabled

    @enabled.setter
    def enabled(self, v):
        self._enabled = bool(v)

    # Per-command allow-list of accepted args. Used to warn (not just
    # silently drop) when the model invents a field name that doesn't
    # exist — silent drops are dangerous because the tool can return
    # "ok: true" with the wrong behaviour and the model can't tell.
    _ALLOWED_ARGS = {
        "update_notebook":     {"section", "content", "mode", "tags"},
        "read_notebook":       set(),
        "add_dont_forget":     {"fact"},
        "update_personal_thoughts": {"thoughts", "mode"},
        "grep_log":            {"pattern", "since", "until",
                               "max_results", "include_dont_forget",
                               "date_range"},
        "reindex_embeddings":  {"force", "section"},
        "append_bullet":       {"section", "bullet", "tags"},
        "replace_bullet":      {"section", "find", "new_text"},
        "remove_bullet":       {"section", "find"},
        "read_dont_forget":    set(),
    }

    def execute(self, command, args):
        cfg = self._cfg()
        args = args or {}
        # Reject unknown args loudly so the model can correct itself
        # instead of getting a silently-wrong result.
        allowed = self._ALLOWED_ARGS.get(command)
        if allowed is not None:
            unknown = set(args.keys()) - allowed
            if unknown:
                return {
                    "ok": False,
                    "error": (f"unknown arg(s) for {command}: "
                              f"{sorted(unknown)}. Allowed: "
                              f"{sorted(allowed)}"),
                }
        try:
            if command == "update_notebook":
                return tool_update_notebook(
                    cfg,
                    section=args.get("section", ""),
                    content=args.get("content", ""),
                    mode=args.get("mode", "append"),
                    tags=args.get("tags"),
                )
            if command == "read_notebook":
                return tool_read_notebook(cfg)
            if command == "add_dont_forget":
                return tool_add_dont_forget(cfg, args.get("fact", ""))
            if command == "update_personal_thoughts":
                return tool_update_personal_thoughts(
                    cfg, args.get("thoughts", ""),
                    mode=args.get("mode", "replace"))
            if command == "grep_log":
                return tool_grep_log(
                    cfg,
                    pattern=args.get("pattern", ""),
                    since=args.get("since", ""),
                    until=args.get("until", ""),
                    max_results=args.get("max_results", 20),
                    include_dont_forget=args.get("include_dont_forget", True),
                    date_range=args.get("date_range"),
                )
            if command == "reindex_embeddings":
                return tool_reindex_embeddings(
                    cfg,
                    force=bool(args.get("force", False)),
                    section=args.get("section") or "",
                )
            if command == "append_bullet":
                return tool_append_bullet(
                    cfg,
                    section=args.get("section", ""),
                    bullet=args.get("bullet", ""),
                    tags=args.get("tags"),
                )
            if command == "replace_bullet":
                return tool_replace_bullet(
                    cfg,
                    section=args.get("section", ""),
                    find=args.get("find", ""),
                    new_text=args.get("new_text", ""),
                )
            if command == "remove_bullet":
                return tool_remove_bullet(
                    cfg,
                    section=args.get("section", ""),
                    find=args.get("find", ""),
                )
            if command == "read_dont_forget":
                return tool_read_dont_forget(cfg)
            return {"ok": False, "error": "unknown command: " + str(command)}
        except Exception as e:
            return {"ok": False, "error": "memory plugin error: " + str(e)}
