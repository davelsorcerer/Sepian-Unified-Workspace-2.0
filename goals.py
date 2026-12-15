#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""goals.py - Adam's persistent goals, with evidence-gated tasks.

A goal is a title and a short plan: ordered tasks, each of which closes
only when a check actually passes. "Done" is therefore a fact about the
machine -- a command exited 0, a git worktree changed, a file was re-read
and still contains what it should -- never a claim in a reply.

The supervisor reads the open tasks into its dossier, so a goal that
stalls shows up in the existing whisper loop without a second model.

Layout of goals.json:

    {"goals": [
      {"id": "g1", "title": "...", "status": "open|done",
       "created": 1730000000.0, "tasks": [
         {"id": "t1", "text": "...", "status": "open|done",
          "created": 1730000000.0, "attempts": 0,
          "watch": "", "baseline_sha": "",
          "evidence": {"kind": ..., "passed": true, "summary": ...},
          "last_failure": {"kind": ..., "summary": ..., "at": ...}}]}]}

Checks
  command   a test or build command. It is run through the approved shell
            plugin, so a human still approves anything that executes.
  file      re-read a file: passes when ``contains`` is found, or when the
            sha256 differs from the one recorded at creation (a task made
            with ``watch``). Without either there is nothing to prove, so
            it refuses to close.
  git_diff  read a repository: passes when the worktree has changes
            (default) or is clean (``expect: "clean"``). Read-only git,
            no approval needed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

DEFAULT_PATH = "~/sepian_server_mount/goals.json"
MAX_TEXT = 300
MAX_SUMMARY = 600
MAX_OUTPUT = 1200
MAX_DOSSIER_GOALS = 8
MAX_DOSSIER_TASKS = 6
GIT_TIMEOUT = 20

_LOCK = threading.RLock()


class GoalsError(Exception):
    """A goals request that cannot be carried out as asked."""


# ----------------------------------------------------------------------
# storage
# ----------------------------------------------------------------------

def resolve_path(cfg: Optional[Dict[str, Any]] = None) -> str:
    """Where goals.json lives: config key, else the server mount."""
    cfg = cfg or {}
    raw = str(cfg.get("goals_path") or "").strip()
    return os.path.expanduser(raw or DEFAULT_PATH)


def _now() -> float:
    return time.time()


def _empty() -> Dict[str, Any]:
    return {"goals": []}


def _normalize(data: Dict[str, Any]) -> Dict[str, Any]:
    """Keep a hand-edited file usable: fill gaps, never invent goals."""
    goals = []
    for index, raw in enumerate(data.get("goals") or [], start=1):
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        goal = {
            "id": str(raw.get("id") or "").strip() or f"g{index}",
            "title": title[:MAX_TEXT],
            "status": "done" if raw.get("status") == "done" else "open",
            "created": float(raw.get("created") or _now()),
            "tasks": [],
        }
        for t_index, t_raw in enumerate(raw.get("tasks") or [], start=1):
            if isinstance(t_raw, str):
                t_raw = {"text": t_raw}
            if not isinstance(t_raw, dict):
                continue
            text = str(t_raw.get("text") or "").strip()
            if not text:
                continue
            task = {
                "id": str(t_raw.get("id") or "").strip() or f"t{t_index}",
                "text": text[:MAX_TEXT],
                "status": "done" if t_raw.get("status") == "done" else "open",
                "created": float(t_raw.get("created") or goal["created"]),
                "attempts": int(t_raw.get("attempts") or 0),
                "watch": str(t_raw.get("watch") or ""),
                "baseline_sha": str(t_raw.get("baseline_sha") or ""),
                "evidence": t_raw.get("evidence") if isinstance(
                    t_raw.get("evidence"), dict) else None,
                "last_failure": t_raw.get("last_failure") if isinstance(
                    t_raw.get("last_failure"), dict) else None,
            }
            goal["tasks"].append(task)
        goals.append(goal)
    return {"goals": goals}


