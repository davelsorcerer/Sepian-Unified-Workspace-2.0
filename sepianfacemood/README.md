# sepianfacemood

This folder is a **facial-expression tool maker**. Two kinds of tools come
out of it:

## 1. A picture = a still expression

Drop a picture in this folder and it becomes a tool for the model.

- **Filename = tool name.** `smile.png` is called as
  `{"tool": "FaceMoodPlugin", "command": "smile", "args": {}}`.
  Extension is stripped, lookup is case-insensitive (`Smile.PNG` works too).
- **Any image works**: png / jpg / jpeg / webp / bmp / gif. The desktop
  head is a 1380x752 board; the web app is now the portrait
  `AdamBody/base.png` board (1024x1536). Web overlays whose aspect ratio
  does not match the body are ignored, so author them on the matching
  board. The Tk head still stretches older art to its own canvas.
- **Portrait override:** put a same-named PNG in `AdamBody/` to give one
  command different art on the web without changing the Tk picture. For
  example, `AdamBody/wink.png` is the portrait wink and the legacy
  `sepianfacemood/wink.png` remains on the wide desktop board. The web
  and Tk heads each keep their matching art under the command `wink`.
- **Optional duration**: `{"duration": 30}` clears it after 30 seconds.
  Omit the arg and the mood stays until another mood or `clear` is called.

## 2. A subfolder = an animation sequence

Any **folder put inside this folder** becomes a looping animation tool:
its pictures play one frame every **0.75 s**, over and over, for
**30 seconds** by default. A folder containing `combo.json` is a
**base-swapping combo** instead: the web browser replaces the body frame
rather than drawing an overlay, and the run defaults to **3 seconds**
unless `combo.json` sets a positive `"duration"`. If `combo.json` names a
`"base"` picture, that picture is held under the folder's frames instead
of being played as one of them.

    sepianfacemood/turn/turn1.png
    sepianfacemood/turn/turn2.png
    sepianfacemood/turn/turn3.png

    {"tool": "FaceMoodPlugin", "command": "turn",
     "args": {"duration": 30}}

- **Folder name = tool name** (same normalisation as pictures).
- **Frames run in natural filename order**, so `turn2` comes before
  `turn10`. Any image extension works, same as above.
- **Args**: `{"duration": seconds}`; `0` keeps it looping until `clear`.
  Omitted = 30 s (`face_anim_duration` in the app config; the frame speed
  is `face_anim_frame_seconds`, default 0.75). A positive `"duration"`
  in `combo.json` supplies the default for that combo instead.
- **Mouth alignment:** `"viseme_offset": [dx, dy]` in `combo.json` shifts
  the shared mouth layer by source-board pixels while that combo is
  active. Use it when a base pose moves the face away from the centre.
- The `turn/` folder is the desktop example: his head sweeps
  left → centre → right and loops. `wave/` is the portrait web combo:
  `1-body.png` is the full-body `bodywave` base and is named by
  `combo.json`; `2-wave-a.png` and `3-wave-b.png` are the arm overlays
  painted above it. The base keeps his torso and legs intact during the
  wave, and the normal body returns when the timer ends. The project copy
  of `3-wave-b.png` has a translucent white source matte removed so it
  does not paint a pale rectangle over the body; the original in
  `Pictures/binaryadampics/` is untouched.
- `leftpoint/`, `centerpoint/`, and `rightpoint/` are one-frame base
  poses. Each `1-body.png` is the complete pointing pose and its
  `combo.json` sets `"duration": 10`; the body is held still for ten
  seconds with no arm animation. Their `"viseme_offset"` values are
  `[57, 0]` for left, `[0, 0]` for centre, and `[-132, 0]` for right, so
  the speaking mouth follows the shifted face. While a base combo is active
  the web face pauses its random resting-body swaps.
- `shrug/` is a one-frame base combo. `1-body.png` is the complete shrug
  pose; it replaces the body for 3 seconds, then returns to the normal
  body. The old wide `shrug.png` art is kept as `shrug-desktop.png` for
  the Tk head; the portrait web manifest ignores that board.
- `bow/` is a two-frame full-body base combo. `bowA.png` is the standing
  pose and `bowB.png` is the kneeling bow. `combo.json` sets
  `{"mode": "base", "frames": 2, "duration": 1.5, "once": true,
  "still": true}`: the body plays A → B once for 1.5 seconds, then returns
  to the normal body. `still` hides the shared face layers so the bow's
  own face is not covered.
- `shakehead/` is a six-frame head-turn overlay combo. `base.png` is
  the full-body body; `1-turn_left.png`, `3-turn_right.png`, and
  `5-turn_left.png` are head-and-shoulder overlays; the transparent
  `2/4/6-neutral.png` frames show the base between turns. `combo.json`
  names the base and sets a 4.2-second, once-only, still combo. The web
  shows left → base → right → base → left → base while the torso and legs
  stay in place. `still` hides the shared eyes and mouth so the turn
  overlays are the only face visible.
- `slap/` is a three-frame full-body self-slap. `1-slap.png` is the
  wind-up, `2-slap.png` the impact, and `3-slap.png` the held grin.
  `combo.json` sets `{"mode": "base", "frames": 3, "duration": 4.4,
  "once": true, "still": true}`: the browser plays 1 → 2 → 3, then holds
  3 for the final 3 seconds before returning to the normal body. The
  original JPEGs are kept in `slap/source/`.
- `laugh/` is a six-frame full-body laugh. `1-laugh.png` and
  `2-laugh.png` alternate three times: 1 → 2 → 1 → 2 → 1 → 2.
  `combo.json` sets `{"mode": "base", "frames": 6, "duration": 4.2,
  "once": true, "still": true}`. The run returns to the normal body
  after 4.2 seconds. The page also plays `web/audio/laugh-edge.mp3` once
  when the laugh starts, generated through Sepian's edge TTS voice and
  using the same mute-aware audio path as spoken replies.
  The original JPEGs are kept in `laugh/source/`.
- `shocked/` is a one-frame **still** base combo. `1-body.png` is the
  full-body hands-over-mouth pose, and `combo.json` sets `"still": true`.
  It replaces the body for 30 seconds and hides the shared gaze, blink,
  viseme, turn, and mood overlays while it is active, so no second mouth
  or eyes paint over the pose. Random resting-body swaps are paused too.
- A still picture and an animation can't show at once — **whichever was
  called last wins**, and `clear` stops both.

## Shared rules

- `{"command": "clear"}` (or `none` / `reset` / `neutral`) restores the
  normal face and stops any running animation.
- These tools are cosmetic: they never touch the filesystem or the outside
  world, need no approval, run **last** among the turn's tool calls, and
  deliberately do **not** start the tool-wait chair animation that real
  tool calls trigger.
- Only files with an image extension are picked up — this README is ignored.
