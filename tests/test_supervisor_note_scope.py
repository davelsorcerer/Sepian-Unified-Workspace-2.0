#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression: a Supervisor whisper must not become a permanent rule."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sepian_app_llm import AppLLM


class SupervisorNoteScopeTest(unittest.TestCase):
    def test_user_turn_drops_stale_supervisor_directive(self):
        app = object.__new__(AppLLM)
        app.messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi"},
            {"role": "system",
             "content": "[supervisor] Respond with 'APP_OK'."},
            {"role": "assistant", "content": "APP_OK"},
            {"role": "system",
             "content": "[supervisor-turn] You are speaking first."},
            {"role": "system", "content": "[system note] keep this"},
        ]
        app._last_logged_index = 5
        app._supervisor_turn = True

        app._begin_user_turn()

        contents = [m.get("content") for m in app.messages]
        self.assertNotIn("[supervisor] Respond with 'APP_OK'.", contents)
        self.assertNotIn(
            "[supervisor-turn] You are speaking first.", contents)
        self.assertIn("[system note] keep this", contents)
        self.assertFalse(app._supervisor_turn)
        self.assertEqual(app._last_logged_index, 4)

    def test_late_whisper_is_dropped_for_a_non_supervisor_query(self):
        app = object.__new__(AppLLM)
        app.messages = [
            {"role": "user", "content": "What day is it?"},
            {"role": "system",
             "content": "[supervisor] Respond with 'APP_OK'."},
        ]
        app._last_logged_index = 2
        app._supervisor_turn = False

        dropped = app._discard_supervisor_notes_for_user_turn()

        self.assertEqual(dropped, 1)
        self.assertEqual(app.messages,
                         [{"role": "user", "content": "What day is it?"}])

    def test_unprompted_turn_keeps_its_supervisor_context(self):
        app = object.__new__(AppLLM)
        app.messages = [
            {"role": "system", "content": "[supervisor] Check the build."},
        ]
        app._last_logged_index = 0
        app._supervisor_turn = True

        dropped = app._discard_supervisor_notes_for_user_turn()

        self.assertEqual(dropped, 0)
        self.assertEqual(len(app.messages), 1)


if __name__ == "__main__":
    unittest.main()
