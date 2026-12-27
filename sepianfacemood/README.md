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
  `AdamBody/base.png` board (1536x2304). Web overlays whose aspect ratio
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

The portrait combo pictures are rendered by `make_adam_moods.py` from the
same code as `AdamBody/`, so a mood is the same Adam in another pose. The
wide `wink.png`, `stressed.png`, `surprised.png`, `shrug.png` and `turn/`
are still the older hand-painted board for the Tk head.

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
  left → centre → right and loops.   `nod/` is the agreement nod: five full-body frames (neutral, head
  down, deepest down, back up, neutral) with `combo.json` (`{"mode":
  "base", "frames": 5, "duration": 1.5, "once": true, "still": true}`).
  The browser steps them every 260 ms and holds the last neutral frame
  until the short run ends.
  `wave/` is the portrait web combo:
  `1-body.png` is the full-body `bodywave` base and is named by
  `combo.json`; `2-wave-a.png`, `3-wave-mid.png`, `4-wave-b.png` and
  `5-wave-mid2.png` are the arm frames painted above it, so the hand rocks
  out and back instead of snapping between two positions. The base keeps
  his torso and legs intact during the wave, and the normal body returns
  when the timer ends. `combo.json` also sets `"duration": 6` so the
  gesture is not over in a couple of seconds. The frames are drawn on the
  body's own board, so the wave wears the same face and body as the
  resting body.
- `thumbsup/` is a four-frame base still combo: neutral body, then the
  right arm comes up in a fist with the thumb pointing up and a smile,
  pushes a little higher, and settles. It runs once for 6 seconds and
  holds the final thumbs-up frame, then the normal body returns.
- `leftpoint/`, `centerpoint/`, and `rightpoint/` are one-frame base
  poses. Each `1-body.png` is the complete pointing pose and its
  `combo.json` sets `"duration": 10`; the body is held still for ten
  seconds with no arm animation. Left and right swing that arm out to the
  side, about 11° below level. Centre folds the right forearm across the
  chest, shortened, so the hand points forward at the viewer in front of
  the chest centre. All three keep `"viseme_offset"` at `[0, 0]`: the
  pose is drawn face-forward, so the speaking mouth lands on the drawn
  face without a shift. While a base combo is active the web face pauses
  its random resting-body swaps.
- **Speak and show an expression together.** `happy`, `sad`, `angry`,
  `surprised`, `stressed`, `shrug`, `excited`, `uncertain`, `sarcastic` and
  `singing` have a mood picture in `AdamBody/` and matching
  `mouth-*-<mood>.png` frames. On the web the picture wins over the combo
  folder of the same name, and the browser puts the mood mouth over the
  face while he speaks, so lips move with the expression still showing.
  Other combos (wave, bow, laugh, slap, shocked, hellsoul, turn, walk and
  the point poses) stay still combos with a frozen mouth.
- **Clear background.** Every body frame and combo frame has a transparent
  background: the source picture's room is cut away with the ISNet
  segmentation model in `make_adam_body_from_image.py`, so the room
  picture of the web stage shows behind Adam. Older frames without alpha
  would cover the room again; rebuild with
  `venv/bin/python make_adam_body_from_image.py` after changing the
  source picture.
- `shrug/` is a one-frame base combo. `1-body.png` is the complete shrug
  pose; it replaces the body for 3 seconds, then returns to the normal
  body. The old wide `shrug.png` art is kept as `shrug-desktop.png` for
  the Tk head; the portrait web manifest ignores that board.
- `bow/` is a two-frame full-body base combo. `bowA.png` is the standing
  pose and `bowB.png` is the bow itself: bent at the waist, head down,
  arms hanging. `combo.json` sets
  `{"mode": "base", "frames": 2, "duration": 1.5, "once": true,
  "still": true}`: the body plays A → B once for 1.5 seconds, then returns
  to the normal body. `still` hides the shared face layers so the bow's
  own face is not covered.
- `shakehead/` is a six-frame head-turn overlay combo. `base.png` is
  the full-body body; `1-turn_left.png`, `3-turn_right.png`, and
  `5-turn_left.png` are turned-head overlays; the transparent
  `2/4/6-neutral.png` frames show the base between turns. `combo.json`
  names the base and sets a 4.2-second, once-only, still combo. The web
  shows left → base → right → base → left → base while the torso and legs
  stay in place. `still` hides the shared eyes and mouth so the turn
  overlays are the only face visible.
