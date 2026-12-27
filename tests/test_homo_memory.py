"""Tests for HoMo Memory Optimizer's safe cleanup and web surface."""

import threading
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

import homo_memory
import sepian_web
from local_image_backend import LocalStableDiffusionBackend


class FakeImagePlugin:
    def __init__(self, backend):
        self.local_backend = backend


class FakeManager:
    def __init__(self, plugin=None):
        self.plugin = plugin

    def get_plugin(self, name):
        if name == "ImageGenerationPlugin":
            return self.plugin
        return None


class FakeApp:
    def __init__(self, plugin=None):
        self.plugin_manager = FakeManager(plugin)


class FakeBackend:
    def __init__(self, loaded=True, busy=False):
        self.loaded = loaded
        self.busy = busy
        self.unloaded = False
        self.unload_calls = 0

    def status(self):
        return {
            "loaded": self.loaded,
            "edit_loaded": False,
            "busy": self.busy,
            "mode": "generate" if self.loaded else "",
            "model": "Lykon/dreamshaper-8" if self.loaded else "",
            "device": "cuda" if self.loaded else "",
            "edit_model": "Lykon/dreamshaper-xl-1-0",
            "error": "",
        }

    def unload_if_idle(self):
        self.unload_calls += 1
        if self.busy:
            return {"ok": True, "busy": True, "unloaded": False,
                    "model": "Lykon/dreamshaper-8"}
        was_loaded = self.loaded
        self.loaded = False
        self.unloaded = True
        return {"ok": True, "busy": False, "unloaded": was_loaded,
                "model": "Lykon/dreamshaper-8"}


def _snapshot_app(plugin=None):
    return FakeApp(plugin)


class MemorySnapshotTests(unittest.TestCase):
    def test_meminfo_is_reported_in_gigabytes(self):
        raw = {
            "MemTotal": 16 * 1024 * 1024,
            "MemAvailable": 8 * 1024 * 1024,
            "MemFree": 2 * 1024 * 1024,
            "Cached": 3 * 1024 * 1024,
            "SReclaimable": 1 * 1024 * 1024,
            "Buffers": 512 * 1024,
            "SwapTotal": 4 * 1024 * 1024,
            "SwapFree": 3 * 1024 * 1024,
        }
        with patch.object(homo_memory, "_read_meminfo", return_value=raw), \
                patch.object(homo_memory, "_gpu_snapshot", return_value=[]), \
                patch.object(homo_memory, "_top_processes", return_value=[]):
            result = homo_memory.snapshot(_snapshot_app())

        self.assertTrue(result["ok"])
        self.assertEqual(result["memory"]["total_gb"], 16.0)
        self.assertEqual(result["memory"]["available_gb"], 8.0)
        self.assertEqual(result["memory"]["used_gb"], 8.0)
        self.assertEqual(result["memory"]["cached_gb"], 4.0)
        self.assertEqual(result["memory"]["percent_used"], 50.0)
        self.assertEqual(result["memory"]["swap_used_gb"], 1.0)
        self.assertEqual(result["image_model"]["available"], False)

    def test_snapshot_exposes_the_loaded_image_model(self):
        backend = FakeBackend()
        with patch.object(homo_memory, "_read_meminfo", return_value={}), \
                patch.object(homo_memory, "_gpu_snapshot", return_value=[]), \
                patch.object(homo_memory, "_top_processes", return_value=[]):
            result = homo_memory.snapshot(
                _snapshot_app(FakeImagePlugin(backend)))

        self.assertTrue(result["image_model"]["available"])
        self.assertTrue(result["image_model"]["loaded"])
        self.assertEqual(result["image_model"]["model"],
                         "Lykon/dreamshaper-8")


