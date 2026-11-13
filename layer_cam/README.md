# Layer Cam

Layer Cam is a standalone camera app with a live crop window, 90-degree
rotation, photo capture, and video recording. It is not part of Sepian and
does not import or change any Sepian code.

## Run

Close GNOME Snapshot or any other process using the camera first, then:

```bash
python3 layer_cam/app.py
```

The **Layer Cam** icon is also available in the application grid and on the
Desktop. Both launch this directory's `run.sh` directly.

Useful flags:

```bash
python3 layer_cam/app.py --windowed          # windowed mode for testing
python3 layer_cam/app.py --camera 2          # override the default /dev/video1
python3 layer_cam/app.py --rotation 270     # start at a different rotation
python3 layer_cam/app.py --no-audio          # record video without the mic
python3 -m layer_cam.test_crop               # crop-math checks
```

The app needs GTK 4, PyGObject, OpenCV, NumPy, Pycairo, and `ffmpeg` for
recording. It records at 15 fps to `~/Videos/Layer Cam`; photos go to
`~/Pictures/Layer Cam`.

## Controls

- **Crop** enters crop mode. Drag inside the box to move it, drag a corner to
  resize it, and scroll to zoom. **Apply crop** or `C` leaves crop mode.
- **Fill 9:16** restores a centered portrait crop that fills the display.
- **Rotate 90°** cycles the camera through 90°, 180°, 270°, and 0°. The crop
  resets whenever the rotation changes.
- **Photo** saves the visible crop at 1080x1920.
- **Record** starts/stops a 720x1280 video of the visible crop. The default
  microphone is included when available; otherwise the recording is silent.
- `Space` toggles recording, `P` takes a photo, `R` rotates, and `Escape`
  leaves crop mode or closes the app.

The preview is rotated 90° by default for a portrait display. The camera source
is landscape, so the default crop takes the full height and trims the sides.
