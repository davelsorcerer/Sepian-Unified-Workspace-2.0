"""Wall-clock labels shared by the chat views and the LLM context."""

import re
import time
from datetime import datetime

_MISSING = object()

_TIMESTAMP_PREFIX_RE = re.compile(
    r"^\s*\[\s*(?:"
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    r"\s+\d{1,2},\s+\d{4}\s+\d{1,2}:\d{2}\s*(?:AM|PM)"
    r")\s*\]\s*",
    re.IGNORECASE,
)


def context_note(ts=_MISSING):
    """Return one private current-time note for the model's system prompt.

    Do not put this on individual messages: repeated timestamp prefixes are
    what the model copied into replies. A single system-level note provides
    the clock context without teaching a format to imitate.
    """
    dt = _local_datetime(ts)
    if dt is None:
        return ""
    return (
        "\n\nPRIVATE CURRENT-TIME CONTEXT: "
        f"{dt.isoformat(timespec='seconds')} ({dt.strftime('%A')}). "
        "Use this only to understand the current date, time, and elapsed "
        "time. Never quote or restate this block, its timestamp, its date, "
        "or its clock time in your reply unless David explicitly asks what "
        "time or date it is."
    )


def strip_leading_timestamp(text):
    """Remove a timestamp prefix from model-visible text.

    The chat UI keeps its own timestamps, but models were copying the
    bracketed metadata into their replies (and TTS then spoke it aloud).
    Only a leading stamp is removed, so a time mentioned inside a real
    answer is left alone.
    """
    if not isinstance(text, str) or not text:
        return text
    return _TIMESTAMP_PREFIX_RE.sub("", text, count=1)


def now():
    """Return the current epoch timestamp."""
    return time.time()


def _local_datetime(ts=_MISSING):
    try:
        value = now() if ts is _MISSING else float(ts)
        return datetime.fromtimestamp(value).astimezone()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def format_display(ts=_MISSING):
    """Return a short local label for a chat bubble, e.g. Nov 12, 2026 2:05 PM."""
    dt = _local_datetime(ts)
    if dt is None:
        return ""
    hour = dt.strftime("%I").lstrip("0") or "0"
    return f"{dt.strftime('%b')} {dt.day}, {dt.year} {hour}:{dt:%M %p}"


def format_context(ts=_MISSING):
    """Return an unambiguous local ISO-8601 stamp for Adam's context."""
    dt = _local_datetime(ts)
    if dt is None:
        return ""
    return dt.isoformat(timespec="seconds")


def stamp_message(message, ts=None):
    """Give one message a persistent timestamp without replacing an existing one."""
    if isinstance(message, dict) and not message.get("ts"):
        message["ts"] = now() if ts is None else ts
    return message
