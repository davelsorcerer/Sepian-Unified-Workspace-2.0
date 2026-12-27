"""LLM transport: streaming and non-streaming requests, server
liveness checks, and model/server discovery on the LAN.
"""

import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from sepian_env import REQUESTS_AVAILABLE, requests
from llm_auth import auth_headers, is_google, missing_key_message


GOOGLE_OPENAI_HOST = "generativelanguage.googleapis.com"


def _is_google_openai_base(base):
    """True for Gemini's OpenAI-compatible base, which has no /v1."""
    base = str(base or "").rstrip("/")
    try:
        host = (urlparse(base).hostname or "").lower()
    except ValueError:
        return False
    return host == GOOGLE_OPENAI_HOST and base.endswith("/openai")


def _openai_endpoint(base, suffix):
    """Append an OpenAI-compatible path without doubling /v1."""
    base = str(base or "").rstrip("/")
    if _is_google_openai_base(base):
        return base + suffix
    if base.endswith("/v1"):
        return base + suffix
    return base + "/v1" + suffix


def _ensure_openai_user_tail(messages):
    """Gemini rejects histories whose last turn is not a user turn.

    Sepian can append supervisor/system notes after the current user
    message.  Keep those notes, but give the provider a final user turn so
    the request is valid for both Gemini and OpenAI-compatible servers.
    """
    if not messages:
        return messages
    if str(messages[-1].get("role", "")).lower() == "user":
        return messages
    out = list(messages)
    out.append({
        "role": "user",
        "content": "Continue the response to the most recent user message.",
    })
    return out


def _chat_endpoint(url, server_type):
    base = str(url or "").rstrip("/")
    if str(server_type or "ollama").lower() == "ollama":
        return base + "/api/chat"
    return _openai_endpoint(base, "/chat/completions")


def _models_endpoint(url, server_type):
    base = str(url or "").rstrip("/")
    if str(server_type or "ollama").lower() == "ollama":
        return base + "/api/tags"
    return _openai_endpoint(base, "/models")


def _thinking_payload(endpoint, options):
    """Ask a reasoning model not to think before it answers, when we can.

    Nemotron and the other reasoning models on NVIDIA's hosted NIM API  
    stream their work in `reasoning_content` for thousands of tokens before
    the first word of the answer. That is the whole wait before Adam speaks,
    and it made the stream look empty to a parser that only reads `content`.
    NIM accepts `chat_template_kwargs.enable_thinking = false`, which answers
    this project's intent (thinking is suppressed anyway) and starts real
    content in well under a second.

    Only sent to endpoints known to accept it, so a plain OpenAI-compatible
    server never receives a field it would reject.
    """
    options = options if isinstance(options, dict) else {}
    if not _nim_endpoint(endpoint):
        return {}
    wanted = options.get("disable_model_thinking")
    if wanted is None:
        # Reasoning is only worth its cost when somebody can see it. When it
        # is hidden (the default) the model would burn the whole waiting time
        # thinking words that are then thrown away.
        wanted = not bool(options.get("show_thinking_to_user", False))
    if not wanted:
        return {}
    return {"chat_template_kwargs": {"enable_thinking": False}}


def _nim_endpoint(endpoint):
    """Is this NVIDIA's hosted API, which understands enable_thinking?"""
    return "integrate.api.nvidia.com" in str(endpoint or "")


# Some hosted reasoning models (Nemotron on NVIDIA's NIM API) answer a
# "use the camera" request with a native function call and *nothing* in
# `content` when no function definitions are supplied: the text channel
# stays empty and the turn dies as "stream ended with no content". Give
# them one generic function, and turn the call back into the text tool
# call the rest of Sepian already executes.
NATIVE_TOOL = {
    "type": "function",
    "function": {
        "name": "call_plugin",
        "description": (
            "Run one Sepian plugin command. Use this to act -- look through "
            "the camera, take a snapshot, move in the house, turn on a "
            "light, read or edit a file -- instead of describing the action "
            "in prose."),
        "parameters": {
            "type": "object",
            "properties": {
                "tool": {"type": "string",
                         "description": "Plugin name, e.g. CameraVisionPlugin"},
                "command": {"type": "string",
                            "description": "Command, e.g. describe_camera"},
                "args": {"type": "object",
                         "description": "Command arguments, may be empty"},
            },
            "required": ["tool", "command"],
        },
    },
}


