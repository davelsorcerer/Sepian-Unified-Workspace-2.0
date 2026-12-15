import re
import json

import chat_time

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


def _strip_internal_timestamps(messages):
    """Remove Sepian's internal ``ts`` fields from model-visible turns.

    Timestamps are UI bookkeeping. Prefixing them into message text made
    models copy the bracketed stamp into replies, and TTS then spoke it.
    For older history that already contains a leading stamp, remove it
    here as well.
    """
    out = []
    for msg in messages:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        new_msg = dict(msg)
        new_msg.pop("ts", None)
        content = new_msg.get("content")
        if isinstance(content, str):
            new_msg["content"] = chat_time.strip_leading_timestamp(content)
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    part = dict(part)
                    part["text"] = chat_time.strip_leading_timestamp(
                        part.get("text", ""))
                parts.append(part)
            new_msg["content"] = parts
        out.append(new_msg)
    return out


def _strip_image_payloads(messages):
    """Remove image bytes from a request while preserving a readable note.

    Text-only models reject OpenAI's image_url parts with a 400 (for example,
    "Received multimodal data but multimodal processing is not enabled").
    The stored conversation keeps its images so local image tools can still
    use them; only the outgoing request is flattened.
    """
    out = []
    for msg in messages:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        new_msg = dict(msg)
        images = new_msg.get("images")
        omitted = len(images) if isinstance(images, list) else 0
        content = new_msg.get("content")
        if isinstance(content, list):
            kept = []
            for part in content:
                if (isinstance(part, dict)
                        and part.get("type") in (
                            "image_url", "input_image", "image")):
                    omitted += 1
                    continue
                kept.append(part)
            new_msg["content"] = kept
        elif content is not None:
            new_msg["content"] = str(content)
        new_msg.pop("images", None)
        if omitted:
            if omitted == 1:
                note = ("[Image attachment omitted: the active model does "
                        "not process images. The file remains available to "
                        "local image tools in Sepian.]")
            else:
                note = (f"[{omitted} image attachments omitted: the active "
                        "model does not process images. The files remain "
                        "available to local image tools in Sepian.]")
            current = new_msg.get("content")
            if isinstance(current, list):
                current.append({"type": "text", "text": note})
            else:
                current = str(current or "")
                new_msg["content"] = (
                    current + "\n\n" + note if current else note)
        out.append(new_msg)
    return out


