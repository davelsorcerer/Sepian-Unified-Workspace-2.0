#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""knowledge.py -- study volumes Adam keeps for himself, people and projects.

``docs/knowledge.md`` is the human-readable index. Each volume has its own
Markdown file under ``docs/knowledge/volumes/`` and a small JSON index at
``docs/knowledge/index.json`` for fast search. The volumes are NOT loaded
into Adam's automatic context: he uses the KnowledgePlugin tools
(knowledge_search, knowledge_read, knowledge_list, knowledge_write) when he
wants to study or recall something.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - keeps the module importable alone
    SepianPlugin = object

DEFAULT_VOLUMES = {
    "self": ("Self", "What Adam has studied about himself: his nature, habits, "
             "lessons and views."),
    "people": ("People", "What Adam has learned about David and other people: "
               "preferences, history and relationships."),
    "projects": ("Projects", "What Adam has studied about projects, tools and "
                 "work in progress."),
}

KNOWLEDGE_INDEX_DEFAULT = Path("docs/knowledge.md")
VOLUMES_DIR_DEFAULT = Path("docs/knowledge/volumes")
DATA_FILE_DEFAULT = Path("docs/knowledge/index.json")

INDEX_START = "<!-- knowledge-volumes:start -->"
INDEX_END = "<!-- knowledge-volumes:end -->"

MAX_TITLE = 120
MAX_CONTENT = 20000
MAX_TAGS = 10
MAX_TAG_CHARS = 40
MAX_SEARCH_RESULTS = 20
SNIPPET_CHARS = 240

_TITLE_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_META_RE = re.compile(r"^_updated\s+(.+?)\s+·\s+tags:\s*(.*?)_\s*$")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_']+")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _slug(text):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return slug or "note"


def _one_line(value, limit):
    return " ".join(str(value or "").split())[:int(limit)]


def _norm_tags(tags):
    if isinstance(tags, str):
        raw = re.split(r"[,;]", tags)
    elif isinstance(tags, (list, tuple, set)):
        raw = list(tags)
    else:
        raw = []
    out = []
    for tag in raw:
        clean = _one_line(tag, MAX_TAG_CHARS).lower()
        if clean and clean not in out:
            out.append(clean)
        if len(out) >= MAX_TAGS:
            break
    return out


def _tokens(text):
    return [t.lower() for t in _TOKEN_RE.findall(str(text or ""))
            if len(t) >= 2]


def _resolve(root, value, default):
    raw = str(value or "").strip()
    path = Path(raw).expanduser() if raw else default
    return path if path.is_absolute() else root / path


