#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""An empty streaming response must retry non-streaming, not go silent.

Regression for Gemini turns that ended with HTTP 200, no SSE content,
and no exception. The UI logged "Chunks: 0, Reply: 0 chars" and then
discarded the turn as internal-only, so the user got no answer and no
tool call.
"""

import os
import sys
from unittest import mock

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, WS)

import sepian_llm

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=512):
        yield self.body


def run_stream(fallback_content):
    body = b'data: {"choices":[{"delta":{}}]}\n\ndata: [DONE]\n\n'
    resp = FakeResponse(body)
    fake_requests = mock.Mock()
    fake_requests.post.return_value = resp
    with mock.patch.object(sepian_llm, "REQUESTS_AVAILABLE", True), \
            mock.patch.object(sepian_llm, "requests", fake_requests), \
            mock.patch.object(
                sepian_llm, "non_streaming_request",
                return_value=(fallback_content, "")):
        return list(sepian_llm.stream_llm_response(
            "http://localhost:11434",
            "gemini-3.5-flash-lite",
            "openai",
            [{"role": "user", "content": "take a snapshot"}],
            "system",
            1,
            options={
                "max_retries": 0,
                "retry_backoff": 0,
                "stream_chunk_timeout": 30,
                "api_key": "test-key",
            },
        ))


print("Empty stream: falls back instead of silently discarding the turn")

chunks = run_stream("Recovered answer")
check(chunks == [("Recovered answer", "content")],
      "an empty stream retries non-streaming", chunks)

chunks = run_stream("")
check(len(chunks) == 1 and chunks[0][1] == "error",
      "two empty responses surface an error", chunks)
check("no content" in chunks[0][0].lower(),
      "the error explains that the model returned nothing", chunks)

if FAILURES:
    print(f"\nFAILED: {len(FAILURES)}")
    sys.exit(1)

print("\nAll empty-stream fallback checks passed.")
