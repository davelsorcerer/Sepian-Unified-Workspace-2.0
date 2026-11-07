#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
calendar_plugin.py - Calendar and time-aware memory for Sepian.

Provides:
  * Event storage with date/time, timezone, recurrence
  * Query: today, this week, upcoming, date range
  * Integration with MemoryPlugin (notebook) for persistence
  * Integration with TimePlugin for timezone-aware operations

Commands (via plugin.execute(command, args)):
  add        -> add a calendar event
  list       -> list events (with filters: today, week, month, range)
  upcoming   -> next N events
  remove     -> remove event by ID
  edit       -> edit an existing event
  search     -> search events by keyword
  import_ical -> import from ICS file/URL (future)

Storage: events are stored in the notebook under a "## Calendar" section
as structured Markdown with frontmatter for machine parsing.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone, timedelta, date
from typing import Any, Dict, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception

try:
    from sepian_plugin import SepianPlugin
except Exception:
    SepianPlugin = object

# Try to import TimePlugin for timezone utilities
try:
    from plugins.time_plugin import TimePlugin, _resolve_tz, _iso, DEFAULT_TZ
except Exception:
    TimePlugin = None
    def _resolve_tz(name):
        if name is None or name == "":
            name = "America/New_York"
        if ZoneInfo is None:
            return None, "zoneinfo not available"
        try:
            return ZoneInfo(name), None
        except ZoneInfoNotFoundError:
            return None, f"unknown timezone: {name!r}"
    def _iso(dt):
        return dt.replace(microsecond=0).isoformat()
    DEFAULT_TZ = "America/New_York"


PLUGIN_NAME = "CalendarPlugin"

# Calendar section header in notebook
CALENDAR_SECTION_HEADER = "## Calendar"

# Event frontmatter pattern: <!-- cal: {"id": "...", "start": "...", ...} -->
CAL_EVENT_RE = re.compile(
    r"<!--\s*cal:\s*(\{.*?\})\s*-->",
    re.DOTALL
)

# Recurrence rules (simplified RRULE subset)
RECUR_FREQ = {"daily", "weekly", "monthly", "yearly"}


# --------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------- #

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_local(tz_name: Optional[str] = None) -> datetime:
    tz, _ = _resolve_tz(tz_name)
    return datetime.now(tz=tz)


def _parse_dt(s: str, tz_name: Optional[str] = None) -> Tuple[Optional[datetime], Optional[str]]:
    """Parse a datetime string. Returns (dt, error)."""
    tz, err = _resolve_tz(tz_name)
    if err:
        return None, err
    s = s.strip()
    # Try ISO format first
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc), None
    except ValueError:
        pass
    # Try common formats
    formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y",
        "%B %d, %Y %H:%M",
        "%B %d, %Y",
        "%b %d, %Y %H:%M",
        "%b %d, %Y",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
            return dt.astimezone(timezone.utc), None
        except ValueError:
            continue
    return None, f"could not parse datetime: {s!r}"