def _tools_payload(endpoint, options):
    """Function definitions for servers that need them, else None.

    Only NVIDIA's hosted API is opted in automatically: its reasoning
    models are the ones that return an empty answer instead of a text tool
    call. Everything else keeps the text protocol it already understands;
    `native_tool_calls` can force or forbid it for any server.
    """
    options = options if isinstance(options, dict) else {}
    wanted = options.get("native_tool_calls")
    if wanted is None:
        wanted = _nim_endpoint(endpoint)
    return [NATIVE_TOOL] if wanted else None


def _tool_calls_text(parts):
    """Native tool-call fragments as Sepian's <tool_call> blocks.

    `parts` maps a call index to {"name": ..., "args": ...}; streaming
    arrives split across deltas, non-streaming as whole calls, and both
    end up here.
    """
    blocks = []
    for index in sorted(parts or {}):
        slot = parts[index] or {}
        name = str(slot.get("name") or "").strip()
        raw = str(slot.get("args") or "").strip()
        try:
            args = json.loads(raw) if raw else {}
        except Exception:
            args = {}
        if not isinstance(args, dict):
            args = {}
        tool = str(args.pop("tool", "") or "").strip()
        command = str(args.pop("command", "") or "").strip()
        # Some templates wrap the real parameters one level down:
        # arguments = {"tool": ..., "command": ..., "args": {...}}.
        for key in ("args", "arguments"):
            inner = args.get(key)
            if isinstance(inner, dict) and len(args) == 1:
                args = inner
                break
        if not tool and "__" in name:
            tool, _, command = name.partition("__")
        elif not tool and "." in name:
            tool, _, command = name.partition(".")
        if not tool and name and name != "call_plugin":
            tool = name
        if not tool or not command:
            continue
        call = {"tool": tool, "command": command, "args": args}
        blocks.append("<tool_call>" + json.dumps(call) + "</tool_call>")
    return "\n".join(blocks)


def _ollama_single_system(messages):
    """Fit messages to Ollama templates that allow one system message.

    Qwen3.5's chat template raises "System message must be at the beginning"
    for a second system message or a system note later in history. Join
    leading system messages into one, and send later system notes as user
    messages so the template does not reject the turn.
    """
    leading = []
    rest = []
    seen_other = False
    for msg in messages:
        if not isinstance(msg, dict):
            rest.append(msg)
            seen_other = True
            continue
        role = str(msg.get("role") or "").lower()
        if role == "system":
            content = msg.get("content")
            if isinstance(content, list):
                content = "\n".join(
                    str(part.get("text", "")) if isinstance(part, dict)
                    else str(part) for part in content)
            text = str(content or "").strip()
            if text:
                if seen_other:
                    note = dict(msg)
                    note["role"] = "user"
                    note["content"] = "[system note] " + text
                    note.pop("images", None)
                    rest.append(note)
                else:
                    leading.append(text)
            continue
        seen_other = True
        rest.append(msg)
    if leading:
        return [{"role": "system", "content": "\n\n".join(leading)}] + rest
    return rest


def _http_error_detail(exc):
    """Short response body for an HTTP error, for useful logs."""
    try:
        resp = getattr(exc, "response", None)
        if resp is not None:
            return str(getattr(resp, "text", "") or "")[:500]
        if hasattr(exc, "read"):
            raw = exc.read()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            return str(raw or "")[:500]
    except Exception:
        pass
    return ""


