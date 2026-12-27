#!/usr/bin/env python3
"""Tests for the XDG application launcher plugin.

The tests use temporary .desktop files and a fake launch method. They do not
open a GUI, require a display, or depend on which desktop applications are
installed on the host.
"""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from plugins.app_launcher_plugin import AppLauncherPlugin

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


def write_desktop(path, name, exec_line, **extra):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={name}",
        f"Exec={exec_line}",
    ]
    for key, value in extra.items():
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class FakeLauncher(AppLauncherPlugin):
    def __init__(self):
        super().__init__()
        self.started = []

    def _launch(self, app, uri=None):
        self.started.append((app, uri))
        return {"ok": True, "method": "fake"}


print("--- plugin contract ---")
p = AppLauncherPlugin()
check("plugin instantiates", isinstance(p, AppLauncherPlugin))
check("name is stable", p.name == "AppLauncherPlugin")
check("description mentions desktop apps",
      "desktop" in p.get_description().lower())
check("commands are exposed",
      p.get_commands() == ["launch_app", "list_apps", "find_app", "close_app"],
      str(p.get_commands()))

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    write_desktop(
        root / "test-browser.desktop",
        "Test Browser",
        "/usr/bin/test-browser %U",
        GenericName="Web Browser",
        Keywords="internet;web;",
    )
    write_desktop(
        root / "test-editor.desktop",
        "Test Editor",
        "test-editor %F",
        GenericName="Text Editor",
    )
    write_desktop(
        root / "nested" / "test-files.desktop",
        "Test Files",
        "/usr/bin/test-files",
        GenericName="File Manager",
    )
    write_desktop(
        root / "hidden.desktop",
        "Hidden Test App",
        "/usr/bin/hidden-test",
        NoDisplay="true",
    )
    write_desktop(
        root / "no-exec.desktop",
        "No Exec Test App",
        "",
    )

    fake = FakeLauncher()
    fake.set_config({"desktop_dirs": [str(root)]})

    print("\n--- discovery and lookup ---")
    listed = fake.execute("list_apps", {})
    ids = {app["desktop_id"] for app in listed.get("apps", [])}
    check("list_apps succeeds", listed.get("ok") is True)
    check("temporary apps are discovered",
          {"test-browser", "test-editor", "nested-test-files"} <= ids)
    check("NoDisplay apps are hidden", "hidden" not in ids)
    check("desktop files without Exec are skipped", "no-exec" not in ids)

    found = fake.execute("find_app", {"query": "Test Browser"})
    check("find_app resolves a display name",
          found.get("ok") is True and found.get("count") == 1, str(found))
    check("find_app reports the desktop id",
          found.get("apps", [{}])[0].get("desktop_id") == "test-browser",
          str(found))
    check("generic name search works",
          fake.execute("find_app", {"query": "Text Editor"}).get("ok") is True)
    check("keyword search works",
          fake.execute("find_app", {"query": "internet"}).get("ok") is True)
    check("nested desktop ids are searchable",
          fake.execute("find_app", {"query": "Test Files"}).get("ok") is True)

    print("\n--- launch dispatch ---")
    res = fake.execute("launch_app", {"app_name": "Test Browser"})
    check("launch_app succeeds", res.get("ok") is True, str(res))
    check("the correct desktop entry was launched",
          fake.started and fake.started[0][0].desktop_id == "test-browser",
          str(fake.started))
    check("launch returns a useful message",
          "Test Browser" in res.get("message", ""), str(res))

    fake.started.clear()
    res = fake.execute("launch", {"app_name": "test-browser"})
    check("launch alias accepts a desktop id",
          res.get("ok") is True and fake.started[0][0].desktop_id == "test-browser",
          str(res))

    fake.started.clear()
    res = fake.execute("open", {"application": "Test Editor"})
    check("open alias accepts the application argument",
          res.get("ok") is True and fake.started[0][0].desktop_id == "test-editor",
          str(res))

    fake.started.clear()
    res = fake.execute("launch_app", {
        "app_name": "Test Browser",
        "uri": "https://example.com",
    })
    check("URI is forwarded to the desktop launcher",
          res.get("ok") is True and fake.started[0][1] == "https://example.com",
          str(fake.started))

    fake.started.clear()
    res = fake.execute("launch_app", {"app_name": "Definitely Not Installed"})
    check("unknown app fails clearly",
          res.get("ok") is False and "No installed application" in res.get("error", ""),
          str(res))
    check("unknown app does not launch anything", not fake.started)

    fake.started.clear()
    res = fake.execute("launch_app", {"app_name": "Test Browser; touch /tmp/nope"})
    check("shell-like names are not treated as commands",
          res.get("ok") is False and not fake.started, str(res))

    write_desktop(
        root / "duplicate-a.desktop",
        "Duplicate Test App",
        "/usr/bin/duplicate-a",
    )
    write_desktop(
        root / "duplicate-b.desktop",
        "Duplicate Test App",
        "/usr/bin/duplicate-b",
    )
    fake.started.clear()
    res = fake.execute("launch_app", {"app_name": "Duplicate Test App"})
    check("ambiguous app names are refused",
          res.get("ok") is False and "more than one" in res.get("error", ""),
          str(res))
    check("ambiguous names do not launch anything", not fake.started)

    missing = fake.execute("launch_app", {})
    check("missing app_name fails clearly",
          missing.get("ok") is False and "app_name is required" in missing.get("error", ""),
          str(missing))

    print("\n--- launcher command construction ---")
    app = fake._scan_apps()
    browser = next(item for item in app if item.desktop_id == "test-browser")
    with patch("plugins.app_launcher_plugin.shutil.which") as which, \
            patch("plugins.app_launcher_plugin.subprocess.run") as run:
        which.side_effect = lambda name: "/usr/bin/gio" if name == "gio" else None
        run.return_value.returncode = 0
        run.return_value.stdout = ""
        run.return_value.stderr = ""
        launched = AppLauncherPlugin._launch(
            fake, browser, "https://example.com")
    check("gio launch is preferred", launched.get("method") == "gio launch",
          str(launched))
    check("gio launch receives the desktop path and URI",
          run.call_args.args[0] == [
              "/usr/bin/gio", "launch", browser.path, "https://example.com"],
          str(run.call_args))

    argv, env = fake._exec_argv(
        "env TEST_FLAG=1 /usr/bin/demo --title 100%% %U", "https://example.com")
    check("Exec fallback expands %% and substitutes %U",
          argv == ["/usr/bin/demo", "--title", "100%", "https://example.com"],
          str(argv))
    check("Exec fallback preserves env assignments",
          env.get("TEST_FLAG") == "1", str(env))

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
    sys.exit(1)
