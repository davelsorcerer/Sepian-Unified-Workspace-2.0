from sepian_plugin import SepianPlugin
import os
import tkinter as tk
from tkinter import ttk

# PIL is initialised in sepianai.py at startup. Import the flag from
# there so we can refuse cleanly when it's not available, instead of
# crashing on `PIL_AVAILABLE` not being defined. Also import the
# Image / ImageTk names so we can resize and create PhotoImage for
# the fullscreen canvas.
try:
    from sepianai import PIL_AVAILABLE
except ImportError:
    PIL_AVAILABLE = False

if PIL_AVAILABLE:
    try:
        from PIL import Image, ImageTk
    except ImportError:
        PIL_AVAILABLE = False


class FullscreenHeadPlugin(SepianPlugin):
    """Toggles ONLY the talking head canvas into fullscreen.

    Strategy: when entering fullscreen, hide the right_panel (which
    contains chat / input / toolbar) and let left_panel (the head side
    of the PanedWindow) expand to fill the window. On exit, restore
    the PanedWindow so right_panel comes back.

    Press Esc, click the head button again, or call the command to
    exit.
    """

    def __init__(self):
        self.name = "Fullscreen Head"
        self.enabled = True
        self.app = None
        self._is_fullscreen = False
        self._toggle_button = None
        # Saved layout state for restore-on-exit.
        self._saved = {}
        # Screen-sized copies of the tool-call animation frames (chair1..7).
        self._fs_tool_anim_images = []
        # Screen-sized copies of the face-mood overlays (sepianfacemood/).
        self._fs_mood_images = {}
        # Screen-sized copies of the folder animations' frames,
        # keyed by folder name exactly as head_pil_anim is.
        self._fs_anim_images = {}

    def get_description(self):
        return ("Makes the talking head canvas fullscreen while keeping "
                "chat, input, and toolbar visible as compact overlays.")

    def set_app(self, app):
        self.app = app
        self._add_ui_controls()

    def get_commands(self):
        return ["toggle_head_fullscreen"]

    def execute(self, command, args):
        if not self.app:
            return {"ok": False, "error": "Plugin not initialized"}
        if command == "toggle_head_fullscreen":
            return self._toggle()
        return {"ok": False, "error": f"Unknown command: {command}"}

    # ------------------------------------------------------------------
    # UI control
    # ------------------------------------------------------------------
    def _add_ui_controls(self):
        if not self.app:
            return
        master = self.app.master
        # Always create a fresh small toolbar at the very top of master,
        # above everything else. This makes the button discoverable
        # regardless of UI layout differences.
        toolbar = ttk.Frame(master)
        toolbar.pack(side="top", fill="x", padx=10, pady=(10, 0))
        self._toggle_button = ttk.Button(
            toolbar,
            text="Head Fullscreen: Off",
            command=self._toggle,
            width=22,
        )
        self._toggle_button.pack(side="left", padx=(0, 6))
        self._toolbar = toolbar

    def _set_button(self):
        if not self._toggle_button:
            return
        self._set_button_text()

    def _set_button_text(self):
        try:
            self._toggle_button.config(
                text="Head Fullscreen: On" if self._is_fullscreen
                     else "Head Fullscreen: Off"
            )
        except Exception:
            pass

    def _toggle(self):
        try:
            if self._is_fullscreen:
                r = self._exit()
            else:
                r = self._enter()
            self._set_button_text()
            return r
        except Exception as e:
            import traceback
            print(f"[FullscreenHead] toggle exception: {e}", flush=True)
            traceback.print_exc()
            return {"ok": False, "error": f"toggle failed: {e}"}

    # ------------------------------------------------------------------
    # Locate UI pieces by walking the widget tree.
    # ------------------------------------------------------------------
    def _walk(self, widget):
        """Yield widget and all its descendants."""
        yield widget
        for child in widget.winfo_children():
            yield from self._walk(child)

    def _find_by_class(self, root, class_name):
        for w in self._walk(root):
            try:
                if w.winfo_class() == class_name:
                    return w
            except Exception:
                continue
        return None

    def _head_canvas(self):
        if not self.app:
            return None
        return getattr(self.app, "head_canvas", None)

    def _left_panel(self):
        """The Tkinter.Frame inside the PanedWindow that holds the head."""
        canvas = self._head_canvas()
        if canvas is None:
            return None
        return canvas.master  # left_panel

    def _right_panel(self):
        """The Tkinter.Frame inside the PanedWindow that holds chat/input/toolbar."""
        lp = self._left_panel()
        if lp is None:
            return None
        main_pane = lp.master
        if not isinstance(main_pane, tk.PanedWindow):
            return None
        for sibling in main_pane.winfo_children():
            if sibling is not lp:
                return sibling
        return None

    # ------------------------------------------------------------------
    # Enter / Exit
    # ------------------------------------------------------------------
    def _enter(self):
        """Open a fullscreen Toplevel showing the head at large size.

        Strategy:
          1. Hide the original head canvas (it stays in the widget
             tree but isn't packed/visible).
          2. Forget right_panel from the PanedWindow so the chat side
             disappears.
          3. Open a fullscreen Toplevel with a NEW canvas.
          4. Resize every head image to the screen size using PIL
             and create new PhotoImage objects (PhotoImage can't
             scale). The Toplevel canvas uses these scaled images.
          5. Wrap update_animation so it draws the CURRENT viseme
             into the fullscreen canvas at the scaled size.
        """
        app = self.app
        master = app.master
        head = getattr(app, "head", None)
        if head is None or not getattr(head, "images", None):
            return {"ok": False,
                    "error": "head animation not available on app"}
        if not PIL_AVAILABLE:
            return {"ok": False,
                    "error": "PIL not available — cannot scale head images"}

        try:
            screen_w = master.winfo_screenwidth()
            screen_h = master.winfo_screenheight()

            # 1. Find panels.
            left_panel = self._left_panel()
            right_panel = self._right_panel()
            main_pane = left_panel.master if left_panel else None

            self._saved = {
                "right_panel": right_panel,
                "main_pane": main_pane,
            }

            # 2. Forget right_panel from the PanedWindow so the chat
            #    side disappears in the original window. We DO NOT hide
            #    the head canvas or status label — they stay visible in
            #    the original window alongside the fullscreen Toplevel.
            if right_panel is not None and isinstance(main_pane, tk.PanedWindow):
                try:
                    main_pane.forget(right_panel)
                except Exception:
                    pass

            # 3. Hide this plugin's toolbar (the one with the toggle
            #    button) — it's no longer useful while fullscreen.
            if hasattr(self, "_toolbar") and self._toolbar is not None:
                try:
                    self._toolbar.pack_forget()
                except Exception:
                    pass

            # 4. Build SCALED versions of every head layer. The layers are
            #    full-canvas squares in the AdamLegionApple set, so they are
            #    fit-to-height and centred horizontally as a square block.
            #    We re-scale the PIL layers the head already loaded rather
            #    than re-opening the legacy top-level PNGs, which are a
            #    different size (400x450) and a different art style.
            src_w, src_h = 400, 450  # legacy head PNG dimensions (fallback)
            src_pil = getattr(head, "head_pil", None) if head else None
            if src_pil and src_pil.get("base"):
                src_w, src_h = src_pil["base"].size
            scale = screen_h / src_h
            new_w = int(src_w * scale)
            new_h = screen_h
            # Centre the scaled square block horizontally.
            x_offset = (screen_w - new_w) // 2
            self._fs_x_offset = x_offset
            self._fs_y_offset = 0

            def _rescale(layer):
                if layer is None:
                    return None
                return layer.resize((new_w, new_h), Image.LANCZOS)

            scaled = {}
            for name in getattr(head, "images", {}):
                try:
                    layer = (src_pil or {}).get(name)
                    if layer is None:
                        print(f"[FullscreenHead] no PIL layer for {name}",
                              flush=True)
                        continue
                    scaled[name] = ImageTk.PhotoImage(_rescale(layer))
                except Exception as e:
                    print(f"[FullscreenHead] skip image {name}: {e}",
                          flush=True)
                    continue
            # Remember the size/version so a base-face swap (person on the
            # left/right → look art becomes the bottom layer) can re-scale
            # these copies instead of showing the old centre face.
            self._fs_size = (new_w, new_h)
            self._fs_pil_version = getattr(head, "pil_version", lambda: 0)()
            scaled_gaze = {}
            gaze_pil = getattr(head, "head_pil_gaze", {}) if head else {}
            for name in getattr(head, "gaze_images", {}):
                try:
                    layer = _rescale(gaze_pil.get(name))
                    if layer is None:
                        print(f"[FullscreenHead] no PIL gaze layer for {name}",
                              flush=True)
                        continue
                    scaled_gaze[name] = ImageTk.PhotoImage(layer)
                except Exception as e:
                    print(f"[FullscreenHead] skip gaze image {name}: {e}",
                          flush=True)
            # Expressions are shown on top of the gaze layer, mirroring the
            # main canvas.
            scaled_expression = {}
            expression_pil = (getattr(head, "head_pil_expression", {})
                              if head else {})
            for name in getattr(head, "expression_images", {}):
                try:
                    layer = _rescale(expression_pil.get(name))
                    if layer is None:
                        continue
                    scaled_expression[name] = ImageTk.PhotoImage(layer)
                except Exception as e:
                    print(f"[FullscreenHead] skip expression {name}: {e}",
                          flush=True)
            if not scaled:
                return {"ok": False, "error": "failed to scale head images"}
            self._fs_images = scaled
            self._fs_gaze_images = scaled_gaze
            self._fs_expression_images = scaled_expression

            # Tool-call animation frames (chair1..chair7): scale the PIL
            # copies the head loaded so the fullscreen canvas can play the
            # sequence at screen size. They share base.png's art board, so
            # _rescale() maps them onto the same offset as every layer.
            self._fs_tool_anim_images = []
            for _pil in (getattr(head, "tool_anim_pil", None) or []):
                try:
                    _layer = _rescale(_pil)
                    if _layer is not None:
                        self._fs_tool_anim_images.append(
                            ImageTk.PhotoImage(_layer))
                except Exception as e:
                    print(f"[FullscreenHead] skip tool-anim frame: {e}",
                          flush=True)

            # Face-mood overlays (sepianfacemood/) — same treatment, keyed
            # by the picture's filename stem exactly as on the main canvas.
            self._fs_mood_images = {}
            for _key, _pil in (getattr(head, "head_pil_mood", None)
                               or {}).items():
                try:
                    _layer = _rescale(_pil)
                    if _layer is not None:
                        self._fs_mood_images[_key] = ImageTk.PhotoImage(_layer)
                except Exception as e:
                    print(f"[FullscreenHead] skip mood {_key}: {e}",
                          flush=True)

            # Folder animations (sepianfacemood/<folder>/) — the whole
            # frame list per folder, keyed the same way, so this view
            # shows the identical frame as the main canvas.
            self._fs_anim_images = {}
            for _key, _frames in (getattr(head, "head_pil_anim", None)
                                  or {}).items():
                _scaled = []
                for _pil in _frames:
                    try:
                        _layer = _rescale(_pil)
                        if _layer is not None:
                            _scaled.append(ImageTk.PhotoImage(_layer))
                    except Exception as e:
                        print(f"[FullscreenHead] skip anim {_key} frame: {e}",
                              flush=True)
                if _scaled:
                    self._fs_anim_images[_key] = _scaled

            # 6. Create the fullscreen Toplevel.
            top = tk.Toplevel(master)
            top.title("Head Fullscreen")
            top.configure(bg="#000000")
            top.bind("<Escape>", lambda e: self._exit())
            top.protocol("WM_DELETE_WINDOW", self._exit)

            try:
                top.attributes("-fullscreen", True)
                top.attributes("-topmost", True)
            except Exception:
                try:
                    top.state("zoomed")
                except Exception:
                    pass

            fs_canvas = tk.Canvas(top, bg="#000000",
                                  width=screen_w, height=screen_h,
                                  highlightthickness=0)
            fs_canvas.pack(fill="both", expand=True)

            # Place the base image first so the canvas isn't blank.
            base = scaled.get("base")
            if base is not None:
                self._fs_base_id = fs_canvas.create_image(
                    x_offset, 0, image=base, anchor="nw")
            else:
                self._fs_base_id = None

            # Status label at the top — mirrors the app's status_label
            # (which is hidden because right_panel is gone). The label
            # gets updated whenever the main app calls _set_status.
            self._fs_status_var = tk.StringVar(value="Status: Ready")
            try:
                status_label = tk.Label(
                    top, textvariable=self._fs_status_var,
                    fg=getattr(app, "user_col", "#ff3333"),
                    bg="#000000",
                    font=("Segoe UI", 14, "bold"),
                )
                status_label.place(relx=0.5, rely=0.0, x=0, y=20,
                                   anchor="n")
            except Exception:
                pass

            # Hook into the app's _set_status so the fullscreen status
            # label updates in real time.
            self._install_status_hook(app, self._fs_status_var)

            # Hint at the bottom.
            try:
                hint = tk.Label(top, text="Press Esc to exit fullscreen",
                                fg="#888888", bg="#000000",
                                font=("Segoe UI", 10))
                hint.place(relx=0.5, rely=1.0, x=0, y=-20, anchor="s")
            except Exception:
                pass

            self._fs_window = top
            self._fs_canvas = fs_canvas

            # 7. Install animation hook.
            self._install_fs_animation_hook(head, fs_canvas, scaled,
                                            scaled_gaze,
                                            scaled_expression)

            self._is_fullscreen = True
            
            # Kickstart the animation loop to ensure eyes move immediately
            if head is not None and hasattr(head, "update_animation"):
                try:
                    head.update_animation()
                except Exception:
                    pass

            print(f"[FullscreenHead] Entered fullscreen "
                  f"({screen_w}x{screen_h}).", flush=True)
            return {"ok": True, "message": "Head fullscreen ON (Esc to exit)"}
        except Exception as e:
            import traceback
            print(f"[FullscreenHead] _enter exception: {e}", flush=True)
            traceback.print_exc()
            return {"ok": False, "error": f"enter failed: {e}"}

    def _install_fs_animation_hook(self, head, fs_canvas, scaled_images,
                                   scaled_gaze_images,
                                   scaled_expression_images=None):
        """Wrap head.update_animation so the fullscreen canvas shows
        the current viseme at fullscreen size (using the pre-scaled
        PhotoImage objects in `scaled_images`)."""
        if not hasattr(head, "_orig_update_animation"):
            head._orig_update_animation = head.update_animation

        overlay_id = [None]
        gaze_id = [None]
        blink_id = [None]
        expression_id = [None]
        mood_id = [None]
        anim_id = [None]
        tool_anim_id = [None]

        def _put(layer_ids, image, x, y):
            """Create-or-update one fullscreen canvas layer.

            The item is created even while empty, so every layer reserves
            its stacking position from the first tick — otherwise a layer
            that first appears later (mood, then the folder animation)
            would land on top of the layers it belongs under."""
            if layer_ids[0] is None:
                layer_ids[0] = fs_canvas.create_image(
                    x, y, image=image if image is not None else "",
                    anchor="nw")
                return
            fs_canvas.itemconfig(layer_ids[0],
                                 image=image if image is not None else "")

        x_off = getattr(self, "_fs_x_offset", 0)
        y_off = getattr(self, "_fs_y_offset", 0)

        def _wrapped_update_animation():
            # Call the original first so the (now-hidden) small canvas
            # still updates — keeps state consistent if we exit.
            try:
                head._orig_update_animation()
            except Exception:
                pass
            # Mirror the current viseme to the fullscreen canvas at
            # the SCALED size. Every layer is full-canvas, so they all
            # sit at the same offset and stack.
            try:
                # The head may have swapped its base face since the last
                # tick (person detected on the left/right) — re-scale the
                # fullscreen copies first so the layers below draw the
                # current face rather than the old centre one.
                self._resync_base_face(head, fs_canvas, scaled_images,
                                       scaled_expression_images)
                viseme_name = head._get_current_viseme()
                # No viseme means "rest" — draw no mouth overlay rather
                # than falling back to the full base face.
                current = scaled_images.get(viseme_name)
                gaze = getattr(head, "gaze", "center")
                expr_active = getattr(head, "_expression_active", False)
                expr_image = (scaled_expression_images or {}).get(
                    getattr(head, "_expression_image_key", None)
                )
                if not expr_active:
                    expr_image = None
                # An active expression hides the gaze layer, as on the
                # main canvas.
                _put(expression_id, expr_image, x_off, y_off)
                _put(gaze_id, None if expr_image
                     else scaled_gaze_images.get(gaze), x_off, y_off)
                blink = (scaled_images.get("blink")
                         if getattr(head, "_blink_active", False) else None)
                _put(blink_id, blink, x_off, y_off)
                _put(overlay_id, current, x_off, y_off)
                # Face-mood overlay (sepianfacemood/): same key, same
                # "hide while a viseme is showing" rule as the main canvas,
                # so his mouth still moves while he talks. Created before
                # the chair layer so a running tool animation covers it.
                _mood_key = None
                try:
                    _mood_get = getattr(head, "mood_key_now", None)
                    if callable(_mood_get):
                        _mood_key = _mood_get()
                except Exception:
                    _mood_key = None
                _mood_img = None
                if _mood_key and not viseme_name:
                    _mood_img = (getattr(self, "_fs_mood_images", None)
                                 or {}).get(_mood_key)
                _put(mood_id, _mood_img, x_off, y_off)
                # Folder animation (sepianfacemood/<folder>/): the head
                # owns the clock (frame every face_anim_frame_seconds,
                # looping, face_anim_duration long), so this view asks for
                # (folder, frame index) and shows the same frame it does.
                _anim_state = None
                try:
                    _anim_get = getattr(head, "anim_state", None)
                    if callable(_anim_get):
                        _anim_state = _anim_get()
                except Exception:
                    _anim_state = None
                _anim_img = None
                if _anim_state and not viseme_name:
                    _frames = (getattr(self, "_fs_anim_images", None)
                               or {}).get(_anim_state[0]) or []
                    if 0 <= _anim_state[1] < len(_frames):
                        _anim_img = _frames[_anim_state[1]]
                _put(anim_id, _anim_img, x_off, y_off)
                # Tool-call animation (chair1..chair7) goes on top of every
                # other layer, mirroring the main canvas: same frame index,
                # same start time — head.tool_anim_frame_index() owns the
                # timing so both views can't drift apart.
                _frames = getattr(self, "_fs_tool_anim_images", None) or []
                _idx = None
                try:
                    _getter = getattr(head, "tool_anim_frame_index", None)
                    if callable(_getter):
                        _idx = _getter()
                except Exception:
                    _idx = None
                _frame = None
                if _idx is not None and 0 <= _idx < len(_frames):
                    _frame = _frames[_idx]
                _put(tool_anim_id, _frame, x_off, y_off)
            except Exception:
                pass

        head.update_animation = _wrapped_update_animation

    def _resync_base_face(self, head, fs_canvas, scaled, scaled_expression):
        """Re-scale the fullscreen copies after the head swapped its base
        face (the person detector seeing someone on the left/right turns
        that look art into the bottom layer). Driven by the head's
        pil_version() counter, called from the animation hook on the Tk
        thread, and a no-op unless the version actually moved."""
        size = getattr(self, "_fs_size", None)
        if not size:
            return
        try:
            version = getattr(head, "pil_version", lambda: 0)()
        except Exception:
            version = 0
        if version == getattr(self, "_fs_pil_version", version):
            return

        def _rescale(layer):
            if layer is None:
                return None
            return layer.resize(size, Image.LANCZOS)

        src_pil = getattr(head, "head_pil", {}) or {}
        for name in list(scaled):
            try:
                layer = _rescale(src_pil.get(name))
                if layer is not None:
                    scaled[name] = ImageTk.PhotoImage(layer)
            except Exception as e:
                print(f"[FullscreenHead] resync {name}: {e}", flush=True)
        expr_pil = getattr(head, "head_pil_expression", {}) or {}
        for name in list(scaled_expression or {}):
            try:
                layer = _rescale(expr_pil.get(name))
                if layer is not None:
                    scaled_expression[name] = ImageTk.PhotoImage(layer)
            except Exception as e:
                print(f"[FullscreenHead] resync expression {name}: {e}",
                      flush=True)
        base_id = getattr(self, "_fs_base_id", None)
        base_img = scaled.get("base")
        if base_id is not None and base_img is not None:
            try:
                fs_canvas.itemconfig(base_id, image=base_img)
            except Exception:
                pass
        self._fs_pil_version = version

    def _install_status_hook(self, app, fs_status_var):
        """Wrap app._set_status so the fullscreen status label updates
        whenever the main app's status changes."""
        if not hasattr(app, "_orig_set_status"):
            app._orig_set_status = app._set_status

        def _wrapped_set_status(text):
            # Call the original first (updates the original label, if any).
            try:
                app._orig_set_status(text)
            except Exception:
                pass
            # Mirror into the fullscreen label.
            try:
                fs_status_var.set(f"Status: {text}")
            except Exception:
                pass

        app._set_status = _wrapped_set_status

    def _exit(self):
        if not self._saved and not getattr(self, "_fs_window", None):
            self._is_fullscreen = False
            self._set_button_text()
            return {"ok": True, "message": "Head fullscreen OFF (nothing to restore)"}
        try:
            app = self.app
            master = app.master
            head = getattr(app, "head", None)

            # 1. Restore the original update_animation method on the
            #    head (we wrapped it during _enter).
            if head is not None and hasattr(head, "_orig_update_animation"):
                try:
                    head.update_animation = head._orig_update_animation
                    del head._orig_update_animation
                except Exception:
                    pass

            # 1b. Restore the original _set_status method on the app.
            if hasattr(app, "_orig_set_status"):
                try:
                    app._set_status = app._orig_set_status
                    del app._orig_set_status
                except Exception:
                    pass

            # 2. Destroy the fullscreen Toplevel.
            fs = getattr(self, "_fs_window", None)
            if fs is not None:
                try:
                    fs.destroy()
                except Exception:
                    pass
                self._fs_window = None
                self._fs_canvas = None

            # Drop the scaled image refs so they can be GC'd.
            self._fs_images = None
            self._fs_gaze_images = None
            self._fs_tool_anim_images = []
            self._fs_mood_images = {}
            self._fs_anim_images = {}
            self._fs_base_id = None
            self._fs_size = None

            # 3. Unbind Escape on master (we re-bound it).
            try:
                master.unbind("<Escape>")
            except Exception:
                pass

            # 4. Restore the original layout: re-add right_panel to
            #    the PanedWindow.
            saved = self._saved or {}
            right_panel = saved.get("right_panel")
            main_pane = saved.get("main_pane")
            if right_panel is not None and isinstance(main_pane, tk.PanedWindow):
                try:
                    main_pane.add(right_panel, minsize=500, sticky="nsew")
                except Exception:
                    pass

            # 5. Restore the head canvas size (it was unchanged in
            #    _enter, but reset just in case).
            canvas = self._head_canvas()
            if canvas is not None:
                try:
                    canvas.configure(
                        width=400,
                        height=450,
                        bg=getattr(app, "bg", "#000000"),
                        highlightthickness=0,
                    )
                except Exception:
                    pass

            # 6. Restore our toolbar. It MUST be packed BEFORE main_pane:
            #    main_pane is packed fill="both", expand=True, so anything
            #    packed after it gets squeezed into the leftover space
            #    (~15px) and the button becomes invisible. On first launch
            #    the toolbar is packed before main_pane, so pack the same
            #    way here to keep it at full height.
            if hasattr(self, "_toolbar") and self._toolbar is not None:
                try:
                    pane_for_order = (saved.get("main_pane")
                                      if isinstance(saved, dict) else None)
                    kwargs = dict(in_=master, side="top", fill="x",
                                  padx=10, pady=(10, 0))
                    if pane_for_order is not None and \
                            pane_for_order.master is master:
                        kwargs["before"] = pane_for_order
                    self._toolbar.pack(**kwargs)
                except Exception as e:
                    print(f"[FullscreenHead] toolbar restore failed: {e}",
                          flush=True)

            # 7. Force redraw.
            if head is not None and hasattr(head, "update_animation"):
                try:
                    head.update_animation()
                except Exception:
                    pass

            # 7b. Clear the state, THEN refresh the label — _exit() is
            #     reached directly from the Esc / window-close bindings,
            #     bypassing _toggle(), so without this the button would
            #     keep saying "On" after exiting. It must run after
            #     _is_fullscreen is cleared or it reads stale state.
            self._is_fullscreen = False
            self._saved = {}
            self._set_button_text()
            print("[FullscreenHead] Exited fullscreen.", flush=True)
            return {"ok": True, "message": "Head fullscreen OFF"}
        except Exception as e:
            import traceback
            print(f"[FullscreenHead] _exit exception: {e}", flush=True)
            traceback.print_exc()
            self._is_fullscreen = False
            self._saved = {}
            self._set_button_text()
            return {"ok": False, "error": f"exit failed: {e}"}

    def _right_panel_from_place(self):
        """Find the right_panel widget even if the PanedWindow layout
        has been destroyed (right_panel may be placed in master now)."""
        if not self.app:
            return None
        master = self.app.master
        # Look for a Frame child that contains a ScrolledText (chat).
        for w in master.winfo_children():
            if isinstance(w, tk.Frame):
                for child in self._walk(w):
                    try:
                        if child.winfo_class() == "ScrolledText":
                            return w
                    except Exception:
                        continue
        return None


def get_plugin():
    return FullscreenHeadPlugin()