def _ollama_think(options):
    """Ask an Ollama thinking model not to think when nobody will see it.

    A local reasoning model otherwise writes hundreds of hidden tokens
    before its first word -- minutes on Adam's card. Only sent when the
    caller asks for it, so an ordinary model is never handed the field.
    """
    options = options if isinstance(options, dict) else {}
    if not options.get("disable_model_thinking"):
        return {}
    return {"think": False}


def non_streaming_request(url, model, server_type, messages, system, timeout, options=None):
    options = options if isinstance(options, dict) else {}
    server_type = str(server_type or "ollama").lower()
    endpoint = _chat_endpoint(url, server_type)
    headers = {"Content-Type": "application/json"}
    headers.update(auth_headers(url, options))
    all_msgs = [{"role": "system", "content": system}] + list(messages)
    if server_type == "ollama":
        all_msgs = _ollama_single_system(all_msgs)
    else:
        all_msgs = _ensure_openai_user_tail(all_msgs)

    if server_type == "ollama":
        payload = {
            "model": model,
            "messages": all_msgs,
            "stream": False,
            "keep_alive": options.get("keep_alive", "30m"),
            "options": {
                "num_ctx": int(options.get("num_ctx", 4096)),
                "temperature": float(options.get("temperature", 0.7)),
            }
        }
        payload.update(_ollama_think(options))
    else:
        payload = {
            "model": model,
            "messages": all_msgs,
            "stream": False,
            "temperature": float(options.get("temperature", 0.7)),
        }
        payload.update(_thinking_payload(endpoint, options))
        tools = _tools_payload(endpoint, options)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = options.get("tool_choice", "auto")

    if REQUESTS_AVAILABLE:
        r = requests.post(endpoint, json=payload, headers=headers,
                          timeout=timeout)
        r.raise_for_status()
        data = r.json()
    else:
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

    if server_type == "ollama":
        msg = data.get("message", {}) or {}
        return msg.get("content", "") or "", msg.get("thinking", "") or ""
    else:
        choices = data.get("choices") or [{}]
        message = choices[0].get("message", {}) or {}
        content = message.get("content", "") or ""
        calls = message.get("tool_calls") or []
        if calls:
            parts = {}
            for index, call in enumerate(calls):
                function = (call or {}).get("function") or {}
                parts[index] = {"name": function.get("name") or "",
                                "args": function.get("arguments") or ""}
            text = _tool_calls_text(parts)
            if text:
                content = (content + "\n" + text) if content else text
        thinking = message.get("reasoning_content") or ""
        return content, thinking

