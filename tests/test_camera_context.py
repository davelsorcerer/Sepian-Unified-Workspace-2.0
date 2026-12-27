"""Background camera context tests: evaluation, pacing and prompt injection.

Run with ./venv/bin/python tests/test_camera_context.py
"""

import os
import sys
import threading
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from camera_context import (CameraContext, build_context_note,  # noqa: E402
                            format_age, match_watch_item, parse_watch_items)
from sepian_app_llm import AppLLM  # noqa: E402
from sepian_app_voice import AppVoice  # noqa: E402


class FakeCameraPlugin:
    def __init__(self):
        self.enabled = True
        self._suspended = False
        self._suspended_reason = ""
        self.calls = []
        self.resumed = 0
        self.result = {"ok": True, "description": "A person sits at a desk."}

    def execute(self, command, args):
        self.calls.append((command, dict(args or {})))
        if self._suspended:
            return {"ok": False, "suspended": True, "error": "camera off"}
        return dict(self.result)

    def resume(self):
        self.resumed += 1
        self._suspended = False
        self._suspended_reason = ""
        return {"ok": True}


class FakePluginManager:
    def __init__(self, plugin):
        self.plugin = plugin

    def get_plugin(self, name):
        if name == "CameraVisionPlugin":
            return self.plugin
        return None


class FakeApp:
    def __init__(self, plugin, cfg=None):
        self.plugin_manager = FakePluginManager(plugin)
        self.cfg = {
            "camera_context_enabled": True,
            "camera_context_interval_s": 20,
            "camera_context_history": 3,
            "camera_context_max_chars": 600,
        }
        if cfg:
            self.cfg.update(cfg)
        self._shutting_down = False
        self._generation_active = False
        self.events = []

    @property
    def generation_active(self):
        return self._generation_active

    def camera_event(self, whisper):
        self.events.append(whisper)


class FakeVoice:
    WAKE_LOOP = "WAKE_LOOP"

    def __init__(self, mode="WAKE_LOOP"):
        self.mode = mode
        self._tts_active = threading.Event()

    def get_mode(self):
        return self.mode


