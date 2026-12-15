"""Tests for the persistent, evidence-gated goals checklist."""

import os
import stat
import subprocess
import tempfile
import unittest

import goals
from plugins.goals_plugin import GoalsPlugin
from supervisor import Supervisor


def _runner(ok, code=0, stdout="", stderr=""):
    def run(cmd, cwd, timeout):
        return {"ok": ok, "exit_code": code, "stdout": stdout,
                "stderr": stderr, "argv": [cmd], "cwd": cwd}
    return run


class GoalsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.cfg = {"goals_path": os.path.join(self.root, "goals.json")}

    def _goal_with_tasks(self, *tasks):
        return goals.add_goal(self.cfg, "Ship the fix", list(tasks))

    def test_add_goal_writes_private_file_and_returns_tasks(self):
        goal = self._goal_with_tasks("read the file", "run the test")
        self.assertEqual(goal["id"], "g1")
        self.assertEqual([t["id"] for t in goal["tasks"]], ["t1", "t2"])
        self.assertTrue(all(t["status"] == "open" for t in goal["tasks"]))
        path = self.cfg["goals_path"]
        self.assertTrue(os.path.exists(path))
        mode = stat.S_IMODE(os.stat(path).st_mode)
        self.assertEqual(mode, 0o600)

    def test_failed_command_keeps_task_open_and_records_why(self):
        self._goal_with_tasks("run the test")
        result = goals.check_task(
            self.cfg, "g1", "t1", {"command": "pytest -q"},
            command_runner=_runner(False, code=1, stderr="3 failed"))
        self.assertFalse(result["passed"])
        self.assertEqual(result["task"]["status"], "open")
        self.assertIn("exited 1", result["task"]["last_failure"]["summary"])
        self.assertIn("3 failed", result["task"]["last_failure"]["summary"])

    def test_passing_command_closes_task_and_goal(self):
        self._goal_with_tasks("run the test")
        result = goals.check_task(
            self.cfg, "g1", "t1", {"command": "pytest -q"},
            command_runner=_runner(True, code=0, stdout="4 passed"))
        self.assertTrue(result["passed"])
        self.assertEqual(result["task"]["status"], "done")
        self.assertEqual(result["goal"]["status"], "done")
        self.assertIn("exited 0", result["task"]["evidence"]["summary"])

    def test_denied_command_is_not_evidence(self):
        self._goal_with_tasks("run the test")
        denied = lambda cmd, cwd, timeout: {"ok": False, "denied": True}
        result = goals.check_task(self.cfg, "g1", "t1",
                                  {"command": "pytest"}, command_runner=denied)
        self.assertFalse(result["passed"])
        self.assertIn("not approved", result["task"]["last_failure"]["summary"])

    def test_missing_runner_refuses_to_close(self):
        self._goal_with_tasks("run the test")
        result = goals.check_task(self.cfg, "g1", "t1", {"command": "pytest"})
        self.assertFalse(result["passed"])
        self.assertIn("no approved-shell path",
                      result["task"]["last_failure"]["summary"])

    def test_file_contains_closes_only_when_found(self):
        path = os.path.join(self.root, "auth.py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("def login():\n    pass\n")
        self._goal_with_tasks("add login")

        missing = goals.check_task(self.cfg, "g1", "t1",
                                   {"file": path, "contains": "def logout"})
        self.assertFalse(missing["passed"])

        found = goals.check_task(self.cfg, "g1", "t1",
                                 {"file": path, "contains": "def login"})
        self.assertTrue(found["passed"])
        self.assertEqual(found["task"]["status"], "done")

    def test_file_without_criteria_never_closes(self):
        path = os.path.join(self.root, "notes.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("hello\n")
        self._goal_with_tasks("re-read notes.txt")
        result = goals.check_task(self.cfg, "g1", "t1", {"file": path})
        self.assertFalse(result["passed"])
        self.assertIn("contains=", result["task"]["last_failure"]["summary"])

    def test_watch_baseline_closes_when_the_file_changes(self):
        path = os.path.join(self.root, "server.py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("old = True\n")
        goal = goals.add_goal(self.cfg, "Change the server")
        added = goals.add_task(self.cfg, goal["id"], "update server.py",
                               watch=path)
        self.assertTrue(added["task"]["baseline_sha"])

        unchanged = goals.check_task(self.cfg, goal["id"],
                                     added["task"]["id"], {"file": path})
        self.assertFalse(unchanged["passed"])
        self.assertIn("unchanged", unchanged["evidence"]["summary"])

        with open(path, "w", encoding="utf-8") as fh:
            fh.write("new = True\n")
        changed = goals.check_task(self.cfg, goal["id"],
                                   added["task"]["id"], {"file": path})
        self.assertTrue(changed["passed"])
        self.assertIn("changed", changed["evidence"]["summary"])

    def test_summary_lists_open_tasks_and_failures_only(self):
        goal = goals.add_goal(self.cfg, "Fix login", ["read auth.py",
                                                      "run the test"])
        goals.check_task(self.cfg, goal["id"], "t1",
                         {"command": "true"}, command_runner=_runner(True))
        goals.check_task(self.cfg, goal["id"], "t2",
                         {"command": "pytest -q"},
                         command_runner=_runner(False, code=2,
                                                stderr="2 failed"))
        summary = goals.summary(self.cfg)
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["goal"], "Fix login")
        self.assertEqual(summary[0]["open_tasks"], ["run the test"])
        self.assertEqual(summary[0]["done"], 1)
        self.assertIn("exited 2", summary[0]["last_failure"])

        goals.check_task(self.cfg, goal["id"], "t2",
                         {"command": "pytest -q"}, command_runner=_runner(True))
        self.assertEqual(goals.summary(self.cfg), [])

    def test_reopen_needs_new_evidence(self):
        goal = goals.add_goal(self.cfg, "Fix login", ["run the test"])
        goals.check_task(self.cfg, goal["id"], "t1",
                         {"command": "pytest"}, command_runner=_runner(True))
        reopened = goals.reopen(self.cfg, goal["id"], "t1")
        self.assertEqual(reopened["task"]["status"], "open")
        self.assertIsNone(reopened["task"]["evidence"])
        self.assertEqual(reopened["goal"]["status"], "open")

    def test_drop_removes_task_then_goal(self):
        goal = goals.add_goal(self.cfg, "Fix login", ["one", "two"])
        dropped = goals.drop(self.cfg, goal["id"], "t1")
        self.assertEqual([t["id"] for t in dropped["goal"]["tasks"]], ["t2"])
        dropped_goal = goals.drop(self.cfg, goal["id"])
        self.assertEqual(dropped_goal["dropped"], "goal")
        self.assertEqual(goals.load(self.cfg)["goals"], [])

    def test_unknown_refuses_cleanly(self):
        goals.add_goal(self.cfg, "Fix login", ["one"])
        with self.assertRaises(goals.GoalsError):
            goals.check_task(self.cfg, "nope", "t1", {"command": "true"})
        with self.assertRaises(goals.GoalsError):
            goals.check_task(self.cfg, "g1", "nope", {"command": "true"})


class GitEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # The plan file must not live inside the repo it is checking, or it
        # would make every worktree look dirty.
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        self.cfg = {"goals_path": os.path.join(self.tmp.name, "goals.json")}
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        self._write("app.py", "print('one')\n")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c",
                        "user.email=test@example.com", "commit", "-qm", "one"],
                       cwd=self.repo, check=True)

    def _write(self, name, text):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_changes_then_clean(self):
        goal = goals.add_goal(self.cfg, "Touch the repo", ["edit app.py"])

        clean = goals.check_task(self.cfg, goal["id"], "t1",
                                 {"git_repo": self.repo, "expect": "clean"})
        self.assertTrue(clean["passed"])

        self._write("app.py", "print('two')\n")
        changed = goals.check_task(self.cfg, goal["id"], "t1",
                                   {"git_repo": self.repo})
        self.assertTrue(changed["passed"])
        self.assertIn("1 changed path", changed["evidence"]["summary"])

    def test_expect_changes_fails_on_a_clean_tree(self):
        goal = goals.add_goal(self.cfg, "Touch the repo", ["edit app.py"])
        result = goals.check_task(self.cfg, goal["id"], "t1",
                                  {"git_repo": self.repo,
                                   "expect": "changes"})
        self.assertFalse(result["passed"])
        self.assertIn("0 changed path", result["evidence"]["summary"])

    def test_not_a_repository_reports_why(self):
        plain = os.path.join(self.tmp.name, "plain")
        os.makedirs(plain)
        goal = goals.add_goal(self.cfg, "Touch the repo", ["edit app.py"])
        result = goals.check_task(self.cfg, goal["id"], "t1",
                                  {"git_repo": plain})
        self.assertFalse(result["passed"])
        self.assertIn("not a git worktree", result["evidence"]["summary"])


