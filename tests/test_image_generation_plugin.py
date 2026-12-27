#!/usr/bin/env python3
"""Tests for the image generation plugin.

The HTTP layer is replaced with a fake response and the local SD backend with
a fake pipeline, so these tests make no network calls, need no API key, and
never load a model. They cover the free hosted path, local generation, local
image editing, source validation, dimensions, and saved files.
"""
import base64
import io
import os
import sys
import tempfile

from PIL import Image

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

import plugins.image_generation_plugin as mod
from plugins.image_generation_plugin import ImageGenerationPlugin

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


def jpeg_bytes(size=(64, 64)):
    buf = io.BytesIO()
    Image.new("RGB", size, (180, 40, 30)).save(buf, format="JPEG")
    return buf.getvalue()


def b64_image(size=(64, 64)):
    return base64.b64encode(jpeg_bytes(size)).decode("ascii")


class FakeResponse:
    def __init__(self, body, status=200, content_type="image/jpeg",
                 model="flux-test"):
        self.content = body
        self.status_code = status
        self.headers = {"Content-Type": content_type,
                        "X-Model-Used": model}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size=65536):
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start:start + chunk_size]


class FakeRequests:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


class FakeLocalBackend:
    def __init__(self):
        self.generate_calls = []
        self.edit_calls = []

    def generate(self, prompt, **kwargs):
        self.generate_calls.append((prompt, kwargs))
        width = kwargs.get("width", 512)
        height = kwargs.get("height", 512)
        return (Image.new("RGB", (width, height), (20, 80, 160)),
                {"model": "fake-local", "device": "cpu", "seconds": 0.01,
                 "seed": kwargs.get("seed")})

    def edit(self, source, prompt, **kwargs):
        self.edit_calls.append((source, prompt, kwargs))
        width = kwargs.get("width", 512)
        height = kwargs.get("height", 512)
        return (Image.new("RGB", (width, height), (160, 80, 20)),
                {"model": "fake-local", "device": "cpu", "seconds": 0.01,
                 "seed": kwargs.get("seed")})


print("--- prompt and configuration ---")
p = ImageGenerationPlugin()
check("description mentions images", "image" in p.get_description().lower())
check("description mentions local", "local" in p.get_description().lower())
check("commands are exposed",
      p.get_commands() == ["generate", "local_generate", "local_edit",
                           "local_inpaint", "local_redraw", "local_pose",
                           "animate"])
check("missing prompt is rejected", not p.execute("generate", {}).get("ok"))
check("unknown command is rejected", not p.execute("bogus", {}).get("ok"))
check("width clamps to the supported range",
      mod._align_dimension(37, 1024) == 256)
check("width is aligned to 16", mod._align_dimension(300, 1024) == 288)
check("height is clamped", mod._align_dimension(9999, 1024) == 1536)
check("local width is aligned to 8",
      mod._align_local_dimension(300, 512) == 296)
check("the edit model follows instructions",
      "instruct" in p.get_default_config().get("local_edit_model", "").lower())
check("the edit family is the instruct pipeline",
      p.get_default_config().get("local_edit_family") == "sd15-instruct",
      str(p.get_default_config().get("local_edit_family")))
check("edit dimensions default to the instruct model's size",
      p.get_default_config().get("local_edit_width") == 512)

print("--- free hosted request and save ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    p.set_config({
        "base_url": "https://image.pollinations.ai/prompt",
        "model": "flux",
        "width": 512,
        "height": 512,
        "timeout_seconds": 30,
        "output_dir": "generated_images",
        "api_key_env": "TEST_IMAGE_TOKEN",
    })
    fake = FakeRequests(FakeResponse(jpeg_bytes((64, 48))))
    old_requests = mod.requests
    mod.requests = fake
    old_token = os.environ.get("TEST_IMAGE_TOKEN")
    os.environ["TEST_IMAGE_TOKEN"] = "not-printed"
    try:
        result = p.execute("generate", {
            "prompt": "a red fox in a snowy forest",
            "width": 300,
            "height": 900,
            "seed": 42,
        })
    finally:
        mod.requests = old_requests
        if old_token is None:
            os.environ.pop("TEST_IMAGE_TOKEN", None)
        else:
            os.environ["TEST_IMAGE_TOKEN"] = old_token

    check("hosted generation succeeds", result.get("ok") is True,
          str(result.get("error", "")))
    check("hosted result is not marked edited", result.get("edited") is False)
    check("hosted provider is Pollinations",
          result.get("provider") == "pollinations")
    check("hosted generation is attached to the model",
          result.get("show_to_model") is True)
    check("hosted generation is labelled as an image",
          result.get("image_kind") == "generated_image")
    check("returns an absolute image_path",
          os.path.isabs(result.get("image_path", "")))
    check("returns a workspace-relative path",
          result.get("path", "").startswith("generated_images/"),
          str(result.get("path")))
    check("saved file exists", os.path.isfile(result.get("image_path", "")))
    check("saved file is a valid JPEG",
          Image.open(result["image_path"]).format == "JPEG")
    check("reports the actual image size",
          (result.get("width"), result.get("height")) == (64, 48),
          str((result.get("width"), result.get("height"))))
    check("request carries the aligned dimensions",
          fake.calls and fake.calls[0][1]["params"]["width"] == 288
          and fake.calls[0][1]["params"]["height"] == 896,
          str(fake.calls[0][1]["params"] if fake.calls else "no call"))
    check("request carries the chosen seed",
          fake.calls and fake.calls[0][1]["params"]["seed"] == 42)
    check("request encodes the prompt in the path",
          fake.calls and "a%20red%20fox%20in%20a%20snowy%20forest"
          in fake.calls[0][0], fake.calls[0][0] if fake.calls else "")
    check("token is sent as a bearer header",
          fake.calls and fake.calls[0][1]["headers"].get("Authorization")
          == "Bearer not-printed")
    check("returned model used is preserved",
          result.get("model_used") == "flux-test")

