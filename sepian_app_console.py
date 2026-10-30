"""SepianApp mixin: the terminal chat pane and video-call controls.
"""

import os
import re
import subprocess
import tempfile
import threading
import tkinter as tk

from sepian_defaults import INTERACTIVE_CMDS, PYTHON_CMDS, SHELL_CMDS, TERM_WRAPPERS
from tkinter import ttk, scrolledtext, font, messagebox, filedialog

class AppConsole:
    """SepianApp mixin: the terminal chat pane and video-call controls."""
    def _toggle_terminal_chat(self):
        """Menu toggle: enable/disable T> shell lines in the chat."""
        self.terminal_chat = bool(self._terminal_chat_var.get())
        self.cfg["terminal_chat"] = self.terminal_chat
        self._save_config()
        state = ("ON \u2014 lines starting with T> run as shell commands"
                 if self.terminal_chat else "OFF")
        self._display("System", f"Terminal chat {state}", system=True)
        print(f"[Sepian] Terminal chat "
              f"{'enabled' if self.terminal_chat else 'disabled'}", flush=True)

    def _display_terminal(self, line):
        if self._shutting_down:
            return
        try:
            self.chat.configure(state="normal")
            self.chat.insert("end", line + "\n", "terminal")
            self.chat.configure(state="disabled")
            self.chat.see("end")
        except Exception as e:
            print(f"[DISPLAY] error: {e}", flush=True)

    def _is_interactive_command(self, cmd):
        """True when a T> line needs a real terminal (TTY) to work.

        Batch subprocess gives every program pipes for stdin/stdout, so
        anything that draws a full screen or asks for a TTY — nano,
        htop, `bash` without -c, `python` without a script — would exit
        (or hang) immediately. Those must open the embedded terminal
        pane instead. Pure function of the text; touches no state.
        """
        try:
            import shlex
            tokens = shlex.split(cmd)
        except ValueError:
            tokens = cmd.split()
        # Skip launchers: `sudo nano`, `env FOO=1 nano`, `FOO=1 nano`.
        while tokens and (os.path.basename(tokens[0]).lower() in TERM_WRAPPERS
                          or re.match(r"^[A-Za-z_]\w*=", tokens[0])):
            tokens.pop(0)
        if not tokens:
            return False
        name = os.path.basename(tokens[0]).lower()
        if name in SHELL_CMDS:
            return "-c" not in tokens          # `bash -c '…'` is batch
        if name in PYTHON_CMDS:
            # A non-flag argument is a script: `python x.py` is batch.
            return not any(not a.startswith("-") for a in tokens[1:])
        return name in INTERACTIVE_CMDS

    def _build_terminal_script(self, cmd):
        """Temp bash script for an interactive T> run.

        Runs the command, prints its exit code, then waits for Enter so
        the pane doesn't vanish the instant the program exits — the
        user needs a moment to see whether nano saved or git aborted.
        Unlinked by _watch_terminal when the pane closes.
        """
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".sh",
                                        prefix="sepian_term_", delete=False)
        try:
            f.write("#!/bin/bash\n"
                    f"{cmd}\n"
                    "ec=$?\n"
                    "echo\n"
                    "echo \"[process exited with code $ec] "
                    "- press Enter to close\"\n"
                    "read -r\n")
        finally:
            f.close()
        os.chmod(f.name, 0o755)
        return f.name

    def _run_interactive_terminal(self, line):
        """Open the chat's terminal pane and run a T> line on a PTY.

        The chat Text widget is swapped for a black frame and xterm is
        reparented into it (-into <window id>), running the command on
        a real PTY — so interactive programs behave exactly as they do
        in a normal terminal. On exit the frame is destroyed, the chat
        returns, and a result note is appended to the history the same
        way _run_terminal_line does, so the model knows a session ran.
        """
        cmd = line[2:].strip() if line.startswith("T>") else line.strip()
        if not cmd:
            return
        if self._term_proc is not None and self._term_proc.poll() is None:
            # One pane at a time — report it where the user can see it:
            # the chat itself is hidden behind the open pane right now.
            if self._term_status is not None:
                try:
                    self._term_status.config(
                        text="busy: close the running terminal first (✕)")
                except Exception:
                    pass
            return

        script = self._build_terminal_script(cmd)
        # Size the pane from the same font xterm renders with, so
        # COLS x ROWS fills the frame without clipping the status line.
        f = font.Font(family="DejaVu Sans Mono", size=10)
        cw = max(f.measure("M"), 4)
        lh = max(f.metrics("linespace"), 8)

        frame = tk.Frame(self.right_panel, bg="black")
        bar = tk.Frame(frame, bg="#101418")
        bar.pack(side="top", fill="x")
        status = tk.Label(bar, text=f"▌ {cmd}", fg="#4af626", bg="#101418",
                          font=("monospace", 9), anchor="w")
        status.pack(side="left", fill="x", expand=True, padx=6, pady=2)
        tk.Button(bar, text="✕", command=self._kill_terminal,
                  fg="#ff5555", bg="#101418", relief="flat",
                  padx=6).pack(side="right", padx=4, pady=2)
        term = tk.Frame(frame, bg="black")
        term.pack(side="top", fill="both", expand=True)

        self.chat.pack_forget()
        frame.pack(side="top", fill="both", expand=True, padx=10, pady=5)
        frame.update_idletasks()
        cols = max(40, (term.winfo_width() - 8) // cw)
        rows = max(12, (term.winfo_height() - 8) // lh)

        argv = ["xterm", "-into", str(term.winfo_id()),
                "-fa", "DejaVu Sans Mono", "-fs", "10", "-bw", "0", "+sb",
                "-geometry", f"{cols}x{rows}+0+0",
                "-title", f"T> {cmd.split()[0]}",
                "-e", "/bin/bash", script]
        try:
            proc = subprocess.Popen(argv)
        except Exception as e:
            try:
                os.unlink(script)
            except OSError:
                pass
            frame.destroy()
            self.chat.pack(side="top", fill="both", expand=True,
                           padx=10, pady=5)
            self._display("System", f"Could not open terminal: {e}",
                          system=True)
            return

        self._term_proc = proc
        self._term_frame = frame
        self._term_status = status
        self._term_cmd = f"T> {cmd}"
        self._display_terminal(f"$ {cmd}")
        threading.Thread(target=self._watch_terminal, args=(proc, script),
                         daemon=True).start()

    def _watch_terminal(self, proc, script):
        """Wait for the embedded xterm to exit, then restore the chat."""
        try:
            rc = proc.wait()
        except Exception:
            rc = -1
        try:
            os.unlink(script)
        except OSError:
            pass
        self._after(0, self._close_terminal_pane, rc)

    def _kill_terminal(self):
        """Close button: terminate xterm — closing its PTY hangs up the
        child too, so _watch_terminal runs and restores the chat."""
        try:
            if self._term_proc is not None and self._term_proc.poll() is None:
                self._term_proc.terminate()
        except Exception:
            pass

    def _close_terminal_pane(self, rc):
        """Destroy the pane, repack the chat, and tell the model about
        the session in the same [terminal result] shape batch T> uses."""
        self._term_proc = None
        self._term_status = None
        frame, self._term_frame = self._term_frame, None
        cmd, self._term_cmd = self._term_cmd, ""
        if frame is not None:
            try:
                frame.destroy()
            except Exception:
                pass
        try:
            self.chat.pack(side="top", fill="both", expand=True,
                           padx=10, pady=5)
        except Exception:
            pass
        self._display_terminal(f"[interactive session ended: exit code {rc}]")
        self.messages.append({
            "role": "user",
            "content": f"{cmd}\n[terminal result]\n"
                       "[interactive session: ran in an embedded terminal; "
                       "live output is not captured] "
                       f"exit code {rc}"})
        self._save_chat_history()

    def _run_terminal_line(self, line):
        """Run one "T> ..." line as a shell command and print the result.

        The typed line plus its result are also appended to the message
        history as a user message, so the model sees what the terminal
        returned on its next turn — otherwise T> is a side channel the
        conversation can never observe. Saved the same way _send saves
        a normal user turn (messages.append + _save_chat_history).
        """
        import subprocess as _sp
        cmd = line[2:].strip()
        if not cmd:
            return
        self._display_terminal(f"$ {cmd}")
        out = ""
        rc = None
        note = ""
        try:
            proc = _sp.run(cmd, shell=True, executable="/bin/bash",
                           capture_output=True, text=True, errors="replace",
                           timeout=30, cwd=os.getcwd())
            rc = proc.returncode
            out = (proc.stdout or "") + (proc.stderr or "")
        except _sp.TimeoutExpired:
            note = "[timeout after 30s]"
        except Exception as e:
            note = f"[error: {e}]"
        cap = 8000
        if len(out) > cap:
            out = out[:cap] + f"\n...[output truncated; {len(out)} chars total]"
        if out.strip():
            for ln in out.rstrip("\n").split("\n"):
                self._display_terminal(ln)
        if note:
            self._display_terminal(note)
        if rc not in (None, 0):
            self._display_terminal(f"[exit code {rc}]")

        # Hand the same result to the model: the command exactly as
        # typed, a marker, then what came back (capped to the same
        # 8000 chars the chat display gets).
        parts = [line, "[terminal result]"]
        parts.append(out.rstrip("\n") if out.strip() else "(no output)")
        if note:
            parts.append(note)
        if rc not in (None, 0):
            parts.append(f"[exit code {rc}]")
        self.messages.append({"role": "user",
                              "content": "\n".join(parts)})
        self._save_chat_history()

    def _video_pane_geometry(self):
        """Return the chat panel's screen geometry for the Messenger window."""
        panel = self.right_panel
        try:
            panel.update_idletasks()
            return (int(panel.winfo_rootx()), int(panel.winfo_rooty()),
                    max(int(panel.winfo_width()), 320),
                    max(int(panel.winfo_height()), 240))
        except Exception:
            return None

    def _video_pane_show(self):
        """Place Messenger over the existing chat panel without changing layout."""
        return self._video_pane_geometry()

    def _video_pane_hide(self):
        """No layout cleanup is needed; video calls never reparent the chat."""
        return None

    def _video_contacts_dialog(self, contacts, pick_cb):
        """Clickable contacts picker. pick_cb runs on the Tk thread with
        the chosen contact dict when the user presses Call/double-clicks.
        """
        old = getattr(self, "_video_dialog", None)
        if old is not None:
            try:
                if old.winfo_exists():
                    old.lift()
                    return
            except Exception:
                pass
        dlg = tk.Toplevel(self.master)
        self._video_dialog = dlg
        dlg.title("Video contacts")
        try:
            dlg.geometry("340x430+%d+%d" % (
                self.master.winfo_rootx() + 90,
                self.master.winfo_rooty() + 140))
        except Exception:
            pass
        tk.Label(dlg, text="Pick a contact to video call:",
                 anchor="w").pack(fill="x", padx=8, pady=(8, 4))
        lb = tk.Listbox(dlg, font=("monospace", 10))
        lb.pack(fill="both", expand=True, padx=8)
        for c in contacts:
            lb.insert("end", (c.get("name") or c.get("url") or "?").strip())
        if contacts:
            lb.selection_set(0)
        else:
            tk.Label(dlg, fg="#c00",
                     text=("No contacts yet.\n"
                           "Add them to video_contacts.json or run the\n"
                           "sync_video_contacts tool while a messenger\n"
                           "conversation is open."),
                     justify="left").pack(fill="x", padx=8, pady=6)
        btns = tk.Frame(dlg)
        btns.pack(fill="x", padx=8, pady=8)

        def chosen(event=None):
            sel = lb.curselection()
            if not sel:
                return
            dlg.destroy()
            pick_cb(contacts[sel[0]])

        tk.Button(btns, text="Call", command=chosen).pack(side="left")
        tk.Button(btns, text="Cancel",
                  command=dlg.destroy).pack(side="right")
        lb.bind("<Double-Button-1>", chosen)

    def _video_confirm_call(self, name, cb):
        """One-click consent before camera + microphone go live for a
        direct (named) call. cb runs on the Tk thread on Call."""
        dlg = tk.Toplevel(self.master)
        try:
            dlg.geometry("320x130+%d+%d" % (
                self.master.winfo_rootx() + 110,
                self.master.winfo_rooty() + 200))
        except Exception:
            pass
        dlg.title("Start video call")
        tk.Label(dlg, text=f"Video call {name} now?",
                 font=("Segoe UI", 11)).pack(padx=12, pady=(14, 2))
        tk.Label(dlg, fg="#c00",
                 text="camera + microphone will turn on").pack()
        btns = tk.Frame(dlg)
        btns.pack(pady=14)

        def go():
            dlg.destroy()
            cb()

        tk.Button(btns, text="Call", width=8, command=go).pack(side="left",
                                                               padx=6)
        tk.Button(btns, text="Cancel", width=8,
                  command=dlg.destroy).pack(side="left", padx=6)
