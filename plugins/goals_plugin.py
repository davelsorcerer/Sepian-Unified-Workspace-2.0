#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""plugins/goals_plugin.py - Adam's persistent goals, with proven steps.

Adam keeps a plan across turns. Each task closes only when a check
passes, so "done" is evidence rather than a sentence in a reply:

  add_goal  {"title": "Fix the login bug",
             "tasks": ["read auth.py", "add the test", "run the test"]}
  add_task  {"goal": "g1", "text": "run the test",
             "watch": "/path/to/auth.py"}       # watch records a baseline
  list      {} or {"goal": "g1", "status": "open|done|all"}
  check     {"goal": "g1", "task": "t3", "command": "pytest -q tests/test_auth.py",
             "cwd": "/path/to/project"}
  check     {"goal": "g1", "task": "t1", "file": "/path/to/auth.py",
             "contains": "def login"}
  check     {"goal": "g1", "task": "t2", "git_repo": "/path/to/project",
             "expect": "changes"}
  reopen    {"goal": "g1", "task": "t1"}
  drop      {"goal": "g1"} or {"goal": "g1", "task": "t1"}

Commands run through ApprovedShellPlugin, so anything that executes asks
the human first. A task whose check fails stays open and keeps the
failure, which the supervisor then sees in its dossier.
"""

from sepian_plugin import SepianPlugin

import goals


class GoalsPlugin(SepianPlugin):
    """Persistent goals whose tasks close only on passing evidence."""

    def get_description(self):
        return ("Persistent goals and stepped tasks. A task is closed only "
                "by a passing evidence check: a command or test that exits "
                "0 (approved shell), a git worktree read, or a re-read file. "
                "Use it to keep a plan across turns; the supervisor sees "
                "open tasks, so a stalled goal can be nudged.")

    def get_commands(self):
        return ["add_goal", "add_task", "list", "check", "reopen", "drop"]

    def get_default_config(self):
        return {"path": ""}

    def set_app(self, app):
        """The host app, for its config and the approved shell plugin."""
        self._app = app

    # -- plumbing -------------------------------------------------------
    def _goals_cfg(self):
        cfg = {}
        app = getattr(self, "_app", None)
        app_cfg = getattr(app, "cfg", None)
        if isinstance(app_cfg, dict):
            cfg.update(app_cfg)
        path = str((self.config or {}).get("path") or "").strip()
        if path:
            cfg["goals_path"] = path
        return cfg

    def _shell(self):
        app = getattr(self, "_app", None)
        manager = getattr(app, "plugin_manager", None)
        if manager is None:
            return None
        return manager.get_plugin("ApprovedShellPlugin")

    def _run_command(self, cmd, cwd, timeout):
        """One command, through the approval gate. No shell metacharacters."""
        shell = self._shell()
        if shell is None:
            return {"ok": False,
                    "error": "ApprovedShellPlugin is not loaded, so the "
                             "check cannot be run"}
        return shell.execute("run_command", {
            "cmd": cmd,
            "cwd": cwd or "",
            "timeout": timeout,
            "reason": "Evidence for a goal task",
        })

    def _fail(self, message):
        return {"ok": False, "error": str(message)}

    def execute(self, command, args):
        args = args or {}
        cfg = self._goals_cfg()
        try:
            if command == "add_goal":
                goal = goals.add_goal(cfg, args.get("title") or args.get("goal"),
                                      args.get("tasks"))
                return {"ok": True, "goal": goal,
                        "message": (f"Goal {goal['id']} {goal['title']!r} "
                                    f"with {len(goal['tasks'])} task(s).")}
            if command == "add_task":
                result = goals.add_task(
                    cfg, args.get("goal") or args.get("goal_id"),
                    args.get("text") or args.get("task"),
                    args.get("watch") or "")
                task = result["task"]
                return {"ok": True, **result,
                        "message": (f"Task {task['id']} {task['text']!r} "
                                    f"added to {result['goal']['title']!r}.")}
            if command == "list":
                return self._list(cfg, args)
            if command == "check":
                return self._check(cfg, args)
            if command == "reopen":
                result = goals.reopen(
                    cfg, args.get("goal") or args.get("goal_id"),
                    args.get("task") or args.get("task_id"))
                return {"ok": True, **result,
                        "message": (f"Task {result['task']['id']} is open "
                                    f"again; it needs new evidence.")}
            if command == "drop":
                result = goals.drop(
                    cfg, args.get("goal") or args.get("goal_id"),
                    args.get("task") or args.get("task_id"))
                return {"ok": True, **result,
                        "message": f"Dropped the {result['dropped']}."}
        except goals.GoalsError as exc:
            return self._fail(exc)
        except Exception as exc:
            return self._fail(f"{type(exc).__name__}: {exc}")
        return self._fail(f"unknown command: {command}")

    # -- commands -------------------------------------------------------
    def _list(self, cfg, args):
        data = goals.load(cfg)
        wanted = str(args.get("status") or "all").strip().lower()
        ref = args.get("goal") or args.get("goal_id")
        rows = []
        for goal in data.get("goals") or []:
            if ref:
                try:
                    if goal["id"] != goals._find_goal(data, ref)["id"]:
                        continue
                except goals.GoalsError:
                    continue
            tasks = [goals.task_view(t) for t in goal.get("tasks") or []]
            if wanted in ("open", "done"):
                tasks = [t for t in tasks if t["status"] == wanted]
                if not tasks:
                    continue
            rows.append({"id": goal["id"], "title": goal["title"],
                         "status": goal["status"], "tasks": tasks})
        if not rows:
            return {"ok": True, "goals": [],
                    "message": "No goals match. Add one with add_goal."}
        lines = []
        for goal in rows:
            lines.append(f"{goal['id']} [{goal['status']}] {goal['title']}")
            for task in goal["tasks"]:
                mark = "x" if task["status"] == "done" else " "
                extra = ""
                if task["status"] != "done" and task.get("last_failure"):
                    extra = (f" (last check failed: "
                             f"{str(task['last_failure'].get('summary'))[:90]})")
                lines.append(f"  [{mark}] {task['id']} {task['text']}{extra}")
        return {"ok": True, "goals": rows, "message": "\n".join(lines)}

    def _check(self, cfg, args):
        if not args.get("command") and not args.get("file") and not (
                args.get("git_repo") or args.get("repo")):
            return self._fail("check needs one of: command, file, git_repo")
        spec = {}
        if args.get("command"):
            spec["command"] = args.get("command")
            spec["cwd"] = args.get("cwd") or ""
            spec["timeout"] = args.get("timeout") or 120
        elif args.get("file"):
            spec["file"] = args.get("file")
            spec["contains"] = args.get("contains") or ""
        else:
            spec["git_repo"] = args.get("git_repo") or args.get("repo")
            spec["expect"] = args.get("expect") or "changes"
        result = goals.check_task(
            cfg, args.get("goal") or args.get("goal_id"),
            args.get("task") or args.get("task_id"), spec,
            command_runner=self._run_command)
        task, evidence = result["task"], result["evidence"]
        if result["passed"]:
            message = (f"Closed {task['id']} {task['text']!r}: "
                       f"{evidence['summary']}")
        else:
            message = (f"{task['id']} {task['text']!r} is still open — "
                       f"{evidence['summary']}")
        return {"ok": True, **result, "message": message}


# Allow `python -m plugins.goals_plugin` smoke test
if __name__ == "__main__":
    p = GoalsPlugin()
    print("Description:", p.get_description())
    print("Commands:", p.get_commands())
    print("Default config:", p.get_default_config())
