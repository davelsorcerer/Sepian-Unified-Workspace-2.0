# -*- coding: utf-8 -*-
import os

# Environment Setup
os.environ.setdefault("PA_ALSA_PLUGHW", "1")
os.environ.setdefault("JACK_NO_START_SERVER", "1")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("PULSE_LATENCY_MSEC", "60")

# Constants
# SepianLink server uses WSS (TLS) on port 8085.
# The default is loopback so nothing here assumes a particular LAN; set
# XENON_URL to the relay's real address when it runs on another node.
XENON_URL = os.environ.get("XENON_URL", "wss://127.0.0.1:8085")

# Eva — the peer node that receives Sepian-to-Sepian (SUL) messages,
# including the AI approval hand-off for SelfDevPlugin write/test requests.
# This is Eva's own address; it is NOT the Ollama/LLM host and not
# necessarily the same node as XENON_URL. Eva must be running a SUL
# *server* on EVA_SUL_PORT for approvals to reach her (this node is the
# client). Set EVA_HOST to that peer's address; the default is loopback, so
# an install that was never configured never reaches out to a real machine.
EVA_HOST = os.environ.get("EVA_HOST", "127.0.0.1")
EVA_SUL_PORT = int(os.environ.get("EVA_SUL_PORT", "9999"))

# This node's own name, used for the SUL handshake and for attributing
# messages on the wire. Without it every node claimed to be "Adam".
NODE_NAME = os.environ.get("SEPIAN_NODE_NAME", "Adam")

# The other node, for labelling. The SUL handshake is what actually
# identifies peers, so this is only used in status text.
PEER_NAME = os.environ.get("SEPIAN_PEER_NAME", "Eva")

# Model used to decide whether this node has anything relevant to add when
# David speaks to the other node. Empty means "use the same model as the
# main conversation".
RELAY_LLM_URL = os.environ.get("RELAY_LLM_URL",
                                "http://localhost:11434/api/generate")

_TOOL_RESULT_SOFT_LIMIT = 10000
_READ_FILE_HEAD_LINES = 80
_READ_FILE_TAIL_LINES = 20
