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


class CallDialectTests(unittest.TestCase):
    """The `<|open|>call tool=...` dialect Nemotron writes instead of JSON.

    Live failure it fixes: Adam read files, emitted this shape, the parser
    dropped it, the app answered "call was incomplete", and he re-read and
    retried in the same dialect until the conversation was nothing but
    reads and retries.
    """

    def test_special_token_call_is_parsed(self):
        text = ('<|open|>call tool="SelfDevPlugin" command="read_file" '
                'args={"path": "/tmp/x.py"}<|close|>')

        clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["plugin"], "SelfDevPlugin")
        self.assertEqual(calls[0]["command"], "read_file")
        self.assertEqual(calls[0]["args"], {"path": "/tmp/x.py"})
        self.assertEqual(clean.strip(), "")

    def test_call_without_markers_keeps_the_prose(self):
        text = ('Let me look at that file. '
                'call tool=SelfDevPlugin command=list_files args={"path": "/x"}')

        clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["command"], "list_files")
        self.assertIn("Let me look at that file.", clean)
        self.assertNotIn("call tool", clean)

    def test_comma_separated_attributes(self):
        text = ('call tool="SelfDevPlugin", command="search_code", '
                'args={"query": "plugin", "path": "/x"}')

        _clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["args"]["query"], "plugin")

    def test_incomplete_args_are_not_a_call(self):
        text = 'call tool="SelfDevPlugin" command="read_file" args={"path": '

        clean, calls = parse_tool_calls(text)

        self.assertEqual(calls, [])
        self.assertIn("call tool", clean)

    def test_xml_function_blocks_parse_two_calls(self):
        # Exactly what a live turn produced: two blocks, no JSON anywhere.
        text = (
            "Good - let me read those.\n\n"
            "<function=SelfDevPlugin.read_file>\n"
            "<parameter=path>\n/a/plugin_manager.py\n</parameter>\n"
            "</function>\n\n"
            "<function=SelfDevPlugin.read_file>\n"
            "<parameter=path>\n/b/sepian_text.py\n</parameter>\n"
            "</function>")

        clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 2, calls)
        self.assertEqual(calls[0]["plugin"], "SelfDevPlugin")
        self.assertEqual(calls[0]["command"], "read_file")
        self.assertEqual(calls[0]["args"], {"path": "/a/plugin_manager.py"})
        self.assertEqual(calls[1]["args"], {"path": "/b/sepian_text.py"})
        self.assertIn("Good - let me read those.", clean)
        self.assertNotIn("<function", clean)

    def test_xml_function_without_plugin_and_scalars(self):
        text = ("<function=list_files>\n<parameter=path>/tmp</parameter>\n"
                "<parameter=hidden>false</parameter>\n</function>")

        _clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["plugin"], "")
        self.assertEqual(calls[0]["command"], "list_files")
        self.assertEqual(calls[0]["args"]["hidden"], False)

    def test_unclosed_empty_function_block_is_left_alone(self):
        text = "<function=something> and then ordinary prose continues."

        clean, calls = parse_tool_calls(text)

        self.assertEqual(calls, [])
        self.assertIn("ordinary prose continues", clean)

    def test_dialect_inside_a_tool_call_tag_is_parsed(self):
        # The live shape: a literal <tool_call> wrapper around the text
        # dialect. Scanning after wrapper removal dropped the call and
        # sent the turn into the incomplete-call retry loop.
        text = ('Let me look at the main app. <tool_call> <|open|>call '
                'tool="SelfDevPlugin" command="read_file" '
                'args={"path": "/x/main.py"}')

        clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0]["args"]["path"], "/x/main.py")
        self.assertIn("Let me look at the main app.", clean)
        self.assertNotIn("call tool", clean)

    def test_special_token_debris_is_removed(self):
        text = ('<|open|>call tool="SelfDevPlugin" command="read_file" '
                'args={"path": "/x"}<|close|>argument<|sep|><|close|>call'
                '<|sep|><|close|>tools<|sep|><|close|>message<|sep|>')

        clean, calls = parse_tool_calls(text)

        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(clean.strip(), "")

    def test_history_strip_removes_dialect_calls(self):
        from sepian_text import _strip_tool_calls_from_message

        text = ('Sure. call tool="SelfDevPlugin" command="read_file" '
                'args={"path": "/x"}')

        clean, removed = _strip_tool_calls_from_message(text)

        self.assertGreaterEqual(removed, 1)
        self.assertEqual(clean, "Sure.")

    def test_the_same_call_twice_runs_once(self):
        call = ('call tool="SelfDevPlugin" command="read_file" '
                'args={"path": "/tmp/x.py"}')

        _clean, calls = parse_tool_calls(f"{call}\n{call}")

        self.assertEqual(len(calls), 1, calls)


if __name__ == "__main__":
    unittest.main(verbosity=2)