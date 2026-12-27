#!/usr/bin/env python3
"""app_launcher_plugin.py - launch installed desktop applications.

This plugin resolves applications from the XDG ``.desktop`` directories and
starts them with ``gio launch`` (falling back to ``gtk-launch`` and then the
desktop file's ``Exec`` line). It never passes an application name through a
shell, so a name containing punctuation cannot become a shell command.

Commands:
  - launch_app: launch an installed application by name or desktop id
  - list_apps: list visible installed applications
  - find_app: search installed applications by name, generic name, or keyword
  - close_app: close a running application by name

Example:
  plugin.execute("launch_app", {"app_name": "Firefox"})
"""

from __future__ import annotations

import configparser
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sepian_plugin import SepianPlugin

DEFAULT_DESKTOP_DIRS = ("/usr/local/share/applications",
                        "/usr/share/applications")
_FIELD_CODE_RE = re.compile(r"%[fFuUidDnNickvm]")


def _norm(value: Any) -> str:
    """Normalise a user-facing name for case/punctuation-insensitive matches."""
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _truthy(value: Any) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class DesktopApp:
    desktop_id: str
    name: str
    generic_name: str
    path: str
    exec_line: str
    executable: str
    keywords: Tuple[str, ...]
    terminal: bool

    def as_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "desktop_id": self.desktop_id,
            "desktop_file": self.path,
            "generic_name": self.generic_name,
            "executable": self.executable,
            "keywords": list(self.keywords),
            "terminal": self.terminal,
        }


