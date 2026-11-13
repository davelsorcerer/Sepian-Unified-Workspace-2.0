#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Durable journal for ambient speech Adam heard but did not answer.

The Conversation Supervisor deliberately keeps only a rolling in-memory
map.  That is enough for the current conversation, but it means an ignored
side conversation is gone after a restart.  A dream replay needs a durable
record that is separate from the normal chat log: these turns were *not*
part of Adam's conversation and must not be picked up by ordinary recall.

Each rejected ambient turn is appended as one JSON object on its own line
under ``docs/ambient_journal/ambient-YYYY-MM-DD.jsonl``.  The filename uses
the local day, while ``ts`` is UTC.  Dreamed entries are marked separately
in ``dreamed.jsonl`` so the original journal stays append-only; the dream
text itself is stored in ``dreams.jsonl``.  Neither is read by ordinary
chat recall.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_DIR = str(Path(__file__).resolve().parent / "docs" / "ambient_journal")
DEFAULT_RETENTION_DAYS = 30
MAX_RETENTION_DAYS = 3650
MAX_TEXT = 400
MAX_SPEAKER = 80
MAX_FIELD = 240
MAX_DREAM_TEXT = 8000
MAX_REFLECTION_TEXT = 5000
MAX_IMAGE_PATH = 600
MAX_DREAM_ENTRIES = 50
# A bounded read for live context (the Supervisor), not an unbounded dump.
MAX_CONTEXT_ENTRIES = 80
DREAMED_FILE = "dreamed.jsonl"
DREAMS_FILE = "dreams.jsonl"

_LOCK = threading.Lock()
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _one_line(value: Any, limit: int) -> str:
    """Flatten untrusted speech so it cannot add journal structure."""
    return " ".join(str(value or "").split())[:int(limit)]


def enabled(cfg: Optional[Dict[str, Any]]) -> bool:
    """Whether the journal is enabled for this configuration."""
    return bool((cfg or {}).get("ambient_journal_enabled", True))


def journal_dir(cfg: Optional[Dict[str, Any]]) -> Path:
    """Return the configured journal directory (default under docs/)."""
    raw = (cfg or {}).get("ambient_journal_dir") or DEFAULT_DIR
    return Path(str(raw)).expanduser()


def journal_path(cfg: Optional[Dict[str, Any]],
                 day: Optional[str] = None) -> Path:
    """Return the journal file for *day*, defaulting to the local today."""
    if day is None:
        day = datetime.now().astimezone().strftime("%Y-%m-%d")
    day = str(day)
    if not _DAY_RE.match(day):
        raise ValueError("journal day must be YYYY-MM-DD")
    return journal_dir(cfg) / f"ambient-{day}.jsonl"


def retention_days(cfg: Optional[Dict[str, Any]]) -> int:
    """Return the configured retention, bounded to 0..3650 days.

    Zero means "keep everything".  The bound keeps a hand-edited config
    from turning into an accidental negative (delete today) or an absurd
    number when it is shown in a spinbox.
    """
    raw = (cfg or {}).get("ambient_journal_retention_days",
                          DEFAULT_RETENTION_DAYS)
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        value = DEFAULT_RETENTION_DAYS
    return max(0, min(MAX_RETENTION_DAYS, value))


def _day_for_path(path: Path) -> Optional[str]:
    """Return the YYYY-MM-DD day encoded in a journal filename."""
    name = path.name
    if not name.startswith("ambient-") or not name.endswith(".jsonl"):
        return None
    day = name[len("ambient-"):-len(".jsonl")]
    return day if _DAY_RE.match(day) else None


