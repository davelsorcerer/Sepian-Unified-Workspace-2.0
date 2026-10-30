#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
peer_relay.py — active, bidirectional context sharing between Sepian nodes.

Sits alongside SUL so the two nodes can help each other in conversation.

How it works
------------
When David speaks to a node, that node sends a light copy of the utterance
to its peer. The peer does NOT answer automatically. It only speaks up if
it actually holds something relevant, which is judged by asking its own
local model a narrow question. Silence is the default: a node that has
nothing to add says nothing, and David never sees a second answer.

This matters because a naive "always reply" design makes both nodes talk
over each other and over David.

Loop safety
-----------
Relayed text is marked and never re-relayed, so A -> B -> A cannot ping
pong. A cooldown and a per-session round cap bound bursts.

Verbs
-----
  speak     David said something to this node
  share     This node proactively offers information
  note      A one-way note from the peer, no reply expected
"""

import json
import logging
import os
import queue
import threading
import time
import urllib.error
import urllib.request

logger = logging.getLogger("PeerRelay")
if not logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("[RELAY] %(levelname)s: %(message)s"))
    logger.addHandler(_h)
    logger.setLevel(logging.INFO)
    logger.propagate = False

MAX_UTTERANCE_CHARS = 600
MAX_REPLY_CHARS = 500
RELAY_COOLDOWN = 12.0        # seconds between outbound relays
MAX_ROUNDS_PER_SESSION = 3   # stop a conversation from ping-ponging
CONTEXT_CHARS = 2500         # how much local state to show the model


def gather_context(home=None, limit=CONTEXT_CHARS):
    """Collect this node's own state so the model has something to reason
    from.

    Without this the relay asks a bare model "do you know anything about
    this?", which it can only answer NO to — it has no access to anything
    this node actually did. Grounding it in the real audit log, recent
    conversation and notes is what turns the relay from a formality into
    an actual memory.
    """
    parts = []
    home = home or os.path.expanduser("~")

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
    except OSError:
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
    except (OSError, ValueError):
        pass

    # Any notes the operator left for this node.
    for rel in ("Sepian_Collaboration/ledger.md",
                "Public/bridge_updates.md"):
        try:
            with open(os.path.join(home, rel), "r", encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                parts.append(f"- {rel}: {text[:400]}")
        except OSError:
            continue

    if not parts:
        return "(no local state available)"
    return "\n".join(parts)[-limit:]


class PeerRelay:
    """Shares conversation context with the peer node, selectively."""

    def __init__(self, app=None, bus=None, sul=None, node_name="Adam",
                 peer_name="Eva", llm_url=None, llm_model=None,
                 enabled=True, inject=None):
        self.app = app
        self.bus = bus
        self.sul = sul
        # inject(text) drops the peer's words into this node's own
        # conversation so the main model can actually use them. Without it
        # the information is shown on screen but never reaches an answer.
        self.inject = inject
        self.node_name = node_name
        self.peer_name = peer_name
        self.llm_url = llm_url or os.environ.get(
            "RELAY_LLM_URL", "http://localhost:11434/api/generate")
        self.llm_model = llm_model or os.environ.get(
            "RELAY_LLM_MODEL", "gemma4:cloud")
        self.enabled = enabled
        self.peer_available = False

        self._lock = threading.Lock()
        self._last_relay = 0.0
        self._rounds = 0
        self._session_seen = set()
        self._inflight = threading.Event()
        self._inflight.clear()

    # ------------------------------------------------------------------
    # Outbound: tell the peer what was said
    # ------------------------------------------------------------------

    def on_user_speech(self, text):
        """Called when David speaks to this node. Offers the peer context."""
        if not self.enabled or not text:
            return False
        if not self.sul or not self.sul.is_connected():
            return False
        clean = (text or "").strip()
        if not clean:
            return False

        # Rate limit: a burst of speech must not become a burst of relays.
        now = time.time()
        with self._lock:
            if self._last_relay and (now - self._last_relay) < RELAY_COOLDOWN:
                logger.debug("relay suppressed by cooldown")
                return False
            self._last_relay = now

        packet = {
            "sender": self.node_name,
            "event_name": "peer_speak",
            "payload": {
                "utterance": clean[:MAX_UTTERANCE_CHARS],
                "from": self.node_name,
            },
        }
        if not self.sul.send(packet):
            return False
        logger.info(f"relayed speech to {self.peer_name}")
        return True

    # ------------------------------------------------------------------
    # Inbound: the peer asked whether we know anything useful
    # ------------------------------------------------------------------

    def handle_peer_packet(self, message):
        """Handle an inbound peer packet. Returns True if it was ours."""
        event = message.get("event_name")
        if event not in ("peer_speak", "peer_share", "peer_note"):
            return False

        # Anything the peer forwarded must never be re-relayed, or the two
        # nodes will bounce the same text back and forth forever.
        payload = dict(message.get("payload") or {})
        if payload.get("relayed"):
            logger.info("ignoring relayed packet to prevent a loop")
            return True

        sender = message.get("sender", self.peer_name)
        utterance = payload.get("utterance") or payload.get("text") or ""
        if not utterance.strip():
            return True

        if event == "peer_note":
            self._absorb(sender, "shared a note", utterance)
            return True

        # A share is the peer already having decided this is relevant and
        # speaking up. It is terminal: surface it and stop. Re-judging it
        # here would either discard it ("nothing to add") or bounce it back,
        # which is the exact ping-pong this module exists to prevent.
        if event == "peer_share":
            logger.info(f"{sender} volunteered information")
            self._absorb(sender, "volunteered", utterance)
            return True

        # Decide whether we actually hold something relevant. The question
        # is deliberately narrow so a "no" is cheap and common.
        answer = self._ask_relevant(utterance, sender)
        if not answer:
            logger.info(f"nothing relevant to add for {sender}")
            return True

        logger.info(f"relaying relevant info to {sender}")
        with self._lock:
            if self._rounds >= MAX_ROUNDS_PER_SESSION:
                logger.info("round cap reached, staying quiet")
                return True
            self._rounds += 1
        self.sul.send({
            "sender": self.node_name,
            "event_name": "peer_share",
            "payload": {
                "text": answer[:MAX_REPLY_CHARS],
                "for": sender,
                "re": utterance[:120],
            },
        })
        self._absorb(sender, "shared with", answer)
        return True

    def _absorb(self, sender, action, text):
        """Show peer information and feed it into our own conversation.

        Both halves matter. Displaying alone means the user sees the words
        but the model answering David has no idea they exist; injecting
        alone means it is answered silently.
        """
        self._offer_to_ui(f"{sender} {action}", text)
        if self.inject is None:
            return
        try:
            self.inject(text)
        except Exception as e:
            logger.warning(f"could not inject peer text: {e}")

    # ------------------------------------------------------------------
    # Relevance check
    # ------------------------------------------------------------------

    def _ask_relevant(self, utterance, sender):
        """Ask the local model whether this node has something to add.

        Returns a short answer, or None to stay silent.
        """
        prompt = (
            f"You are {self.node_name}, one node in a two-node system. Your "
            f"partner is {self.peer_name}.\n\n"
            f"David just said this to {self.node_name}: \"{utterance}\"\n\n"
            f"YOUR LOCAL STATE (the only things you actually know):\n"
            f"{gather_context()}\n\n"
            f"Based ONLY on your local state above, do you hold information "
            f"that would genuinely help answer David's question? Answer NO "
            f"if your state does not contain it — silence is much better "
            f"than padding or inventing something.\n"
            f"If YES, reply with one or two sentences of specific, useful "
            f"information drawn from your state, and nothing else."
        )
        text = self._ask_llm(prompt)
        if not text:
            return None
        upper = text.strip().upper()
        if upper.startswith("NO") or upper in ("N/A", "NONE"):
            return None
        if upper.startswith("YES"):
            # Take the sentence after the YES.
            _, _, rest = text.partition("\n")
            body = rest.strip() or text
            return body.strip()[:MAX_REPLY_CHARS]
        # A direct sentence is treated as the answer.
        return text.strip()[:MAX_REPLY_CHARS]

    def _ask_llm(self, prompt, timeout=45):
        if self._inflight.is_set():
            logger.debug("LLM busy, staying quiet")
            return None
        self._inflight.set()
        try:
            body = json.dumps({
                "model": self.llm_model,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.2},
            }).encode("utf-8")
            req = urllib.request.Request(
                self.llm_url, data=body,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return (data.get("response") or "").strip()
        except (urllib.error.URLError, OSError, ValueError,
                TimeoutError) as e:
            logger.warning(f"relay LLM unavailable: {e}")
            return None
        except Exception as e:
            logger.warning(f"relay LLM error: {e}")
            return None
        finally:
            self._inflight.clear()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _offer_to_ui(self, title, body):
        """Show peer traffic in the chat panel, on the Tk thread."""
        app = self.app
        if app is None:
            return
        try:
            after = getattr(app, "_after", None)
            fn = lambda: self._display(title, body)
            if callable(after):
                after(0, fn)
            else:
                fn()
        except Exception as e:
            logger.warning(f"could not display relay: {e}")

    def _display(self, title, body):
        app = self.app
        try:
            app._display(title, body, system=False)
        except Exception:
            pass

    def new_session(self):
        """Call when a new conversation starts, to re-arm the round cap."""
        with self._lock:
            self._rounds = 0
            self._last_relay = 0.0
        logger.info("relay session reset")

    def status(self):
        connected = bool(self.sul and self.sul.is_connected())
        with self._lock:
            rounds = self._rounds
        return (f"peer relay {'on' if self.enabled else 'off'} | "
                f"{self.node_name} <-> {self.peer_name} | "
                f"link {'up' if connected else 'down'} | "
                f"rounds {rounds}/{MAX_ROUNDS_PER_SESSION} | "
                f"speaking {'on' if self.enabled else 'off'}")
