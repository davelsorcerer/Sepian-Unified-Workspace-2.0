"""Text-only models must never receive image parts.

A history containing an attachment is normal (and is needed for local image
editing), but sending its bytes to a text-only provider turns every later
turn into an HTTP 400. These tests cover the request-side flattening.
"""

import json
import os
import sys
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from dream_replay import (DREAM_REFLECTION_TEXT_ONLY_SYSTEM_PROMPT,
                          generate_reflection)
from llm_utils import convert_messages_for_server
from sepian_app_llm import AppLLM
from sepian_text import is_vision_model


class ModelImageCapabilityTests(unittest.TestCase):
    def test_text_model_request_omits_images(self):
        messages = [{
            "role": "user",
            "content": "Make the sky warmer.",
            "images": ["fake-image-bytes"],
        }]
        wire = convert_messages_for_server(
            messages, "openai",
            {"enable_context_capping": False}, include_images=False)

        self.assertEqual(len(wire), 1)
        self.assertNotIn("images", wire[0])
        self.assertIsInstance(wire[0]["content"], str)
        self.assertIn("Image attachment omitted", wire[0]["content"])
        self.assertNotIn("fake-image-bytes", json.dumps(wire))

    def test_text_model_ollama_request_also_omits_images(self):
        messages = [{
            "role": "user",
            "content": "What is in this picture?",
            "images": ["fake-image-bytes"],
        }]
        wire = convert_messages_for_server(
            messages, "ollama",
            {"enable_context_capping": False}, include_images=False)

        self.assertNotIn("images", wire[0])
        self.assertIn("Image attachment omitted", wire[0]["content"])

    def test_vision_model_request_still_carries_the_image(self):
        messages = [{
            "role": "user",
            "content": "",
            "images": ["fake-image-bytes"],
        }]
        wire = convert_messages_for_server(
            messages, "openai",
            {"enable_context_capping": False}, include_images=True)

        content = wire[0]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "image_url")
        self.assertIn("fake-image-bytes", content[0]["image_url"]["url"])
        self.assertNotIn("images", wire[0])

    def test_existing_image_parts_are_removed_for_text_models(self):
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "Describe it"},
                {"type": "image_url",
                 "image_url": {"url": "data:image/jpeg;base64,abc"}},
            ],
        }]
        wire = convert_messages_for_server(
            messages, "openai",
            {"enable_context_capping": False}, include_images=False)

        content = wire[0]["content"]
        self.assertIsInstance(content, list)
        self.assertFalse(any(part.get("type") == "image_url"
                             for part in content if isinstance(part, dict)))
        self.assertTrue(any("Image attachment omitted" in part.get("text", "")
                            for part in content if isinstance(part, dict)))

    def test_capability_detection_and_override(self):
        app = AppLLM()
        app.cfg = {}
        app.model_name = "nvidia/nemotron-3.5-lightning-30b-a3b"
        self.assertFalse(app._model_accepts_images())

        app.model_name = "google/gemini-3.5-flash-lite"
        self.assertTrue(app._model_accepts_images())
        self.assertTrue(is_vision_model("gemma4:cloud"))

        app.model_name = "nvidia/nemotron-3.5-super-vl-120b-a12b"
        self.assertTrue(app._model_accepts_images())

        app.model_name = "custom/text-model"
        app.cfg = {"supports_vision": True}
        self.assertTrue(app._model_accepts_images())
        app.cfg = {"supports_vision": "false"}
        self.assertFalse(app._model_accepts_images())

        app.model_name = "nvidia/nemotron-3.5-super-vl-120b-a12b"
        app.cfg = {"send_images_to_model": False}
        self.assertFalse(app._model_accepts_images())
        app.cfg = {"send_images_to_model": "false"}
        self.assertFalse(app._model_accepts_images())
        app.cfg = {"send_images_to_model": True}
        self.assertTrue(app._model_accepts_images())

    def test_dream_reflection_does_not_encode_or_send_an_image_to_text_model(self):
        class DreamApp:
            server_url = "https://integrate.api.nvidia.com/v1"
            model_name = "nvidia/nemotron-3.5-lightning-30b-a3b"
            server_type = "openai"
            cfg = {
                "enable_context_capping": False,
                "dream_reflection_temperature": 0.7,
            }

        captured = {}

        def fake_stream(url, model, server_type, messages, system, timeout,
                        cancel, options):
            captured.update({"messages": messages, "system": system})
            yield "The garden feels like a held breath.", "content"

        # The missing path would fail image encoding. The text-only path must
        # not need to read or encode an image at all.
        reflection = generate_reflection(
            DreamApp(), "A table under a garden moon.",
            "/nonexistent/dream.jpg", stream=fake_stream)

        self.assertIn("garden", reflection)
        self.assertNotIn("image_url", json.dumps(captured["messages"]))
        self.assertNotIn("images", json.dumps(captured["messages"]))
        self.assertEqual(captured["system"],
                         DREAM_REFLECTION_TEXT_ONLY_SYSTEM_PROMPT)

    def test_tool_image_is_not_attached_to_a_text_model(self):
        app = AppLLM()
        app.cfg = {}
        app.model_name = "nvidia/nemotron-3.5-lightning-30b-a3b"
        result = {
            "show_to_model": True,
            "image_path": "/tmp/does-not-exist.jpg",
            "image_kind": "generated_image",
        }
        self.assertIsNone(app._tool_vision_image(result))


if __name__ == "__main__":
    unittest.main(verbosity=2)