def convert_messages_for_server(messages, server_type, cap_config=None,
                                include_images=True):
    """Convert internal message format to server-specific format. Handles images.

    `cap_config` is an optional dict with keys:
      - enable_context_capping (bool): default True
      - max_history_messages (int):   keep this many recent entries
      - max_history_chars (int):      walk back further if total chars exceed this

    `include_images` must be False for a text-only model. The images stay in
    the caller's stored history; the outgoing request gets a short note
    instead of an image_url part that the provider would reject.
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

    messages = _strip_internal_timestamps(messages)
    if not include_images:
        messages = _strip_image_payloads(messages)
    server_type = str(server_type or "ollama").lower()
    if server_type == "ollama":
        return messages
    out = []
    for msg in messages:
        new_msg = dict(msg)
        role = str(new_msg.get("role") or "").lower()
        if role in ("tool", "function"):
            # Gemini's OpenAI-compatible endpoint rejects an orphan tool
            # message that has no matching assistant tool_calls envelope
            # (HTTP 400 for every later turn once one is in history).
            # Sepian records textual tool calls and already adds a user
            # reinforcement with the result, so represent the result as
            # ordinary user context for hosted providers.
            label = (new_msg.get("tool_name")
                     or new_msg.get("name") or "tool")
            content = new_msg.get("content")
            if not isinstance(content, str):
                content = str(content or "")
            out.append({
                "role": "user",
                "content": f"[tool result: {label}]\n{content}",
            })
            continue
        images = msg.get("images")
        if role == "user" and images:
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

# Some models echo the tool marker with a zero-width space after the
# opening angle bracket. It is invisible in the transcript but makes the
# canonical regex miss the call entirely. Normalize these formatting
# characters before parsing so the call is still executable.
_INVISIBLE_TAG_CHARS = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")

# Some chat templates write a tool call as text instead of JSON in a tag:
#   <|open|>call tool="SelfDevPlugin" command="read_file" args={"path": ...}
# Nemotron does this. The parser used to drop it, the app told the model its
# call was malformed, and it answered in the same dialect forever.
_OPEN_CLOSE_TAG_RE = re.compile(r"<\|(?:open|close)\|>")
# Special tokens leak into text when a chat template writes a native tool
# call (`<|sep|>`, `<|open|>`, `<|close|>`, ...). They are never prose.
_SPECIAL_TOKEN_RE = re.compile(r"<\|\w+\|>")
# What is left when only the token names survive: "argument<|sep|>call...".
_TOKEN_DEBRIS_RE = re.compile(
    r"^(?:argument|call|tools?|message|tool_call|assistant|user|system|"
    r"function|json)+$", re.IGNORECASE)
_CALL_DIALECT_RE = re.compile(
    r"(?:<\|open\|>\s*)?call\s+tool\s*=\s*[\"']?([A-Za-z_][\w.]*)[\"']?\s*,?\s*"
    r"command\s*=\s*[\"']?([A-Za-z_]\w*)[\"']?\s*,?\s*args\s*=\s*",
    re.IGNORECASE)
# Native XML function-call dialect from the Nemotron chat template:
#   <function=SelfDevPlugin.read_file>
#   <parameter=path>
#   /abs/path
#   </parameter>
#   </function>
# Several of these can appear in one reply. The parser used to speak them
# aloud as prose, then call the turn incomplete, and the model re-sent the
# identical block.
_FUNCTION_CALL_RE = re.compile(
    r"<\s*function\s*=\s*[\"']?([A-Za-z_][\w.\-]*)[\"']?\s*>(.*?)"
    r"(<\s*/\s*function\s*>|(?=<\s*function\s*=)|\Z)",
    re.DOTALL | re.IGNORECASE)
_PARAMETER_RE = re.compile(
    r"<\s*parameter\s*(?:=\s*|name\s*=\s*)?[\"']?([A-Za-z_][\w.\-]*)[\"']?\s*>"
    r"(.*?)<\s*/\s*parameter\s*>",
    re.DOTALL | re.IGNORECASE)


def _coerce_scalar(value):
    """Turn XML parameter text into the closest JSON scalar."""
    if value == "":
        return value
    low = value.lower()
    if low in ("true", "false"):
        return low == "true"
    if low == "null":
        return None
    try:
        return json.loads(value)
    except Exception:
        return value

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


def _find_balanced_json_objects(text):
    """Return every top-level ``{...}`` object in *text*.

    Brace counting respects nested objects/arrays and ignores braces inside
    JSON strings. Models wrap tool calls in varying numbers of
    ``<tool_call>`` tags, so the caller scans the *contents* of each
    outermost wrapper rather than relying on a single non-greedy regex.
    """
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth = 0
        j = i
        in_string = False
        escape = False
        while j < n:
            ch = text[j]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
            else:
                if ch == '"':
                    in_string = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        out.append((i, j + 1, text[i:j + 1]))
                        i = j
                        break
            j += 1
        i += 1
    return out


_TOOL_CALL_TAG_RE = re.compile(
    r"<\s*(/?)\s*tool_call\s*>", re.IGNORECASE)


def _outer_tool_call_blocks(text):
    """Pair nested ``<tool_call>`` tags into their outermost spans.

    Returns ``(blocks, unmatched)`` where each block is
    ``(start, end, inner_text)``. A malformed doubled wrapper such as
    ``<tool_call><tool_call>{...}</tool_call></tool_call>`` therefore yields
    one block whose inner text still contains the JSON object. Unmatched
    opening tags are returned separately so the caller can salvage a call
    whose closing tag the model forgot.
    """
    stack = []
    blocks = []
    for match in _TOOL_CALL_TAG_RE.finditer(text):
        if not match.group(1):
            stack.append(match)
        elif stack:
            opening = stack.pop()
            if not stack:
                blocks.append((
                    opening.start(), match.end(),
                    text[opening.end():match.start()],
                ))
    return blocks, stack


def _merge_spans(spans):
    """Merge overlapping/adjacent (start, end) spans for safe removal."""
    if not spans:
        return []
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def parse_tool_calls(text):
    """Extract tool calls from `text` in any of the common formats.

    Returns a tuple (clean_text, calls) where:
      - clean_text: the original text with all detected call blocks removed
      - calls: list of {"plugin", "command", "args"} dicts
    """
    if not text:
        return "", []

    if isinstance(text, str):
        text = text.translate(_INVISIBLE_TAG_CHARS)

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

    # 1. Canonical <tool_call> blocks, including nested/doubled wrappers
    # that the vision model emits (and which a single non-greedy regex
    # cannot parse). Scan every JSON object inside each outermost wrapper.
    tag_blocks, unmatched = _outer_tool_call_blocks(text)
    removal_spans = []
    for start, end, inner in tag_blocks:
        for _obj_start, _obj_end, obj_text in _find_balanced_json_objects(inner):
            _try_add(obj_text)
        removal_spans.append((start, end))

    # Salvage an opening marker whose closing tag was forgotten. Parse to
    # the end, but remove only through the last recognised JSON object so
    # ordinary prose after the marker survives.
    for opening in unmatched:
        if any(start <= opening.start() < end
               for start, end in removal_spans):
            continue
        last_end = None
        for _obj_start, obj_end, obj_text in _find_balanced_json_objects(
                text[opening.end():]):
            if _try_add(obj_text):
                last_end = opening.end() + obj_end
        if last_end is not None:
            removal_spans.append((opening.start(), last_end))

    # 1b. The text dialect: `call tool=... command=... args={...}`, with or
    # without the <|open|>/<|close|> markers. The arguments are a real JSON
    # object; without one the call is genuinely incomplete and is left in
    # the text so the app can say so.
    #
    # Scanned on the ORIGINAL text: the model frequently wraps this dialect
    # inside a literal <tool_call> tag, and the wrapper spans are removed
    # below. Scanning the cleaned text would throw the call away with the
    # wrapper -- which is exactly how a live turn ended up in the
    # "incomplete tool call" retry loop.
    seen_calls = set()
    for match in _CALL_DIALECT_RE.finditer(text):
        candidates = _find_balanced_json_objects(text[match.end():])
        if not candidates:
            continue
        _obj_start, obj_end, obj_text = candidates[0]
        try:
            args = json.loads(obj_text)
        except Exception:
            continue
        if not isinstance(args, dict):
            continue
        key = (match.group(1), match.group(2), obj_text)
        if key in seen_calls:
            continue
        seen_calls.add(key)
        end = match.end() + obj_end
        close = re.match(r"\s*<\|close\|>", text[end:])
        if close:
            end += close.end()
        calls.append({"plugin": match.group(1),
                      "command": match.group(2), "args": args})
        removal_spans.append((match.start(), end))

    # 1c. XML function/parameter dialect: `<function=Plugin.command>` with
    # `<parameter=name>value</parameter>` children. Each block is one call.
    for match in _FUNCTION_CALL_RE.finditer(text):
        target = match.group(1)
        plugin, _, command = target.rpartition(".")
        if not command:
            plugin, command = "", target
        args = {}
        for pm in _PARAMETER_RE.finditer(match.group(2)):
            args[pm.group(1)] = _coerce_scalar(pm.group(2).strip())
        # An unclosed block with no parameters is not a call; leaving it in
        # the text is safer than deleting the prose that follows it.
        if not args and not match.group(3).strip():
            continue
        key = (plugin, command,
               json.dumps(args, sort_keys=True, default=str))
        if key in seen_calls:
            continue
        seen_calls.add(key)
        calls.append({"plugin": plugin, "command": command, "args": args})
        removal_spans.append((match.start(), match.end()))

    # Remove every recognised wrapper, then drop any leftover tag tokens
    # (a bare `<tool_call>` must never reach TTS or chat history).
    clean_text = text
    for start, end in reversed(_merge_spans(removal_spans)):
        clean_text = clean_text[:start] + clean_text[end:]
    clean_text = _TOOL_CALL_TAG_RE.sub("", clean_text)
    clean_text = _SPECIAL_TOKEN_RE.sub("", clean_text)
    if _TOKEN_DEBRIS_RE.match(re.sub(r"\s+", "", clean_text)):
        clean_text = ""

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
