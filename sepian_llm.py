"""LLM transport: streaming and non-streaming requests, server
liveness checks, and model/server discovery on the LAN.
"""

import json
import time
import urllib.error
import urllib.request

from sepian_env import REQUESTS_AVAILABLE, requests

def non_streaming_request(url, model, server_type, messages, system, timeout, options):
    endpoint = url.rstrip("/") + ("/api/chat" if server_type == "ollama" else "/v1/chat/completions")
    all_msgs = [{"role": "system", "content": system}] + list(messages)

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
    else:
        payload = {
            "model": model,
            "messages": all_msgs,
            "stream": False,
            "temperature": float(options.get("temperature", 0.7)),
        }

    if REQUESTS_AVAILABLE:
        r = requests.post(endpoint, json=payload, timeout=timeout)
        r.raise_for_status()
        data = r.json()
    else:
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

    if server_type == "ollama":
        msg = data.get("message", {}) or {}
        return msg.get("content", "") or "", msg.get("thinking", "") or ""
    else:
        choices = data.get("choices") or [{}]
        return (choices[0].get("message", {}) or {}).get("content", "") or "", ""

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
                    return
            except Exception as e:
                if attempt < max_retries:
                    wait = backoff * (attempt + 1)
                    print(f"[LLM] Non-stream attempt {attempt+1} failed: {e}, retry in {wait}s", flush=True)
                    time.sleep(wait)
                else:
                    yield f" Error: non-streaming failed after retries: {e} ", "error"
                    return
        return

    endpoint = url.rstrip("/") + ("/api/chat" if server_type == "ollama" else "/v1/chat/completions")
    all_msgs = [{"role": "system", "content": system}] + list(messages)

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
    else:
        payload = {
            "model": model,
            "messages": all_msgs,
            "stream": True,
            "temperature": float(options.get("temperature", 0.7)),
        }

    suppress_thinking = bool(options.get("suppress_thinking", True))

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
                content = delta.get("content", "") or ""
                if not content:
                    content = choices[0].get("text", "") or ""
                if content:
                    out.append((content, "content"))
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
                endpoint, json=payload, stream=True,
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
                headers={"Content-Type": "application/json"},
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
        fail_reason = f"{type(e).__name__}: {e}"
        print(f"[LLM] Streaming error: {fail_reason}", flush=True)

    if cancelled:
        yield None, "cancelled"
        return

    if stream_failed and not accumulated_content.strip():
        if options.get("stream_fallback", True):
            max_retries = int(options.get("max_retries", 2))
            backoff = float(options.get("retry_backoff", 2.0))
            print(f"[LLM] Stream failed, trying non-streaming (timeout={fallback_timeout:.0f}s)...", flush=True)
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
                except Exception as e2:
                    fail_reason += f" | fallback#{attempt+1}: {e2}"
                    if attempt < max_retries:
                        wait = backoff * (attempt + 1)
                        print(f"[LLM] Non-stream attempt {attempt+1} failed: {e2}, retry in {wait}s", flush=True)
                        time.sleep(wait)
            yield f" Error: stream failed, fallback also failed: {fail_reason} ", "error"
        else:
            yield f" Error: {fail_reason} ", "error"
    elif stream_failed and accumulated_content.strip():
        print(f"[LLM] Stream interrupted after {len(accumulated_content)} chars: {fail_reason}", flush=True)

def test_server_connection(url, server_type, timeout=5):
    try:
        test_url = url.rstrip("/") + ("/api/tags" if server_type == "ollama" else "/v1/models")
        req = urllib.request.Request(test_url, method="GET")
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

def list_models(url, server_type, timeout=5):
    try:
        test_url = url.rstrip("/") + ("/api/tags" if server_type == "ollama" else "/v1/models")
        if REQUESTS_AVAILABLE:
            r = requests.get(test_url, timeout=timeout)
            r.raise_for_status()
            data = r.json()
        else:
            req = urllib.request.Request(test_url, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        if server_type == "ollama":
            return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
        else:
            return [m.get("id", "") for m in data.get("data", []) if m.get("id")]
    except Exception as e:
        print(f"[Sepian] list_models error: {e}")
        return []