- `turn_left/` and `turn_right/` are three-frame full-body turn combos:
  `1-front.png` faces forward, `2-turning.png` is halfway, and
  `3-turned.png` holds the turn. `combo.json` sets
  `{"mode": "base", "frames": 3, "duration": 2.4, "once": true,
  "still": true}`, so he turns to look to that side, holds it, then faces
  front again. `turn_right/` is the same art mirrored, and both front
  frames are identical.
- `walk/` is a six-frame full-body walk cycle (`1-walk.png` to
  `6-walk.png`) with `combo.json` `{"mode": "base", "frames": 6,
  "duration": 4.2, "still": true}`. His legs take alternating raised
  steps, the arms swing the opposite way, and the upper body rises a
  little on each passing step. It loops on the spot for about four
  seconds, then the normal body returns.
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
- `singing/` is a one-frame, twelve-second base still: Adam's mouth is
  open and his head is tipped back. The web page starts
  `web/audio/ta_doot.wav` when it begins (its path is in `ANIM_SOUNDS` in
  `web/app.js`). The `singing` face command starts it; the WAV is built
  by `make_song.py`.
- The **feeling set** — `happy/`, `excited/`, `uncertain/`, `sarcastic/`,
  `sad/` — is five short full-body performances, each with the face
  already in that mood (`happy`/`excited`/`uncertain`/`sarcastic` are new
  head expressions in `make_adam_body.py`'s `EXPRESSIONS`; `sad` reuses
  the existing one). `happy/` brings both hands together at his chest and
  opens them; `excited/` throws both hands up beside his head; 
  `uncertain/` scratches behind his ear with the head tipped; `sarcastic/`
  cocks his head with a palm up and a slow clap; `sad/` lets his shoulders
  drop over a slight bow. All five are `"once": true, "still": true`
  combos, so each frame's baked-in face is used and the run returns to the
  normal body afterwards (`4.0`, `3.0`, `5.0`, `6.0` and `5.0` seconds).
  Every frame also names its own expression, so `1-body.png` is the same
  feeling at rest.
- A still picture and an animation can't show at once — **whichever was
  called last wins**, and `clear` stops both.

## 3. The kit overlays

The hat, coat, keychain and staff are **not** folders here and **not**
printed into the body. They are four transparent pictures in
`AdamBody/` (`kit_hat.png`, `kit_coat.png`, `kit_keys.png`,
`kit_staff.png`). `FaceMoodPlugin` exposes them as the commands
`wear_hat`, `wear_coat`, `carry_keys`, `hold_staff` and `dress`; the
matching take-offs are `take_off_hat`, `take_off_coat`, `take_off_keys`,
`put_down_staff` and `undress`. The web page paints each worn layer over
whatever body or mood is showing, so the items stay on until the user
removes them. The hat layer is solid, with a mohawk-shaped hole, and the page tips it
with the head-tilt moods. `hold_staff` also uses `staff_body/`, a plain
staff-pose body, so the hand grips the staff.
The speedo is different: `wear_speedo/` is a base combo because it
removes the trousers, belt and shirt, and `take_off_speedo/` puts them
back.

## 4. Chaining expressions

`sequence` (alias `chain`) takes an ordered list and plays it in one call:

    {"tool": "FaceMoodPlugin", "command": "sequence",
     "args": {"faces": ["wave", "bow", "centerpoint", "happy"],
              "wear": ["hat", "coat"], "take_off": []}}

The faces run one after another, each for its own usual time. The overlay
items go on at once and stay; `speedo` returns as his body after the
faces. A new sequence replaces any chain still waiting, and the next turn
stops it. `clear` drops the queue as well as the face.

## Shared rules

- `{"command": "clear"}` (or `none` / `reset` / `neutral`) restores the
  normal face and stops any running animation.
- These tools are cosmetic: they never touch the filesystem or the outside
  world, need no approval, run **last** among the turn's tool calls, and
  deliberately do **not** start the tool-wait chair animation that real
  tool calls trigger.
- Only files with an image extension are picked up — this README is ignored.
