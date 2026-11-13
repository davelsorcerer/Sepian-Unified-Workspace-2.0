"""Tool-call markers must survive invisible formatting characters.

The vision model emits `<\u200btool_call>` with a zero-width space after
the opening bracket. The old parser treated that as plain prose, so the
tool never ran and the empty marker was fed back into later turns.
"""

import os
import sys
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from llm_utils import parse_tool_calls
from sepian_text import (_strip_tool_calls_from_message,
                         _strip_tool_calls_from_messages)


ZW = "\u200b"


class ToolCallMarkupTests(unittest.TestCase):
    def test_zero_width_marker_is_parsed(self):
        text = (f"<{ZW}tool_call>\n"
                '{"tool": "SystemDiagnosticsPlugin", '
                '"command": "get_system_stats", "args": {}}\n'
                f"</{ZW}tool_call>")

        clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["plugin"], "SystemDiagnosticsPlugin")
        self.assertEqual(calls[0]["command"], "get_system_stats")
        self.assertEqual(clean.strip(), "")

    def test_nested_doubled_markers_are_parsed_and_deduped(self):
        # Real shape from the live log: each call is wrapped twice and the
        # model repeats all four calls. All four distinct devices must run,
        # while the duplicate pass must not execute twice.
        one = ('<tool_call> <tool_call> '
               '{"tool": "WizPlugin", "command": "set_color", '
               '"args": {"device": "WiZ light %s", "color": "red"}} '
               '</tool_call> </tool_call>')
        devices = ("041a", "7cca", "a61e", "e08d")
        body = "".join(one % dev for dev in devices)
        text = "Changing them now.\n" + body + body + "\nAll four are set."

        clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 4, calls)
        self.assertEqual([c["args"]["device"] for c in calls],
                         [f"WiZ light {dev}" for dev in devices])
        self.assertEqual(clean.strip(),
                         "Changing them now.\n\nAll four are set.")

    def test_empty_marker_is_removed_from_history(self):
        clean, removed = _strip_tool_calls_from_message(f"<{ZW}tool_call>")
        self.assertEqual(clean, "")
        self.assertEqual(removed, 1)

    def test_malformed_marker_is_removed_but_prose_survives(self):
        clean, removed = _strip_tool_calls_from_message(
            "Checking now.\n\n<tool_call>")
        self.assertEqual(clean, "Checking now.")
        self.assertEqual(removed, 1)

    def test_empty_assistant_turn_is_dropped(self):
        messages = [
            {"role": "assistant", "content": f"<{ZW}tool_call>"},
            {"role": "user", "content": "hello"},
        ]
        cleaned = _strip_tool_calls_from_messages(messages)
        self.assertEqual(cleaned, [{"role": "user", "content": "hello"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)