def _format_dt(dt: datetime, tz_name: Optional[str] = None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Format datetime in target timezone."""
    tz, _ = _resolve_tz(tz_name)
    local = dt.astimezone(tz)
    return local.strftime(fmt)


def _event_to_markdown(event: Dict[str, Any]) -> str:
    """Serialize event to markdown with frontmatter comment."""
    # Store minimal data in frontmatter for parsing
    frontmatter = {
        "id": event.get("id"),
        "title": event.get("title"),
        "start": event.get("start"),  # ISO UTC
        "end": event.get("end"),      # ISO UTC
        "tz": event.get("tz", DEFAULT_TZ),
        "all_day": event.get("all_day", False),
        "recur": event.get("recur"),  # e.g. "weekly", "monthly"
        "recur_until": event.get("recur_until"),
        "location": event.get("location"),
        "description": event.get("description"),
        "tags": event.get("tags", []),
        "created": event.get("created", _iso(_now_utc())),
    }
    # Remove None values
    frontmatter = {k: v for k, v in frontmatter.items() if v is not None}
    
    fm_json = json.dumps(frontmatter, separators=(",", ":"))
    lines = [f"<!-- cal: {fm_json} -->"]
    
    # Human-readable summary
    tz = frontmatter.get("tz", DEFAULT_TZ)
    start_dt = datetime.fromisoformat(frontmatter["start"].replace("Z", "+00:00"))
    end_dt = datetime.fromisoformat(frontmatter["end"].replace("Z", "+00:00")) if frontmatter.get("end") else None
    
    if frontmatter.get("all_day"):
        start_str = _format_dt(start_dt, tz, "%Y-%m-%d")
        lines.append(f"- **{frontmatter['title']}** — {start_str} (all day)")
    else:
        start_str = _format_dt(start_dt, tz, "%Y-%m-%d %H:%M")
        if end_dt:
            end_str = _format_dt(end_dt, tz, "%H:%M")
            lines.append(f"- **{frontmatter['title']}** — {start_str}–{end_str} {tz}")
        else:
            lines.append(f"- **{frontmatter['title']}** — {start_str} {tz}")
    
    if frontmatter.get("location"):
        lines.append(f"  📍 {frontmatter['location']}")
    if frontmatter.get("description"):
        lines.append(f"  {frontmatter['description']}")
    if frontmatter.get("recur"):
        until = frontmatter.get("recur_until")
        until_str = f" until {until}" if until else ""
        lines.append(f"  🔁 Recurs: {frontmatter['recur']}{until_str}")
    if frontmatter.get("tags"):
        lines.append(f"  🏷️ {', '.join(frontmatter['tags'])}")
    
    return "\n".join(lines)


def _parse_calendar_section(text: str) -> List[Dict[str, Any]]:
    """Extract all events from a Calendar section."""
    events = []
    # Find the Calendar section
    lines = text.splitlines()
    in_calendar = False
    current_event_lines = []
    
    for line in lines:
        if line.strip() == CALENDAR_SECTION_HEADER:
            in_calendar = True
            continue
        if in_calendar and line.startswith("## "):
            # Next section
            break
        if in_calendar:
            current_event_lines.append(line)
    
    # Parse events from the collected lines
    section_text = "\n".join(current_event_lines)
    for match in CAL_EVENT_RE.finditer(section_text):
        try:
            fm = json.loads(match.group(1))
            # Reconstruct full event
            event = {
                "id": fm.get("id"),
                "title": fm.get("title"),
                "start": fm.get("start"),
                "end": fm.get("end"),
                "tz": fm.get("tz", DEFAULT_TZ),
                "all_day": fm.get("all_day", False),
                "recur": fm.get("recur"),
                "recur_until": fm.get("recur_until"),
                "location": fm.get("location"),
                "description": fm.get("description"),
                "tags": fm.get("tags", []),
                "created": fm.get("created"),
            }
            events.append(event)
        except json.JSONDecodeError:
            continue
    
    return events


def _expand_recurring(event: Dict[str, Any], range_start: datetime, range_end: datetime) -> List[Dict[str, Any]]:
    """Expand a recurring event into individual occurrences within a date range."""
    if not event.get("recur"):
        return [event] if _event_in_range(event, range_start, range_end) else []
    
    freq = event["recur"].lower()
    if freq not in RECUR_FREQ:
        return [event] if _event_in_range(event, range_start, range_end) else []
    
    start_dt = datetime.fromisoformat(event["start"].replace("Z", "+00:00"))
    end_dt = datetime.fromisoformat(event["end"].replace("Z", "+00:00")) if event.get("end") else None
    duration = end_dt - start_dt if end_dt else timedelta(hours=1)
    
    recur_until = None
    if event.get("recur_until"):
        try:
            recur_until = datetime.fromisoformat(event["recur_until"].replace("Z", "+00:00"))
        except ValueError:
            pass
    
    occurrences = []
    current = start_dt
    
    while current <= range_end:
        if recur_until and current > recur_until:
            break
        if current >= range_start:
            occ = event.copy()
            occ["start"] = _iso(current)
            occ["end"] = _iso(current + duration) if end_dt else None
            occ["_recurrence_instance"] = True
            occ["_instance_start"] = _iso(current)
            occurrences.append(occ)
        
        # Advance to next occurrence
        if freq == "daily":
            current += timedelta(days=1)
        elif freq == "weekly":
            current += timedelta(weeks=1)
        elif freq == "monthly":
            # Approximate: add ~30 days
            # For proper month arithmetic, would need dateutil
            current += timedelta(days=30)
        elif freq == "yearly":
            current += timedelta(days=365)
    
    return occurrences


def _event_in_range(event: Dict[str, Any], range_start: datetime, range_end: datetime) -> bool:
    """Check if event (single or recurring) falls in range."""
    start_dt = datetime.fromisoformat(event["start"].replace("Z", "+00:00"))
    end_dt = datetime.fromisoformat(event["end"].replace("Z", "+00:00")) if event.get("end") else start_dt + timedelta(hours=1)
    
    # Check if event overlaps with range
    return start_dt < range_end and end_dt > range_start


def _get_date_bounds(period: str, tz_name: Optional[str] = None) -> Tuple[datetime, datetime]:
    """Get UTC start/end for a period: today, week, month, year."""
    tz, _ = _resolve_tz(tz_name)
    now = datetime.now(tz=tz)
    
    if period == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
    elif period == "tomorrow":
        start = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
    elif period == "week":
        # Start of week (Monday)
        start = now - timedelta(days=now.weekday())
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(weeks=1)
    elif period == "month":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if start.month == 12:
            end = start.replace(year=start.year + 1, month=1)
        else:
            end = start.replace(month=start.month + 1)
    elif period == "year":
        start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        end = start.replace(year=start.year + 1)
    else:
        # Default: next 7 days
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=7)
    
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


# --------------------------------------------------------------------- #
# Plugin
# --------------------------------------------------------------------- #

class CalendarPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Calendar and time-aware memory plugin."""

    def __init__(self):
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = {}
        self._app = None
        self._memory_plugin = None  # Will be set by plugin manager

    def get_description(self) -> str:
        return ("Calendar and time-aware memory: add/list/remove events, "
                "query by date range, recurring events, integrates with notebook memory.")

    def get_commands(self) -> List[str]:
        return ["add", "list", "upcoming", "remove", "edit", "search", "today", "week", "month", "review"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "default_tz": DEFAULT_TZ,
            "default_duration_minutes": 60,
            "notebook_section": "Calendar",
        }

    def on_config_update(self):
        pass

    def set_app(self, app):
        self._app = app
        # Find MemoryPlugin for notebook access
        if app and hasattr(app, 'plugin_manager'):
            for plugin in app.plugin_manager.plugins.values():
                if plugin.name == "MemoryPlugin":
                    self._memory_plugin = plugin
                    break

    def _get_notebook(self) -> str:
        """Get notebook content via MemoryPlugin or direct file read."""
        if self._memory_plugin:
            try:
                result = self._memory_plugin.execute("read_notebook", {})
                if result.get("ok"):
                    return result.get("content", "")
            except Exception:
                pass
        # Fallback: direct read
        try:
            from pathlib import Path
            nb_path = Path("/home/davel/Sepian-Unified-Workspace/docs/notebook.md")
            if nb_path.exists():
                return nb_path.read_text(encoding="utf-8")
        except Exception:
            pass
        return ""

    def _write_notebook(self, content: str) -> bool:
        """Write notebook content via MemoryPlugin or direct file write."""
        if self._memory_plugin:
            try:
                # MemoryPlugin.update_notebook usually takes a section, 
                # but we are replacing the whole notebook here.
                # If MemoryPlugin doesn't have a full-write, we use the fallback.
                result = self._memory_plugin.execute("update_notebook", {"content": content})
                if result.get("ok"):
                    return True
            except Exception:
                pass
        
        try:
            from pathlib import Path
            # Updated to the correct workspace path
            nb_path = Path("/home/davel/Public/Clean Adam 0.91726/Sepian-Unified-Workspace-2.0/docs/notebook.md")
            nb_path.parent.mkdir(parents=True, exist_ok=True)
            nb_path.write_text(content, encoding="utf-8")
            return True
        except Exception:
            return False

    def _upsert_calendar_section(self, notebook: str, events_md: str) -> str:
        """Replace or insert the Calendar section in notebook."""
        lines = notebook.splitlines()
        header = CALENDAR_SECTION_HEADER
        
        # Find existing Calendar section - look for exact match
        start_idx = None
        for i, line in enumerate(lines):
            if line.strip() == header:
                start_idx = i
                break
        
        if start_idx is not None:
            # Find end of section - look for next top-level header (## )
            # that is NOT part of the calendar content (which starts with <!-- cal:)
            end_idx = None
            for i in range(start_idx + 1, len(lines)):
                line = lines[i]
                # Stop at next top-level section header
                if line.startswith("## ") and not line.startswith("### "):
                    # Make sure it's not a false positive from our content
                    # (calendar content lines start with - or space or <!--)
                    end_idx = i
                    break
            if end_idx is None:
                end_idx = len(lines)
            # Replace section content (keep header, replace everything after until end_idx)
            new_lines = lines[:start_idx + 1] + ["", events_md.strip(), ""] + lines[end_idx:]
        else:
            # Append new section at end
            new_lines = lines + ["", header, "", events_md.strip(), ""]
        
        return "\n".join(new_lines)

    def _get_all_events(self) -> List[Dict[str, Any]]:
        """Get all events from notebook."""
        notebook = self._get_notebook()
        return _parse_calendar_section(notebook)

    def _save_events(self, events: List[Dict[str, Any]]) -> bool:
        """Save all events to notebook."""
        events_md = "\n\n".join(_event_to_markdown(e) for e in events)
        notebook = self._get_notebook()
        new_notebook = self._upsert_calendar_section(notebook, events_md)
        return self._write_notebook(new_notebook)

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = (command or "").strip().lower()
        
        if cmd == "add":
            return self._cmd_add(args)
        if cmd == "list":
            return self._cmd_list(args)
        if cmd == "upcoming":
            return self._cmd_upcoming(args)
        if cmd == "remove":
            return self._cmd_remove(args)
        if cmd == "edit":
            return self._cmd_edit(args)
        if cmd == "search":
            return self._cmd_search(args)
        if cmd == "today":
            return self._cmd_period("today", args)
        if cmd == "week":
            return self._cmd_period("week", args)
        if cmd == "month":
            return self._cmd_period("month", args)
        if cmd == "review":
            return self._cmd_review(args)
        
        return {"ok": False, "error": f"unknown command: {command!r}"}

    # ---- Commands ----

    def _cmd_add(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Add a calendar event.
        Args:
          title (required): event title
          start (required): start datetime string
          end: end datetime string (optional, defaults to start + default_duration)
          duration_minutes: alternative to end
          tz: timezone (default from config)
          all_day: boolean
          recur: "daily" | "weekly" | "monthly" | "yearly"
          recur_until: ISO date string
          location: string
          description: string
          tags: list of strings
        """
        title = args.get("title", "").strip()
        if not title:
            return {"ok": False, "error": "title is required"}
        
        start_str = args.get("start", "").strip()
        if not start_str:
            return {"ok": False, "error": "start is required"}
        
        tz_name = args.get("tz") or self.config.get("default_tz", DEFAULT_TZ)
        
        start_dt, err = _parse_dt(start_str, tz_name)
        if err:
            return {"ok": False, "error": f"start: {err}"}
        
        # Determine end
        end_dt = None
        if args.get("end"):
            end_dt, err = _parse_dt(args["end"], tz_name)
            if err:
                return {"ok": False, "error": f"end: {err}"}
        elif args.get("duration_minutes"):
            try:
                end_dt = start_dt + timedelta(minutes=int(args["duration_minutes"]))
            except ValueError:
                return {"ok": False, "error": "invalid duration_minutes"}
        else:
            default_dur = self.config.get("default_duration_minutes", 60)
            end_dt = start_dt + timedelta(minutes=default_dur)
        
        all_day = bool(args.get("all_day", False))
        if all_day:
            # Normalize to midnight in local tz
            tz, _ = _resolve_tz(tz_name)
            local_start = start_dt.astimezone(tz)
            start_dt = local_start.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            end_dt = start_dt + timedelta(days=1)
        
        recur = args.get("recur")
        if recur and recur.lower() not in RECUR_FREQ:
            return {"ok": False, "error": f"invalid recur: must be one of {sorted(RECUR_FREQ)}"}
        
        recur_until = None
        if args.get("recur_until"):
            recur_until_dt, err = _parse_dt(args["recur_until"], tz_name)
            if err:
                return {"ok": False, "error": f"recur_until: {err}"}
            recur_until = _iso(recur_until_dt)
        
        event = {
            "id": str(uuid.uuid4())[:8],
            "title": title,
            "start": _iso(start_dt),
            "end": _iso(end_dt) if end_dt else None,
            "tz": tz_name,
            "all_day": all_day,
            "recur": recur.lower() if recur else None,
            "recur_until": recur_until,
            "location": args.get("location", "").strip() or None,
            "description": args.get("description", "").strip() or None,
            "tags": args.get("tags", []) if isinstance(args.get("tags"), list) else [],
            "created": _iso(_now_utc()),
        }
        
        events = self._get_all_events()
        events.append(event)
        
        if not self._save_events(events):
            return {"ok": False, "error": "failed to save to notebook"}
        
        return {"ok": True, "event": event, "message": f"Added event: {title}"}

    def _cmd_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """List events with filters.
        Args:
          period: "today" | "tomorrow" | "week" | "month" | "year" | "all"
          start: custom range start (ISO)
          end: custom range end (ISO)
          tz: timezone for display
          include_recurring: bool (default True)
          tags: list of tags to filter
        """
        tz_name = args.get("tz") or self.config.get("default_tz", DEFAULT_TZ)
        period = args.get("period", "week")
        include_recurring = args.get("include_recurring", True)
        tag_filter = set(args.get("tags", [])) if args.get("tags") else None
        
        # Determine range
        if args.get("start") and args.get("end"):
            range_start, err = _parse_dt(args["start"], tz_name)
            if err:
                return {"ok": False, "error": f"start: {err}"}
            range_end, err = _parse_dt(args["end"], tz_name)
            if err:
                return {"ok": False, "error": f"end: {err}"}
        else:
            range_start, range_end = _get_date_bounds(period, tz_name)
        
        events = self._get_all_events()
        results = []
        
        for event in events:
            # Tag filter
            if tag_filter and not tag_filter.intersection(event.get("tags", [])):
                continue
            
            if include_recurring and event.get("recur"):
                expanded = _expand_recurring(event, range_start, range_end)
                for occ in expanded:
                    results.append(occ)
            else:
                if _event_in_range(event, range_start, range_end):
                    results.append(event)
        
        # Sort by start time
        results.sort(key=lambda e: e.get("_instance_start") or e.get("start", ""))
        
        # Format for display
        formatted = []
        for ev in results:
            start_dt = datetime.fromisoformat(ev["start"].replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(ev["end"].replace("Z", "+00:00")) if ev.get("end") else None
            
            formatted.append({
                "id": ev.get("id"),
                "title": ev.get("title"),
                "start": _format_dt(start_dt, tz_name),
                "end": _format_dt(end_dt, tz_name) if end_dt else None,
                "all_day": ev.get("all_day", False),
                "location": ev.get("location"),
                "recur": ev.get("recur"),
                "tags": ev.get("tags", []),
                "is_recurring_instance": bool(ev.get("_recurrence_instance")),
            })
        
        return {"ok": True, "events": formatted, "count": len(formatted)}

    def _cmd_upcoming(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Get next N upcoming events."""
        tz_name = args.get("tz") or self.config.get("default_tz", DEFAULT_TZ)
        limit = int(args.get("limit", 10))
        days = int(args.get("days", 30))
        
        range_start = _now_utc()
        range_end = range_start + timedelta(days=days)
        
        events = self._get_all_events()
        results = []
        
        for event in events:
            if event.get("recur"):
                expanded = _expand_recurring(event, range_start, range_end)
                results.extend(expanded)
            else:
                if _event_in_range(event, range_start, range_end):
                    results.append(event)
        
        results.sort(key=lambda e: e.get("_instance_start") or e.get("start", ""))
        results = results[:limit]
        
        formatted = []
        for ev in results:
            start_dt = datetime.fromisoformat(ev["start"].replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(ev["end"].replace("Z", "+00:00")) if ev.get("end") else None
            
            formatted.append({
                "id": ev.get("id"),
                "title": ev.get("title"),
                "start": _format_dt(start_dt, tz_name),
                "end": _format_dt(end_dt, tz_name) if end_dt else None,
                "all_day": ev.get("all_day", False),
                "location": ev.get("location"),
                "recur": ev.get("recur"),
                "tags": ev.get("tags", []),
            })
        
        return {"ok": True, "events": formatted, "count": len(formatted)}

    def _cmd_remove(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Remove event by ID."""
        event_id = args.get("id", "").strip()
        if not event_id:
            return {"ok": False, "error": "id is required"}
        
        events = self._get_all_events()
        original_len = len(events)
        events = [e for e in events if e.get("id") != event_id]
        
        if len(events) == original_len:
            return {"ok": False, "error": f"event not found: {event_id}"}
        
        if not self._save_events(events):
            return {"ok": False, "error": "failed to save"}
        
        return {"ok": True, "message": f"Removed event {event_id}"}

    def _cmd_edit(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Edit an existing event."""
        event_id = args.get("id", "").strip()
        if not event_id:
            return {"ok": False, "error": "id is required"}
        
        events = self._get_all_events()
        event_idx = None
        for i, e in enumerate(events):
            if e.get("id") == event_id:
                event_idx = i
                break
        
        if event_idx is None:
            return {"ok": False, "error": f"event not found: {event_id}"}
        
        event = events[event_idx].copy()
        
        # Update fields
        if "title" in args:
            event["title"] = args["title"].strip()
        if "start" in args:
            tz_name = args.get("tz") or event.get("tz", DEFAULT_TZ)
            start_dt, err = _parse_dt(args["start"], tz_name)
            if err:
                return {"ok": False, "error": f"start: {err}"}
            event["start"] = _iso(start_dt)
        if "end" in args:
            tz_name = args.get("tz") or event.get("tz", DEFAULT_TZ)
            end_dt, err = _parse_dt(args["end"], tz_name)
            if err:
                return {"ok": False, "error": f"end: {err}"}
            event["end"] = _iso(end_dt)
        if "duration_minutes" in args:
            try:
                start_dt = datetime.fromisoformat(event["start"].replace("Z", "+00:00"))
                event["end"] = _iso(start_dt + timedelta(minutes=int(args["duration_minutes"])))
            except Exception:
                return {"ok": False, "error": "invalid duration_minutes"}
        if "tz" in args:
            event["tz"] = args["tz"]
        if "all_day" in args:
            event["all_day"] = bool(args["all_day"])
        if "recur" in args:
            recur = args["recur"]
            if recur and recur.lower() not in RECUR_FREQ:
                return {"ok": False, "error": f"invalid recur: {recur}"}
            event["recur"] = recur.lower() if recur else None
        if "recur_until" in args:
            tz_name = event.get("tz", DEFAULT_TZ)
            if args["recur_until"]:
                recur_until_dt, err = _parse_dt(args["recur_until"], tz_name)
                if err:
                    return {"ok": False, "error": f"recur_until: {err}"}
                event["recur_until"] = _iso(recur_until_dt)
            else:
                event["recur_until"] = None
        if "location" in args:
            event["location"] = args["location"].strip() or None
        if "description" in args:
            event["description"] = args["description"].strip() or None
        if "tags" in args:
            event["tags"] = args["tags"] if isinstance(args["tags"], list) else []
        
        events[event_idx] = event
        
        if not self._save_events(events):
            return {"ok": False, "error": "failed to save"}
        
        return {"ok": True, "event": event, "message": f"Updated event: {event['title']}"}

    def _cmd_search(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Search events by keyword in title/description/location."""
        query = args.get("query", "").strip().lower()
        if not query:
            return {"ok": False, "error": "query is required"}
        
        tz_name = args.get("tz") or self.config.get("default_tz", DEFAULT_TZ)
        events = self._get_all_events()
        
        results = []
        for event in events:
            searchable = " ".join([
                event.get("title", ""),
                event.get("description", "") or "",
                event.get("location", "") or "",
                " ".join(event.get("tags", [])),
            ]).lower()
            
            if query in searchable:
                # Expand recurring if in future
                range_start = _now_utc()
                range_end = range_start + timedelta(days=365)
                if event.get("recur"):
                    expanded = _expand_recurring(event, range_start, range_end)
                    results.extend(expanded[:5])  # Limit recurring expansions
                else:
                    results.append(event)
        
        # Deduplicate by id + instance
        seen = set()
        unique = []
        for ev in results:
            key = (ev.get("id"), ev.get("_instance_start", ev.get("start")))
            if key not in seen:
                seen.add(key)
                unique.append(ev)
        
        unique.sort(key=lambda e: e.get("_instance_start") or e.get("start", ""))
        
        formatted = []
        for ev in unique[:20]:
            start_dt = datetime.fromisoformat(ev["start"].replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(ev["end"].replace("Z", "+00:00")) if ev.get("end") else None
            
            formatted.append({
                "id": ev.get("id"),
                "title": ev.get("title"),
                "start": _format_dt(start_dt, tz_name),
                "end": _format_dt(end_dt, tz_name) if end_dt else None,
                "location": ev.get("location"),
                "recur": ev.get("recur"),
                "tags": ev.get("tags", []),
            })
        
        return {"ok": True, "events": formatted, "count": len(formatted)}

    def _cmd_period(self, period: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Convenience commands: today, week, month."""
        return self._cmd_list({**args, "period": period})

    def _cmd_review(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Generate a daily review / morning briefing.
        Combines:
          - Today's calendar events
          - Upcoming events (next 7 days)
          - Relevant notebook sections (via MemoryPlugin recall if available)
          - "Don't Forget" items from notebook
        Args:
          tz: timezone for display
          include_notebook: bool (default True)
          notebook_query: optional query for auto-recall
        """
        tz_name = args.get("tz") or self.config.get("default_tz", DEFAULT_TZ)
        include_notebook = args.get("include_notebook", True)
        notebook_query = args.get("notebook_query")
        
        # Get today's events
        today_result = self.execute("today", {"tz": tz_name})
        today_events = today_result.get("events", []) if today_result.get("ok") else []
        
        # Get upcoming (next 7 days)
        upcoming_result = self.execute("upcoming", {"tz": tz_name, "limit": 10, "days": 7})
        upcoming_events = upcoming_result.get("events", []) if upcoming_result.get("ok") else []
        
        # Filter upcoming to exclude today's (already shown)
        today_start = _now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
        tomorrow_start = today_start + timedelta(days=1)
        upcoming_filtered = []
        for e in upcoming_events:
            try:
                ev_start = datetime.fromisoformat(e["start"].replace("Z", "+00:00"))
                if ev_start >= tomorrow_start:
                    upcoming_filtered.append(e)
            except Exception:
                pass
        upcoming_filtered = upcoming_filtered[:7]
        
        review = {
            "ok": True,
            "date": _format_dt(_now_utc(), tz_name, "%A, %B %d, %Y"),
            "timezone": tz_name,
            "today_events": today_events,
            "upcoming_events": upcoming_filtered,
            "notebook": {},
        }
        
        # Include notebook content if requested
        if include_notebook and self._memory_plugin:
            try:
                # Get Don't Forget section
                nb_result = self._memory_plugin.execute("read_notebook", {})
                if nb_result.get("ok"):
                    nb_content = nb_result.get("content", "")
                    # Parse notebook to extract Don't Forget
                    from memory import _split_sections, _dont_forget_section
                    header, sections = _split_sections(nb_content)
                    df_idx, df_name, df_body = _dont_forget_section(sections)
                    if df_body:
                        review["notebook"]["dont_forget"] = "\n".join(df_body).strip()
                    
                    # Auto-recall for query if provided
                    if notebook_query:
                        recall_result = self._memory_plugin.execute("recall", {
                            "query": notebook_query,
                            "k": 3
                        })
                        if recall_result.get("ok"):
                            review["notebook"]["recall"] = recall_result.get("results", [])
                    
                    # Get other sections summary (first 200 chars each)
                    other_sections = []
                    for name, body in sections:
                        if name and name != df_name:
                            preview = "\n".join(body).strip()
                            if preview:
                                other_sections.append({
                                    "section": name,
                                    "preview": preview[:200] + ("…" if len(preview) > 200 else "")
                                })
                    review["notebook"]["sections"] = other_sections[:5]
            except Exception as e:
                review["notebook"]["error"] = str(e)
        
        # Generate human-readable summary
        lines = [f"=== Daily Review for {review['date']} ==="]
        
        if today_events:
            lines.append("\n📅 Today:")
            for e in today_events:
                time_str = e["start"]
                if e.get("end"):
                    time_str += f"–{e['end'].split(' ')[-1]}"
                lines.append(f"  {time_str} — {e['title']}")
                if e.get("location"):
                    lines.append(f"    📍 {e['location']}")
        else:
            lines.append("\n📅 Today: Nothing scheduled")
        
        if upcoming_filtered:
            lines.append("\n🔮 Upcoming (next 7 days):")
            for e in upcoming_filtered:
                lines.append(f"  {e['start']} — {e['title']}")
        
        if review["notebook"].get("dont_forget"):
            lines.append("\n📌 Don't Forget:")
            for line in review["notebook"]["dont_forget"].split("\n"):
                if line.strip():
                    lines.append(f"  {line.strip()}")
        
        if review["notebook"].get("recall"):
            lines.append(f"\n🔍 Relevant notes (query: '{notebook_query}'):")
            for r in review["notebook"]["recall"][:3]:
                lines.append(f"  [{r.get('score', 0):.1f}] {r.get('section', '')}: {r.get('preview', '')[:100]}")
        
        review["summary"] = "\n".join(lines)
        return review

    # Voice command hook
    def handle_voice_command(self, text: str) -> Optional[str]:
        if not text:
            return None
        t = text.lower().strip().rstrip("?!. ")
        
        # "what's on my calendar today" / "what do I have today"
        if any(phrase in t for phrase in ["what's on my calendar", "what do i have", "what's on the calendar"]):
            if "today" in t:
                res = self.execute("today", {})
            elif "tomorrow" in t:
                res = self.execute("list", {"period": "tomorrow"})
            elif "this week" in t or "week" in t:
                res = self.execute("week", {})
            elif "next week" in t:
                # Would need more sophisticated parsing
                res = self.execute("week", {})
            else:
                res = self.execute("today", {})
            
            if res.get("ok"):
                events = res.get("events", [])
                if not events:
                    return "You have nothing scheduled."
                lines = [f"{e['start']} — {e['title']}" for e in events[:5]]
                return "Your schedule: " + "; ".join(lines)
            return None
        
        # "add event" / "schedule" - would need NLP parsing, skip for now
        return None


# Standalone test
if __name__ == "__main__":
    p = CalendarPlugin()
    print("Description:", p.get_description())
    print("Commands:", p.get_commands())
    print()
    
    # Test add
    print("Add event:")
    print(p.execute("add", {
        "title": "Team meeting",
        "start": "2026-08-27 10:00",
        "duration_minutes": 30,
        "tags": ["work", "meeting"]
    }))
    print()
    
    print("Add recurring event:")
    print(p.execute("add", {
        "title": "Weekly sync",
        "start": "2026-08-26 09:00",
        "duration_minutes": 60,
        "recur": "weekly",
        "recur_until": "2026-12-31",
        "tags": ["work"]
    }))
    print()
    
    print("Today:")
    print(p.execute("today", {}))
    print()
    
    print("Week:")
    print(p.execute("week", {}))
    print()
    
    print("Upcoming:")
    print(p.execute("upcoming", {"limit": 5}))