def stream_llm_response(url, model, server_type, messages, system, timeout, cancel_event=None, options=None):
    """
    Robust streaming with non-streaming fallback.
    - Per-chunk read timeout
    - Auto-fallback to non-streaming on failure
    - Force non-streaming option for very slow models
    - Retry with exponential backoff
    - Robust last-chunk handling
    """
    if options is None:
        options = {}

    # Force non-streaming path if requested
    if options.get("force_non_streaming", False):
        max_retries = int(options.get("max_retries", 2))
        backoff = float(options.get("retry_backoff", 2.0))
        fallback_timeout = min(float(timeout), 600.0)
        got_content = False
        for attempt in range(max_retries + 1):
            try:
                content, thinking = non_streaming_request(
                    url, model, server_type, messages, system,
                    fallback_timeout, options
                )
                suppress_thinking = bool(options.get("suppress_thinking", True))
                if thinking and not suppress_thinking:
                    yield thinking, "thinking"
                if content:
                    yield content, "content"
                    got_content = True
                    return
            except Exception as e:
                if attempt < max_retries:
                    wait = backoff * (attempt + 1)
                    print(f"[LLM] Non-stream attempt {attempt+1} failed: {e}, retry in {wait}s", flush=True)
                    time.sleep(wait)
                else:
                    yield f" Error: non-streaming failed after retries: {e} ", "error"
                    return
        if not got_content:
            yield " Error: non-streaming returned no content. ", "error"
        return

    server_type = str(server_type or "ollama").lower()
    endpoint = _chat_endpoint(url, server_type)
    headers = {"Content-Type": "application/json"}
    headers.update(auth_headers(url, options))
    all_msgs = [{"role": "system", "content": system}] + list(messages)
    if server_type == "ollama":
        all_msgs = _ollama_single_system(all_msgs)
    else:
        all_msgs = _ensure_openai_user_tail(all_msgs)

    if server_type == "ollama":
        payload = {
            "model": model,
            "messages": all_msgs,
            "stream": True,
            "keep_alive": options.get("keep_alive", "30m"),
            "options": {
                "num_ctx": int(options.get("num_ctx", 4096)),
                "temperature": float(options.get("temperature", 0.7)),
            }
        }
        payload.update(_ollama_think(options))
    else:
        payload = {
            "model": model,
            "messages": all_msgs,
            "stream": True,
            "temperature": float(options.get("temperature", 0.7)),
        }
        payload.update(_thinking_payload(endpoint, options))
        tools = _tools_payload(endpoint, options)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = options.get("tool_choice", "auto")

    suppress_thinking = bool(options.get("suppress_thinking", True))
    # Native function calls arrive split over many deltas; collect them and
    # turn the finished call back into text for parse_tool_calls.
    tool_parts = {}

    def _parse_line(line):
        line = line.strip()
        if not line or line == "[DONE]":
            return []
        if line.startswith("data: "):
            line = line[6:]
        elif line.startswith("data:"):
            line = line[5:].lstrip()
        try:
            chunk = json.loads(line)
        except json.JSONDecodeError:
            return []
        if isinstance(chunk, dict) and chunk.get("error"):
            err = chunk.get("error")
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err)
            raise RuntimeError(f"stream error: {err}")
        out = []
        if server_type == "ollama":
            msg = chunk.get("message", {}) or {}
            content = msg.get("content", "") or ""
            thinking = msg.get("thinking", "") or ""
            if thinking and not suppress_thinking:
                out.append((thinking, "thinking"))
            if content:
                out.append((content, "content"))
            # Check for done signal
            if chunk.get("done"):
                pass
        else:
            choices = chunk.get("choices") or [{}]
            if choices:
                delta = choices[0].get("delta", {}) or {}
                # Reasoning models (Nemotron and friends) spend their first
                # thousands of tokens in reasoning_content. Ignoring that
                # field made a perfectly good stream look empty, which then
                # bought a second, full non-streaming request on every turn.
                thinking = (delta.get("reasoning_content")
                            or delta.get("reasoning") or "")
                if thinking and not suppress_thinking:
                    out.append((thinking, "thinking"))
                content = delta.get("content", "") or ""
                if not content:
                    content = choices[0].get("text", "") or ""
                if content:
                    out.append((content, "content"))
                for call in delta.get("tool_calls") or []:
                    try:
                        index = int((call or {}).get("index") or 0)
                    except (TypeError, ValueError):
                        index = 0
                    slot = tool_parts.setdefault(
                        index, {"name": "", "args": ""})
                    function = (call or {}).get("function") or {}
                    if function.get("name"):
                        slot["name"] += str(function.get("name"))
                    if function.get("arguments"):
                        slot["args"] += str(function.get("arguments"))
        return out

    # Timeout strategy
    chunk_to = float(options.get("stream_chunk_timeout", 60))
    chunk_to = max(30.0, min(chunk_to, 600.0 - 5.0))
    connect_to = min(15.0, float(timeout))
    fallback_timeout = min(float(timeout), 600.0)

    accumulated_content = ""
    accumulated_thinking = ""
    any_yielded = False
    stream_failed = False
    fail_reason = ""
    cancelled = False

    def _do_stream():
        if REQUESTS_AVAILABLE:
            buffer = ""
            with requests.post(
                endpoint, json=payload, headers=headers, stream=True,
                timeout=(connect_to, chunk_to)
            ) as resp:
                resp.raise_for_status()
                last_data = time.time()
                for raw in resp.iter_content(chunk_size=512):
                    if cancel_event and cancel_event.is_set():
                        return
                    if not raw:
                        if time.time() - last_data < 5:
                            time.sleep(0.05)
                            continue
                        break
                    last_data = time.time()
                    if isinstance(raw, bytes):
                        try:
                            raw = raw.decode("utf-8", errors="ignore")
                        except Exception:
                            continue
                    buffer += raw
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        for text, kind in _parse_line(line):
                            yield text, kind
                # Flush remaining buffer
                if buffer.strip():
                    for text, kind in _parse_line(buffer):
                        yield text, kind
                # Handle \r-only separators
                if "\r" in buffer and not buffer.endswith("\n"):
                    for line in buffer.split("\r"):
                        line = line.strip()
                        if line:
                            for text, kind in _parse_line(line):
                                yield text, kind
        else:
            buffer = ""
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=fallback_timeout) as resp:
                while True:
                    if cancel_event and cancel_event.is_set():
                        return
                    raw = resp.read(512)
                    if not raw:
                        break
                    if isinstance(raw, bytes):
                        try:
                            raw = raw.decode("utf-8", errors="ignore")
                        except Exception:
                            continue
                    buffer += raw
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        for text, kind in _parse_line(line):
                            yield text, kind
                if buffer.strip():
                    for text, kind in _parse_line(buffer):
                        yield text, kind

    try:
        for text, kind in _do_stream():
            if cancel_event and cancel_event.is_set():
                cancelled = True
                break
            if kind in ("content", "thinking"):
                any_yielded = True
                if kind == "content":
                    accumulated_content += text
                else:
                    accumulated_thinking += text
            yield text, kind
    except Exception as e:
        stream_failed = True
        detail = _http_error_detail(e)
        fail_reason = f"{type(e).__name__}: {e}"
        if detail:
            fail_reason += f" | {detail}"
        print(f"[LLM] Streaming error: {fail_reason}", flush=True)
        if server_type == "ollama":
            summary = []
            for m in payload.get("messages") or []:
                if isinstance(m, dict):
                    summary.append(
                        f"{m.get('role')} keys={list(m.keys())} "
                        f"imgs={len(m.get('images') or [])}")
            print("[LLM] Ollama request: " + "; ".join(summary)[:2000],
                  flush=True)

    if cancelled:
        yield None, "cancelled"
        return

    # A native function call carries no text of its own. Turn it into the
    # <tool_call> block the turn loop runs, so the plugin actually fires
    # instead of the reply dying as "no content".
    if tool_parts:
        text = _tool_calls_text(tool_parts)
        if text:
            if accumulated_content.strip():
                text = "\n" + text
            accumulated_content += text
            yield text, "content"

    stream_empty = not accumulated_content.strip()
    if (stream_failed or stream_empty) and not cancelled:
        if options.get("stream_fallback", True):
            max_retries = int(options.get("max_retries", 2))
            backoff = float(options.get("retry_backoff", 2.0))
            reason = fail_reason if stream_failed else "stream ended with no content"
            print(f"[LLM] {reason}, trying non-streaming (timeout={fallback_timeout:.0f}s)...", flush=True)
            for attempt in range(max_retries + 1):
                try:
                    content, thinking = non_streaming_request(
                        url, model, server_type, messages, system,
                        fallback_timeout, options
                    )
                    if thinking and not suppress_thinking:
                        yield thinking, "thinking"
                    if content:
                        yield content, "content"
                        print(f"[LLM] Non-streaming fallback returned {len(content)} chars (attempt {attempt+1})", flush=True)
                        return
                    fail_reason += f" | fallback#{attempt+1}: empty content"
                    print(f"[LLM] Non-stream attempt {attempt+1} returned no content", flush=True)
                except Exception as e2:
                    detail = _http_error_detail(e2)
                    fail_reason += f" | fallback#{attempt+1}: {e2}"
                    if detail:
                        fail_reason += f" ({detail})"
                    if attempt < max_retries:
                        wait = backoff * (attempt + 1)
                        extra = f" | {detail}" if detail else ""
                        print(f"[LLM] Non-stream attempt {attempt+1} failed: {e2}{extra}, retry in {wait}s", flush=True)
                        time.sleep(wait)
            yield f" Error: {reason}; non-streaming fallback also failed: {fail_reason} ", "error"
        else:
            reason = fail_reason if stream_failed else "stream ended with no content"
            yield f" Error: {reason} ", "error"
    elif stream_failed and accumulated_content.strip():
        print(f"[LLM] Stream interrupted after {len(accumulated_content)} chars: {fail_reason}", flush=True)