class AppLauncherPlugin(SepianPlugin):
    """Launch local graphical applications from their .desktop entries."""

    def __init__(self):
        super().__init__()
        self.name = "AppLauncherPlugin"
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin surface
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Launches installed desktop applications by name. Finds apps from "
            "XDG .desktop entries and starts the Exec line without a shell, "
            "with gio/gtk-launch as a fallback."
        )

    def get_commands(self) -> List[str]:
        return ["launch_app", "list_apps", "find_app", "close_app"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "desktop_dirs": [],
            "launch_timeout": 10.0,
            "max_results": 100,
            "allow_executables": True,
        }

    def on_config_update(self):
        cfg = self.config if isinstance(self.config, dict) else {}
        dirs = cfg.get("desktop_dirs") or cfg.get("extra_desktop_dirs") or []
        if isinstance(dirs, str):
            dirs = [dirs]
        self.desktop_dirs: List[str] = []
        for raw in dirs:
            if not isinstance(raw, str) or not raw.strip():
                continue
            path = os.path.expanduser(raw.strip())
            if path not in self.desktop_dirs:
                self.desktop_dirs.append(path)

        try:
            self.launch_timeout = max(
                1.0, min(60.0, float(cfg.get("launch_timeout", 10.0))))
        except (TypeError, ValueError):
            self.launch_timeout = 10.0
        try:
            self.max_results = max(1, min(500, int(cfg.get("max_results", 100))))
        except (TypeError, ValueError):
            self.max_results = 100
        self.allow_executables = bool(cfg.get("allow_executables", True))

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if cmd in ("launch", "open", "start", "launch_app", "open_app",
                   "start_app"):
            return self._cmd_launch(args)
        if cmd in ("list", "apps", "list_apps"):
            return self._cmd_list(args)
        if cmd in ("find", "search", "search_apps", "find_app"):
            return self._cmd_find(args)
        if cmd in ("close", "stop", "close_app", "stop_app"):
            return self._cmd_close(args)
        return {
            "ok": False,
            "error": (
                f"Unknown AppLauncherPlugin command {command!r}. Available: "
                + ", ".join(self.get_commands())
            ),
        }

    # ------------------------------------------------------------------
    # Desktop entry discovery
    # ------------------------------------------------------------------

    def _application_dirs(self) -> List[Path]:
        dirs: List[Path] = []

        data_home = os.environ.get("XDG_DATA_HOME")
        if data_home:
            dirs.append(Path(data_home).expanduser() / "applications")
        else:
            dirs.append(Path.home() / ".local" / "share" / "applications")

        data_dirs = os.environ.get("XDG_DATA_DIRS")
        if not data_dirs:
            data_dirs = ":".join(DEFAULT_DESKTOP_DIRS)
        for raw in data_dirs.split(":"):
            if raw.strip():
                dirs.append(Path(raw).expanduser() / "applications")

        for raw in self.desktop_dirs:
            dirs.append(Path(raw).expanduser())

        unique: List[Path] = []
        seen = set()
        for directory in dirs:
            key = str(directory)
            if key not in seen:
                seen.add(key)
                unique.append(directory)
        return unique

    @staticmethod
    def _desktop_id(path: Path, root: Path) -> str:
        try:
            relative = path.relative_to(root)
        except ValueError:
            relative = Path(path.name)
        stem = relative.with_suffix("")
        return str(stem).replace(os.sep, "-")

    @staticmethod
    def _current_desktops() -> set:
        raw = os.environ.get("XDG_CURRENT_DESKTOP", "")
        return {
            item.strip().casefold()
            for item in raw.replace(":", ";").split(";")
            if item.strip()
        }

    @staticmethod
    def _localized(parser: configparser.ConfigParser, key: str) -> str:
        """Return a Name/GenericName value, preferring the current locale."""
        locale = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") \
            or os.environ.get("LANG") or ""
        locale = locale.split(".", 1)[0]
        candidates = []
        if locale:
            candidates.extend((f"{key}[{locale}]", f"{key}[{locale.split('_')[0]}]"))
        candidates.append(key)
        for candidate in candidates:
            value = parser.get("Desktop Entry", candidate, fallback="").strip()
            if value:
                return value
        return ""

    @staticmethod
    def _exec_argv(exec_line: str, uri: Optional[str] = None
                   ) -> Tuple[List[str], Dict[str, str]]:
        """Turn a desktop Exec line into an argv list and extra environment.

        This is only used when both gio and gtk-launch are unavailable. Field
        codes are removed, with %% preserved as a literal percent sign.
        """
        try:
            tokens = shlex.split(exec_line, posix=True)
        except ValueError:
            return [], {}
        # A few desktop files wrap the real command in `env VAR=...`.
        if tokens and tokens[0] == "env":
            tokens = tokens[1:]

        env: Dict[str, str] = {}
        argv: List[str] = []
        uri_used = False
        for token in tokens:
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", token):
                key, value = token.split("=", 1)
                env[key] = value
                continue

            def replace(match: re.Match) -> str:
                nonlocal uri_used
                code = match.group(0)
                if code == "%%":
                    return "%"
                if code in ("%f", "%F", "%u", "%U"):
                    if uri and not uri_used:
                        uri_used = True
                        return uri
                    return ""
                # %i, %c, %k, %d, %D, %n, %N, %v, %m are launcher metadata.
                return ""

            expanded = _FIELD_CODE_RE.sub(replace, token)
            expanded = expanded.replace("%%", "%")
            if expanded:
                argv.append(expanded)

        if uri and not uri_used:
            argv.append(uri)
        if not argv:
            return [], env
        return argv, env

    def _read_desktop(self, path: Path, root: Path) -> Optional[DesktopApp]:
        try:
            parser = configparser.RawConfigParser(
                interpolation=None, strict=False)
            parser.optionxform = str
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                parser.read_file(handle)
        except (OSError, configparser.Error):
            return None

        if not parser.has_section("Desktop Entry"):
            return None

        def get(key: str, default: str = "") -> str:
            return parser.get("Desktop Entry", key, fallback=default).strip()

        if get("Type", "Application") != "Application":
            return None
        if _truthy(get("Hidden")) or _truthy(get("NoDisplay")):
            return None

        current = self._current_desktops()
        only_in = {
            item.strip().casefold()
            for item in get("OnlyShowIn").split(";")
            if item.strip()
        }
        not_in = {
            item.strip().casefold()
            for item in get("NotShowIn").split(";")
            if item.strip()
        }
        if current and only_in and not (current & only_in):
            return None
        if current and not_in and (current & not_in):
            return None

        exec_line = get("Exec")
        if not exec_line:
            return None

        try_exec = get("TryExec")
        if try_exec:
            found = (os.path.isabs(try_exec) and os.access(try_exec, os.X_OK)) \
                or bool(shutil.which(try_exec))
            if not found:
                return None

        name = self._localized(parser, "Name")
        if not name:
            return None
        argv, _ = self._exec_argv(exec_line)
        executable = argv[0] if argv else ""
        if not executable:
            return None

        keywords = tuple(
            item.strip()
            for item in parser.get(
                "Desktop Entry", "Keywords", fallback="").split(";")
            if item.strip()
        )
        return DesktopApp(
            desktop_id=self._desktop_id(path, root),
            name=name,
            generic_name=self._localized(parser, "GenericName"),
            path=str(path),
            exec_line=exec_line,
            executable=executable,
            keywords=keywords,
            terminal=_truthy(get("Terminal")),
        )

    def _scan_apps(self) -> List[DesktopApp]:
        apps: Dict[str, DesktopApp] = {}
        for root in self._application_dirs():
            if not root.is_dir():
                continue
            try:
                paths = sorted(root.rglob("*.desktop"))
            except OSError:
                continue
            for path in paths:
                if not path.is_file():
                    continue
                app = self._read_desktop(path, root)
                if app is not None and app.desktop_id not in apps:
                    # Earlier XDG locations take precedence; do not let a
                    # user override in a later directory silently replace it.
                    apps[app.desktop_id] = app
        return sorted(apps.values(), key=lambda item: (item.name.casefold(),
                                                       item.desktop_id))

    # ------------------------------------------------------------------
    # Matching
    # ------------------------------------------------------------------

    @staticmethod
    def _desktop_terms(app: DesktopApp) -> List[str]:
        terms = [
            _norm(app.name),
            _norm(app.desktop_id),
            _norm(Path(app.desktop_id).name),
            _norm(Path(app.executable).name),
            _norm(app.generic_name),
        ]
        terms.extend(_norm(keyword) for keyword in app.keywords)
        return [term for term in terms if term]

    def _score(self, app: DesktopApp, query: str) -> int:
        q = _norm(query)
        if not q:
            return 0
        name = _norm(app.name)
        desktop_id = _norm(app.desktop_id)
        executable = _norm(Path(app.executable).name)
        generic = _norm(app.generic_name)
        keywords = [_norm(keyword) for keyword in app.keywords]

        if q == name or q == desktop_id:
            return 100
        if q == executable:
            return 96
        if q in (name, desktop_id, executable):
            return 94
        if name.startswith(q) or desktop_id.startswith(q):
            return 88
        if q in name or q in desktop_id or q in executable:
            return 82
        if any(q == keyword for keyword in keywords):
            return 80
        if generic and q == generic:
            return 78
        if generic and q in generic:
            return 68
        if any(q in keyword for keyword in keywords):
            return 64
        # Allow a multi-word query to match individual words in the name.
        if len(q) >= 3 and all(part in name for part in q.split()):
            return 60
        return 0

    def _match_apps(self, query: str) -> List[DesktopApp]:
        apps = self._scan_apps()
        scored = [(self._score(app, query), app) for app in apps]
        scored = [(score, app) for score, app in scored if score]
        if not scored:
            return []
        best = max(score for score, _ in scored)
        return [app for score, app in scored if score == best]

    @staticmethod
    def _suggestions(apps: Sequence[DesktopApp], limit: int = 8) -> str:
        return ", ".join(
            f"{app.name} ({app.desktop_id})" for app in apps[:limit])

    # ------------------------------------------------------------------
    # Launching
    # ------------------------------------------------------------------

    def _launch_env(self) -> Dict[str, str]:
        """Return an environment that can open a window on the user's desktop.

        A systemd user service can start without DISPLAY/XAUTHORITY even when
        the desktop session has them. Without them a GUI app exits at once,
        and `gio launch` still exits 0, so the launch looks successful.
        """
        env = os.environ.copy()
        if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
            runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
            wayland = os.path.join(runtime, "wayland-0")
            if os.path.exists(wayland):
                env["WAYLAND_DISPLAY"] = "wayland-0"
            else:
                try:
                    sockets = sorted(
                        name for name in os.listdir("/tmp/.X11-unix")
                        if name.startswith("X") and name[1:].isdigit())
                except OSError:
                    sockets = []
                if sockets:
                    env["DISPLAY"] = ":" + sockets[0][1:]
        if not env.get("XAUTHORITY"):
            runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
            for candidate in (os.path.join(runtime, "gdm", "Xauthority"),
                              os.path.join(runtime, "Xauthority"),
                              os.path.join(Path.home(), ".Xauthority")):
                if os.path.exists(candidate):
                    env["XAUTHORITY"] = candidate
                    break
        return env

    def _run_launcher(self, argv: Sequence[str], env: Optional[Dict[str, str]] = None
                      ) -> Tuple[int, str]:
        try:
            proc = subprocess.run(
                list(argv),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=self.launch_timeout,
                env=env,
                start_new_session=True,
            )
        except subprocess.TimeoutExpired:
            return 124, f"launcher timed out after {self.launch_timeout:g}s"
        except OSError as exc:
            return 127, str(exc)
        detail = (proc.stderr or proc.stdout or "").strip()
        if len(detail) > 500:
            detail = detail[-500:]
        return proc.returncode, detail

    def _start_via_exec(self, app: DesktopApp, uri: Optional[str]
                        ) -> Tuple[bool, str]:
        argv, extra_env = self._exec_argv(app.exec_line, uri)
        if not argv:
            return False, "desktop file has no runnable Exec line"
        executable = argv[0]
        if not (os.path.isabs(executable) and os.access(executable, os.X_OK)) \
                and not shutil.which(executable):
            return False, f"executable not found: {executable}"
        env = dict(self._launch_env())
        env.update(extra_env)
        try:
            subprocess.Popen(
                argv,
                cwd=str(Path.home()),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            return False, str(exc)
        return True, "desktop Exec"

    def _launch(self, app: DesktopApp, uri: Optional[str] = None
                ) -> Dict[str, Any]:
        errors: List[str] = []
        launch_env = self._launch_env()

        # Start the Exec line first: it detaches at once and reports a real
        # failure (missing binary, no display). gio launch can wait for the
        # app to exit or return 0 after the app dies at startup.
        if self.allow_executables:
            started, detail = self._start_via_exec(app, uri)
            if started:
                return {"ok": True, "method": f"Exec fallback ({detail})"}
            errors.append(f"Exec fallback failed: {detail}")
        else:
            errors.append("Exec fallback disabled")

        gio = shutil.which("gio")
        if gio and (launch_env.get("DISPLAY") or launch_env.get("WAYLAND_DISPLAY")):
            argv = [gio, "launch", app.path]
            if uri:
                argv.append(uri)
            code, detail = self._run_launcher(argv, env=launch_env)
            if code == 0:
                return {"ok": True, "method": "gio launch"}
            errors.append(f"gio launch exited {code}" + (f": {detail}" if detail else ""))

        gtk = shutil.which("gtk-launch")
        if gtk and (launch_env.get("DISPLAY") or launch_env.get("WAYLAND_DISPLAY")):
            argv = [gtk, app.desktop_id]
            if uri:
                argv.append(uri)
            code, detail = self._run_launcher(argv, env=launch_env)
            if code == 0:
                return {"ok": True, "method": "gtk-launch"}
            errors.append(f"gtk-launch exited {code}" + (f": {detail}" if detail else ""))

        return {
            "ok": False,
            "error": (
                f"Could not launch {app.name!r}. "
                + "; ".join(errors)
            ),
        }

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    @staticmethod
    def _arg(args: Dict[str, Any], *names: str) -> Optional[str]:
        for name in names:
            value = args.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        return None

    def _cmd_launch(self, args: Dict[str, Any]) -> Dict[str, Any]:
        app_name = self._arg(args, "app_name", "app", "application", "name",
                             "query")
        if not app_name:
            return {
                "ok": False,
                "error": "app_name is required (use list_apps to see installed applications)",
            }
        uri = self._arg(args, "uri", "url")
        matches = self._match_apps(app_name)
        if not matches:
            suggestions = self._suggestions(self._scan_apps()[:8])
            return {
                "ok": False,
                "error": (
                    f"No installed application matched {app_name!r}."
                    + (f" Some installed apps: {suggestions}." if suggestions else "")
                ),
            }
        if len(matches) > 1:
            return {
                "ok": False,
                "error": (
                    f"{app_name!r} matches more than one application: "
                    + self._suggestions(matches, 12)
                    + ". Use the desktop id to choose one."
                ),
            }

        app = matches[0]
        result = self._launch(app, uri)
        if not result.get("ok"):
            return {
                "ok": False,
                "error": result.get("error", "launch failed"),
                "app": app.name,
                "desktop_id": app.desktop_id,
            }
        self.notify_status(f"Launched {app.name}")
        return {
            "ok": True,
            "app": app.name,
            "desktop_id": app.desktop_id,
            "method": result.get("method", ""),
            "message": f"Launched {app.name}.",
        }

    def _cmd_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        apps = self._scan_apps()
        limit = self.max_results
        try:
            if args.get("limit") is not None:
                limit = max(1, min(500, int(args["limit"])))
        except (TypeError, ValueError):
            pass
        visible = [app.as_dict() for app in apps[:limit]]
        return {
            "ok": True,
            "count": len(apps),
            "returned": len(visible),
            "apps": visible,
        }

    def _cmd_find(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = self._arg(args, "query", "q", "app_name", "name")
        if not query:
            return {"ok": False, "error": "query is required"}
        matches = self._match_apps(query)
        if not matches:
            suggestions = self._suggestions(self._scan_apps()[:8])
            return {
                "ok": False,
                "query": query,
                "count": 0,
                "error": (
                    f"No installed application matched {query!r}."
                    + (f" Some installed apps: {suggestions}." if suggestions else "")
                ),
            }
        return {
            "ok": True,
            "query": query,
            "count": len(matches),
            "apps": [
                app.as_dict()
                for app in matches[:self.max_results]
            ],
        }

    def _cmd_close(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Close an application by name."""
        app_name = self._arg(args, "app_name", "name", "q")
        if not app_name:
            return {"ok": False, "error": "app_name is required"}

        try:
            # Use pgrep to find the PID of the process matching the name
            # -f matches against the full command line
            result = subprocess.run(
                ["pgrep", "-f", app_name], 
                capture_output=True, 
                text=True, 
                check=False
            )
            
            pids = result.stdout.strip().split()
            if not pids:
                return {"ok": False, "error": f"No running process found matching {app_name!r}"}

            for pid in pids:
                subprocess.run(["kill", pid], check=True)
            
            self.notify_status(f"Closed {app_name}")
            return {"ok": True, "message": f"Closed {len(pids)} process(es) matching {app_name!r}"}
        except Exception as e:
            return {"ok": False, "error": f"Failed to close {app_name!r}: {str(e)}"}


if __name__ == "__main__":  # smoke test
    plugin = AppLauncherPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
    print(plugin.get_default_config())
    print(len(plugin._scan_apps()), "visible .desktop applications")