print("--- hosted failure falls back to local ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    fake_local = FakeLocalBackend()
    p.local_backend = fake_local
    p.set_config({
        "base_url": "https://image.pollinations.ai/prompt",
        "model": "flux",
        "width": 512,
        "height": 512,
        "timeout_seconds": 30,
        "output_dir": "generated_images",
        "local_model": "fake-local",
        "local_width": 512,
        "local_height": 512,
        "local_steps": 20,
        "local_guidance": 7.5,
    })
    fake = FakeRequests(FakeResponse(
        b"payment required", status=402, content_type="text/plain"))
    old_requests = mod.requests
    mod.requests = fake
    try:
        result = p.execute("generate", {
            "prompt": "a peanut with a tiny crown",
            "seed": 42,
        })
    finally:
        mod.requests = old_requests

    check("hosted failure falls back successfully", result.get("ok") is True,
          str(result.get("error", "")))
    check("fallback reports the local provider",
          result.get("provider") == "local-sd15-fallback",
          str(result.get("provider")))
    check("fallback is attached to the model",
          result.get("show_to_model") is True)
    check("fallback preserves the hosted failure",
          "402" in str(result.get("hosted_error", "")),
          str(result.get("hosted_error")))
    check("fallback saved a file",
          os.path.isfile(result.get("image_path", "")))
    check("fallback invoked the local backend",
          len(fake_local.generate_calls) == 1)

print("--- local generation ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    fake_local = FakeLocalBackend()
    p.local_backend = fake_local
    p.set_config({
        "output_dir": "generated_images",
        "local_model": "fake-local",
        "local_width": 512,
        "local_height": 512,
        "local_steps": 20,
        "local_guidance": 7.5,
    })
    result = p.execute("local_generate", {
        "prompt": "a lighthouse at dusk",
        "width": 300,
        "height": 700,
        "seed": 7,
    })
    check("local generation succeeds", result.get("ok") is True,
          str(result.get("error", "")))
    check("local provider is reported", result.get("provider") == "local-sd15")
    check("local result is not marked edited", result.get("edited") is False)
    check("local generation is attached to the model",
          result.get("show_to_model") is True)
    check("local generation is labelled as an image",
          result.get("image_kind") == "generated_image")
    check("local saved file exists", os.path.isfile(result.get("image_path", "")))
    check("local saved file is a valid JPEG",
          Image.open(result["image_path"]).format == "JPEG")
    check("local output uses aligned dimensions",
          (result.get("width"), result.get("height")) == (296, 696),
          str((result.get("width"), result.get("height"))))
    check("local backend received aligned dimensions",
          fake_local.generate_calls
          and fake_local.generate_calls[0][1].get("width") == 296
          and fake_local.generate_calls[0][1].get("height") == 696,
          str(fake_local.generate_calls[0][1] if fake_local.generate_calls else "no call"))
    check("local generation did not require a token",
          "Authorization" not in str(result))

print("--- local image edit ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    fake_local = FakeLocalBackend()
    p.local_backend = fake_local
    p.set_config({
        "output_dir": "generated_images",
        "local_model": "fake-local",
        "local_width": 512,
        "local_height": 512,
        "local_steps": 20,
        "local_strength": 0.62,
        "local_edit_steps": 30,
        "local_edit_strength": 0.55,
        "local_edit_image_guidance": 1.5,
    })
    result = p.execute("local_edit", {
        "prompt": "turn the scene into a watercolor",
        "image_b64": b64_image(),
        "width": 512,
        "height": 512,
        "strength": 0.55,
        "seed": 8,
    })
    check("local edit succeeds", result.get("ok") is True,
          str(result.get("error", "")))
    check("local edit is marked edited", result.get("edited") is True)
    check("local edit is attached to the model",
          result.get("show_to_model") is True)
    check("local edit is labelled as an edited image",
          result.get("image_kind") == "edited_image")
    check("local edit reports the source as attached",
          result.get("source") == "inline", str(result.get("source")))
    check("local edit received a Pillow source image",
          fake_local.edit_calls
          and isinstance(fake_local.edit_calls[0][0], Image.Image))
    check("local edit forwarded strength",
          fake_local.edit_calls
          and fake_local.edit_calls[0][2].get("strength") == 0.55,
          str(fake_local.edit_calls[0][2] if fake_local.edit_calls else "no call"))
    check("local edit forwarded image guidance",
          fake_local.edit_calls
          and fake_local.edit_calls[0][2].get("image_guidance") == 1.5,
          str(fake_local.edit_calls[0][2] if fake_local.edit_calls else "no call"))
    check("local edit saved a file", os.path.isfile(result.get("image_path", "")))

    before = len(fake_local.edit_calls)
    missing = p.execute("local_edit", {
        "prompt": "change this image",
        "image": "attached",
    })
    check("local edit rejects a missing attached image",
          not missing.get("ok"))
    check("missing image does not invoke the backend",
          len(fake_local.edit_calls) == before)

print("--- remote edit payload ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    p.set_config({
        "output_dir": "generated_images",
        "local_edit_model": "timbrooks/instruct-pix2pix",
        "local_edit_family": "sd15-instruct",
    })
    sent = {}

    def fake_post(path, payload, cfg):
        sent["path"] = path
        sent.update(payload)
        return {"image": b64_image((32, 32)), "format": "jpeg",
                "width": 32, "height": 32}

    p._remote_post = fake_post
    remote = p._remote_edit(
        "raise his right arm", Image.new("RGB", (64, 64), (10, 20, 30)),
        "attached", p.config, "http://10.0.0.63:8077", width=512,
        height=512, steps=20, strength=0.55, guidance=7.0, seed=3,
        negative="", image_guidance=1.2)
    check("remote edit posts to /edit", sent.get("path") == "/edit",
          str(sent.get("path")))
    check("remote edit sends the instruction as the prompt",
          sent.get("prompt") == "raise his right arm", str(sent.get("prompt")))
    check("remote edit sends image guidance", sent.get("image_guidance") == 1.2,
          str(sent.get("image_guidance")))
    check("remote edit sends the instruct model",
          sent.get("edit_model") == "timbrooks/instruct-pix2pix",
          str(sent.get("edit_model")))
    check("remote edit returns the picture",
          bool(remote and remote.get("ok") and remote.get("edited") is True),
          str(remote))

print("--- remote pose frames ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    p.set_config({"output_dir": "generated_images",
                  "remote_url": "http://10.0.0.63:8077"})
    pose_sent = {}

    def fake_pose_post(path, payload, cfg):
        pose_sent["path"] = path
        pose_sent.update(payload)
        return {"image": b64_image((32, 32)), "format": "jpeg",
                "width": 32, "height": 32, "pose": payload.get("pose"),
                "frame": payload.get("frame")}

    p._remote_post = fake_pose_post
    frame = p.execute("local_pose", {
        "prompt": "blue humanoid robot character", "pose": "walk",
        "frame": 3, "seed": 7})
    check("pose frame succeeds", bool(frame.get("ok")), str(frame.get("error")))
    check("pose frame posts to /pose", pose_sent.get("path") == "/pose",
          str(pose_sent.get("path")))
    check("pose frame sends the pose and frame",
          pose_sent.get("pose") == "walk" and pose_sent.get("frame") == 3,
          str((pose_sent.get("pose"), pose_sent.get("frame"))))
    check("pose frame sends a control scale",
          pose_sent.get("control_scale") == 1.0,
          str(pose_sent.get("control_scale")))
    check("pose frame keeps the prompt",
          pose_sent.get("prompt") == "blue humanoid robot character",
          str(pose_sent.get("prompt")))
    unknown = p.execute("local_pose", {"prompt": "x", "pose": "moonwalk"})
    check("an unknown pose is rejected", not unknown.get("ok"),
          str(unknown.get("error")))

print("--- unavailable local backend ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    p.local_backend = None
    p.set_config({"output_dir": "generated_images"})
    unavailable = p.execute("local_generate", {"prompt": "a test"})
    check("missing local backend is a clear error",
          not unavailable.get("ok")
          and "unavailable" in str(unavailable.get("error", "")).lower(),
          str(unavailable.get("error", "")))

print("--- hosted instruction edit ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    fake_local = FakeLocalBackend()
    p.local_backend = fake_local
    p.set_config({
        "output_dir": "generated_images",
        "api_key_env": "TEST_EDIT_TOKEN",
        "hosted_edit_key_file": os.path.join(tmp, "missing_key"),
        "hosted_edit_url": "https://gen.pollinations.ai/v1/images/edits",
        "hosted_edit_model": "google/gemini-nano-banana-3",
    })
    calls = []

    class EditResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"data": [{"b64_json": b64_image((48, 64))}]}

    class EditRequests:
        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return EditResponse()

    old_requests = mod.requests
    mod.requests = EditRequests()
    old_token = os.environ.get("TEST_EDIT_TOKEN")
    os.environ["TEST_EDIT_TOKEN"] = "edit-secret"
    try:
        result = p.execute("local_edit", {
            "prompt": "make his eyes blue",
            "image_b64": b64_image(),
            "seed": 5,
        })
    finally:
        mod.requests = old_requests
        if old_token is None:
            os.environ.pop("TEST_EDIT_TOKEN", None)
        else:
            os.environ["TEST_EDIT_TOKEN"] = old_token

    check("hosted edit succeeds", result.get("ok") is True,
          str(result.get("error", "")))
    check("hosted edit is marked edited", result.get("edited") is True)
    check("hosted edit reports the Pollinations edit provider",
          result.get("provider") == "pollinations-edit",
          str(result.get("provider")))
    check("hosted edit uses the configured model",
          result.get("model") == "google/gemini-nano-banana-3",
          str(result.get("model")))
    check("hosted edit did not run the local backend",
          len(fake_local.edit_calls) == 0)
    check("hosted edit saved a file",
          os.path.isfile(result.get("image_path", "")))
    check("hosted edit reports the returned size",
          (result.get("width"), result.get("height")) == (48, 64),
          str((result.get("width"), result.get("height"))))
    check("hosted edit posts to the edits endpoint",
          bool(calls) and calls[0][0]
          == "https://gen.pollinations.ai/v1/images/edits",
          str(calls[0][0] if calls else "no call"))
    fields = calls[0][1].get("data", {}) if calls else {}
    files = calls[0][1].get("files", {}) if calls else {}
    instruction = str(fields.get("prompt", ""))
    check("hosted edit sends the instruction",
          "make his eyes blue" in instruction, instruction[:120])
    check("hosted edit tells the model to keep the person",
          "keep the same person" in instruction.lower())
    check("hosted edit sends the model and the source upload",
          fields.get("model") == "google/gemini-nano-banana-3"
          and "image" in files,
          str((fields.get("model"), list(files))))
    check("hosted edit sends the bearer token",
          bool(calls) and calls[0][1].get("headers", {}).get(
              "Authorization") == "Bearer edit-secret")
    check("hosted edit is attached and labelled as edited",
          result.get("show_to_model") is True
          and result.get("image_kind") == "edited_image")

    class BrokenResponse:
        status_code = 402
        text = "payment required"

        def json(self):
            return {}

    class BrokenRequests:
        def post(self, url, **kwargs):
            return BrokenResponse()

    old_requests = mod.requests
    mod.requests = BrokenRequests()
    os.environ["TEST_EDIT_TOKEN"] = "edit-secret"
    try:
        fallback = p.execute("local_edit", {
            "prompt": "make his eyes blue",
            "image_b64": b64_image(),
            "seed": 5,
        })
    finally:
        mod.requests = old_requests
        if old_token is None:
            os.environ.pop("TEST_EDIT_TOKEN", None)
        else:
            os.environ["TEST_EDIT_TOKEN"] = old_token

    check("hosted edit failure falls back to the local editor",
          fallback.get("ok") is True
          and fallback.get("provider") != "pollinations-edit",
          str(fallback.get("error", "")))
    check("fallback runs the local backend",
          len(fake_local.edit_calls) == 1)
    check("fallback preserves the hosted error",
          "402" in str(fallback.get("hosted_error", "")),
          str(fallback.get("hosted_error")))
    check("fallback says the hosted editor failed",
          "hosted" in str(fallback.get("note", "")).lower())

print("--- output stays inside the workspace ---")
with tempfile.TemporaryDirectory() as tmp:
    p = ImageGenerationPlugin()
    p.base_dir = tmp
    p.set_config({"output_dir": "../../outside"})
    try:
        p._output_dir()
        escaped = True
    except ValueError:
        escaped = False
    check("path traversal is rejected", not escaped)

print()
if results:
    print("FAILED:", ", ".join(results))
    sys.exit(1)
print("ALL PASS")
