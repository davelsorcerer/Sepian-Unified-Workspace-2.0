"""Adam's private notes must be visible in text and absent from speech."""

import unittest

from prompts import build_system_prompt
from sepian_text import InternalStreamSplitter, split_internal_blocks


class InternalOutputTest(unittest.TestCase):
    def test_internal_note_is_removed_from_public_reply(self):
        public, notes = split_internal_blocks(
            "I'll answer that. <internal>That wasn't addressed to me.</internal>"
        )
        self.assertEqual(public, "I'll answer that.")
        self.assertEqual(notes, ["That wasn't addressed to me."])

    def test_unclosed_internal_note_stays_private(self):
        public, notes = split_internal_blocks(
            "Here is the answer. <internal>I should wait for David."
        )
        self.assertEqual(public, "Here is the answer.")
        self.assertEqual(notes, ["I should wait for David."])

    def test_internal_only_reply_has_no_public_text(self):
        public, notes = split_internal_blocks(
            "<internal>He was talking to Alex, not me.</internal>"
        )
        self.assertEqual(public, "")
        self.assertEqual(notes, ["He was talking to Alex, not me."])

    def test_stream_splitter_handles_a_tag_split_across_chunks(self):
        splitter = InternalStreamSplitter()
        events = []
        for chunk in ("Hello <inter", "nal>private note</internal",
                      "> friend"):
            events.extend(splitter.feed(chunk))
        events.extend(splitter.flush())
        public = "".join(piece for kind, piece in events if kind == "content")
        private = "".join(piece for kind, piece in events if kind == "internal")
        self.assertEqual(public, "Hello  friend")
        self.assertEqual(private, "private note")

    def test_stream_splitter_flushes_unclosed_note_as_internal(self):
        splitter = InternalStreamSplitter()
        events = splitter.feed("Public.<internal>still thinking")
        events.extend(splitter.flush())
        self.assertEqual(events, [
            ("content", "Public."),
            ("internal", "still thinking"),
        ])

    def test_system_prompt_teaches_the_channel_and_its_limit(self):
        prompt = build_system_prompt({}, [])
        self.assertIn("INTERNAL OUTPUT (NOT SPOKEN)", prompt)
        self.assertIn("<internal>...</internal>", prompt)
        self.assertIn("never sent to text-to-speech", prompt)
        self.assertIn("Never put tool calls inside", prompt)


if __name__ == "__main__":
    unittest.main()
