"""SepianApp mixin: shell and dev approval modals, the pending
approvals list, dev mode, and the dev workflow prompt.
"""

import os
import subprocess
import sys
import threading
import tkinter as tk

from tkinter import ttk, scrolledtext, font, messagebox, filedialog

class AppApproval:
    """SepianApp mixin: shell and dev approval modals, the pending
    approvals list, dev mode, and the dev workflow prompt.
    """
    def _register_approval_modal(self, dlg, owner):
        """
        Handles approval modal registration. Prevents modals from appearing
        stuck by reusing the existing Toplevel if applicable.

        Race-safety: after a modal is closed, Tk processes its Destroy
        event lazily. If a new approval request comes in before the Tk
        event loop has run the destroy, winfo_exists still reports True
        on the old widget. Without the extra check below, that causes
        subsequent tool calls to be silently denied because an approval
        is already pending.
        """
        with self._approval_modal_lock:
            existing = self._approval_modal
            existing_owner = self._approval_modal_owner
            if existing is not None:
                # Probe the existing widget. If it no longer exists, or
                # it's been destroyed but the event hasn't drained yet,
                # clear the stale registration and let this one proceed.
                stale = False
                try:
                    if not existing.winfo_exists():
                        stale = True
                except Exception:
                    stale = True
                if not stale:
                    # Instead of refusing, destroy the existing modal and proceed
                    try:
                        existing.destroy()
                    except Exception:
                        pass
                    # fall through to register new modal
            self._approval_modal = dlg
            self._approval_modal_owner = owner
            return True, owner

    def _clear_approval_modal(self, dlg):
        with self._approval_modal_lock:
            if self._approval_modal is dlg:
                self._approval_modal = None
                self._approval_modal_owner = ""

    def _shell_approval_request(self, payload):
        """
        thread, blocks until the user decides, returns a decision dict.

        Both ApprovedShellPlugin and SelfDevPlugin use this callback.
        Payloads with kind=='shell_command' or kind=='desktop_input' get the
        command-style modal; everything else gets the dev-style modal.
        """
        result_box = {"value": None}
        done = threading.Event()

        def show():
            try:
                kind = payload.get("kind", "")
                if kind in ("shell_command", "desktop_input"):
                    result_box["value"] = self._show_shell_approval(payload)
                else:
                    result_box["value"] = self._show_dev_approval(payload)
                    print(f"[DEBUG] _dev_approval_request show result: {result_box["value"]}")
            except Exception as e:
                result_box["value"] = {"ok": False, "decision": "deny",
                                       "error": f"approval UI error: {e}"}
            finally:
                done.set()

        # Two ways to reach the modal, and the second one matters:
        #   * called from a worker thread -> marshal with after(0, show)
        #     and wait for it to finish.
        #   * already ON the Tk thread (a bus listener marshalled us here
        #     with master.after(0, ...)) -> run show() INLINE. Scheduling
        #     it and then blocking in done.wait() deadlocks: wait() runs
        #     inside the Tk callback, so the very event loop that has to
        #     execute show() is the one we are blocking. Before approvals
        #     stopped expiring, the 90s timeout eventually released that
        #     lock (and silently denied the edit); with no deadline the
        #     freeze is permanent — the UI goes dead and no dialog ever
        #     appears. _show_*_approval opens its own nested
        #     wait_window() loop, so the interface keeps pumping while
        #     David decides.
        try:
            if threading.current_thread() is threading.main_thread():
                show()
            else:
                self.master.after(0, show)
        except Exception as e:
            return {"ok": False, "decision": "deny",
                    "error": f"failed to schedule approval UI: {e}"}

        # Approvals never expire: the request sits here until David
        # decides, however long that takes — a forgotten modal must not
        # auto-deny an edit he meant to approve. The 1s poll exists only
        # so a shutdown can release this worker.
        while not done.wait(timeout=1.0):
            if self._shutting_down:
                print("[DEBUG] _dev_approval_request: shutting down")
                return {"ok": False, "decision": "deny",
                        "error": "shutting down"}
        return result_box["value"] or {"ok": False, "decision": "deny"}
        print(f"[DEBUG] _dev_approval_request returning {result_box["value"]}")

    def _show_shell_approval(self, payload):
        """
        Shows cmd, cwd, timeout, reason; three buttons: Deny, Approve,
        Approve+sticky (when sticky_enabled). Returns:
            {"ok": True,  "decision": "approve"}
            {"ok": True,  "decision": "sticky"}
            {"ok": False, "decision": "deny"}
        """
        if self._shutting_down:
            return {"ok": False, "decision": "deny", "error": "shutting down"}
        if not self._tk_usable():
            return self._show_shell_approval_chat(payload)

        is_desktop = payload.get("kind") == "desktop_input"
        decision = {"ok": False, "decision": "deny"}
        parent = self.master
        dlg = tk.Toplevel(parent)
        dlg.title("Sepian: Approve Desktop Input" if is_desktop
                  else "Sepian: Approve Shell Command")
        dlg.configure(bg="#111111")
        dlg.transient(parent)
        dlg.resizable(True, True)
        # Register modal BEFORE raising so a duplicate request sees it.
        registered, _owner = self._register_approval_modal(
            dlg, "desktop" if is_desktop else "shell")
        if not registered:
            # Another approval modal is already on-screen; raise it and
            # refuse this one so we don't bury the existing prompt.
            dlg.destroy()
            return {"ok": False, "decision": "deny",
                    "error": "another approval is already pending — "
                             "approve or deny that one first"}
        # Make sure we clear the registration when this dialog goes away.
        dlg.bind("<Destroy>", lambda e: self._clear_approval_modal(dlg))
        # --- Robustly raise the modal so the user can actually see/click it.
        # On some WMs (notably Wayland) `transient` + `grab_set` alone leaves
        # the dialog hidden behind the main window, which makes it look like
        # approval is "stuck" until the 5-minute timeout fires.
        try:
            dlg.attributes("-topmost", True)
        except Exception:
            pass
        try:
            dlg.grab_set()
        except Exception:
            pass
        try:
            dlg.lift()
        except Exception:
            pass
        try:
            dlg.focus_force()
        except Exception:
            pass
        try:
            dlg.update_idletasks()
        except Exception:
            pass
        try:
            parent.update_idletasks()
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = 720, 420
            dlg.geometry(f"{w}x{h}+{px + max(0,(pw-w)//2)}+{py + max(0,(ph-h)//3)}")
        except Exception:
            dlg.geometry("720x420")
        dlg.minsize(520, 320)
        # Clear topmost once the user has actually engaged with the dialog,
        # so it doesn't permanently cover other windows.
        def _release_topmost(_evt=None):
            try:
                dlg.attributes("-topmost", False)
            except Exception:
                pass
        try:
            dlg.bind("<FocusIn>", _release_topmost)
        except Exception:
            pass

        mono = font.Font(family="DejaVu Sans Mono", size=10)
        body = font.Font(family="Segoe UI", size=10)
        title = font.Font(family="Segoe UI", size=13, weight="bold")

        tk.Label(dlg,
                 text=("The model wants to control the desktop."
                       if is_desktop
                       else "The model wants to run a shell command."),
                 bg="#111111", fg="#ff6666", font=title).pack(pady=(14, 6))

        # Command box
        body_frame = tk.Frame(dlg, bg="#1a1a1a", bd=1, relief="sunken")
        body_frame.pack(fill="x", padx=14, pady=(2, 6))
        txt = scrolledtext.ScrolledText(body_frame, height=4,
                                        bg="#1a1a1a", fg="#e0e0e0",
                                        insertbackground="#e0e0e0",
                                        font=mono, wrap="word",
                                        relief="flat", bd=4)
        txt.pack(fill="x")
        txt.insert("1.0", payload.get("cmd", ""))
        txt.configure(state="disabled")

        # Metadata
        if is_desktop:
            meta_parts = [f"action: {payload.get('action', '?')}",
                          f"backend: {payload.get('backend', 'auto')}"]
            if payload.get("target"):
                meta_parts.append(f"target: {payload['target']}")
        else:
            meta_parts = [f"cwd: {payload.get('cwd') or '(default)'}",
                          f"timeout: {payload.get('timeout', '?')}s"]
        if payload.get("reason"):
            meta_parts.append(f"reason: {payload['reason']}")
        tk.Label(dlg, text="   |   ".join(meta_parts),
                 bg="#111111", fg="#999999", font=body).pack(pady=(0, 8))

        tk.Label(dlg,
                 text="Approve with Enter, Deny with Escape.",
                 bg="#111111", fg="#777777", font=body).pack(pady=(0, 8))

        btn_frame = tk.Frame(dlg, bg="#111111")
        btn_frame.pack(side="bottom", fill="x", padx=14, pady=14)

        def choose(d):
            decision["decision"] = d
            decision["ok"] = (d in ("approve", "sticky"))
            try: dlg.grab_release()
            except Exception: pass
            dlg.destroy()

        # Desktop input is never sticky: every pointer/key action needs its
        # own consent. Shell commands keep their existing sticky option.
        sticky_on = False
        sticky_secs = 300
        if not is_desktop:
            try:
                shell = self.plugin_manager.get_plugin("ApprovedShellPlugin")
                if shell is not None:
                    sticky_on = bool(shell.config.get("sticky_enabled", False))
                    sticky_secs = int(shell.config.get("sticky_window_seconds", 300))
            except Exception:
                pass

        tk.Button(btn_frame, text="  Deny  ",
                  command=lambda: choose("deny"),
                  bg="#552222", fg="white", activebackground="#883333",
                  activeforeground="white", relief="flat", padx=14, pady=8,
                  font=body).pack(side="right", padx=(6, 0))
        sticky_label = (f"Approve + sticky ({sticky_secs}s)" if sticky_on
                        else "Approve + sticky (off)")
        tk.Button(btn_frame, text=sticky_label,
                  command=lambda: choose("sticky") if sticky_on else choose("approve"),
                  bg="#225522", fg="white", activebackground="#338833",
                  activeforeground="white", relief="flat", padx=14, pady=8,
                  font=body,
                  state=("normal" if sticky_on else "disabled")).pack(side="right", padx=(6, 0))
        tk.Button(btn_frame, text="  Approve (once)  ",
                  command=lambda: choose("approve"),
                  bg="#224488", fg="white", activebackground="#336699",
                  activeforeground="white", relief="flat", padx=14, pady=8,
                  font=body).pack(side="right", padx=(6, 0))

        dlg.bind("<Return>", lambda e: choose("approve"))
        dlg.bind("<Escape>", lambda e: choose("deny"))
        # Closing the dialog via the window manager X button counts as deny.
        try:
            dlg.protocol("WM_DELETE_WINDOW", lambda: choose("deny"))
        except Exception:
            pass

        try:
            parent.wait_window(dlg)
        except Exception:
            pass
        return decision

    def _show_shell_approval_chat(self, payload):
        # If the user has explicitly disabled chat fallback, deny rather
        # than hang the worker thread waiting for /approve.
        if not bool(self.cfg.get("dev_chat_fallback_enabled", True)):
            # NOTE: _after() takes positional args; True -> system=True on _display.
            self._after(0, self._display, "System",
                        "Chat fallback approvals are disabled in Settings; "
                        "denying shell command. Enable "
                        "dev_chat_fallback_enabled to allow /approve.",
                        True)
            return {"ok": False, "decision": "deny",
                    "error": "chat fallback disabled in settings"}
        is_desktop = payload.get("kind") == "desktop_input"
        body = []
        body.append("[DESKTOP INPUT APPROVAL REQUIRED]" if is_desktop
                    else "[SHELL APPROVAL REQUIRED]")
        body.append(f"cmd: {payload.get('cmd')}")
        if is_desktop:
            body.append(f"action: {payload.get('action', '?')}")
            body.append(f"backend: {payload.get('backend', 'auto')}")
            if payload.get("target"):
                body.append(f"target: {payload['target']}")
        else:
            body.append(f"cwd: {payload.get('cwd') or '(default)'}")
            body.append(f"timeout: {payload.get('timeout')}s")
        if payload.get("reason"):
            body.append(f"reason: {payload['reason']}")
        body.append("Type /approve, /sticky, or /reject in chat to decide.")

        self._after(0, self._display, "System", "\n".join(body), True)

        result_box = {"value": None}
        done = threading.Event()
        if not hasattr(self, "_shell_chat_waiters"):
            self._shell_chat_waiters = {}
        self._shell_chat_waiters["shell"] = (done, result_box)

        # Never expires — waits for /approve <id> however long it takes.
        while not done.wait(timeout=1.0):
            if self._shutting_down:
                self._shell_chat_waiters.pop("shell", None)
                return {"ok": False, "decision": "deny",
                        "error": "shutting down"}
        return result_box["value"] or {"ok": False, "decision": "deny"}

    def _handle_shell_chat_command(self, verb):
        if not hasattr(self, "_shell_chat_waiters"):
            return False
        entry = self._shell_chat_waiters.pop("shell", None)
        if not entry:
            return False
        # Honour dev_chat_fallback_enabled for the shell path too.
        if not bool(self.cfg.get("dev_chat_fallback_enabled", True)):
            if not self._tk_usable():
                self._display("System",
                              "Chat fallback approvals are disabled in "
                              "Settings.",
                              system=True)
                # Wake the waiter with a deny so it doesn't hang.
                done, result_box = entry
                result_box["value"] = {"ok": False, "decision": "deny",
                                       "error": "chat fallback disabled"}
                done.set()
                return True
        done, result_box = entry
        if verb == "/approve":
            result_box["value"] = {"ok": True, "decision": "approve"}
        elif verb == "/sticky":
            result_box["value"] = {"ok": True, "decision": "sticky"}
        else:
            result_box["value"] = {"ok": False, "decision": "deny"}
        done.set()
        self._after(0, self._display, "System",
                    f"Approval {verb} -> {result_box['value']['decision']}",
                    True)  # system=True (positional)
        return True

    def _dev_approval_request(self, payload):
        """
        thread, blocks (via threading.Event) until the user decides, and
        returns a decision dict.
        """
        print(f"[DEBUG] _dev_approval_request payload: {payload}")
        result_box = {"value": None}
        done = threading.Event()

        def show():
            try:
                result_box["value"] = self._show_dev_approval(payload)
            except Exception as e:
                result_box["value"] = {"ok": False, "decision": "deny",
                                       "error": f"approval UI error: {e}"}
            finally:
                done.set()

        # We're normally on a worker thread — marshal to the Tk main
        # thread. If we are ALREADY on it, run show() inline instead:
        # see the deadlock note in _shell_approval_request. The bus
        # listener _handle_show_approval_modal is what lands us here
        # from the Tk thread, and scheduling show() from a Tk callback
        # that then blocks would freeze the event loop forever.
        try:
            if threading.current_thread() is threading.main_thread():
                show()
            else:
                self.master.after(0, show)
        except Exception as e:
            return {"ok": False, "decision": "deny",
                    "error": f"failed to schedule approval UI: {e}"}

        # No deadline — see the comment in _shell_approval_request.
        while not done.wait(timeout=1.0):
            if self._shutting_down:
                return {"ok": False, "decision": "deny",
                        "error": "shutting down"}
        return result_box["value"] or {"ok": False, "decision": "deny"}

    def _show_dev_approval(self, payload):
        """
        Returns a decision dict: {ok, decision: 'approve'|'deny', ...}.

        Payload kinds:
          - propose_edit / approve_edit: code diff
          - run_test: shell command
          - snapshot_restore: file list to restore
        """
        print(f"[DEBUG] _show_dev_approval called with kind={payload.get("kind")}")
        if self._shutting_down:
            return {"ok": False, "decision": "deny",
                    "error": "shutting down"}

        kind = payload.get("kind", "unknown")
        # Fallback: chat-only approval when tkinter isn't usable here.
        if not self._tk_usable():
            return self._show_dev_approval_chat(payload)

        decision = {"ok": False, "decision": "deny"}

        parent = self.master
        dlg = tk.Toplevel(parent)
        dlg.title(f"Sepian Dev Approval — {kind}")
        dlg.configure(bg="#111111")
        dlg.transient(parent)
        dlg.resizable(True, True)
        # Register modal BEFORE raising so a duplicate request sees it.
        registered, _owner = self._register_approval_modal(dlg, "dev")
        if not registered:
            dlg.destroy()
            return {"ok": False, "decision": "deny",
                    "error": "another approval is already pending — "
                             "approve or deny that one first"}
        dlg.bind("<Destroy>", lambda e: self._clear_approval_modal(dlg))
        # --- Robustly raise the modal so the user can actually see/click it.
        # On some WMs (Wayland in particular) transient+grab alone leaves
        # the dialog hidden behind the main window, which makes approval
        # look "stuck" until the 5-minute timeout fires.
        try:
            dlg.attributes("-topmost", True)
        except Exception:
            pass
        try:
            dlg.grab_set()
        except Exception:
            pass
        try:
            dlg.lift()
        except Exception:
            pass
        try:
            dlg.focus_force()
        except Exception:
            pass
        try:
            dlg.update_idletasks()
        except Exception:
            pass
        try:
            parent.update_idletasks()
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = 780, 560
            dlg.geometry(f"{w}x{h}+{px + max(0,(pw-w)//2)}+{py + max(0,(ph-h)//3)}")
        except Exception:
            dlg.geometry("780x560")
        dlg.minsize(560, 380)
        def _release_topmost(_evt=None):
            try:
                dlg.attributes("-topmost", False)
            except Exception:
                pass
        try:
            dlg.bind("<FocusIn>", _release_topmost)
        except Exception:
            pass

        mono = font.Font(family="DejaVu Sans Mono", size=10)
        body = font.Font(family="Segoe UI", size=10)
        title = font.Font(family="Segoe UI", size=13, weight="bold")

        # Header
        header_text = {
            "propose_edit":     "Sepian wants to edit a file. Review the diff.",
            "propose_new_file": "Sepian wants to create a NEW file. Review the contents.",
            "approve_edit":     "Final approval: apply this edit?",
            "run_test":         "Sepian wants to run a test command.",
            "snapshot_restore": "Sepian wants to restore files from a snapshot.",
            "homo_coder":      "Sepian wants to open a file in HoMo Coder.",
            "homo_vision":     "Sepian wants to play media in HoMo Vision.",
            "homo_tunes":      "Sepian wants to play a song in HoMo Tunes.",
            "homo_tunes_playlist": "Sepian wants to make a HoMo Tunes playlist.",
        }.get(kind, f"Sepian dev approval: {kind}")

        tk.Label(dlg, text=header_text, bg="#111111", fg="#ff6666",
                 font=title).pack(pady=(14, 6))

        # Metadata line
        meta_parts = []
        if kind in ("propose_edit", "propose_new_file", "approve_edit"):
            meta_parts.append(f"file: {payload.get('path','?')}")
            if payload.get("edit_id"):
                meta_parts.append(f"id: {payload['edit_id']}")
            if payload.get("rationale"):
                meta_parts.append(f"reason: {payload['rationale']}")
            if kind == "propose_new_file":
                size = len((payload.get("new_text") or "").encode("utf-8"))
                meta_parts.append(f"new file ({size} bytes)")
        elif kind == "run_test":
            meta_parts.append(f"cmd: {payload.get('cmd','?')}")
            if payload.get("cwd"):
                meta_parts.append(f"cwd: {payload['cwd']}")
            meta_parts.append(f"timeout: {payload.get('timeout','?')}s")
            if payload.get("reason"):
                meta_parts.append(f"reason: {payload['reason']}")
        elif kind == "snapshot_restore":
            meta_parts.append(f"snapshot: {payload.get('snapshot','?')}")
            files = payload.get("files") or []
            if files:
                meta_parts.append(f"files: {', '.join(files[:6])}"
                                  + ("..." if len(files) > 6 else ""))
        elif kind in ("homo_coder", "homo_vision"):
            meta_parts.append(f"file: {payload.get('path','?')}")
            if payload.get("rationale"):
                meta_parts.append(f"reason: {payload['rationale']}")
        elif kind == "homo_tunes":
            track = payload.get("track") if isinstance(payload.get("track"), dict) else {}
            label = " — ".join(str(part) for part in (
                track.get("title"), track.get("artist")) if part)
            meta_parts.append(f"track: {label or '?'}")
            if track.get("preview"):
                meta_parts.append("30-second iTunes preview")
            if payload.get("rationale"):
                meta_parts.append(f"reason: {payload['rationale']}")
        elif kind == "homo_tunes_playlist":
            playlist = payload.get("playlist") if isinstance(payload.get("playlist"), dict) else {}
            tracks = playlist.get("tracks") if isinstance(playlist.get("tracks"), list) else []
            meta_parts.append(f"playlist: {playlist.get('name') or '?'}")
            meta_parts.append(f"songs: {len(tracks)}")
            if payload.get("rationale"):
                meta_parts.append(f"reason: {payload['rationale']}")

        if meta_parts:
            tk.Label(dlg, text="   |   ".join(meta_parts),
                     bg="#111111", fg="#999999", font=body,
                     wraplength=740, justify="left").pack(pady=(0, 8))

        # Body — diff / new-file content / command / file list
        body_frame = tk.Frame(dlg, bg="#1a1a1a", bd=1, relief="sunken")
        body_frame.pack(fill="both", expand=True, padx=14, pady=(2, 8))
        txt = scrolledtext.ScrolledText(body_frame, bg="#1a1a1a", fg="#e0e0e0",
                                        insertbackground="#e0e0e0", font=mono,
                                        wrap="none", relief="flat", bd=4)
        txt.pack(fill="both", expand=True)
        if kind in ("propose_edit", "approve_edit"):
            txt.insert("1.0", payload.get("diff", "(no diff)"))
        elif kind == "propose_new_file":
            # Show the full proposed new file content (more useful than
            # the unified-diff-with-empty-base for a brand-new file).
            new_text = payload.get("new_text", "")
            label = f"# NEW FILE: {payload.get('path','?')}\n\n"
            txt.insert("1.0", label + new_text)
        elif kind == "run_test":
            argv = payload.get("argv") or []
            txt.insert("1.0", " ".join(argv) if argv else payload.get("cmd",""))
        elif kind == "snapshot_restore":
            txt.insert("1.0",
                       "\n".join(payload.get("files") or []) or "(empty)")
        elif kind in ("homo_coder", "homo_vision"):
            txt.insert("1.0", payload.get("path", "(no path)"))
        elif kind == "homo_tunes":
            track = payload.get("track") if isinstance(payload.get("track"), dict) else {}
            txt.insert("1.0", "\n".join(filter(None, [
                str(track.get("title") or "(unknown track)"),
                str(track.get("artist") or ""),
                str(track.get("album") or ""),
                "30-second iTunes preview" if track.get("preview") else "",
            ])))
        elif kind == "homo_tunes_playlist":
            playlist = payload.get("playlist") if isinstance(payload.get("playlist"), dict) else {}
            tracks = playlist.get("tracks") if isinstance(playlist.get("tracks"), list) else []
            lines = [f"Playlist: {playlist.get('name') or '(no name)'}", ""]
            for index, item in enumerate(tracks, start=1):
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "(unknown track)")
                artist = str(item.get("artist") or "")
                suffix = " (30-second iTunes preview)" if item.get("preview") else ""
                lines.append(f"{index}. {title}"
                             + (f" — {artist}" if artist else "") + suffix)
            txt.insert("1.0", "\n".join(lines))
        # Tag added/removed lines for color
        try:
            txt.tag_config("add", foreground="#88ff88")
            txt.tag_config("rem", foreground="#ff8888")
            content = txt.get("1.0", "end").splitlines()
            for i, line in enumerate(content, start=1):
                if line.startswith("+") and not line.startswith("+++"):
                    txt.tag_add("add", f"{i}.0", f"{i}.end")
                elif line.startswith("-") and not line.startswith("---"):
                    txt.tag_add("rem", f"{i}.0", f"{i}.end")
        except Exception:
            pass
        txt.configure(state="disabled")

        # If the proposed edit touches sepianai.py, surface a warning
        running_script = "/home/davel/Sepian-Unified-Workspace/sepianai.py"
        if kind in ("propose_edit", "approve_edit") and \
                payload.get("path") == running_script:
            tk.Label(dlg,
                     text="⚠ This edit will modify the running Sepian script. "
                          "Restart Sepian after applying.",
                     bg="#111111", fg="#ffcc66", font=body,
                     wraplength=740, justify="left").pack(pady=(0, 6))

        # Buttons
        btn_frame = tk.Frame(dlg, bg="#111111")
        btn_frame.pack(side="bottom", fill="x", padx=14, pady=14)

        def choose(d):
            decision["decision"] = d
            decision["ok"] = (d == "approve")
            try: dlg.grab_release()
            except Exception: pass
            dlg.destroy()

        tk.Button(btn_frame, text="  Deny  ",
                  command=lambda: choose("deny"),
                  bg="#552222", fg="white", activebackground="#883333",
                  activeforeground="white", relief="flat", padx=14, pady=8,
                  font=body).pack(side="right", padx=(6, 0))
        tk.Button(btn_frame, text="  Approve  ",
                  command=lambda: choose("approve"),
                  bg="#224488", fg="white", activebackground="#336699",
                  activeforeground="white", relief="flat", padx=14, pady=8,
                  font=body).pack(side="right", padx=(6, 0))

        dlg.bind("<Return>", lambda e: choose("approve"))
        dlg.bind("<Escape>", lambda e: choose("deny"))
        # Closing the dialog via the window manager X button counts as deny.
        try:
            dlg.protocol("WM_DELETE_WINDOW", lambda: choose("deny"))
        except Exception:
            pass

        try:
            parent.wait_window(dlg)
        except Exception:
            pass
        return decision

    def _tk_usable(self):
        try:
            import threading as _t
            if self.master is None or self._shutting_down:
                return False
            # We must be on Tk's main thread, otherwise widget creation
            # and wait_window() are unsafe. Worker threads should fall
            # back to the chat-based approval flow.
            return _t.current_thread() is _t.main_thread()
        except Exception:
            return False

    def _show_dev_approval_chat(self, payload):
        """
        Chat-based approval flow: prompts the user in the chat
        and blocks (via threading.Event) for the user to type
        their decision.
        """
        # If the user has explicitly disabled chat fallback, deny rather
        # than hang the worker thread.
        if not bool(self.cfg.get("dev_chat_fallback_enabled", True)):
            # NOTE: _after() takes positional args; True -> system=True on _display.
            self._after(0, self._display, "System",
                        "Chat fallback approvals are disabled in Settings; "
                        "denying dev request.",
                        True)
            return {"ok": False, "decision": "deny",
                    "error": "chat fallback disabled in settings"}
        kind = payload.get("kind", "?")
        edit_id = payload.get("edit_id") or payload.get("run_id") or "?"
        # Render a structured pending block in the chat
        body = []
        body.append(f"[DEV APPROVAL REQUIRED — {kind} id={edit_id}]")
        if kind in ("propose_edit", "propose_new_file", "approve_edit"):
            body.append(f"path: {payload.get('path')}")
            if payload.get("rationale"):
                body.append(f"rationale: {payload['rationale']}")
            if kind == "propose_new_file":
                body.append("----- new file contents -----")
                body.append((payload.get("new_text") or "").rstrip())
                body.append("----- end new file -----")
            else:
                body.append("----- diff -----")
                body.append((payload.get("diff") or "").rstrip())
                body.append("----- end diff -----")
        elif kind == "run_test":
            body.append(f"cmd: {payload.get('cmd')}")
            body.append(f"cwd: {payload.get('cwd') or '(default)'}")
            body.append(f"timeout: {payload.get('timeout')}s")
        elif kind == "snapshot_restore":
            body.append(f"snapshot: {payload.get('snapshot')}")
        elif kind in ("homo_coder", "homo_vision"):
            body.append(f"path: {payload.get('path')}")
            if payload.get("rationale"):
                body.append(f"rationale: {payload['rationale']}")
        elif kind == "homo_tunes":
            track = payload.get("track") if isinstance(payload.get("track"), dict) else {}
            body.append(f"track: {track.get('title') or '?'} — {track.get('artist') or '?'}")
            if track.get("preview"):
                body.append("preview: 30-second iTunes preview")
            if payload.get("rationale"):
                body.append(f"rationale: {payload['rationale']}")
        elif kind == "homo_tunes_playlist":
            playlist = payload.get("playlist") if isinstance(payload.get("playlist"), dict) else {}
            tracks = playlist.get("tracks") if isinstance(playlist.get("tracks"), list) else []
            body.append(f"playlist: {playlist.get('name') or '?'} ({len(tracks)} songs)")
            for index, item in enumerate(tracks, start=1):
                if not isinstance(item, dict):
                    continue
                body.append(f"{index}. {item.get('title') or '?'} — {item.get('artist') or '?'}")
            if payload.get("rationale"):
                body.append(f"rationale: {payload['rationale']}")
        body.append(f"Type '/approve {edit_id}' or '/reject {edit_id}' in chat.")

        self._after(0, self._display, "System", "\n".join(body), True)

        result_box = {"value": None, "id": edit_id}
        done = threading.Event()

        # Register a one-shot waiter keyed on this id
        if not hasattr(self, "_dev_chat_waiters"):
            self._dev_chat_waiters = {}
        self._dev_chat_waiters[edit_id] = (done, result_box)

        # Never expires — waits for /approve <id> however long it takes.
        while not done.wait(timeout=1.0):
            if self._shutting_down:
                self._dev_chat_waiters.pop(edit_id, None)
                return {"ok": False, "decision": "deny",
                        "error": "shutting down"}
        return result_box["value"] or {"ok": False, "decision": "deny"}

    def _handle_dev_chat_command(self, text):
        if not text.startswith("/"):
            return False
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            return False
        verb, edit_id = parts[0].lower(), parts[1].strip()
        if verb not in ("/approve", "/reject"):
            return False
        # Honour the dev_chat_fallback_enabled flag: if it's off and we're
        # in chat-fallback mode (no usable GUI), refuse the command rather
        # than silently approving a sensitive action.
        if not bool(self.cfg.get("dev_chat_fallback_enabled", True)):
            if not self._tk_usable():
                self._display("System",
                              "Chat fallback approvals are disabled in "
                              "Settings. Enable 'dev_chat_fallback_enabled' "
                              "or use the GUI modal.",
                              system=True)
                return True
        waiters = getattr(self, "_dev_chat_waiters", {})
        entry = waiters.pop(edit_id, None)
        if not entry:
            self._display("System",
                          f"No pending approval with id '{edit_id}'.",
                          system=True)
            return True
        done, result_box = entry
        decision = "approve" if verb == "/approve" else "deny"
        result_box["value"] = {"ok": decision == "approve",
                               "decision": decision}
        done.set()
        self._display("System", f"{verb} {edit_id} -> {decision}", system=True)
        return True

    def _dev_restart_offer(self, edited_path):
        running = "/home/davel/Sepian-Unified-Workspace/sepianai.py"
        if edited_path != running:
            return
        msg = ("sepianai.py was modified. Restart Sepian to pick up changes.\n"
               "Type '/restart' to relaunch, or ignore to keep current process.")
        # NOTE: _after() only takes positional args; the final True
        # becomes system=True on _display.
        self._after(0, self._display, "System", msg, True)
        # Also light up the toolbar restart hint
        try:
            if getattr(self, "_restart_hint_label", None) is not None:
                self._after(0, lambda: self._restart_hint_label.config(
                    text="sepianai.py changed — Menu → Restart Sepian"))
        except Exception:
            pass

    def _dev_restart(self):
        import subprocess as _sp
        # Relaunch the *actual* script that is currently running, not a
        # hardcoded (and possibly wrong) path.
        script = os.path.abspath(__file__)
        cwd = os.path.dirname(script)
        try:
            _sp.Popen([sys.executable, script],
                      cwd=cwd,
                      start_new_session=True,
                      stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL,
                      stdin=subprocess.DEVNULL)
            # NOTE: _after() takes positional args; True -> system=True on _display.
            self._after(0, self._display, "System",
                        "Relaunched Sepian. Exiting current process.", True)
            self._after(200, self._on_close)
        except Exception as e:
            # NOTE: _after() takes positional args; True -> system=True on _display.
            self._after(0, self._display, "System",
                        f"Failed to relaunch: {e}", True)

    def _self_dev_tools_enabled(self):
        """True when Dev Mode or Game Mode needs the file tools.

        Both modes use SelfDevPlugin, so turning one off must not disable
        the plugin while the other is still on.
        """
        return (bool(self.cfg.get("dev_mode_enabled", False))
                or bool(self.cfg.get("game_mode_enabled", False)))

    def _apply_dev_plugin_state(self):
        """Apply the current mode state to SelfDevPlugin."""
        dev_plugin = getattr(self, "_dev_plugin", None)
        if dev_plugin is None:
            return
        try:
            dev_plugin.enabled = self._self_dev_tools_enabled()
            if hasattr(dev_plugin, "set_config"):
                dev_plugin.set_config(
                    {"allowed_paths": self.cfg.get("dev_allowed_paths")
                                      or ["/home/davel/Sepian-Unified-Workspace"]})
        except Exception as e:
            print(f"[Sepian] dev plugin state error: {e}", flush=True)

    def _dev_mode_button_label(self):
        on = bool(self.cfg.get("dev_mode_enabled", False))
        return "Dev Mode: ON" if on else "Dev Mode: OFF"

    def _refresh_dev_mode_button(self):
        if getattr(self, "_shutting_down", False):
            return
        try:
            self._dev_mode_btn.config(
                text=self._dev_mode_button_label(),
                bg=("#224488" if self.cfg.get("dev_mode_enabled")
                    else "#1a1a1a"),
                fg=("#ffffff" if self.cfg.get("dev_mode_enabled")
                    else "#cccccc"),
            )
        except Exception:
            pass

    def _toggle_dev_mode(self):
        new_state = not bool(self.cfg.get("dev_mode_enabled", False))
        self.cfg["dev_mode_enabled"] = new_state
        # Live-apply to the SelfDevPlugin. Game Mode may still be on, so
        # the helper decides whether the tools stay enabled.
        self._apply_dev_plugin_state()
        # Rebuild the in-memory system prompt so the running model sees
        # the SelfDevPlugin workflow paragraph (it was only built once
        # at startup before). This makes the toggle honest.
        self._rebuild_dev_workflow_prompt()
        # Keep config.json in sync
        self._save_config()
        self._refresh_dev_mode_button()
        state = "ENABLED" if new_state else "disabled"
        # Light up the toolbar restart hint so the user knows the change
        # took effect for the next turn but a restart is the cleanest path.
        try:
            if getattr(self, "_restart_hint_label", None) is not None:
                self._restart_hint_label.config(
                    text=f"Dev Mode {state} — restart recommended for clean prompt")
        except Exception:
            pass
        self._say(f"SelfDevPlugin {state}. In-memory system prompt rebuilt; "
                  "a restart is recommended so the model sees the new "
                  "workflow from the very next turn.")

    def _rebuild_dev_workflow_prompt(self):
        # The full prompt rebuild picks up the dev paragraph from
        # prompts.dev_workflow_prompt when dev_mode is enabled, and
        # drops it when dev_mode is disabled. Calling _rebuild_system_prompt
        # here is the right thing; this method is kept as a stable
        # entry point that the Dev Mode toggle handler calls.
        self._rebuild_system_prompt()

    def _count_pending_dev(self):
        try:
            if self._dev_plugin is None or not self._dev_plugin.enabled:
                return 0
            res = self._dev_plugin.execute("list_pending", {})
            if isinstance(res, dict):
                return int(res.get("count", 0))
        except Exception:
            pass
        return 0

    def _count_pending_shell(self):
        try:
            shell = self.plugin_manager.get_plugin("ApprovedShellPlugin")
            if shell is None:
                return 0
            sticky = shell.list_sticky() or {}
            return len(sticky)
        except Exception:
            return 0

    def _pending_button_label(self):
        n_dev = self._count_pending_dev()
        n_shell = self._count_pending_shell()
        total = n_dev + n_shell
        # If a modal is currently up, surface that — it explains why a
        # Pending click doesn't seem to do anything (the modal is the
        # click target, not Pending itself).
        modal_visible = self._approval_modal_visible()
        if modal_visible == "visible":
            return "Pending: ⚠ modal open"
        if modal_visible == "hidden":
            # Modal exists in the registration dict but is not actually
            # visible on screen (typical Wayland/X11 bug: buried under
            # the main window). This is the "stuck pending" symptom.
            return "Pending: ⚠ MODAL HIDDEN"
        if total <= 0:
            return "Pending: 0"
        parts = []
        if n_dev:
            parts.append(f"{n_dev} edit")
        if n_shell:
            parts.append(f"{n_shell} sticky")
        return f"Pending: {total} ({' + '.join(parts)})"

    def _approval_modal_visible(self):
        '''
        hidden is the dangerous state: a modal is registered but the user
        cannot see it, so every subsequent approval request gets dedupe-rejected
        and times out. The Pending badge uses this to switch into a
        red MODAL HIDDEN state and the button click raises the modal.
        '''
        try:
            with self._approval_modal_lock:
                dlg = self._approval_modal
            if dlg is None:
                return "none"
            try:
                if not dlg.winfo_exists():
                    # Stale registration — clean it up.
                    self._clear_approval_modal(dlg)
                    return "none"
            except Exception:
                return "none"
            # winfo_viewable() returns 0 if the window is mapped but not
            # actually displayed (offscreen, iconified, or buried behind
            # another transient parent on WMs that ignore -topmost).
            try:
                viewable = bool(dlg.winfo_viewable())
            except Exception:
                viewable = True
            # Also check if it's actually on a visible screen region. A
            # window can be viewable but at coordinates off the desktop,
            # which is the classic Wayland "stuck behind main window" bug.
            try:
                dlg.update_idletasks()
                x = dlg.winfo_rootx()
                y = dlg.winfo_rooty()
                w = dlg.winfo_width()
                h = dlg.winfo_height()
                sw = dlg.winfo_screenwidth()
                sh = dlg.winfo_screenheight()
                on_screen = (w > 0 and h > 0 and
                             x + w > 0 and y + h > 0 and
                             x < sw and y < sh)
            except Exception:
                on_screen = True
            return "visible" if (viewable and on_screen) else "hidden"
        except Exception:
            return "none"

    def _raise_pending_modal(self):
        """
        Used when the badge detects the modal is hidden. This is the
        single most common cause of the "stuck pending" symptom.
        """
        try:
            with self._approval_modal_lock:
                dlg = self._approval_modal
            if dlg is None:
                self._say("No approval modal to raise.")
                return
            try:
                if not dlg.winfo_exists():
                    self._clear_approval_modal(dlg)
                    self._say("Modal was already gone.")
                    self._refresh_pending_badge()
                    return
            except Exception:
                pass
            try:
                dlg.attributes("-topmost", True)
            except Exception:
                pass
            try:
                dlg.deiconify()
            except Exception:
                pass
            try:
                dlg.lift()
            except Exception:
                pass
            try:
                dlg.focus_force()
            except Exception:
                pass
            try:
                dlg.grab_set()
            except Exception:
                pass
            try:
                # Re-center over the main window in case it drifted offscreen.
                parent = self.master
                parent.update_idletasks()
                dlg.update_idletasks()
                px, py = parent.winfo_rootx(), parent.winfo_rooty()
                pw, ph = parent.winfo_width(), parent.winfo_height()
                w = max(dlg.winfo_width(), 720)
                h = max(dlg.winfo_height(), 420)
                dlg.geometry(f"{w}x{h}+{px + max(0,(pw-w)//2)}"
                             f"+{py + max(0,(ph-h)//3)}")
            except Exception:
                pass
            self._say("Approval modal raised — click Approve or Deny.")
        except Exception as e:
            self._say(f"Could not raise modal: {e}")
        finally:
            self._refresh_pending_badge()

    def _refresh_pending_badge(self):
        if getattr(self, "_shutting_down", False):
            return
        try:
            label = self._pending_button_label()
            n_total = (self._count_pending_dev() + self._count_pending_shell())
            modal_visible = self._approval_modal_visible()
            if modal_visible == "hidden":
                # Red flashing-style background: an approval modal is
                # registered but not actually visible on screen. Clicking
                # the badge will raise it. This is the "stuck pending"
                # symptom — without this state the user has no signal
                # that something is waiting on them.
                bg, fg = "#cc2222", "#ffffff"
            elif modal_visible == "visible":
                # Bright yellow = "an approval modal is the actual click
                # target right now; Pending itself is a viewer".
                bg, fg = "#aa8800", "#ffffff"
            elif n_total > 0:
                bg, fg = "#882222", "#ffffff"
            else:
                bg, fg = "#1a1a1a", "#cccccc"
            self._pending_btn.config(text=label, bg=bg, fg=fg)
        except Exception:
            pass
        try:
            self.master.after(1500, self._refresh_pending_badge)
        except Exception:
            pass

    def _shell_quick_list(self):
        try:
            shell = self.plugin_manager.get_plugin("ApprovedShellPlugin")
            if shell is None:
                self._say("ApprovedShellPlugin not loaded.")
                return
            res = shell.execute("list_approvals", {})
            sticky = (res or {}).get("sticky_approvals") or {}
            if not sticky:
                self._say("ApprovedShellPlugin loaded. "
                          "0 active sticky approvals. The flow is working "
                          "— when the model asks to run a command, you'll "
                          "get a modal Approve/Deny prompt.")
            else:
                msg = f"ApprovedShellPlugin loaded. {len(sticky)} sticky " \
                      f"approval(s) active:\n" + \
                      "\n".join(f"  {k} ({v:.0f}s left)" for k, v in sticky.items())
                self._say(msg)
        except Exception as e:
            self._say(f"Shell quick-test error: {e}")

    def _show_pending_approvals(self):
        if self._shutting_down:
            return
        # Gather state
        dev_pending = []
        try:
            if self._dev_plugin is not None and self._dev_plugin.enabled:
                r = self._dev_plugin.execute("list_pending", {})
                if isinstance(r, dict):
                    dev_pending = r.get("pending") or []
        except Exception as e:
            self._say(f"Error listing pending dev edits: {e}")
        shell_sticky = {}
        try:
            shell = self.plugin_manager.get_plugin("ApprovedShellPlugin")
            if shell is not None:
                shell_sticky = shell.list_sticky() or {}
        except Exception as e:
            self._say(f"Error listing shell sticky: {e}")

        if not dev_pending and not shell_sticky:
            self._say("No pending approvals.")
            return

        parent = self.master
        dlg = tk.Toplevel(parent)
        dlg.title("Pending Approvals")
        dlg.configure(bg="#111111")
        dlg.transient(parent)
        try:
            parent.update_idletasks()
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = 820, 560
            dlg.geometry(f"{w}x{h}+{px + max(0,(pw-w)//2)}+{py + max(0,(ph-h)//3)}")
        except Exception:
            dlg.geometry("820x560")
        dlg.minsize(640, 400)

        mono = font.Font(family="DejaVu Sans Mono", size=10)
        body = font.Font(family="Segoe UI", size=10)
        title_f = font.Font(family="Segoe UI", size=13, weight="bold")

        tk.Label(dlg, text="Pending Approvals", bg="#111111", fg="#ff6666",
                 font=title_f).pack(pady=(12, 6))

        nb = ttk.Notebook(dlg)
        nb.pack(fill="both", expand=True, padx=12, pady=(2, 8))

        # ---- Dev tab ----
        dev_tab = ttk.Frame(nb)
        nb.add(dev_tab, text=f"Dev edits ({len(dev_pending)})")
        if not dev_pending:
            tk.Label(dev_tab, text="(no pending propose_edit items)",
                     bg="#111111", fg="#888888", font=body).pack(pady=20)
        else:
            for entry in dev_pending:
                self._build_pending_dev_row(dev_tab, entry, dlg, body, mono)

        # ---- Shell tab ----
        shell_tab = ttk.Frame(nb)
        nb.add(shell_tab, text=f"Shell sticky ({len(shell_sticky)})")
        if not shell_sticky:
            tk.Label(shell_tab, text="(no active sticky shell approvals)",
                     bg="#111111", fg="#888888", font=body).pack(pady=20)
        else:
            self._build_pending_shell_rows(shell_tab, shell_sticky, dlg, body, mono)

        # Close button
        ttk.Button(dlg, text="Close", command=dlg.destroy).pack(
            side="bottom", pady=(0, 12))

        # When the modal closes, refresh the badge
        dlg.bind("<Destroy>", lambda e: self._refresh_pending_badge())

    def _build_pending_dev_row(self, parent, entry, dlg, body, mono):
        edit_id = entry.get("edit_id", "?")
        path = entry.get("path", "?")
        rationale = entry.get("rationale", "")
        diff_lines = entry.get("diff_lines", 0)

        row = tk.Frame(parent, bg="#1a1a1a", bd=1, relief="ridge")
        row.pack(fill="x", padx=4, pady=4)

        hdr = tk.Frame(row, bg="#1a1a1a")
        hdr.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(hdr, text=f"id: {edit_id}", bg="#1a1a1a", fg="#ffcc66",
                 font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Label(hdr, text=f"   {path}   ({diff_lines} diff lines)",
                 bg="#1a1a1a", fg="#cccccc", font=body).pack(side="left")
        if rationale:
            tk.Label(row, text=f"rationale: {rationale}", bg="#1a1a1a",
                     fg="#aaaaaa", font=body, wraplength=760,
                     justify="left").pack(anchor="w", padx=8, pady=(0, 4))

        btns = tk.Frame(row, bg="#1a1a1a")
        btns.pack(fill="x", padx=8, pady=(0, 8))

        def _fetch_pending_payload():
            try:
                with self._dev_plugin._pending_lock:
                    return self._dev_plugin._pending.get(edit_id)
            except Exception:
                return None

        def approve():
            # Close Pending first so the approval modal has a clean parent
            # (avoids the previous "stuck behind another Toplevel" symptom).
            # Then re-open the SAME diff in the real approve modal; the
            # modal's Approve button is the one that actually approves.
            #
            # We use apply_pending (NOT approve_edit) once the user clicks
            # Approve inside the modal, because approve_edit would open a
            # SECOND modal that's hidden by the first one — which is the
            # classic "stuck until 5-min timeout" symptom we are fixing.
            payload = _fetch_pending_payload()
            if not payload:
                messagebox.showinfo("Approve",
                                    "This edit is no longer pending "
                                    "(already approved or rejected).",
                                    parent=dlg)
                dlg.destroy()
                self._show_pending_approvals()
                self._refresh_pending_badge()
                return
            # Clear registration BEFORE destroying so the new modal can
            # register itself without colliding with the dedupe lock.
            self._clear_approval_modal(dlg)
            try:
                dlg.destroy()
                # Pump the event loop once so the destroy is fully processed
                # before we open the new modal — otherwise some WMs (Wayland
                # especially) leave the new modal visually buried under the
                # just-destroyed parent's transient chain.
                parent.update_idletasks()
            except Exception:
                pass
            decision = self._show_dev_approval({
                "kind": "approve_edit",
                "edit_id": edit_id,
                "path": payload.get("path"),
                "rationale": payload.get("rationale"),
                "diff": payload.get("diff"),
                "new_text": payload.get("new_text"),
                "is_new_file": payload.get("is_new_file"),
                "session": payload.get("session"),
            })
            approved = (isinstance(decision, dict)
                        and decision.get("decision") == "approve")
            if approved and self._dev_plugin is not None:
                # User clicked Approve inside the modal — apply directly,
                # bypassing the redundant inner _request_approval.
                res = self._dev_plugin.execute("apply_pending",
                                               {"edit_id": edit_id})
                if res.get("ok"):
                    self._display("System",
                                  f"Approved edit {edit_id} ({path})",
                                  system=True)
                    if res.get("restart_recommended"):
                        self._dev_restart_offer(res.get("path"))
                else:
                    self._display("System",
                                  f"approve_edit failed: {res.get('error')}",
                                  system=True)
            elif isinstance(decision, dict) and decision.get("decision") == "deny":
                # User denied — drop the entry from the plugin queue so
                # the model doesn't see it as still pending.
                if self._dev_plugin is not None:
                    self._dev_plugin.execute("reject_edit",
                                             {"edit_id": edit_id})
                self._display("System",
                              f"Denied edit {edit_id}",
                              system=True)
            else:
                err = (decision or {}).get("error", "") if isinstance(decision, dict) else ""
                if err:
                    self._display("System",
                                  f"Approval not granted: {err}",
                                  system=True)
            self._show_pending_approvals()
            self._refresh_pending_badge()

        def reject():
            if self._dev_plugin is None:
                return
            res = self._dev_plugin.execute("reject_edit", {"edit_id": edit_id})
            self._display("System",
                          f"Rejected edit {edit_id}: "
                          f"{res.get('ok') and 'ok' or res.get('error')}",
                          system=True)
            dlg.destroy()
            self._show_pending_approvals()
            self._refresh_pending_badge()

        def view_diff():
            # Read-only viewer. Opens the diff modal; clicking Approve
            # inside it applies via apply_pending (no second modal).
            payload = _fetch_pending_payload()
            if not payload:
                messagebox.showinfo("Diff", "(no diff available)",
                                    parent=dlg)
                return
            try:
                dlg.destroy()
            except Exception:
                pass
            decision = self._show_dev_approval({
                "kind": "approve_edit",
                "edit_id": edit_id,
                "path": payload.get("path"),
                "rationale": payload.get("rationale"),
                "diff": payload.get("diff"),
                "new_text": payload.get("new_text"),
                "is_new_file": payload.get("is_new_file"),
                "session": payload.get("session"),
            })
            approved = (isinstance(decision, dict)
                        and decision.get("decision") == "approve")
            if approved and self._dev_plugin is not None:
                res = self._dev_plugin.execute("apply_pending",
                                               {"edit_id": edit_id})
                if res.get("ok"):
                    self._display("System",
                                  f"Approved edit {edit_id} ({path})",
                                  system=True)
                    if res.get("restart_recommended"):
                        self._dev_restart_offer(res.get("path"))
                else:
                    self._display("System",
                                  f"approve_edit failed: {res.get('error')}",
                                  system=True)
            elif isinstance(decision, dict) and decision.get("decision") == "deny":
                if self._dev_plugin is not None:
                    self._dev_plugin.execute("reject_edit",
                                             {"edit_id": edit_id})
                self._display("System", f"Denied edit {edit_id}",
                              system=True)
            self._show_pending_approvals()
            self._refresh_pending_badge()

        tk.Button(btns, text="View diff", command=view_diff,
                  bg="#333333", fg="white", activebackground="#555555",
                  activeforeground="white", relief="flat", padx=10, pady=4,
                  font=body).pack(side="right", padx=(4, 0))
        tk.Button(btns, text="Reject", command=reject,
                  bg="#552222", fg="white", activebackground="#883333",
                  activeforeground="white", relief="flat", padx=10, pady=4,
                  font=body).pack(side="right", padx=(4, 0))
        tk.Button(btns, text="Approve", command=approve,
                  bg="#224488", fg="white", activebackground="#336699",
                  activeforeground="white", relief="flat", padx=10, pady=4,
                  font=body).pack(side="right", padx=(4, 0))

    def _build_pending_shell_rows(self, parent, sticky_map, dlg, body, mono):
        shell = self.plugin_manager.get_plugin("ApprovedShellPlugin")
        if shell is None:
            return
        for key, secs_left in sticky_map.items():
            row = tk.Frame(parent, bg="#1a1a1a", bd=1, relief="ridge")
            row.pack(fill="x", padx=4, pady=4)
            hdr = tk.Frame(row, bg="#1a1a1a")
            hdr.pack(fill="x", padx=8, pady=(6, 2))
            tk.Label(hdr, text=key, bg="#1a1a1a", fg="#cccccc",
                     font=mono).pack(side="left")
            tk.Label(hdr, text=f"   {max(0, secs_left):.0f}s left",
                     bg="#1a1a1a", fg="#88ff88",
                     font=body).pack(side="left")
            btns = tk.Frame(row, bg="#1a1a1a")
            btns.pack(fill="x", padx=8, pady=(0, 8))

            def revoke():
                # Easiest path: clear all stickies, then re-add the others
                # by re-issuing approvals. To keep it simple, just clear
                # this one key.
                try:
                    with shell._sticky_lock:
                        shell._sticky.pop(key, None)
                    self._display("System", f"Revoked sticky: {key}",
                                  system=True)
                except Exception as e:
                    self._display("System", f"Revoke error: {e}", system=True)
                dlg.destroy()
                self._show_pending_approvals()
                self._refresh_pending_badge()

            tk.Button(btns, text="Revoke", command=revoke,
                      bg="#552222", fg="white", activebackground="#883333",
                      activeforeground="white", relief="flat", padx=10, pady=4,
                      font=body).pack(side="right")