class CameraContextTests(unittest.TestCase):
    def test_format_age(self):
        self.assertEqual(format_age(0), "0s")
        self.assertEqual(format_age(42), "42s")
        self.assertEqual(format_age(180), "3m")
        self.assertEqual(format_age(7200), "2h")

    def test_evaluate_loads_a_camera_view_block(self):
        plugin = FakeCameraPlugin()
        app = FakeApp(plugin)
        clock = [1000.0]
        watcher = CameraContext(app, clock=lambda: clock[0])

        self.assertEqual(watcher.context_note(), "")
        self.assertEqual(watcher.evaluate(), "A person sits at a desk.")
        self.assertEqual(plugin.calls[0][0], "describe_camera")
        self.assertIn("camera sees", plugin.calls[0][1]["prompt"])

        note = watcher.context_note()
        self.assertIn("CAMERA VIEW", note)
        self.assertIn("local vision model", note)
        self.assertIn("A person sits at a desk.", note)
        self.assertIn("0s ago", note)

        clock[0] += 65
        self.assertIn("1m ago", watcher.context_note())

    def test_generation_pauses_evaluation(self):
        plugin = FakeCameraPlugin()
        app = FakeApp(plugin)
        watcher = CameraContext(app, clock=lambda: 1000.0)
        app._generation_active = True
        self.assertEqual(watcher._tick(), "image generation is running")
        self.assertEqual(plugin.calls, [])
        self.assertEqual(watcher.context_note(), "")

    def test_image_generation_suspend_resumes_after_generation(self):
        plugin = FakeCameraPlugin()
        plugin._suspended = True
        plugin._suspended_reason = "image generation"
        app = FakeApp(plugin)
        watcher = CameraContext(app, clock=lambda: 1000.0)

        self.assertEqual(watcher._tick(), "")
        self.assertEqual(plugin.resumed, 1)
        self.assertEqual(len(plugin.calls), 1)

        plugin._suspended = True
        plugin._suspended_reason = "image generation"
        app._generation_active = True
        self.assertEqual(watcher._tick(), "image generation is running")
        self.assertEqual(plugin.resumed, 1)

    def test_other_suspends_are_left_alone(self):
        plugin = FakeCameraPlugin()
        plugin._suspended = True
        plugin._suspended_reason = "unknown person enrollment"
        app = FakeApp(plugin)
        watcher = CameraContext(app, clock=lambda: 1000.0)
        self.assertEqual(watcher._tick(), "camera is suspended")
        self.assertEqual(plugin.resumed, 0)
        self.assertEqual(plugin.calls, [])

    def test_disabled_and_missing_camera_do_not_evaluate(self):
        plugin = FakeCameraPlugin()
        app = FakeApp(plugin, {"camera_context_enabled": False})
        watcher = CameraContext(app, clock=lambda: 1000.0)
        self.assertEqual(watcher._tick(), "disabled")
        self.assertEqual(plugin.calls, [])

        plugin.enabled = False
        app.cfg["camera_context_enabled"] = True
        self.assertEqual(watcher._tick(), "camera plugin is disabled")
        self.assertEqual(plugin.calls, [])

        app.plugin_manager.plugin = None
        self.assertEqual(watcher._tick(), "camera plugin is not loaded")

    def test_same_view_updates_age_and_history_is_capped(self):
        plugin = FakeCameraPlugin()
        app = FakeApp(plugin)
        clock = [1000.0]
        watcher = CameraContext(app, clock=lambda: clock[0])

        plugin.result = {"ok": True, "description": "one"}
        watcher.evaluate()
        clock[0] += 20
        watcher.evaluate()  # same scene: replace the timestamp, no new row
        self.assertEqual(len(watcher.recent()), 1)
        self.assertEqual(watcher.recent()[0]["ts"], 1020.0)

        for text in ("two", "three", "four"):
            plugin.result = {"ok": True, "description": text}
            clock[0] += 20
            watcher.evaluate()
        self.assertEqual([r["text"] for r in watcher.recent()],
                         ["two", "three", "four"])
        note = watcher.context_note()
        self.assertIn("four", note)
        self.assertIn("Earlier camera views:", note)
        self.assertNotIn("one", note)

    def test_long_description_is_truncated(self):
        plugin = FakeCameraPlugin()
        plugin.result = {"ok": True, "description": "x" * 900}
        app = FakeApp(plugin, {"camera_context_max_chars": 120})
        watcher = CameraContext(app, clock=lambda: 1000.0)
        watcher.evaluate()
        self.assertLessEqual(len(watcher.recent()[0]["text"]), 120)

    def test_failed_evaluation_is_not_recorded(self):
        plugin = FakeCameraPlugin()
        plugin.result = {"ok": False, "error": "Failed to capture frame"}
        app = FakeApp(plugin)
        watcher = CameraContext(app, clock=lambda: 1000.0)
        self.assertIsNone(watcher.evaluate())
        self.assertEqual(watcher.context_note(), "")

    def test_failed_evaluation_backs_off_and_recovers(self):
        plugin = FakeCameraPlugin()
        plugin.result = {"ok": False, "error": "Request timeout"}
        app = FakeApp(plugin)
        clock = [1000.0]
        watcher = CameraContext(app, clock=lambda: clock[0])

        self.assertIsNone(watcher.evaluate())
        self.assertEqual(len(plugin.calls), 1)
        self.assertEqual(watcher._next_wait(""), 40.0)

        # Inside the backoff window no new camera call is made.
        clock[0] += 39
        self.assertEqual(watcher._tick(), "")
        self.assertEqual(len(plugin.calls), 1)

        clock[0] += 1
        self.assertEqual(watcher._tick(), "")
        self.assertEqual(len(plugin.calls), 2)
        self.assertEqual(watcher._next_wait(""), 80.0)

        plugin.result = {"ok": True, "description": "A quiet room."}
        clock[0] += 80
        self.assertEqual(watcher._tick(), "")
        self.assertEqual(len(plugin.calls), 3)
        self.assertEqual(watcher._failures, 0)
        self.assertIn("A quiet room.", watcher.context_note())

    def test_conversation_and_awake_voice_pause_evaluation(self):
        plugin = FakeCameraPlugin()
        app = FakeApp(plugin)
        watcher = CameraContext(app, clock=lambda: 1000.0)

        app._turn_active = True
        self.assertEqual(watcher._tick(), "a conversation turn is running")
        self.assertEqual(plugin.calls, [])
        app._turn_active = False

        app.voice = FakeVoice(mode="ACTIVE_LISTEN")
        self.assertEqual(watcher._tick(), "the user is awake or talking")
        self.assertEqual(plugin.calls, [])

        app.voice.mode = "WAKE_LOOP"
        app.voice._tts_active.set()
        self.assertEqual(watcher._tick(), "Adam is speaking")
        self.assertEqual(plugin.calls, [])

        app.voice._tts_active.clear()
        self.assertEqual(watcher._tick(), "")
        self.assertEqual(len(plugin.calls), 1)

    def test_answering_model_reads_the_camera_context(self):
        plugin = FakeCameraPlugin()
        app = FakeApp(plugin)
        watcher = CameraContext(app, clock=lambda: 1000.0)
        watcher.evaluate()

        llm = object.__new__(AppLLM)
        llm.camera_context = watcher
        note = llm._camera_view_note()
        self.assertIn("CAMERA VIEW", note)
        self.assertIn("A person sits at a desk.", note)

        llm.camera_context = None
        self.assertEqual(llm._camera_view_note(), "")

    def test_note_is_empty_without_observations(self):
        self.assertEqual(build_context_note([], 1000.0), "")
        self.assertEqual(build_context_note([{"ts": 1.0, "text": "  "}],
                                            1000.0), "")

    def test_watch_list_parsing_and_matching(self):
        items = parse_watch_items([
            "fire, smoke, flames",
            "  ",
            "fallen | collapsed, on the floor",
        ])
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0][1], ["fire", "smoke", "flames"])
        self.assertEqual(match_watch_item("Smoke is rising in the kitchen.",
                                         items), "fire, smoke, flames")
        self.assertEqual(match_watch_item("A man is lying on the floor.",
                                         items),
                         "fallen | collapsed, on the floor")
        # Word boundaries: "fireplace" is not "fire".
        self.assertEqual(match_watch_item("A brick fireplace is visible.",
                                         items), "")
        # A negated mention is not a sighting.
        self.assertEqual(match_watch_item("There is no smoke or fire.",
                                         items), "")
        self.assertEqual(parse_watch_items("fire, smoke\ncat"),
                         [("fire, smoke", ["fire", "smoke"]),
                          ("cat", ["cat"])])

    def test_new_person_starts_a_who_is_around_turn(self):
        plugin = FakeCameraPlugin()
        plugin.result = {"ok": True,
                         "description": "A person sits at a desk."}
        app = FakeApp(plugin, {"camera_watch_items": []})
        clock = [1000.0]
        watcher = CameraContext(app, clock=lambda: clock[0])

        watcher.evaluate()
        self.assertEqual(len(app.events), 1)
        self.assertIn("anyone around", app.events[0])
        self.assertIn("find out who it is", app.events[0])
        self.assertIn("Do not call camera tools", app.events[0])
        self.assertNotIn("watching the camera for", app.events[0])
        self.assertNotIn("bed, pillow", app.events[0])

        # The same person still in view does not start another turn, and a
        # pillow alone is not a person.
        clock[0] += 200
        plugin.result = {"ok": True,
                         "description": "A man sits at a desk with a pillow."}
        watcher.evaluate()
        self.assertEqual(len(app.events), 1)
        plugin.result = {"ok": True, "description": "A bed and a pillow."}
        watcher.evaluate()
        self.assertEqual(len(app.events), 1)

        # A new person after the view showed nobody starts a new turn.
        clock[0] += 200
        plugin.result = {"ok": True,
                         "description": "A woman stands at the door."}
        watcher.evaluate()
        self.assertEqual(len(app.events), 2)

    def test_watched_thing_starts_a_reaction(self):
        plugin = FakeCameraPlugin()
        plugin.result = {"ok": True,
                         "description": "Smoke is rising from the kitchen."}
        app = FakeApp(plugin, {"camera_watch_items":
                               ["fire, smoke, flames"]})
        clock = [1000.0]
        watcher = CameraContext(app, clock=lambda: clock[0])

        watcher.evaluate()
        self.assertEqual(len(app.events), 1)
        self.assertIn("fire, smoke, flames", app.events[0])
        self.assertIn("Smoke is rising", app.events[0])
        self.assertIn("Do not call camera tools", app.events[0])

        # Still inside the cooldown: no second reaction.
        clock[0] += 30
        watcher.evaluate()
        self.assertEqual(len(app.events), 1)

        # Past the cooldown, but the same item is in its repeat window.
        clock[0] += 200
        watcher.evaluate()
        self.assertEqual(len(app.events), 1)

        # A different watched item can react once the cooldown passed.
        plugin.result = {"ok": True,
                         "description": "A package sits at the front door."}
        app.cfg["camera_watch_items"] = ["fire, smoke", "package, parcel"]
        watcher.evaluate()
        self.assertEqual(len(app.events), 2)
        self.assertIn("package, parcel", app.events[1])

    def test_reaction_can_be_disabled_or_no_match(self):
        plugin = FakeCameraPlugin()
        plugin.result = {"ok": True, "description": "Smoke fills the room."}
        app = FakeApp(plugin, {"camera_watch_items": ["smoke"],
                               "camera_react_enabled": False})
        watcher = CameraContext(app, clock=lambda: 1000.0)
        watcher.evaluate()
        self.assertEqual(app.events, [])

        app.cfg["camera_react_enabled"] = True
        plugin.result = {"ok": True, "description": "A quiet room."}
        watcher.evaluate()
        self.assertEqual(app.events, [])

    def test_camera_event_turn_adds_note_and_trigger(self):
        llm = object.__new__(AppLLM)
        llm._shutting_down = False
        llm._turn_active = False
        llm._supervisor_turn = False
        llm._conversation_decision = None
        llm._last_logged_index = 0
        llm.messages = [{"role": "user", "content": "Hello"},
                        {"role": "system",
                         "content": "[supervisor] old background note"}]
        shown = []
        queries = []
        llm._display = lambda *args, **kwargs: shown.append(args)
        llm._query_llm = lambda: queries.append(True)

        llm._camera_event_on_ui("You are watching the camera for: smoke. "
                                "It was just seen: Smoke in the kitchen.")

        self.assertTrue(queries)
        self.assertTrue(llm._supervisor_turn)
        self.assertEqual(shown[0][0], "Camera")
        contents = [m["content"] for m in llm.messages]
        self.assertFalse(any(c.startswith("[supervisor]") for c in contents))
        self.assertTrue(any(c.startswith("[camera] You are watching")
                            for c in contents))
        self.assertTrue(any(c.startswith("[camera-turn]")
                            for c in contents))

        # The one-turn trigger is removed; the sighting note stays.
        llm._drop_supervisor_turn_notes()
        contents = [m["content"] for m in llm.messages]
        self.assertFalse(any(c.startswith("[camera-turn]")
                             for c in contents))
        self.assertTrue(any(c.startswith("[camera]") for c in contents))

    def test_camera_event_claims_chat_before_note(self):
        llm = object.__new__(AppLLM)
        llm._shutting_down = False
        llm._turn_active = False
        llm._supervisor_turn = False
        llm._conversation_decision = None
        llm._last_logged_index = 0
        llm.messages = []
        calls = []
        llm._claim_background_chat = lambda: calls.append("claim")
        llm._display = lambda *args, **kwargs: None
        llm._query_llm = lambda: calls.append("query")

        llm._camera_event_on_ui("You are watching the camera for: smoke.")
        self.assertEqual(calls, ["claim", "query"])
        self.assertTrue(llm.messages[0]["content"].startswith("[camera]"))

    def test_camera_event_while_busy_leaves_only_a_note(self):
        llm = object.__new__(AppLLM)
        llm._shutting_down = False
        llm._turn_active = True
        llm._supervisor_turn = False
        llm.messages = []
        llm._last_logged_index = 0
        shown = []
        llm._display = lambda *args, **kwargs: shown.append(args)
        llm._query_llm = lambda: self.fail("must not start a turn while busy")
        llm._claim_background_chat = lambda: self.fail(
            "must not claim a chat while busy")

        llm._camera_event_on_ui("You are watching the camera for: smoke.")
        self.assertEqual(len(shown), 1)
        self.assertTrue(llm.messages[0]["content"].startswith("[camera]"))
        self.assertFalse(any(m["content"].startswith("[camera-turn]")
                             for m in llm.messages))

    def test_camera_event_left_as_note_while_user_is_awake(self):
        llm = object.__new__(AppLLM)
        llm._shutting_down = False
        llm._turn_active = False
        llm._supervisor_turn = False
        llm._pending_voice_prompt = None
        llm.messages = []
        llm._last_logged_index = 0
        llm.voice = FakeVoice(mode="ACTIVE_LISTEN")
        llm._display = lambda *args, **kwargs: None
        llm._query_llm = lambda: self.fail(
            "must not start a silent check while the user is talking")
        llm._claim_background_chat = lambda: self.fail(
            "must not claim a chat while the user is talking")

        llm._camera_event_on_ui("Camera check (silent): someone is here.")
        self.assertTrue(llm.messages[0]["content"].startswith("[camera]"))
        self.assertFalse(any(m["content"].startswith("[camera-turn]")
                             for m in llm.messages))
        self.assertFalse(llm._supervisor_turn)

        # Adam speaking aloud also keeps a camera check out of the way.
        llm.messages = []
        llm.voice = FakeVoice(mode="WAKE_LOOP")
        llm.voice._tts_active.set()
        llm._camera_event_on_ui("Camera check (silent): someone is here.")
        self.assertTrue(llm.messages[0]["content"].startswith("[camera]"))
        self.assertFalse(any(m["content"].startswith("[camera-turn]")
                             for m in llm.messages))

    def test_spoken_prompt_cancels_camera_silent_turn(self):
        app = object.__new__(AppVoice)
        app.voice = None
        app._turn_active = True
        app._camera_silent_turn = True
        app._subconscious_turn = False
        app.cancel_event = threading.Event()
        app._pending_voice_prompt = None

        app._on_command("Adam, what time is it?", {"name": "David"},
                        direct=True)
        self.assertTrue(app.cancel_event.is_set())
        pending = app._pending_voice_prompt
        self.assertIsNotNone(pending)
        self.assertEqual(pending[0], "Adam, what time is it?")
        self.assertEqual(pending[1], {"name": "David"})
        self.assertTrue(pending[2])

    def test_wake_word_cancels_camera_silent_turn(self):
        app = object.__new__(AppVoice)
        app.cfg = {"wake_mode": "command"}
        app._turn_active = True
        app._camera_silent_turn = True
        app._subconscious_turn = False
        app.cancel_event = threading.Event()
        app._display = lambda *args, **kwargs: None
        app._set_status = lambda *args, **kwargs: None
        app._set_head_state = lambda *args, **kwargs: None

        app._on_wake("Adam")
        self.assertTrue(app.cancel_event.is_set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