class FakeShell:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def execute(self, command, args):
        self.calls.append((command, args))
        return {"ok": self.ok, "exit_code": 0 if self.ok else 1,
                "stdout": "ok" if self.ok else "", "stderr": "" if self.ok
                else "boom"}


class FakeManager:
    def __init__(self, plugin):
        self.plugin = plugin

    def get_plugin(self, name):
        return self.plugin if name == "ApprovedShellPlugin" else None


class FakeApp:
    def __init__(self, shell):
        self.cfg = {}
        self.plugin_manager = FakeManager(shell)


class GoalsPluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plugin = GoalsPlugin()
        self.plugin.set_config({"path": os.path.join(self.tmp.name, "g.json")})
        self.shell = FakeShell()
        self.plugin.set_app(FakeApp(self.shell))

    def test_plugin_creates_and_closes_a_task_through_the_shell(self):
        made = self.plugin.execute("add_goal", {
            "title": "Fix login", "tasks": ["run the test"]})
        self.assertTrue(made["ok"])
        checked = self.plugin.execute("check", {
            "goal": "g1", "task": "t1",
            "command": "pytest -q tests/test_auth.py"})
        self.assertTrue(checked["passed"])
        self.assertEqual(self.shell.calls[0][0], "run_command")
        self.assertEqual(self.shell.calls[0][1]["cmd"],
                         "pytest -q tests/test_auth.py")

        listed = self.plugin.execute("list", {})
        self.assertIn("[x] t1 run the test", listed["message"])

    def test_failed_check_is_reported_and_left_open(self):
        self.plugin.execute("add_goal", {"title": "Fix login",
                                         "tasks": ["run the test"]})
        self.shell.ok = False
        checked = self.plugin.execute("check", {
            "goal": "g1", "task": "t1", "command": "pytest -q"})
        self.assertFalse(checked["passed"])
        self.assertIn("still open", checked["message"])

    def test_check_without_evidence_is_refused(self):
        self.plugin.execute("add_goal", {"title": "Fix login",
                                         "tasks": ["run the test"]})
        refused = self.plugin.execute("check", {"goal": "g1", "task": "t1"})
        self.assertFalse(refused["ok"])
        self.assertIn("command, file, git_repo", refused["error"])


class SupervisorDossierTests(unittest.TestCase):
    def test_dossier_carries_open_goals(self):
        sup = Supervisor(cfg={"supervisor_enabled": False},
                         goals_provider=lambda: [{"goal": "Fix login",
                                                  "open_tasks": ["run test"]}])
        dossier = sup.dossier()
        self.assertEqual(dossier["goals"][0]["goal"], "Fix login")
        self.assertIn("Fix login", sup.build_prompt(dossier))

    def test_a_broken_goals_provider_is_silent(self):
        def broken():
            raise RuntimeError("no file")
        sup = Supervisor(cfg={}, goals_provider=broken)
        self.assertEqual(sup.dossier()["goals"], [])


if __name__ == "__main__":
    unittest.main()
