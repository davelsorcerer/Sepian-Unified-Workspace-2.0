import re
import json

def _trim_leading_non_user(messages):
    """Drop leading assistant/tool messages so the first message sent to
    the model is a user or system message.

    Some Ollama cloud models (notably Nemotron and the M3 cloud endpoint)
    refuse to evaluate a conversation that starts with role=assistant or
    role=tool and return done=load with empty content. Chat histories
    loaded from disk frequently begin with an assistant turn (the model's
    first reply), which triggers this. Strip those leading entries.

    Only the leading run is removed — once we hit a user/system message,
    we keep everything from there on (assistant+tool after a user are fine).
    """
    if not messages:
        return messages
    drop = 0
    for m in messages:
        role = (m.get("role") or "").lower()
        if role in ("user", "system"):
            break
        drop += 1
    if drop == 0:
        return messages
    if drop == len(messages):
        # Nothing usable left — let caller decide how to handle.
        return messages
    print(
        f"[LLM] Trimmed {drop} leading non-user message(s) from history "
        f"({[m.get('role','?') for m in messages[:drop]]}) to avoid "
        f"cloud-model done=load rejection.",
        flush=True,
    )
    return messages[drop:]


def _cap_context_window(messages, max_messages=None, max_chars=None):
    """Bound the conversation sent to the LLM to the most-recent entries.

    Long histories grow past the model's context window and start getting
    truncated by the server (or rejected with done=load when a cloud
    endpoint can't fit the prompt at all). We bound the slice we send in
    two passes:

      1. Keep at most `max_messages` entries from the tail.
      2. If the resulting slice still exceeds `max_chars`, walk back from
         the head of the slice and drop oldest entries until under budget.

    The input list is NOT mutated; we return a new list. The full history
    stays in self.messages and on disk so the user can scroll back through
    old turns — we only shrink what's sent over the wire.

    After capping, we re-run _trim_leading_non_user so the first surviving
    message is still a user/system (a chat that ends in many tool calls
    could otherwise become assistant-led after capping).
    """
    if not messages:
        return messages

    # Make a working copy so we never mutate the caller's list (the doc
    # above promises this). Slicing below produces a new list already,
    # but in case Pass 1 is skipped (no count cap), we still need our own
    # list to safely pop in Pass 2.
    capped = list(messages)
    n_dropped = 0

    # Pass 1: bound by message count
    if max_messages and max_messages > 0 and len(capped) > max_messages:
        n_dropped = len(capped) - max_messages
        capped = capped[n_dropped:]

    # Pass 2: bound by character count
    if max_chars and max_chars > 0:
        current_chars = sum(len(m.get("content", "")) if isinstance(m.get("content"), str) else 0 for m in capped)
        while current_chars > max_chars and capped:
            dropped_m = capped.pop(0)
            current_chars -= len(dropped_m.get("content", "")) if isinstance(dropped_m.get("content"), str) else 0
            n_dropped += 1

    if n_dropped:
        print(f"[LLM] Capped history: dropped {n_dropped} oldest message(s).", flush=True)

    return _trim_leading_non_user(capped)


def _truncate_tool_result_content(messages, max_chars=10000):
    """Truncate long tool results to prevent context overflow.

    Iterates through messages; if a message has role='tool' and content
    exceeds max_chars, it is truncated with an ellipsis.
    """
    out = []
    total_orig = 0
    total_new = 0
    truncated_count = 0

    for m in messages:
        orig_content = m.get("content", "")
        if m.get("role") == "tool" and isinstance(orig_content, str) and len(orig_content) > max_chars:
            total_orig += len(orig_content)
            new_content = orig_content[:max_chars] + "... [truncated]"
            total_new += len(new_content)
            truncated_count += 1
            new_m = dict(m)
            new_m["content"] = new_content
            out.append(new_m)
        else:
            total_new += len(orig_content) if isinstance(orig_content, str) else 0
            out.append(m)
    
    if truncated_count:
        print(
            f"[LLM] Truncated {truncated_count} tool result(s) for persistence: "
            f"{total_orig} -> {total_new} chars "
            f"({100.0 * (1 - total_new / max(total_orig, 1)):.0f}% smaller).",
            flush=True,
        )
    return out


def _truncate_messages_for_persistence(messages, max_chars=10000):
    """Wrapper for _truncate_tool_result_content to maintain naming consistency.
    """
    return _truncate_tool_result_content(messages, max_chars)


def convert_messages_for_server(messages, server_type, cap_config=None):
    """Convert internal message format to server-specific format. Handles images.

    `cap_config` is an optional dict with keys:
      - enable_context_capping (bool): default True
      - max_history_messages (int):   keep this many recent entries
      - max_history_chars (int):      walk back further if total chars exceed this
    """
    messages = _trim_leading_non_user(messages)

    if cap_config is None:
        cap_config = {}
    if cap_config.get("enable_context_capping", True):
        messages = _cap_context_window(
            messages,
            max_messages=cap_config.get("max_history_messages", 24),
            max_chars=cap_config.get("max_history_chars", 50_000),
        )

    if server_type == "ollama":
        return messages
    out = []
    for msg in messages:
        new_msg = dict(msg)
        images = msg.get("images")
        if msg.get("role") == "user" and images:
            content = msg.get("content", "")
            new_content = []
            if content:
                new_content.append({"type": "text", "text": content})
            for img_b64 in images:
                new_content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"},
                })
            new_msg["content"] = new_content
            new_msg.pop("images", None)
        out.append(new_msg)
    return out

