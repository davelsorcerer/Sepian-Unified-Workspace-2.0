# sepianfacemood

This folder is a **facial-expression tool maker**. Two kinds of tools come
out of it:

## 1. A picture = a still expression

Drop a picture in this folder and it becomes a tool for the model.

- **Filename = tool name.** `smile.png` is called as
  `{"tool": "FaceMoodPlugin", "command": "smile", "args": {}}`.
  Extension is stripped, lookup is case-insensitive (`Smile.PNG` works too).
- **Any image works**: png / jpg / jpeg / webp / bmp / gif. Art authored on
  the 1380x752 head board lines up exactly; anything else is stretched to
  the head canvas and composited over the face.
- **Optional duration**: `{"duration": 30}` clears it after 30 seconds.
  Omit the arg and the mood stays until another mood or `clear` is called.

## 2. A subfolder = an animation sequence

Any **folder put inside this folder** becomes a looping animation tool:
its pictures play one frame every **0.75 s**, over and over, for
**30 seconds** by default.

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
  is `face_anim_frame_seconds`, default 0.75).
- The `turn/` folder here is the shipped example: his head sweeps
  left → centre → right and loops.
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