class MemoryOptimizeTests(unittest.TestCase):
    def test_idle_image_model_is_released(self):
        backend = FakeBackend()
        with patch.object(homo_memory, "_read_meminfo", return_value={}), \
                patch.object(homo_memory, "_gpu_snapshot", return_value=[]), \
                patch.object(homo_memory, "_top_processes", return_value=[]):
            result = homo_memory.optimize(
                _snapshot_app(FakeImagePlugin(backend)))

        self.assertTrue(result["ok"])
        self.assertEqual(backend.unload_calls, 1)
        self.assertTrue(backend.unloaded)
        action = next(item for item in result["actions"]
                      if item["id"] == "image_model")
        self.assertTrue(action["changed"])
        self.assertIn("Released the idle local model", action["detail"])
        self.assertIn("Released the idle local image model",
                      result["summary"])

    def test_running_image_job_is_not_interrupted(self):
        backend = FakeBackend(busy=True)
        with patch.object(homo_memory, "_read_meminfo", return_value={}), \
                patch.object(homo_memory, "_gpu_snapshot", return_value=[]), \
                patch.object(homo_memory, "_top_processes", return_value=[]):
            result = homo_memory.optimize(
                _snapshot_app(FakeImagePlugin(backend)))

        action = next(item for item in result["actions"]
                      if item["id"] == "image_model")
        self.assertFalse(action["changed"])
        self.assertIn("running", action["detail"])
        self.assertEqual(backend.unload_calls, 0)

    def test_missing_image_backend_is_safe(self):
        with patch.object(homo_memory, "_read_meminfo", return_value={}), \
                patch.object(homo_memory, "_gpu_snapshot", return_value=[]), \
                patch.object(homo_memory, "_top_processes", return_value=[]):
            result = homo_memory.optimize(_snapshot_app())

        action = next(item for item in result["actions"]
                      if item["id"] == "image_model")
        self.assertTrue(result["ok"])
        self.assertFalse(action["changed"])
        self.assertIn("not loaded", action["detail"])

    def test_keeping_the_model_is_optional(self):
        backend = FakeBackend()
        with patch.object(homo_memory, "_read_meminfo", return_value={}), \
                patch.object(homo_memory, "_gpu_snapshot", return_value=[]), \
                patch.object(homo_memory, "_top_processes", return_value=[]):
            result = homo_memory.optimize(
                _snapshot_app(FakeImagePlugin(backend)),
                unload_models=False)

        self.assertEqual(backend.unload_calls, 0)
        action = next(item for item in result["actions"]
                      if item["id"] == "image_model")
        self.assertIn("unloading was disabled", action["detail"])


class ImageBackendIdleTests(unittest.TestCase):
    def test_unload_if_idle_clears_a_loaded_pipeline(self):
        backend = LocalStableDiffusionBackend()
        backend._pipe = object()
        backend._loaded_mode = "generate"
        backend._model_id = "test/model"
        backend._device = "cpu"

        result = backend.unload_if_idle()

        self.assertTrue(result["ok"])
        self.assertTrue(result["unloaded"])
        self.assertFalse(result["busy"])
        self.assertIsNone(backend._pipe)
        self.assertFalse(backend.status()["loaded"])

    def test_unload_if_idle_does_not_wait_for_inference(self):
        backend = LocalStableDiffusionBackend()
        backend._pipe = object()
        backend._loaded_mode = "generate"
        backend._model_id = "test/model"
        locked = threading.Event()
        release = threading.Event()

        def hold_lock():
            with backend._lock:
                locked.set()
                release.wait(2.0)

        holder = threading.Thread(target=hold_lock)
        holder.start()
        try:
            self.assertTrue(locked.wait(1.0))
            result = backend.unload_if_idle()
            self.assertTrue(result["busy"])
            self.assertFalse(result["unloaded"])
            self.assertIsNotNone(backend._pipe)
        finally:
            release.set()
            holder.join(2.0)


class MemoryPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = sepian_web.build_app(
            FakeApp(), sepian_web.EventHub(), "memory-test-token", False)
        self.client = TestClient(TestServer(self.server))
        await self.client.start_server()
        self.headers = {"X-Sepian-Token": "memory-test-token"}

    async def asyncTearDown(self):
        await self.client.close()

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/memory")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_and_assets_load_with_a_token(self):
        response = await self.client.get("/memory?t=memory-test-token")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>HoMo Memory Optimizer</title>", text)
        self.assertIn("/static/memory.js?v=3", text)
        self.assertIn("/static/memory.css?v=1", text)
        self.assertIn("sepian_token", response.cookies)

        for path in ("/static/memory.js?v=3", "/static/memory.css?v=1",
                     "/static/memory-mark.svg"):
            asset = await self.client.get(path)
            self.assertEqual(asset.status, 200, path)
            await asset.release()

    async def test_memory_api_returns_a_snapshot(self):
        with patch.object(sepian_web.homo_memory, "snapshot",
                          return_value={"ok": True, "memory": {}}):
            response = await self.client.get(
                "/api/memory", headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["ok"])

    async def test_memory_api_requires_auth(self):
        response = await self.client.get("/api/memory")
        self.assertEqual(response.status, 401)

    async def test_optimize_api_runs_a_cleanup(self):
        expected = {"ok": True, "summary": "Cleanup finished.",
                    "actions": [], "after": {"ok": True}}
        with patch.object(sepian_web.homo_memory, "optimize",
                          return_value=expected) as optimize:
            response = await self.client.post(
                "/api/memory",
                headers=self.headers,
                json={"action": "optimize", "unload_models": True},
            )
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data["summary"], "Cleanup finished.")
        optimize.assert_called_once()
        self.assertEqual(optimize.call_args.args[1], True)

    async def test_optimize_rejects_a_cross_site_origin(self):
        response = await self.client.post(
            "/api/memory",
            headers={**self.headers, "Origin": "https://evil.example"},
            json={"action": "optimize"},
        )
        self.assertEqual(response.status, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