def entry_key(entry: Dict[str, Any]) -> str:
    """Return a stable key for one journal entry.

    The key is a hash rather than a new field in the append-only journal,
    so existing entries and hand-written files can be marked without
    rewriting them.
    """
    try:
        raw = json.dumps(entry, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    except Exception:
        raw = str(entry)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def dreamed_path(cfg: Optional[Dict[str, Any]]) -> Path:
    """Return the marker file shared by every journal day."""
    return journal_dir(cfg) / DREAMED_FILE


def dream_path(cfg: Optional[Dict[str, Any]]) -> Path:
    """Return the separate store for dream text."""
    return journal_dir(cfg) / DREAMS_FILE


def _dreamed_keys_unlocked(path: Path) -> set:
    """Read marker keys while the caller holds ``_LOCK``."""
    keys = set()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if isinstance(item, dict):
                    key = item.get("key")
                else:
                    key = item
                if isinstance(key, str) and 0 < len(key) <= 128:
                    keys.add(key)
    except Exception:
        pass
    return keys


def dreamed_keys(cfg: Optional[Dict[str, Any]]) -> set:
    """Return the keys of entries already replayed in a dream."""
    with _LOCK:
        return _dreamed_keys_unlocked(dreamed_path(cfg))

def journal_files(cfg: Optional[Dict[str, Any]]) -> List[Path]:
    """Return every valid day file in chronological order."""
    directory = journal_dir(cfg)
    try:
        paths = list(directory.glob("ambient-*.jsonl"))
    except Exception:
        return []
    valid = [(day, path) for path in paths
             for day in [_day_for_path(path)] if day is not None]
    valid.sort(key=lambda item: item[0])
    return [path for _, path in valid]


def _count_file(path: Path, skipped: Optional[set] = None) -> int:
    """Count structurally valid entries in one journal file."""
    total = 0
    try:
        with _LOCK:
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if (isinstance(item, dict)
                            and _one_line(item.get("text"), MAX_TEXT)
                            and (skipped is None
                                 or entry_key(item) not in skipped)):
                        total += 1
    except Exception:
        pass
    return total


def pending_count(cfg: Optional[Dict[str, Any]]) -> int:
    """How many ignored ambient turns are waiting to be dreamed."""
    skipped = dreamed_keys(cfg)
    return sum(_count_file(path, skipped) for path in journal_files(cfg))


def pending_entries(cfg: Optional[Dict[str, Any]],
                    max_entries: int = MAX_DREAM_ENTRIES) -> List[Dict[str, Any]]:
    """Return the most recent entries that have not been dreamed yet."""
    files = journal_files(cfg)
    entries: List[Dict[str, Any]] = []
    with _LOCK:
        skipped = _dreamed_keys_unlocked(dreamed_path(cfg))
        for path in files:
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except (TypeError, ValueError):
                            continue
                        if (isinstance(item, dict)
                                and _one_line(item.get("text"), MAX_TEXT)
                                and entry_key(item) not in skipped):
                            entries.append(item)
            except Exception:
                continue
    try:
        limit = max(1, int(max_entries))
    except (TypeError, ValueError):
        limit = MAX_DREAM_ENTRIES
    return entries[-limit:]


def recent_entries(cfg: Optional[Dict[str, Any]],
                   max_entries: int = MAX_CONTEXT_ENTRIES
                   ) -> List[Dict[str, Any]]:
    """Return the most recent retained side-conversation entries.

    Unlike :func:`pending_entries`, this includes entries already replayed
    in a dream.  The Supervisor needs the whole recent side-conversation
    map to judge context; dreams must not erase the context that made a
    later turn relevant.  This is read-only: it never marks or mutates a
    journal entry.  The result is bounded so a long retention window cannot
    grow every prompt without limit.
    """
    if not enabled(cfg):
        return []
    entries: List[Dict[str, Any]] = []
    with _LOCK:
        for path in journal_files(cfg):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except (TypeError, ValueError):
                            continue
                        if (isinstance(item, dict)
                                and _one_line(item.get("text"), MAX_TEXT)):
                            entries.append(item)
            except Exception:
                continue
    try:
        limit = max(1, int(max_entries))
    except (TypeError, ValueError):
        limit = MAX_CONTEXT_ENTRIES
    return entries[-limit:]


def status(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Small, JSON-safe summary for the status view."""
    files = journal_files(cfg)
    days = [_day_for_path(path) for path in files]
    days = [day for day in days if day is not None]
    skipped = dreamed_keys(cfg)
    waiting = sum(_count_file(path, skipped) for path in files)
    return {
        "ok": True,
        "enabled": enabled(cfg),
        "pending": waiting,
        "waiting": waiting,
        "days": len(files),
        "oldest": days[0] if days else None,
        "newest": days[-1] if days else None,
        "retention_days": retention_days(cfg),
        "journal_dir": str(journal_dir(cfg)),
    }


def prune(cfg: Optional[Dict[str, Any]],
          now: Optional[datetime] = None) -> Dict[str, Any]:
    """Delete journal day files older than the configured retention.

    Files for today are never selected, even when retention is zero (zero
    means keep everything).  A failure to remove one file is reported but
    does not stop the other files from being cleaned up.
    """
    days = retention_days(cfg)
    files = journal_files(cfg)
    result: Dict[str, Any] = {
        "ok": True,
        "retention_days": days,
        "deleted": [],
        "deleted_days": [],
        "removed": 0,
        "kept": len(files),
    }
    if days <= 0:
        return result
    today = now.date() if isinstance(now, datetime) else (
        now if isinstance(now, date) else datetime.now().astimezone().date())
    cutoff = today - timedelta(days=days)
    deleted: List[str] = []
    deleted_days: List[str] = []
    errors: List[str] = []
    for path in files:
        day = _day_for_path(path)
        try:
            file_day = date.fromisoformat(day) if day else None
        except ValueError:
            file_day = None
        if file_day is None or file_day >= cutoff:
            continue
        try:
            path.unlink()
            deleted.append(str(path))
            deleted_days.append(day)
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
    result["deleted"] = deleted
    result["deleted_days"] = deleted_days
    result["removed"] = len(deleted)
    result["kept"] = len(files) - len(deleted)
    if errors:
        result["ok"] = False
        result["error"] = "; ".join(errors)
    return result


def _decision_snapshot(decision: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Keep the small, useful part of the Supervisor's verdict."""
    data = decision if isinstance(decision, dict) else {}
    out: Dict[str, Any] = {"respond": False}
    likelihood = data.get("likelihood")
    if likelihood is not None:
        try:
            out["likelihood"] = max(0.0, min(1.0, float(likelihood)))
        except (TypeError, ValueError):
            pass
    for key in ("addressed_to", "topic", "clue", "reason"):
        value = _one_line(data.get(key) or "", MAX_FIELD)
        if value:
            out[key] = value
    return out


def append_unanswered(cfg: Optional[Dict[str, Any]], *, text: Any,
                      speaker: Any = "", source: Any = "voice-ambient",
                      decision: Optional[Dict[str, Any]] = None,
                      when: Optional[datetime] = None) -> Optional[str]:
    """Append one ignored ambient turn; return the journal path or None.

    This is intentionally best-effort: a full disk or unwritable docs
    directory must never break the voice loop or make Adam answer a turn
    the Supervisor rejected.
    """
    if not enabled(cfg):
        return None
    body = _one_line(text, MAX_TEXT)
    if not body:
        return None

    now = when or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.astimezone()
    local = now.astimezone()
    day = local.strftime("%Y-%m-%d")
    entry = {
        "ts": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "day": day,
        "speaker": _one_line(speaker, MAX_SPEAKER) or "unknown",
        "source": _one_line(source, 40) or "voice-ambient",
        "text": body,
        "decision": _decision_snapshot(decision),
    }

    try:
        path = journal_path(cfg, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _LOCK:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                         0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line)
        return str(path)
    except Exception:
        return None


def read_day(cfg: Optional[Dict[str, Any]], day: Optional[str] = None,
             max_entries: int = 500) -> List[Dict[str, Any]]:
    """Read one day's ignored ambient turns in chronological order.

    Invalid or partially written lines are skipped.  ``max_entries`` keeps
    the most recent records, which is what a dream replay wants when a day
    is unusually noisy.
    """
    try:
        path = journal_path(cfg, day)
        if not path.exists():
            return []
        entries: List[Dict[str, Any]] = []
        with _LOCK:
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(item, dict) and _one_line(
                            item.get("text"), MAX_TEXT):
                        entries.append(item)
        try:
            limit = max(1, int(max_entries))
        except (TypeError, ValueError):
            limit = 500
        return entries[-limit:]
    except Exception:
        return []


def mark_dreamed(cfg: Optional[Dict[str, Any]],
                 entries: List[Dict[str, Any]]) -> int:
    """Mark entries as dreamed and return how many new marks were added.

    The caller must only call this after the dream was generated and saved.
    A marker write failure leaves the entries pending, so a later replay can
    retry without silently losing them.
    """
    if not isinstance(entries, (list, tuple)):
        return 0
    path = dreamed_path(cfg)
    new_keys: List[str] = []
    with _LOCK:
        existing = _dreamed_keys_unlocked(path)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if not _one_line(entry.get("text"), MAX_TEXT):
                continue
            key = entry_key(entry)
            if key in existing or key in new_keys:
                continue
            new_keys.append(key)
        if not new_keys:
            return 0
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                         0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                stamp = datetime.now(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")
                for key in new_keys:
                    handle.write(json.dumps({
                        "key": key,
                        "ts": stamp,
                    }) + "\n")
        except Exception:
            return 0
    return len(new_keys)


def _dream_image_meta(image: Any) -> Dict[str, Any]:
    """Keep only JSON-safe image details supplied by the image plugin."""
    if not isinstance(image, dict):
        return {}
    out: Dict[str, Any] = {}
    for key, limit in (("path", MAX_IMAGE_PATH),
                       ("image_path", MAX_IMAGE_PATH),
                       ("prompt", 1000),
                       ("provider", 80),
                       ("model", 120),
                       ("caption", 500)):
        value = _one_line(image.get(key), limit)
        if value:
            out[key] = value
    for key in ("width", "height", "seed"):
        try:
            out[key] = int(image.get(key))
        except (TypeError, ValueError):
            pass
    return out


def _dream_notebook_meta(result: Any) -> Dict[str, Any]:
    """Keep the notebook result small and useful in the dream record."""
    if not isinstance(result, dict):
        return {}
    out: Dict[str, Any] = {}
    if "ok" in result:
        out["ok"] = bool(result.get("ok"))
    for key in ("section", "error", "message"):
        value = _one_line(result.get(key), 600)
        if value:
            out[key] = value
    return out


def append_dream(cfg: Optional[Dict[str, Any]], text: Any, *,
                 entry_count: int = 0, image: Any = None,
                 reflection: Any = "", notebook: Any = None,
                 when: Optional[datetime] = None) -> Optional[str]:
    """Store one complete dream separately from chat and ambient entries.

    `image` is the image plugin's result dict, `reflection` is the model's
    reflection on that image, and `notebook` records whether the notebook
    write succeeded. Existing callers that only pass dream text remain
    valid.
    """
    body = _one_line(text, MAX_DREAM_TEXT)
    if not body:
        return None
    now = when or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.astimezone()
    record = {
        "ts": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "text": body,
        "entries": max(0, int(entry_count or 0)),
    }
    reflection_text = _one_line(reflection, MAX_REFLECTION_TEXT)
    if reflection_text:
        record["reflection"] = reflection_text
    image_meta = _dream_image_meta(image)
    if image_meta:
        record["image"] = image_meta
    notebook_meta = _dream_notebook_meta(notebook)
    if notebook_meta:
        record["notebook"] = notebook_meta
    try:
        path = dream_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with _LOCK:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                         0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line)
        return str(path)
    except Exception:
        return None


def read_dreams(cfg: Optional[Dict[str, Any]],
                max_entries: int = 20) -> List[Dict[str, Any]]:
    """Read stored dreams in chronological order."""
    try:
        path = dream_path(cfg)
        if not path.exists():
            return []
        entries: List[Dict[str, Any]] = []
        with _LOCK:
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(item, dict) and _one_line(
                            item.get("text"), MAX_DREAM_TEXT):
                        entries.append(item)
        try:
            limit = max(1, int(max_entries))
        except (TypeError, ValueError):
            limit = 20
        return entries[-limit:]
    except Exception:
        return []


def last_dream(cfg: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return the newest stored dream, if any."""
    dreams = read_dreams(cfg, max_entries=1)
    return dreams[-1] if dreams else None