def _atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        tmp.replace(path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def _render_volume(name, title, description, entries):
    lines = [f"# Volume: {title}", "", description, ""]
    for entry in entries:
        tags = ", ".join(entry.get("tags") or []) or "none"
        lines.append(f"## {entry.get('title', '')}")
        lines.append(f"_updated {entry.get('updated', '')} · tags: {tags}_")
        lines.append("")
        lines.append(str(entry.get("text") or "").strip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _parse_volume(name, text):
    """Read one volume Markdown file when the JSON index is missing."""
    title, description = DEFAULT_VOLUMES[name]
    entries = []
    matches = list(_TITLE_RE.finditer(text or ""))
    if not matches:
        return entries
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        chunk = text[match.end():end]
        lines = chunk.splitlines()
        updated = ""
        tags = []
        body_start = 0
        for j, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                body_start = j + 1
                continue
            meta = _META_RE.match(stripped)
            if meta:
                updated = meta.group(1).strip()
                tags = _norm_tags(meta.group(2))
            body_start = j + 1
            break
        body = "\n".join(lines[body_start:]).strip()
        entry_title = match.group(1).strip()
        if entry_title and body:
            entries.append({
                "id": _slug(entry_title),
                "title": entry_title,
                "tags": tags,
                "updated": updated,
                "text": body,
            })
    return entries


def _snippet(text, terms):
    body = " ".join(str(text or "").split())
    low = body.lower()
    positions = [low.find(t) for t in terms if t and low.find(t) >= 0]
    if not positions:
        return body[:SNIPPET_CHARS] + ("…" if len(body) > SNIPPET_CHARS else "")
    start = max(0, min(positions) - 60)
    end = min(len(body), start + SNIPPET_CHARS)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(body) else ""
    return prefix + body[start:end] + suffix


class KnowledgeVolumes:
    """A small on-disk store of indexed study volumes."""

    def __init__(self, root=None, cfg=None, index_path=None,
                 volumes_dir=None, data_path=None):
        self.root = (Path(root) if root else
                     Path(__file__).resolve().parent)
        cfg = cfg or {}
        self.index_path = _resolve(
            self.root,
            index_path or cfg.get("knowledge_index_path"),
            KNOWLEDGE_INDEX_DEFAULT)
        self.volumes_dir = _resolve(
            self.root,
            volumes_dir or cfg.get("knowledge_volumes_dir"),
            VOLUMES_DIR_DEFAULT)
        self.data_path = _resolve(
            self.root,
            data_path or cfg.get("knowledge_data_path"),
            DATA_FILE_DEFAULT)
        self.log = print

    # -- storage ----------------------------------------------------------
    def _empty_data(self):
        return {
            "version": 1,
            "updated": "",
            "volumes": {
                name: {
                    "title": title,
                    "description": description,
                    "updated": "",
                    "entries": [],
                }
                for name, (title, description) in DEFAULT_VOLUMES.items()
            },
        }

    def _load(self):
        data = None
        try:
            if self.data_path.exists():
                loaded = json.loads(self.data_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(
                        loaded.get("volumes"), dict):
                    data = loaded
        except Exception:
            data = None
        if data is None:
            data = self._empty_data()
        # Fill any missing default volume and recover a volume Markdown file
        # when the JSON index was lost.
        for name, (title, description) in DEFAULT_VOLUMES.items():
            volume = data["volumes"].setdefault(name, {})
            volume.setdefault("title", title)
            volume.setdefault("description", description)
            volume.setdefault("updated", "")
            if not isinstance(volume.get("entries"), list):
                volume["entries"] = []
            if not volume["entries"]:
                md_path = self.volumes_dir / f"{name}.md"
                if md_path.exists():
                    try:
                        volume["entries"] = _parse_volume(
                            name, md_path.read_text(encoding="utf-8"))
                    except Exception:
                        pass
        return data

    def _save(self, data):
        data["updated"] = _now()
        for name, (title, description) in DEFAULT_VOLUMES.items():
            volume = data["volumes"][name]
            _atomic_write(
                self.volumes_dir / f"{name}.md",
                _render_volume(name, title, description,
                               volume.get("entries") or []))
        _atomic_write(self.data_path,
                      json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        self._write_index_md(data)

    def _write_index_md(self, data):
        stamp = data.get("updated") or _now()
        lines = [
            "# Knowledge",
            "",
            "Index of Adam's study volumes and the files he has read. The "
            "volumes are searched on demand with the knowledge tools; they "
            "are not loaded into his automatic context.",
            "",
            INDEX_START,
            "## Study volumes",
            "",
        ]
        for name, (title, description) in DEFAULT_VOLUMES.items():
            volume = data["volumes"].get(name, {})
            entries = volume.get("entries") or []
            updated = volume.get("updated") or "never"
            lines.append(f"### {title} (`{name}`) — {len(entries)} note(s), "
                         f"updated {updated}")
            lines.append(description)
            lines.append("")
            if entries:
                for entry in reversed(entries[-50:]):
                    tags = ", ".join(entry.get("tags") or [])
                    tag_part = f" [tags: {tags}]" if tags else ""
                    lines.append(f"- {entry.get('updated', '')} — "
                                 f"{entry.get('title', '')}{tag_part}")
            else:
                lines.append("- (no notes yet)")
            lines.append("")
        lines.append(f"_index updated {stamp}_")
        lines.append(INDEX_END)
        block = "\n".join(lines)

        existing = ""
        if self.index_path.exists():
            try:
                existing = self.index_path.read_text(encoding="utf-8")
            except Exception:
                existing = ""
        start = existing.find(INDEX_START)
        end = existing.find(INDEX_END)
        if start != -1 and end != -1 and end > start:
            merged = (existing[:start] + block
                      + existing[end + len(INDEX_END):])
        else:
            base = (existing.rstrip() + "\n\n" if existing.strip()
                    else "# Knowledge\n\n")
            # New digests are appended below the index by ReadCondenser.
            merged = base + block + "\n\n## Read file digests\n"
        _atomic_write(self.index_path, merged.rstrip() + "\n")

    # -- public API -------------------------------------------------------
    def ensure(self):
        """Create the index and empty volume files if they do not exist."""
        data = self._load()
        self._save(data)
        return {"ok": True, "index": str(self.index_path),
                "volumes_dir": str(self.volumes_dir)}

    @staticmethod
    def volumes():
        return [
            {"name": name, "title": title, "description": description}
            for name, (title, description) in DEFAULT_VOLUMES.items()
        ]

    def _volume_name(self, volume):
        name = _one_line(volume, 40).lower()
        if name not in DEFAULT_VOLUMES:
            return None
        return name

    def write(self, volume, title, content, tags=None, mode="append"):
        name = self._volume_name(volume)
        if name is None:
            return {"ok": False,
                    "error": "unknown volume; use self, people or projects"}
        clean_title = _one_line(title, MAX_TITLE)
        if not clean_title:
            return {"ok": False, "error": "title is required"}
        text = str(content or "").strip()
        if not text:
            return {"ok": False, "error": "content is required"}
        if len(text) > MAX_CONTENT:
            text = text[:MAX_CONTENT]
        mode = str(mode or "append").strip().lower()
        if mode not in ("append", "replace"):
            return {"ok": False,
                    "error": "mode must be append or replace"}
        clean_tags = _norm_tags(tags)
        data = self._load()
        vol = data["volumes"][name]
        entries = vol.setdefault("entries", [])
        key = clean_title.casefold()
        existing = next((e for e in entries
                         if str(e.get("title", "")).casefold() == key), None)
        stamp = _now()
        action = "updated" if existing else "created"
        if existing is None:
            entry_id = _slug(clean_title)
            used = {e.get("id") for e in entries}
            base, n = entry_id, 2
            while entry_id in used:
                entry_id = f"{base}-{n}"
                n += 1
            entries.append({
                "id": entry_id,
                "title": clean_title,
                "tags": clean_tags,
                "updated": stamp,
                "text": text,
            })
        else:
            if mode == "replace":
                existing["text"] = text
            else:
                old = str(existing.get("text") or "").strip()
                if text.casefold() not in old.casefold():
                    existing["text"] = (old + "\n\n" + text).strip()
            existing["updated"] = stamp
            merged_tags = list(existing.get("tags") or [])
            for tag in clean_tags:
                if tag not in merged_tags and len(merged_tags) < MAX_TAGS:
                    merged_tags.append(tag)
            existing["tags"] = merged_tags
            entry_id = existing.get("id") or _slug(clean_title)
        vol["updated"] = stamp
        self._save(data)
        saved = existing or entries[-1]
        return {
            "ok": True,
            "action": action,
            "volume": name,
            "id": saved.get("id"),
            "title": saved.get("title"),
            "tags": saved.get("tags") or [],
            "updated": saved.get("updated"),
            "notes": len(entries),
        }

    def search(self, query, volume="", limit=5):
        terms = _tokens(query)
        phrase = " ".join(str(query or "").lower().split())
        if not terms:
            return {"ok": False, "error": "query is required"}
        name = ""
        if str(volume or "").strip():
            name = self._volume_name(volume)
            if name is None:
                return {"ok": False,
                        "error": "unknown volume; use self, people or projects"}
        try:
            limit = max(1, min(MAX_SEARCH_RESULTS, int(limit or 5)))
        except (TypeError, ValueError):
            limit = 5
        data = self._load()
        hits = []
        for vol_name, (title, _desc) in DEFAULT_VOLUMES.items():
            if name and vol_name != name:
                continue
            for entry in data["volumes"][vol_name].get("entries") or []:
                entry_title = str(entry.get("title") or "")
                entry_tags = [str(t) for t in (entry.get("tags") or [])]
                body = str(entry.get("text") or "")
                title_low = entry_title.lower()
                tag_text = " ".join(entry_tags).lower()
                body_low = body.lower()
                score = 0.0
                if phrase and phrase in (title_low + " " + tag_text
                                         + " " + body_low):
                    score += 6.0
                for term in terms:
                    if term in title_low:
                        score += 5.0
                    if term in tag_text:
                        score += 4.0
                    count = body_low.count(term)
                    if count:
                        score += min(count, 5) * 1.5
                if score <= 0:
                    continue
                hits.append({
                    "score": round(score, 2),
                    "volume": vol_name,
                    "id": entry.get("id"),
                    "title": entry_title,
                    "tags": entry_tags,
                    "updated": entry.get("updated", ""),
                    "snippet": _snippet(body, terms),
                })
        # Newest first among equal scores.
        hits.sort(key=lambda h: h["updated"], reverse=True)
        hits.sort(key=lambda h: h["score"], reverse=True)
        return {"ok": True, "query": str(query), "volume": name or "all",
                "count": len(hits), "results": hits[:limit]}

    def read(self, volume, title=""):
        name = ""
        if str(volume or "").strip():
            name = self._volume_name(volume)
            if name is None:
                return {"ok": False,
                        "error": "unknown volume; use self, people or projects"}
        key = _one_line(title, MAX_TITLE).casefold()
        if not key:
            return {"ok": False, "error": "title is required"}
        data = self._load()
        names = [name] if name else list(DEFAULT_VOLUMES)
        matches = []
        for vol_name in names:
            for entry in data["volumes"][vol_name].get("entries") or []:
                if (str(entry.get("title") or "").casefold() == key
                        or str(entry.get("id") or "").casefold() == key):
                    matches.append((vol_name, entry))
        if not matches:
            for vol_name in names:
                for entry in data["volumes"][vol_name].get("entries") or []:
                    if key in str(entry.get("title") or "").casefold():
                        matches.append((vol_name, entry))
        if not matches:
            return {"ok": False,
                    "error": f"no note titled {title!r} in "
                             f"{name or 'any volume'}"}
        vol_name, entry = matches[0]
        return {
            "ok": True,
            "volume": vol_name,
            "id": entry.get("id"),
            "title": entry.get("title"),
            "tags": entry.get("tags") or [],
            "updated": entry.get("updated", ""),
            "content": entry.get("text", ""),
            "matches": len(matches),
        }

    def list_notes(self, volume=""):
        name = ""
        if str(volume or "").strip():
            name = self._volume_name(volume)
            if name is None:
                return {"ok": False,
                        "error": "unknown volume; use self, people or projects"}
        data = self._load()
        volumes = []
        for vol_name, (title, description) in DEFAULT_VOLUMES.items():
            if name and vol_name != name:
                continue
            vol = data["volumes"][vol_name]
            entries = vol.get("entries") or []
            volumes.append({
                "name": vol_name,
                "title": title,
                "description": description,
                "count": len(entries),
                "updated": vol.get("updated") or "",
                "entries": [
                    {"id": e.get("id"), "title": e.get("title"),
                     "tags": e.get("tags") or [],
                     "updated": e.get("updated", "")}
                    for e in reversed(entries)
                ],
            })
        return {"ok": True, "volumes": volumes}


class KnowledgePlugin(SepianPlugin if SepianPlugin is not object else object):
    """Expose the study volumes as LLM tools, never auto-loaded context."""

    name = "KnowledgePlugin"

    def __init__(self, cfg_provider=None, root=None):
        try:
            super().__init__()
        except Exception:
            pass
        self.name = "KnowledgePlugin"
        self.description = (
            "Indexed study volumes about Adam himself, people and projects. "
            "Notes are searched on demand and are not loaded automatically.")
        self._cfg_provider = cfg_provider or (lambda: {})
        self._root = root
        self._app = None
        self.enabled = True

    def get_description(self):
        return self.description

    def get_commands(self):
        return ["knowledge_search", "knowledge_read", "knowledge_list",
                "knowledge_write"]

    def get_default_config(self):
        return {}

    def set_app(self, app):
        self._app = app

    def _cfg(self):
        try:
            return self._cfg_provider() or {}
        except Exception:
            return {}

    def _store(self):
        return KnowledgeVolumes(root=self._root, cfg=self._cfg())

    _ALLOWED_ARGS = {
        "knowledge_search": {"query", "volume", "limit"},
        "knowledge_read": {"volume", "title"},
        "knowledge_list": {"volume"},
        "knowledge_write": {"volume", "title", "content", "tags", "mode"},
    }

    def execute(self, command, args):
        args = args or {}
        allowed = self._ALLOWED_ARGS.get(command)
        if allowed is None:
            return {"ok": False,
                    "error": "unknown command: " + str(command)}
        unknown = set(args.keys()) - allowed
        if unknown:
            return {
                "ok": False,
                "error": (f"unknown arg(s) for {command}: {sorted(unknown)}. "
                          f"Allowed: {sorted(allowed)}"),
            }
        try:
            store = self._store()
            if command == "knowledge_search":
                return store.search(args.get("query", ""),
                                    volume=args.get("volume", ""),
                                    limit=args.get("limit", 5))
            if command == "knowledge_read":
                return store.read(args.get("volume", ""),
                                  title=args.get("title", ""))
            if command == "knowledge_list":
                return store.list_notes(args.get("volume", ""))
            if command == "knowledge_write":
                return store.write(args.get("volume", ""),
                                   args.get("title", ""),
                                   args.get("content", ""),
                                   tags=args.get("tags"),
                                   mode=args.get("mode", "append"))
        except Exception as exc:
            return {"ok": False, "error": "knowledge plugin error: " + str(exc)}
        return {"ok": False, "error": "unknown command: " + str(command)}