def test_server_connection(url, server_type, timeout=5, options=None):
    options = options if isinstance(options, dict) else {}
    missing = missing_key_message(url, options)
    if missing:
        return False, missing
    try:
        test_url = _models_endpoint(url, server_type)
        req = urllib.request.Request(
            test_url, headers=auth_headers(url, options), method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, "Server reachable"
    except Exception as e:
        return False, str(e)

def _scan_for_ollama(timeout_per_host=0.4, ports=(11434,)):
    """Scans for Ollama using local IP/subnet mask."""
    import concurrent.futures as _cf
    found = []
    seen = set()

    def _probe(host, port):
        url = f"http://{host}:{port}"
        try:
            ok, _ = test_server_connection(url, "ollama", timeout=timeout_per_host)
            if ok:
                return url
        except Exception:
            pass
        return None

    # Derive candidate hosts from the local interface addresses.
    candidates = set()
    try:
        import socket
        # Get all IPs this machine has. For each, also include the /24
        # neighbours (covers typical home networks 192.168.x.x / 10.x.x.x).
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ip = info[4][0]
            if ip.startswith("127.") or ":" in ip:
                continue
            candidates.add(ip)
            parts = ip.split(".")
            if len(parts) == 4:
                # /24 sweep
                base = ".".join(parts[:3])
                for last in range(1, 255):
                    candidates.add(f"{base}.{last}")
    except Exception:
        pass
    # Always include the canonical localhost.
    candidates.add("127.0.0.1")
    candidates.add("localhost")

    with _cf.ThreadPoolExecutor(max_workers=64) as ex:
        futs = []
        for host in candidates:
            for port in ports:
                futs.append(ex.submit(_probe, host, port))
        for f in _cf.as_completed(futs):
            url = f.result()
            if url and url not in seen:
                seen.add(url)
                found.append(url)
    found.sort()
    return found

def list_models(url, server_type, timeout=5, options=None):
    options = options if isinstance(options, dict) else {}
    missing = missing_key_message(url, options)
    if missing:
        print(f"[Sepian] list_models: {missing}", flush=True)
        return []
    try:
        test_url = _models_endpoint(url, server_type)
        headers = auth_headers(url, options)
        if REQUESTS_AVAILABLE:
            r = requests.get(test_url, headers=headers, timeout=timeout)
            r.raise_for_status()
            data = r.json()
        else:
            req = urllib.request.Request(test_url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        if server_type == "ollama":
            return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
        ids = [m.get("id", "") for m in data.get("data", []) if m.get("id")]
        if is_google(url):
            # Gemini's OpenAI model list prefixes IDs with "models/".
            # Sepian's configured model names and request payloads do not.
            ids = [i[len("models/"):] if i.startswith("models/") else i
                   for i in ids]
        return ids
    except Exception as e:
        print(f"[Sepian] list_models error: {e}")
        return []
