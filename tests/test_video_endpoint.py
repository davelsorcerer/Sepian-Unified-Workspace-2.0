"""Tests for the /video animation endpoint and its Sepian command.

No diffusers and no GPU are needed: the frame crossfade and the ffmpeg
stitch are tested directly, and the plugin's remote call is replaced with
a recorder that returns a tiny MP4.

Run:  ./venv/bin/python tests/test_video_endpoint.py
"""
import base64
import io
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import adam_image_server as server
from PIL import Image

from plugins.image_generation_plugin import ImageGenerationPlugin


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label +
          (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        raise SystemExit(1)


def solid(colour, size=(64, 64)):
    return Image.new("RGB", size, colour)


print("Frame crossfade")

first = [solid((255, 0, 0)) for _ in range(4)]
second = [solid((0, 0, 255)) for _ in range(4)]
joined = server._crossfade_frames(first, second, 2)

check(len(joined) == 6, "two 4-frame clips with 2 blended give 6 frames",
      len(joined))
check(joined[0].getpixel((32, 32)) == (255, 0, 0), "the first frames are untouched")
check(joined[-1].getpixel((32, 32)) == (0, 0, 255), "the last frames are untouched")

seam = [frame.getpixel((32, 32)) for frame in joined[2:4]]
check(all(0 < red < 255 and 0 < blue < 255 for red, _, blue in seam),
      "the seam frames are blends, not cuts", seam)

check(server._crossfade_frames(first, second, 0) == first + second,
      "zero crossfade is a plain join")
check(len(server._crossfade_frames(first, [], 2)) == 4,
      "a missing second segment does not break the join")
full = server._crossfade_frames(first, second, 99)
check(len(full) == 4, "a full-length crossfade keeps max(len) frames", len(full))
check(all(0 < frame.getpixel((32, 32))[0] < 255 for frame in full),
      "a full-length crossfade blends every frame")

print("MP4 encode")

video = server._encode_mp4(
    [solid((index * 30, 40, 200)) for index in range(6)], 8)
check(len(video) > 1000, "ffmpeg produced a non-trivial file", len(video))
check(b"ftyp" in video[:32], "the output is an MP4 container", video[:16])

print("Animation flow (fake pipeline)")


class FakeGenerator:
    def manual_seed(self, _seed):
        return self


class FakeCuda:
    def is_available(self):
        return False


class FakeTorch:
    float32 = "float32"
    cuda = FakeCuda()

    def Generator(self, device="cpu"):
        return FakeGenerator()


class FakePipe:
    calls = []

    def __call__(self, video, prompt, negative_prompt, strength,
                 num_inference_steps, guidance_scale, generator,
                 height=None, width=None):
        FakePipe.calls.append({"frames": len(video), "strength": strength,
                               "steps": num_inference_steps,
                               "height": height, "width": width})
        colour = int(255 * strength)

        class Result:
            frames = [[solid((colour, 20, 20))] * 16]

        return Result()


original_torch = server._torch
original_pipeline = server._video_pipeline
server._torch = lambda: FakeTorch()
server._video_pipeline = lambda model, adapter: FakePipe()
png = io.BytesIO()
solid((15, 60, 90)).save(png, format="PNG")
try:
    animated = server._animate({
        "image": base64.b64encode(png.getvalue()).decode("ascii"),
        "prompt": "a red fox in the snow",
        "frames": 16,
        "segments": 2,
        "crossfade": 4,
        "fps": 8,
    })
finally:
    server._torch = original_torch
    server._video_pipeline = original_pipeline

check(animated.get("ok"), "the animation flow returns a result", animated)
check(len(FakePipe.calls) == 2, "two segments are generated", FakePipe.calls)
check([call["strength"] for call in FakePipe.calls] == [0.8, 0.6],
      "the continuation uses the lower strength", FakePipe.calls)
check([(call["width"], call["height"]) for call in FakePipe.calls]
      == [(512, 512), (512, 512)],
      "the requested size is passed to the pipeline, not its default",
      FakePipe.calls)
check(animated["frames"] == 28,
      "16 + 16 with a 4-frame crossfade gives 28 frames", animated["frames"])
check(animated["segments"] == 2 and animated["crossfade"] == 4,
      "the result reports the stitch", animated)
check(animated["width"] == 512 and animated["height"] == 512,
      "the default animation size is 512x512", animated)
check(b"ftyp" in base64.b64decode(animated["video"])[:32],
      "the returned video is an MP4")

print("Plugin command")

plugin = ImageGenerationPlugin()
plugin.config = {"remote_url": "http://10.0.0.63:8077",
                 "output_dir": "video_out"}
tmp = tempfile.mkdtemp(prefix="sepian_video_")
plugin.base_dir = tmp

seen = {}


def fake_post(path, payload, cfg, key="image", timeout=None):
    seen.update({"path": path, "payload": payload, "key": key,
                 "timeout": timeout})
    return {"video": base64.b64encode(video).decode("ascii"),
            "format": "mp4", "width": 512, "height": 512, "frames": 28,
            "fps": 8, "segments": 2, "crossfade": 4, "seconds": 91.4,
            "seed": payload.get("seed"), "model": "Lykon/dreamshaper-8",
            "device": "cuda"}


plugin._remote_post = fake_post

buf = io.BytesIO()
solid((10, 120, 200)).save(buf, format="PNG")
result = plugin.execute("animate", {
    "prompt": "a red fox in the snow",
    "image_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
})

check(result.get("ok"), "animate succeeds", result)
check(seen["path"] == "/video" and seen["key"] == "video",
      "the command calls POST /video and expects a video", seen)
check(seen["payload"]["segments"] == 2 and seen["payload"]["crossfade"] == 4,
      "the payload asks for two crossfaded segments", seen["payload"])
check(seen["payload"]["frames"] == 16, "default segment length is 16 frames",
      seen["payload"])
check(seen["payload"]["fps"] == 8, "default frame rate is 8", seen["payload"])
check(seen["payload"]["continue_strength"] == 0.6,
      "continuation uses the lower strength", seen["payload"])
check(seen["timeout"] == 2400, "video jobs get the long timeout", seen["timeout"])
check(result["video_path"].endswith(".mp4") and
      os.path.getsize(result["video_path"]) == len(video),
      "the MP4 is written under the output directory")
check(not result.get("image_path") and result.get("show_to_model") is False,
      "a video is not advertised as a chat image", result)
check(result["frames"] == 28 and result["segments"] == 2,
      "the reply carries frame and segment counts", result)

missing = plugin.execute("animate", {"prompt": "no picture"})
check(not missing.get("ok") and "image" in missing.get("error", "").lower(),
      "animate without a picture fails cleanly", missing)

offline = ImageGenerationPlugin()
offline.config = {"output_dir": "video_out"}
offline.base_dir = tmp
check(not offline.execute("animate", {"prompt": "x"}).get("ok"),
      "animate without remote_url fails cleanly")

print("\nALL PASS")