def _read(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return _empty()
    except OSError as exc:
        raise GoalsError(f"cannot read {path}: {exc}")
    except ValueError as exc:
        raise GoalsError(f"{path} is not valid JSON: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("goals"), list):
        raise GoalsError(f"{path} is not a goals file (expected {{\"goals\": []}})")
    return _normalize(data)


def load(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Read the goals, tolerating a missing or unreadable file."""
    try:
        return _read(resolve_path(cfg))
    except GoalsError:
        return _empty()


def _save(path: str, data: Dict[str, Any]) -> None:
    """Atomic write, owner-only: a half-written plan is worse than none."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".goals-", suffix=".json",
                                     dir=directory, text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def _mutate(cfg, fn):
    """Read-modify-write under the lock, keeping goal status in step."""
    path = resolve_path(cfg)
    with _LOCK:
        data = _read(path)
        result = fn(data)
        _stamp_goal_status(data)
        _save(path, data)
        return result


# ----------------------------------------------------------------------
# lookups and small helpers
# ----------------------------------------------------------------------

def _next_id(prefix: str, items: List[Dict[str, Any]]) -> str:
    highest = 0
    for item in items:
        raw = str(item.get("id") or "")
        if raw.startswith(prefix) and raw[len(prefix):].isdigit():
            highest = max(highest, int(raw[len(prefix):]))
    return f"{prefix}{highest + 1}"


def _find_goal(data, ref) -> Dict[str, Any]:
    ref = str(ref or "").strip()
    goals = data.get("goals") or []
    if not ref:
        raise GoalsError("which goal? pass its id (g1) or title")
    for goal in goals:
        if goal["id"] == ref:
            return goal
    low = ref.lower()
    for goal in goals:
        if goal["title"].lower() == low:
            return goal
    matches = [g for g in goals if low in g["title"].lower()]
    if len(matches) == 1:
        return matches[0]
    if matches:
        names = ", ".join(f"{g['id']} {g['title']!r}" for g in matches)
        raise GoalsError(f"several goals match {ref!r}: {names}")
    raise GoalsError(f"no goal called {ref!r}")


def _find_task(goal, ref) -> Dict[str, Any]:
    ref = str(ref or "").strip()
    tasks = goal.get("tasks") or []
    if not ref:
        raise GoalsError("which task? pass its id (t1) or number (1)")
    for task in tasks:
        if task["id"] == ref:
            return task
    if ref.isdigit() and 1 <= int(ref) <= len(tasks):
        return tasks[int(ref) - 1]
    low = ref.lower()
    for task in tasks:
        if task["text"].lower() == low:
            return task
    matches = [t for t in tasks if low in t["text"].lower()]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise GoalsError(f"several tasks match {ref!r} in {goal['title']!r}")
    raise GoalsError(f"no task called {ref!r} in {goal['title']!r}")


def _stamp_goal_status(data) -> None:
    for goal in data.get("goals") or []:
        tasks = goal.get("tasks") or []
        if tasks and all(t.get("status") == "done" for t in tasks):
            goal["status"] = "done"
        else:
            goal["status"] = "open"


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tail(text: str, limit: int = MAX_OUTPUT) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1][:200] if lines else ""


def task_view(task) -> Dict[str, Any]:
    out = {k: task.get(k) for k in
           ("id", "text", "status", "attempts", "watch", "baseline_sha",
            "evidence", "last_failure")}
    out["status"] = task.get("status") or "open"
    return out


def goal_view(goal) -> Dict[str, Any]:
    return {"id": goal.get("id"), "title": goal.get("title"),
            "status": goal.get("status"),
            "tasks": [task_view(t) for t in goal.get("tasks") or []]}


# ----------------------------------------------------------------------
# evidence
# ----------------------------------------------------------------------

def _verify_command(spec, command_runner) -> Dict[str, Any]:
    cmd = str(spec.get("command") or "").strip()
    if not cmd:
        return {"kind": "command", "passed": False,
                "summary": "no command given"}
    if command_runner is None:
        return {"kind": "command", "passed": False,
                "summary": "no approved-shell path is available, so the "
                           "command was not run"}
    cwd = str(spec.get("cwd") or "").strip()
    try:
        timeout = int(spec.get("timeout") or 120)
    except (TypeError, ValueError):
        timeout = 120
    try:
        result = command_runner(cmd, cwd, timeout) or {}
    except Exception as exc:
        return {"kind": "command", "passed": False,
                "summary": f"command failed to run: {exc}"}
    if result.get("denied"):
        return {"kind": "command", "passed": False, "denied": True,
                "summary": f"`{cmd}` was not approved"}
    code = result.get("exit_code")
    passed = bool(result.get("ok")) and code in (0, None)
    detail = _last_line(result.get("stderr") or "") or \
        _last_line(result.get("stdout") or "")
    if passed:
        summary = f"`{cmd}` exited 0"
        if detail:
            summary += f" ({detail})"
    else:
        summary = f"`{cmd}` exited {code if code is not None else '?'}"
        reason = detail or _last_line(str(result.get("error") or ""))
        if reason:
            summary += f": {reason}"
    return {"kind": "command", "passed": passed, "summary": summary,
            "exit_code": code, "output": _tail(result.get("stdout") or ""),
            "error_output": _tail(result.get("stderr") or "")}


def _verify_file(spec, baseline_sha: str) -> Dict[str, Any]:
    raw = str(spec.get("file") or "").strip()
    if not raw:
        return {"kind": "file", "passed": False, "summary": "no file given"}
    path = os.path.expanduser(raw)
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return {"kind": "file", "passed": False,
                "summary": f"{path} does not exist"}
    except OSError as exc:
        return {"kind": "file", "passed": False,
                "summary": f"cannot read {path}: {exc}"}
    try:
        sha = _sha256(path)
    except OSError as exc:
        return {"kind": "file", "passed": False,
                "summary": f"cannot hash {path}: {exc}"}
    needle = spec.get("contains")
    summary = f"{path}: {len(text)} chars, sha256 {sha[:12]}"
    if isinstance(needle, str) and needle:
        found = needle in text
        summary += (f", contains {needle[:60]!r}" if found
                    else f", missing {needle[:60]!r}")
        return {"kind": "file", "passed": found, "summary": summary,
                "sha256": sha, "bytes": len(text.encode("utf-8"))}
    if baseline_sha:
        changed = sha != baseline_sha
        summary += (", changed since the task was created" if changed
                    else ", unchanged since the task was created")
        return {"kind": "file", "passed": changed, "summary": summary,
                "sha256": sha, "baseline_sha": baseline_sha,
                "bytes": len(text.encode("utf-8"))}
    return {"kind": "file", "passed": False, "sha256": sha,
            "summary": summary + "; pass contains=... or create the task "
                                 "with watch=<file> so a change can be proven"}


def _git(repo: str, *args: str):
    proc = subprocess.run(["git", "-C", repo, *args], capture_output=True,
                          text=True, timeout=GIT_TIMEOUT)
    return proc.returncode, proc.stdout, proc.stderr


def _verify_git(spec) -> Dict[str, Any]:
    raw = str(spec.get("git_repo") or spec.get("repo") or "").strip()
    if not raw:
        return {"kind": "git_diff", "passed": False,
                "summary": "no repository given"}
    repo = os.path.expanduser(raw)
    try:
        code, out, err = _git(repo, "rev-parse", "--show-toplevel")
    except FileNotFoundError:
        return {"kind": "git_diff", "passed": False,
                "summary": "git is not installed"}
    except subprocess.TimeoutExpired:
        return {"kind": "git_diff", "passed": False,
                "summary": f"git timed out reading {repo}"}
    if code != 0:
        return {"kind": "git_diff", "passed": False,
                "summary": f"{repo} is not a git worktree: "
                           f"{_last_line(err) or 'git said no'}"}
    root = out.strip() or repo
    try:
        _, status, _ = _git(root, "status", "--porcelain")
        _, unstaged, _ = _git(root, "diff", "--stat")
        _, staged, _ = _git(root, "diff", "--cached", "--stat")
        _, head, _ = _git(root, "rev-parse", "--short", "HEAD")
    except subprocess.TimeoutExpired:
        return {"kind": "git_diff", "passed": False,
                "summary": f"git timed out reading {root}"}
    paths = [ln for ln in status.splitlines() if ln.strip()]
    expect = str(spec.get("expect") or "changes").strip().lower()
    if expect not in ("changes", "clean"):
        expect = "changes"
    stat = (staged.strip() + ("\n" if staged.strip() and unstaged.strip() else "")
            + unstaged.strip())
    passed = bool(paths) if expect == "changes" else not paths
    summary = (f"{root}: {len(paths)} changed path(s), HEAD "
               f"{head.strip() or '?'} — expected "
               f"{'changes' if expect == 'changes' else 'a clean worktree'}")
    return {"kind": "git_diff", "passed": passed, "summary": summary,
            "repo": root, "changed": paths[:20], "stat": _tail(stat)}


def verify(spec, baseline_sha: str = "",
           command_runner: Optional[Callable[..., Dict[str, Any]]] = None,
           ) -> Dict[str, Any]:
    """Run one check and report what it proved. Never raises."""
    spec = spec if isinstance(spec, dict) else {}
    try:
        if spec.get("command"):
            evidence = _verify_command(spec, command_runner)
        elif spec.get("file"):
            evidence = _verify_file(spec, baseline_sha)
        elif spec.get("git_repo") or spec.get("repo"):
            evidence = _verify_git(spec)
        else:
            evidence = {"kind": "none", "passed": False,
                        "summary": "no check given: pass command, file or "
                                   "git_repo"}
    except Exception as exc:                     # a check must never crash a turn
        evidence = {"kind": spec.get("kind") or "unknown", "passed": False,
                    "summary": f"check failed: {type(exc).__name__}: {exc}"}
    evidence["at"] = _now()
    evidence["summary"] = str(evidence.get("summary") or "")[:MAX_SUMMARY]
    return evidence


# ----------------------------------------------------------------------
# commands used by the plugin
# ----------------------------------------------------------------------

def add_goal(cfg, title, tasks=None) -> Dict[str, Any]:
    title = str(title or "").strip()
    if not title:
        raise GoalsError("a goal needs a title")
    planned = []
    for item in tasks or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            watch = str(item.get("watch") or "").strip()
        else:
            text, watch = str(item or "").strip(), ""
        if text:
            planned.append((text, watch))

    def apply(data):
        goal = {
            "id": _next_id("g", data["goals"]),
            "title": title[:MAX_TEXT],
            "status": "open",
            "created": _now(),
            "tasks": [],
        }
        data["goals"].append(goal)
        for text, watch in planned:
            goal["tasks"].append(_new_task(goal, text, watch))
        return goal

    return goal_view(_mutate(cfg, apply))


def _new_task(goal, text, watch="") -> Dict[str, Any]:
    task = {
        "id": _next_id("t", goal.get("tasks") or []),
        "text": str(text).strip()[:MAX_TEXT],
        "status": "open",
        "created": _now(),
        "attempts": 0,
        "watch": "",
        "baseline_sha": "",
        "evidence": None,
        "last_failure": None,
    }
    if watch:
        path = os.path.expanduser(str(watch).strip())
        task["watch"] = path
        try:
            task["baseline_sha"] = _sha256(path)
        except OSError:
            task["baseline_sha"] = ""
    return task


def add_task(cfg, goal_ref, text, watch="") -> Dict[str, Any]:
    text = str(text or "").strip()
    if not text:
        raise GoalsError("a task needs text")

    def apply(data):
        goal = _find_goal(data, goal_ref)
        task = _new_task(goal, text, watch)
        goal["tasks"].append(task)
        goal["status"] = "open"
        return goal, task

    goal, task = _mutate(cfg, apply)
    return {"goal": goal_view(goal), "task": task_view(task)}


def check_task(cfg, goal_ref, task_ref, spec,
               command_runner=None) -> Dict[str, Any]:
    """Run the evidence and close the task only if it passed."""
    path = resolve_path(cfg)
    with _LOCK:
        data = _read(path)
        goal = _find_goal(data, goal_ref)
        task = _find_task(goal, task_ref)
        goal_id, task_id = goal["id"], task["id"]
        baseline = str(task.get("baseline_sha") or "")

    evidence = verify(spec, baseline_sha=baseline,
                      command_runner=command_runner)

    with _LOCK:
        data = _read(path)
        goal = _find_goal(data, goal_id)
        task = _find_task(goal, task_id)
        task["attempts"] = int(task.get("attempts") or 0) + 1
        if evidence["passed"]:
            task["status"] = "done"
            task["closed_at"] = evidence["at"]
            task["evidence"] = evidence
            task["last_failure"] = None
        else:
            task["last_failure"] = {"kind": evidence.get("kind"),
                                    "summary": evidence.get("summary"),
                                    "at": evidence["at"]}
        _stamp_goal_status(data)
        _save(path, data)
        return {"ok": True, "passed": bool(evidence["passed"]),
                "evidence": evidence, "task": task_view(task),
                "goal": goal_view(goal)}


def reopen(cfg, goal_ref, task_ref) -> Dict[str, Any]:
    def apply(data):
        goal = _find_goal(data, goal_ref)
        task = _find_task(goal, task_ref)
        task["status"] = "open"
        task["evidence"] = None
        task["last_failure"] = None
        goal["status"] = "open"
        return goal, task

    goal, task = _mutate(cfg, apply)
    return {"goal": goal_view(goal), "task": task_view(task)}


def drop(cfg, goal_ref, task_ref=None) -> Dict[str, Any]:
    """Remove a task, or a whole goal when no task is named."""
    def apply(data):
        goal = _find_goal(data, goal_ref)
        if task_ref:
            task = _find_task(goal, task_ref)
            goal["tasks"] = [t for t in goal["tasks"] if t["id"] != task["id"]]
            return {"dropped": "task", "task": task_view(task),
                    "goal": goal_view(goal)}
        data["goals"] = [g for g in data["goals"] if g["id"] != goal["id"]]
        return {"dropped": "goal", "goal": goal_view(goal)}

    return _mutate(cfg, apply)


def summary(cfg=None, max_goals: int = MAX_DOSSIER_GOALS,
            max_tasks: int = MAX_DOSSIER_TASKS) -> List[Dict[str, Any]]:
    """Open goals for the supervisor dossier. Never raises."""
    try:
        data = _read(resolve_path(cfg))
    except GoalsError:
        return []
    out = []
    for goal in data["goals"]:
        tasks = goal.get("tasks") or []
        open_tasks = [t for t in tasks if t.get("status") != "done"]
        if not open_tasks:
            continue
        entry = {
            "goal": goal["title"],
            "open_tasks": [t["text"][:180] for t in open_tasks[:max_tasks]],
            "done": len(tasks) - len(open_tasks),
            "total": len(tasks),
        }
        failed = [t for t in open_tasks if t.get("last_failure")]
        if failed:
            last = failed[-1]
            entry["last_failure"] = (
                f"{last['text'][:90]}: "
                f"{str((last.get('last_failure') or {}).get('summary') or '')[:180]}")
        out.append(entry)
        if len(out) >= max_goals:
            break
    return out
