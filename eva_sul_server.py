#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eva_sul_server.py — run a Sepian node as the SUL *server* on the LAN.

A node starts its SUL link as a client (it dials out to
sepian_config.EVA_HOST:EVA_SUL_PORT), so on a two-node setup the other
node has to be listening. Run this there:

    python3 eva_sul_server.py --port 9999

Framing is newline-delimited JSON, matching sepian_sul.SepianSUL. Note the
old ad-hoc bridge wrote bare JSON with no delimiter and parsed whole recv()
buffers; that breaks as soon as TCP splits or coalesces a message, which
for diff-sized payloads was guaranteed.

The server accepts many peers and re-accepts forever, so a node restarting
does not take the listener down with it.
"""

import argparse
import json
import logging
import os
import signal
import socket
import sys
import urllib.request
import threading
import time

logger = logging.getLogger("EvaSUL")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [EvaSUL] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

MAX_LINE_BYTES = 8 * 1024 * 1024

# Peer relay limits. Silence is the default: a node only speaks up when it
# holds something specific, and these bound how often that may happen.
RELAY_COOLDOWN = 12.0        # seconds between outbound relays
MAX_RELAY_ROUNDS = 3         # stop a conversation ping-ponging


def build_diff(payload, limit=4000):
    """Prefer a real diff; fall back to old/new text from the payload."""
    diff = payload.get("diff") or ""
    if not diff:
        old = payload.get("old_text") or ""
        new = payload.get("new_text") or ""
        diff = f"--- old\n{old}\n+++ new\n{new}"
    if len(diff) > limit:
        diff = diff[:limit] + "\n... [truncated]"
    return diff


def ask_llm(url, model, prompt, timeout):
    """Ask the local model for one word. Returns (verdict, raw_text).

    Any failure degrades to 'manual' so an unreachable model can never
    silently approve a change.
    """
    body = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0},
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        logger.error(f"LLM unreachable ({e}) -> replying MANUAL")
        return "manual", f"LLM unreachable: {e}"

    text = (data.get("response") or "").strip()
    upper = text.upper()
    # Check REJECT before APPROVE so a reply like "NOT APPROVE" is a reject.
    if "REJECT" in upper:
        return "reject", text[:300]
    if "APPROVE" in upper:
        return "approve", text[:300]
    return "manual", text[:300] or "no verdict returned"


def gather_context(limit=2500):
    """Collect this node's own state so the model has something to reason
    from.

    Without this the relay asks a bare model "do you know anything about
    this?", which it can only answer NO to — it has no access to anything
    this node actually did. Grounding it in the real audit log, recent
    conversation and notes is what turns the relay from a formality into
    an actual memory.
    """
    parts = []
    home = os.path.expanduser("~")

    # Recent self-dev decisions: what this node has been doing.
    audit = os.path.join(home, "sepian_server_mount", "self_dev_audit.jsonl")
    try:
        with open(audit, "r", encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
        for ln in lines[-6:]:
            try:
                rec = json.loads(ln)
                parts.append(
                    f"- {rec.get('ts', '?')[:19]} {rec.get('event')} "
                    f"{rec.get('path', '')}"
                    + (f" ({rec.get('reason')})" if rec.get("reason") else "")
                )
            except ValueError:
                continue
    except (OSError, IOError):
        pass

    # Recent conversation turns.
    chat = os.path.join(home, "sepian_server_mount", "chat_history.json")
    try:
        with open(chat, "r", encoding="utf-8") as f:
            hist = json.load(f)
        for m in hist[-6:]:
            content = str(m.get("content", "")).replace("\n", " ")[:180]
            if content:
                parts.append(f"- {m.get('role')}: {content}")
    except (OSError, IOError, ValueError):
        pass

    # Any notes the operator left for this node.
    for rel in ("Sepian_Collaboration/ledger.md", "EvaLegionApple/sepianDNA.md"):
        try:
            with open(os.path.join(home, rel), "r", encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                parts.append(f"- {rel}: {text[:400]}")
        except (OSError, IOError):
            continue

    if not parts:
        return "(no local state available)"
    blob = "\n".join(parts)
    return blob[-limit:]


def ask_relay(url, model, utterance, node_name, peer_name, timeout,
              limit=500):
    """Decide whether this node holds anything relevant to add.

    Returns a short answer, or None to stay silent. Silence is the default:
    a node with nothing specific to say says nothing, so David never gets
    two competing answers.
    """
    prompt = (
        f"You are {node_name}, one node in a two-node system. Your partner "
        f"is {peer_name}.\n\n"
        f"David just said this to {peer_name}: \"{utterance}\"\n\n"
        f"YOUR LOCAL STATE (the only things you actually know):\n"
        f"{gather_context()}\n\n"
        f"Based ONLY on your local state above, do you hold information "
        f"that would genuinely help answer David's question? Answer NO if "
        f"your state does not contain it — silence is much better than "
        f"padding or inventing something.\n"
        f"If YES, reply with one or two sentences of specific, useful "
        f"information drawn from your state, and nothing else."
    )
    body = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.2},
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        logger.warning(f"relay LLM unavailable ({e}); staying quiet")
        return None

    text = (data.get("response") or "").strip()
    if not text:
        return None
    upper = text.upper()
    if upper.startswith("NO") or upper in ("N/A", "NONE"):
        return None
    if upper.startswith("YES"):
        _, _, rest = text.partition("\n")
        return (rest.strip() or text).strip()[:limit]
    return text[:limit]


def read_frame(conn, buf):
    """Pull one newline-delimited JSON frame off the buffer.

    Returns (frame_or_None, new_buf). None means 'need more bytes'; a
    frame of None with an exhausted buffer means the peer closed.
    """
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        if not line.strip():
            continue
        try:
            return json.loads(line.decode("utf-8")), buf
        except (ValueError, UnicodeDecodeError) as e:
            logger.warning(f"dropping unparseable frame: {e}")
            return read_frame(conn, buf)      # keep going, do not die
    if len(buf) > MAX_LINE_BYTES:
        logger.error("frame exceeded size limit; dropping peer")
        return None, b""
    return None, buf


def read_frame_blocking(conn, buf, timeout=None):
    """Like read_frame but pulls more bytes when the buffer has no frame."""
    conn.settimeout(timeout)
    try:
        while True:
            frame, buf = read_frame(conn, buf)
            if frame is not None:
                return frame, buf
            chunk = conn.recv(65536)
            if not chunk:
                return None, buf
            buf += chunk
    except OSError:
        return None, buf
    finally:
        conn.settimeout(None)


def send_frame(conn, obj):
    data = json.dumps(obj).encode("utf-8") + b"\n"
    conn.sendall(data)


def handle_peer(conn, addr, node_name, on_event, on_ready=None, on_close=None):
    logger.info(f"peer connected from {addr[0]}")
    buf = b""
    # Identity handshake, so we can attribute what arrives.
    conn.settimeout(10)
    try:
        frame, buf = read_frame_blocking(conn, buf, timeout=10)
    except OSError:
        frame = None
    peer = addr[0]
    if isinstance(frame, dict) and frame.get("type") == "hello":
        peer = frame.get("name", addr[0])
        logger.info(f"peer identified as '{peer}'")
        try:
            send_frame(conn, {"type": "hello", "name": node_name,
                              "role": "server"})
        except OSError:
            return
    else:
        logger.info("peer sent no handshake; treating as anonymous")
    if on_ready is not None:
        on_ready(conn)

    count = 0
    while True:
        frame, buf = read_frame_blocking(conn, buf, timeout=None)
        if frame is None:
            break
        if not isinstance(frame, dict):
            continue
        if frame.get("type") == "hello":
            continue
        count += 1
        sender = frame.get("sender", peer)
        event = frame.get("event_name", "?")
        logger.info(f"#{count} '{event}' from {sender}")
        try:
            on_event(frame, origin=conn)
        except Exception as e:
            logger.error(f"handler error: {e}")
    logger.info(f"peer '{peer}' disconnected after {count} message(s)")
    if on_close is not None:
        on_close(conn)
    try:
        conn.close()
    except OSError:
        pass


def main(argv=None):
    p = argparse.ArgumentParser(description="Sepian SUL server")
    p.add_argument("--bind", default=os.environ.get("SUL_BIND", "0.0.0.0"))
    p.add_argument("--port", type=int,
                   default=int(os.environ.get("SUL_PORT", "9999")))
    p.add_argument("--name", default=os.environ.get("SEPIAN_NODE_NAME", "Eva"))
    p.add_argument("--echo", action="store_true",
                   help="echo every unhandled event back, for testing")
    p.add_argument("--mode", choices=("auto", "approve", "reject"), default="auto",
                   help="auto = ask the local model; approve/reject = force "
                        "that verdict (staging)")
    # A node's own Ollama may only hold :cloud models, which return 401
    # without an API key. Point SUL_LLM_URL / OLLAMA_URL at an Ollama that
    # can serve them; the default is loopback so no peer address is baked in.
    p.add_argument("--llm-url",
                   default=os.environ.get(
                       "SUL_LLM_URL",
                       os.environ.get("OLLAMA_URL",
                                      "http://127.0.0.1:11434/api/generate")))
    p.add_argument("--llm-model",
                   default=os.environ.get("OLLAMA_MODEL", "gpt-oss:120b-cloud"))
    p.add_argument("--llm-timeout", type=int, default=90)
    p.add_argument("--signal-file",
                   default=os.environ.get("SEPIAN_PERSON_SIGNAL", ""),
                   help="person-detector signal file to push to connected "
                        "peers as person_signal events (default: env "
                        "SEPIAN_PERSON_SIGNAL; empty = off)")
    args = p.parse_args(argv)
    signal_file = str(args.signal_file or "").strip()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.bind, args.port))
    srv.listen(8)
    logger.info(f"listening on {args.bind}:{args.port} as '{args.name}'")
    print(f"[EvaSUL] Listening on {args.bind}:{args.port} — node "
          f"'{args.name}'. Ctrl-C to stop.", flush=True)

    # ------------------------------------------------------------------
    # Audit evaluation
    # ------------------------------------------------------------------
    # Adam sends 'request_ai_audit' whenever a write or test needs
    # approval. Eva's job is to judge the change and answer with
    # 'audit_result', which Adam's EvaApprovalPlugin turns into an
    # apply/reject/prompt-the-human decision.
    #
    # Verdict contract:
    #   approve -> Adam applies the edit automatically
    #   reject  -> Adam drops it
    #   manual  -> Adam shows the human modal
    # Anything unrecognised degrades to 'manual' rather than approving, so
    # a confused evaluator can never wave a change through.

    def decide(frame):
        payload = frame.get("payload") or {}
        edit_id = payload.get("edit_id")
        kind = payload.get("kind") or payload.get("type") or "edit"
        path = payload.get("path") or "?"
        rationale = payload.get("rationale") or "(none given)"

        if args.mode in ("approve", "reject"):
            verdict = args.mode
            reason = f"{args.mode} mode forced by configuration"
            logger.info(f"{edit_id}: {verdict} ({reason})")
            return verdict, reason, edit_id

        prompt = (
            "You are Eva, the security auditor for another Sepian node named "
            "Adam. You decide whether a proposed change is safe to apply "
            "automatically.\n\n"
            f"CHANGE TYPE: {kind}\n"
            f"PATH: {path}\n"
            f"ADAM'S RATIONALE: {rationale}\n\n"
            f"DIFF:\n{build_diff(payload)}\n\n"
            "Reply with APPROVE if the change is safe, sensible, and limited "
            "to the stated intent.\n"
            "Reply with REJECT if it is destructive, deceptive, exfiltrates "
            "data, touches credentials, or clearly contradicts the rationale.\n"
            "Reply with MANUAL if you are unsure, or the change is unusually "
            "large or sensitive.\n\n"
            "Answer with exactly one word (APPROVE, REJECT, or MANUAL) and "
            "nothing else."
        )
        verdict, response = ask_llm(args.llm_url, args.llm_model, prompt,
                                    args.llm_timeout)
        logger.info(f"{edit_id}: {verdict.upper()} — {response[:120]}")
        return verdict, response, edit_id

    _peers = []
    _peers_lock = threading.Lock()
    _send_locks = {}
    stop = threading.Event()

    def _send(conn, obj):
        """Send one frame under a per-connection lock (safe across threads)."""
        with _peers_lock:
            lock = _send_locks.get(conn)
            if lock is None:
                lock = threading.Lock()
                _send_locks[conn] = lock
        try:
            with lock:
                send_frame(conn, obj)
            return True
        except OSError:
            return False

    def on_event(frame, origin=None):
        event = frame.get("event_name")
        payload = frame.get("payload") or {}
        sender = frame.get("sender", "peer")

        if event == "request_ai_audit":
            verdict, response, edit_id = decide(frame)
            reply = {
                "sender": args.name,
                "event_name": "audit_result",
                "payload": {
                    "edit_id": edit_id,
                    "verdict": verdict,
                    "response": response,
                },
            }
            targets = [origin] if origin is not None else list(_peers)
            for conn in targets:
                if not _send(conn, reply):
                    logger.error("could not deliver verdict")
            return

        if event == "ping":
            for conn in ([origin] if origin else list(_peers)):
                _send(conn, {"sender": args.name,
                             "event_name": "pong",
                             "payload": {}})
            return

        # ---- peer relay -------------------------------------------------
        # Adam spoke to David and offered us a copy of the utterance. Speak
        # up only if we actually hold something relevant.
        if event == "peer_speak":
            utterance = (payload.get("utterance") or "").strip()[:600]
            if not utterance:
                return
            # Rate limit: a burst of speech must not become a burst of
            # relay work.
            with _relay_lock:
                now = time.time()
                last = _relay_state["last"]
                if last and (now - last) < RELAY_COOLDOWN:
                    return
                _relay_state["last"] = now
            answer = ask_relay(args.llm_url, args.llm_model, utterance,
                               args.name, sender, args.llm_timeout)
            if not answer:
                logger.info(f"nothing relevant to add for {sender}")
                return
            logger.info(f"relaying relevant info to {sender}")
            with _relay_lock:
                if _relay_state["rounds"] >= MAX_RELAY_ROUNDS:
                    logger.info("round cap reached, staying quiet")
                    return
                _relay_state["rounds"] += 1
            for conn in ([origin] if origin else list(_peers)):
                if not _send(conn, {
                        "sender": args.name,
                        "event_name": "peer_share",
                        "payload": {"text": answer,
                                    "for": sender,
                                    "re": utterance[:120]},
                }):
                    logger.error("could not deliver share")
            return

        # A share is the peer already having spoken up. Terminal: never
        # re-judge it here, or the two nodes bounce the same text forever.
        if event in ("peer_share", "peer_note"):
            logger.info(f"{sender} {event}: {str(payload.get('text'))[:120]}")
            return

        logger.info(f"unhandled event '{event}' from {sender}")

        if args.echo:
            reply = dict(frame)
            reply["sender"] = args.name
            reply["echoed_by"] = args.name
            targets = [origin] if origin is not None else list(_peers)
            for conn in targets:
                _send(conn, reply)

    # Relay state. A cooldown plus a round cap stop two nodes from trading
    # the same information back and forth indefinitely. Held in a dict so
    # the nested handlers can mutate it without rebinding a closure
    # variable (which 'global' would not fix and 'nonlocal' would make
    # easy to get wrong).
    _relay_lock = threading.Lock()
    _relay_state = {"rounds": 0, "last": 0.0}

    def _read_signal_file():
        """The local person-detector signal, or None when nobody is seen."""
        if not signal_file:
            return None
        try:
            with open(signal_file, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    def _signal_frame(data):
        return {
            "sender": args.name,
            "event_name": "person_signal",
            "payload": {"present": bool(data), "signal": data or {}},
        }

    def _on_ready(conn):
        """Track a peer and send it the current presence signal at once."""
        with _peers_lock:
            if conn not in _peers:
                _peers.append(conn)
        if signal_file:
            _send(conn, _signal_frame(_read_signal_file()))

    def _on_close(conn):
        with _peers_lock:
            if conn in _peers:
                _peers.remove(conn)
            _send_locks.pop(conn, None)

    def _watch_signal():
        """Push the person detector's signal to connected peers on change."""
        last_raw = ""
        while not stop.is_set():
            data = _read_signal_file()
            raw = json.dumps(data, sort_keys=True) if data else ""
            if raw != last_raw:
                last_raw = raw
                frame = _signal_frame(data)
                with _peers_lock:
                    targets = list(_peers)
                for conn in targets:
                    _send(conn, frame)
            time.sleep(0.15)

    def shutdown(signum, _frame):
        logger.info("shutting down")
        stop.set()
        try:
            srv.close()
        except OSError:
            pass

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    if signal_file:
        threading.Thread(target=_watch_signal, daemon=True,
                         name="person-signal").start()
        logger.info(f"pushing person signal from {signal_file}")

    while not stop.is_set():
        try:
            srv.settimeout(1.0)
            conn, addr = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(
            target=handle_peer,
            args=(conn, addr, args.name, on_event),
            kwargs={"on_ready": _on_ready, "on_close": _on_close},
            daemon=True).start()

    logger.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