# --- Tool Parsing Logic ---

TOOL_CALL_RE = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)

def _looks_like_tool_call_obj(obj):
    """Check if a JSON object has the structure of a tool call."""
    if not isinstance(obj, dict):
        return False
    # Check for canonical keys
    if "tool" in obj and "command" in obj:
        return True
    # Check for OpenAI/Nemotron style
    if "name" in obj and "args" in obj:
        return True
    # Check for bare command with args
    if "command" in obj and ("args" in obj or "arguments" in obj):
        return True
    return False

def _obj_to_call(obj):
    """Normalize various tool call JSON schemas into {plugin, command, args}."""
    # Schema 1: Canonical {"tool": "...", "command": "...", "args": {...}}
    if "tool" in obj:
        return {
            "plugin": obj.get("tool", ""),
            "command": obj.get("command", ""),
            "args": obj.get("args") or obj.get("arguments") or {},
        }
    # Schema 2: Alternative {"plugin": "...", "command": "...", "args": {...}}
    if "plugin" in obj:
        return {
            "plugin": obj.get("plugin", ""),
            "command": obj.get("command", ""),
            "args": obj.get("args") or obj.get("arguments") or {},
        }
    # Schema 3: Nemotron/OpenAI native format: {"name": "X.y", "args": {...}}
    name = obj.get("name", "")
    if isinstance(name, str) and "." in name:
        plugin, _, command = name.partition(".")
        return {
            "plugin": plugin,
            "command": command,
            "args": obj.get("args") or obj.get("arguments") or {},
        }
    # Schema 4: bare command name with `arguments` or `args`.
    if isinstance(name, str):
        return {
            "plugin": "",
            "command": name,
            "args": obj.get("arguments") or obj.get("args") or {},
        }
    return {"plugin": "", "command": "", "args": obj.get("args") or {}}

def _load_tool_call_json(raw):
    """Parse a tool-call payload, tolerating trailing junk.

    Models routinely close the object with one brace too many
    ({"tool": ..., "rationale": "..."}}) or append a sentence after the
    closing brace. json.loads rejects the whole block for that, and a
    rejected block is dropped on the floor: no execution, no result, and
    the model sits there waiting for a tool reply that was never
    dispatched -- which is exactly the "calls never come back" loop.

    So: try a strict load first (correct payloads stay strict), then fall
    back to raw_decode, which parses the leading JSON value and ignores
    whatever trails it. Returns the object, or None if nothing usable
    could be parsed.
    """
    for candidate in (raw, raw.strip("`").strip()):
        candidate = candidate.strip()
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except Exception:
            pass
        try:
            obj, _end = json.JSONDecoder().raw_decode(candidate)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def parse_tool_calls(text):
    """Extract tool calls from `text` in any of the common formats.

    Returns a tuple (clean_text, calls) where:
      - clean_text: the original text with all detected call blocks removed
      - calls: list of {"plugin", "command", "args"} dicts
    """
    if not text:
        return "", []

    calls = []
    seen_keys = set()

    def _try_add(raw_text):
        raw = raw_text.strip()
        if not raw or raw in seen_keys:
            return False
        obj = _load_tool_call_json(raw)
        if obj is None:
            # Never drop silently: an unparsed block means the model will
            # wait forever for a result. Say so loudly on the console.
            print(f"[ToolParse] DROPPED unparseable tool call: "
                  f"{raw[:200]}", flush=True)
            return False
        if not _looks_like_tool_call_obj(obj):
            return False
        # Surface the repair so a malformed-but-salvaged call is visible
        # instead of quietly looking like a clean parse.
        try:
            json.loads(raw)
        except Exception:
            print(f"[ToolParse] repaired malformed tool-call JSON "
                  f"(trailing junk): {raw[:160]}", flush=True)
        calls.append(_obj_to_call(obj))
        seen_keys.add(raw)
        return True

    # 1. Canonical <tool_call> blocks
    canonical_spans = []
    for m in TOOL_CALL_RE.finditer(text):
        if _try_add(m.group(1)):
            canonical_spans.append((m.start(), m.end()))

    # Remove canonical blocks from text
    clean_text = text
    for start, end in reversed(canonical_spans):
        clean_text = clean_text[:start] + clean_text[end:]

    # 2. Fenced JSON blocks (```json ... ```)
    fenced_re = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
    fenced_spans = []
    for m in fenced_re.finditer(clean_text):
        if _try_add(m.group(1)):
            fenced_spans.append((m.start(), m.end()))

    clean_text = clean_text
    for start, end in reversed(fenced_spans):
        clean_text = clean_text[:start] + clean_text[end:]

    # 3. Bare JSON objects (last resort)
    # This is risky as it can catch non-tool JSON. We only do this if no canonicals were found
    # or if the remaining text looks like a single JSON object.
    if not calls:
        stripped = clean_text.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                obj = json.loads(stripped)
                if _looks_like_tool_call_obj(obj):
                    calls.append(_obj_to_call(obj))
                    clean_text = ""
            except Exception:
                pass

    return clean_text, calls
