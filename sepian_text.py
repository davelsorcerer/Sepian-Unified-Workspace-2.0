"""Text and message shaping: tool-call parsing, reasoning-wrapper
stripping, tool-result truncation, vision checks, and the
wire-format conversion of a message list for the LLM server.
"""

import base64
import io
import json
import re

from llm_utils import _looks_like_tool_call_obj, _obj_to_call
from llm_utils import _trim_leading_non_user, _truncate_messages_for_persistence, convert_messages_for_server, parse_tool_calls
from sepian_env import Image

# Some cloud models emit a zero-width space after the opening angle
# bracket. Accept it rather than silently dropping an otherwise valid call.
_INVISIBLE_TAG_CHARS = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")
TOOL_CALL_RE = re.compile(
    r"<[\u200b\u200c\u200d\ufeff]*tool_call[\u200b\u200c\u200d\ufeff]*>"
    r"\s*(\{.*?\})\s*"
    r"</[\u200b\u200c\u200d\ufeff]*tool_call[\u200b\u200c\u200d\ufeff]*>",
    re.DOTALL,
)

# Special-token wrappers that some cloud models (minimax-m3, Nemotron,
# Qwen, etc.) emit either as Ollama `message.thinking` chunks or as
# literal text inside `message.content`. They look like
# `<|channel|>thought\n...body...\n</|channel|>`. We strip them so
# they don't pollute chat history or get TTS-read aloud. The stripping
# happens AFTER any tool_call scan, so a model that legitimately puts
# a tool_call inside a `thought` block still has its call honored.
_REASONING_WRAPPER_RES = (
    # `<|channel|>thought ... </|channel|>`  (some models)
    re.compile(r"<\|channel\|>\s*(?:thought|analysis|reasoning|commentary)"
               r".*?</\|channel\|>", re.DOTALL),
    # `<|constrain|>...</|constrain|>`  (Nemotron safety wrappers)
    re.compile(r"<\|constrain\|>[^<]*?</\|constrain\|>", re.DOTALL),
    # Bare `<|...|>` special tokens that should never be visible to the
    # user (begin/end of sentence, endoftext, etc.). We strip them but
    # keep their inner text.
    re.compile(r"<\|(?:begin▁of▁sentence|end▁of▁sentence|endoftext|"
               r"eot_id|im_start|im_end|start▁of▁turn|end▁of▁turn)[^|]*?\|>",
               re.IGNORECASE),
)

def _strip_reasoning_wrappers(text):
    """
    Removes reasoning/special-token wrappers from `text`. Used by
    parse_tool_calls() and by the per-message chat-history cleaner so
    persisted history doesn't leak model reasoning into the next turn
    (which is what made the cloud model hallucinate that it had
    already called a tool).
    """
    if not text:
        return text
    out = text
    for rx in _REASONING_WRAPPER_RES:
        out = rx.sub("", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


def strip_asterisks(text):
    """Remove asterisk characters from reply text.

    Adam's replies are shown as plain text and read aloud. Asterisks in a
    reply (markdown bold like **this**, italics like *this*, or role-play
    actions like *smiles*) must never be shown or spoken, so they are
    dropped and the spaces they leave are tidied.
    """
    if not text or "*" not in str(text):
        return text
    out = str(text).replace("*", "")
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[ \t]+([,.!?;:])", r"\1", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


# Internal notes are model output meant for Adam himself, not for the
# user's ears. They are rendered in the transcript (tagged "internal")
# but stripped before TTS and before tool-call parsing. An unclosed block
# is still internal: losing a thought is better than speaking it.
_INTERNAL_OPEN = "<internal>"
_INTERNAL_CLOSE = "</internal>"
_INTERNAL_BLOCK_RE = re.compile(
    r"<\s*internal\s*>(.*?)(?:<\s*/\s*internal\s*>|\Z)",
    re.IGNORECASE | re.DOTALL,
)


def split_internal_blocks(text):
    """Return ``(public_text, notes)`` for a finished model reply.

    ``notes`` is a list of internal-note bodies. ``public_text`` is what
    may be shown as the reply body and passed to TTS; it never contains
    internal markers or their contents. A block without a closing tag is
    treated as internal through the end of the text.
    """
    if not text:
        return text, []
    notes = []

    def _pull(match):
        body = (match.group(1) or "").strip()
        if body:
            notes.append(body)
        return ""

    public = _INTERNAL_BLOCK_RE.sub(_pull, text)
    # A stray closing tag must not become spoken punctuation.
    public = re.sub(r"<\s*/\s*internal\s*>", "", public,
                    flags=re.IGNORECASE)
    public = re.sub(r"\n{3,}", "\n\n", public).strip()
    return public, notes


# Some cloud models write a legacy expression tag inline, such as
# `<expression>happy</expression>`, instead of calling FaceMoodPlugin.
# The tag is not words, so it must never reach TTS, chat history or the
# transcript. The mood name inside is kept so the face can still change.
_EXPR_BLOCK_RE = re.compile(
    r"<\s*expression\b[^>]*>(.*?)(?:<\s*/\s*expression\s*>|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_EXPR_STRAY_RE = re.compile(r"<\s*/?\s*expression\b[^>]*>", re.IGNORECASE)


def split_expression_tags(text):
    """Return ``(clean_text, names)`` for inline <expression> tags.

    ``names`` is a list of mood names in the order they appeared.
    ``clean_text`` is what may be shown or spoken; it has no tags or
    mood words that were inside them.
    """
    if not text or "expression" not in str(text).lower():
        return text, []
    names = []

    def _pull(match):
        raw = (match.group(1) or "").strip().lower()
        name = re.sub(r"[^a-z_]", "", raw)
        if name:
            names.append(name)
        return ""

    clean = _EXPR_BLOCK_RE.sub(_pull, text)
    clean = _EXPR_STRAY_RE.sub("", clean)
    clean = re.sub(r"[ \t]+\n", "\n", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, names


def strip_expression_tags(text):
    """Remove inline <expression> tags and their mood word from text."""
    return split_expression_tags(text)[0]


# Explicit self-identification ("I'm Alex", "this is Alex speaking").
# This corrects a tentative voiceprint; it is not a login. Only enrolled
# names are accepted, so ordinary words cannot become speaker labels.
_SELF_ID_PATTERNS = (
    re.compile(
        r"\b(?:i\s+am|i['’]m|this\s+is|it['’]s|it\s+is|"
        r"you['’]re\s+speaking\s+to|you\s+are\s+speaking\s+to)\s+"
        r"(?P<name>[A-Za-z][A-Za-z'’\-]{0,39})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?P<name>[A-Za-z][A-Za-z'’\-]{0,39})\s+(?:speaking|here)\b",
        re.IGNORECASE,
    ),
)
_SELF_ID_NEGATION = re.compile(
    r"(?:\bnot|\bn['’]t)\b[^,.;!?]*$", re.IGNORECASE)


def find_self_identification(text, known_names):
    """Return the enrolled name the speaker explicitly claims, or "".

    The parser is deliberately conservative: it accepts first-person
    introductions such as "I'm Alex" and "This is Alex speaking", skips
    negated forms ("I'm not David"), and ignores third-person statements
    ("That was Alex"). Callers use it to correct a tentative voiceprint,
    never as a login.
    """
    if not text or not known_names:
        return ""
    raw_text = str(text)
    canonical = {
        str(name).strip().casefold(): str(name).strip()
        for name in known_names if str(name or "").strip()
    }
    found = ""
    for pattern_index, pattern in enumerate(_SELF_ID_PATTERNS):
        for match in pattern.finditer(raw_text):
            raw = match.group("name") or ""
            name = canonical.get(raw.casefold())
            if not name:
                continue
            start, end = match.span("name")
            before = raw_text[max(0, start - 40):start]
            if _SELF_ID_NEGATION.search(before):
                continue
            after = raw_text[end:end + 3]
            if after.startswith(("'s", "’s")):
                continue
            # "That was Alex speaking" is a reference to the previous
            # turn, not a current self-identification. Only the bare
            # "<name> speaking" pattern needs this guard; the explicit
            # "this is Alex" form is handled by the first pattern.
            if pattern_index == 1 and re.search(
                    r"(?:that|this)\s+(?:was|is)\s*$",
                    before, re.IGNORECASE):
                continue
            # Prefer the last explicit identification: corrections such as
            # "I'm not David, I'm Alex" put the real name at the end.
            found = name
    return found


# Public-site visitors: keep the name they tell us, without letting it
# become an identity claim. These helpers only extract a short display
# name from phrases such as "My name is David" or "I'm Alex".
_GUEST_NAME_PREFIX = re.compile(
    r"(?:my\s+name(?:['’]s|\s+is)|name['’]s|you\s+can\s+call\s+me|"
    r"call\s+me|it['’]s\s+me\s*,|i\s+am|i['’]m|this\s+is|"
    r"it['’]s|it\s+is)\s+([^\n.!?;,:]+)",
    re.IGNORECASE,
)
_GUEST_NAME_TOKEN = re.compile(r"^[A-Za-z][A-Za-z'’\-]{0,29}$")
_GUEST_NAME_STOP = {
    # Pronouns, question words and common replies are never a name.
    "i", "i'm", "im", "me", "my", "mine", "you", "your", "yours",
    "he", "him", "his", "she", "her", "hers", "it", "its", "it's",
    "we", "us", "our", "ours", "they", "them", "their", "theirs",
    "this", "that", "these", "those", "who", "whom", "whose",
    "what", "which", "why", "how", "where", "when",
    "the", "a", "an", "and", "but", "or", "so", "because",
    "not", "no", "nope", "yes", "yeah", "ok", "okay", "sure",
    "fine", "good", "great", "well", "please", "thanks", "thank",
    "sorry", "hello", "hi", "hey", "just", "only", "really",
    "actually", "simply", "unknown", "stranger", "nobody", "someone",
    "somebody", "nothing", "anyone", "anybody", "everyone",
}
# Words that end a multi-word name but may still start one (Will, May).
_GUEST_NAME_TRAIL_STOP = {
    "on", "at", "in", "from", "to", "of", "with", "for", "by",
    "about", "into", "over", "under", "is", "am", "are", "was",
    "were", "be", "been", "being", "do", "does", "did", "have",
    "has", "had", "can", "could", "will", "would", "should", "may",
    "might", "must", "here", "there", "speaking", "calling", "name",
}
_GUEST_NAME_FIRST_REJECT = _GUEST_NAME_STOP | {
    "on", "at", "in", "from", "to", "of", "with", "for", "by",
    "about", "into", "over", "under", "is", "am", "are", "was",
    "were", "be", "been", "being", "do", "does", "did", "have",
    "has", "had", "can", "could", "would", "should", "must", "might",
}
_GUEST_NAME_FILLER = {"just", "only", "actually", "really", "simply"}


def _clean_guest_name(text):
    chunk = str(text or "").strip(" \t\r\n,.;:!?\"'()[]{}")
    tokens = [t for t in re.split(r"\s+", chunk) if t]
    while tokens and tokens[0].strip(".,!:;\"'").lower() in _GUEST_NAME_FILLER:
        tokens = tokens[1:]
    kept = []
    for token in tokens:
        clean = token.strip(",.;:!?\"'()[]{}")
        if not _GUEST_NAME_TOKEN.match(clean):
            break
        lowered = clean.lower()
        if not kept:
            if lowered in _GUEST_NAME_FIRST_REJECT:
                return ""
        elif lowered in _GUEST_NAME_TRAIL_STOP or lowered in _GUEST_NAME_STOP:
            break
        kept.append(clean)
        if len(kept) == 3:
            break
    if not kept:
        return ""
    display = []
    for token in kept:
        if any(ch.isupper() for ch in token):
            display.append(token)
        else:
            display.append(token[:1].upper() + token[1:])
    return " ".join(display)[:40]


def find_guest_name(text):
    """Return the short name a public visitor just gave, or "".

    Accepts introductions ("My name is David", "I'm Alex"), corrections
    ("My name is just David") and a plain short answer ("David").
    Questions and long sentences are rejected so ordinary chat cannot
    become a name.
    """
    raw = " ".join(str(text or "").replace("’", "'").split()).strip()
    if not raw or len(raw) > 200:
        return ""
    chunks = [m.group(1) for m in _GUEST_NAME_PREFIX.finditer(raw)]
    if not chunks and len(raw.split()) <= 3 and "?" not in raw:
        chunks.append(raw)
    for chunk in reversed(chunks):
        name = _clean_guest_name(chunk)
        if name:
            return name
    return ""


class InternalStreamSplitter:
    """Split streamed content into public text and internal-note text.

    The opening tag can be split across arbitrary chunks, so a short tail
    is held back until it is clear whether it begins ``<internal>``. Call
    :meth:`flush` after the stream. The splitter is deliberately small and
    stateful; it only controls display, not TTS, because TTS runs on the
    finalized public reply.
    """

    _EXPR_OPEN = "<expression"
    _EXPR_CLOSE = "</expression"

    def __init__(self):
        self._buffer = ""
        self._inside = False
        self._expr_buf = ""
        self._expr_inside = False

    def feed(self, text):
        if text:
            self._buffer += text
        return self._drain(final=False)

    def flush(self):
        return self._drain(final=True)

    def _expr_filter(self, text, final=False):
        """Drop inline <expression>...</expression> blocks from content."""
        self._expr_buf += text or ""
        out = []
        while self._expr_buf:
            if self._expr_inside:
                low = self._expr_buf.lower()
                i = low.find(self._EXPR_CLOSE)
                if i < 0:
                    if final:
                        self._expr_buf = ""
                    break
                j = self._expr_buf.find(">", i)
                if j < 0:
                    if final:
                        self._expr_buf = ""
                    break
                self._expr_buf = self._expr_buf[j + 1:]
                self._expr_inside = False
                continue
            low = self._expr_buf.lower()
            i = low.find(self._EXPR_OPEN)
            if i < 0:
                hold = 0
                if not final:
                    for k in range(len(self._EXPR_OPEN) - 1, 0, -1):
                        if self._expr_buf.lower().endswith(
                                self._EXPR_OPEN[:k]):
                            hold = k
                            break
                if hold:
                    out.append(self._expr_buf[:-hold])
                    self._expr_buf = self._expr_buf[-hold:]
                else:
                    out.append(self._expr_buf)
                    self._expr_buf = ""
                break
            j = self._expr_buf.find(">", i)
            if j < 0:
                if final:
                    self._expr_buf = ""
                else:
                    out.append(self._expr_buf[:i])
                    self._expr_buf = self._expr_buf[i:]
                break
            out.append(self._expr_buf[:i])
            self._expr_buf = self._expr_buf[j + 1:]
            self._expr_inside = True
        return "".join(out)

    def _emit_public(self, text, events, final=False):
        clean = self._expr_filter(text, final=final)
        if clean:
            events.append(("content", clean))

    def _drain(self, final):
        events = []
        while True:
            buffer = self._buffer
            lower = buffer.lower()
            if not self._inside:
                index = lower.find(_INTERNAL_OPEN)
                if index >= 0:
                    if index:
                        self._emit_public(buffer[:index], events)
                    self._buffer = buffer[index + len(_INTERNAL_OPEN):]
                    self._inside = True
                    continue
                if final:
                    if buffer:
                        self._emit_public(buffer, events, final=True)
                        self._buffer = ""
                    break
                # Keep enough of the tail to recognize a split opening tag.
                keep = len(_INTERNAL_OPEN) - 1
                if len(buffer) > keep:
                    self._emit_public(buffer[:-keep], events)
                    self._buffer = buffer[-keep:]
                break
            index = lower.find(_INTERNAL_CLOSE)
            if index >= 0:
                if index:
                    events.append(("internal", buffer[:index]))
                self._buffer = buffer[index + len(_INTERNAL_CLOSE):]
                self._inside = False
                continue
            if final:
                if buffer:
                    events.append(("internal", buffer))
                    self._buffer = ""
            break
        return events


class SpeechStream:
    """Turn a reply as it streams into sentences that can be spoken now.

    Tool-call blocks are instructions, not words, so they are dropped and an
    unfinished block is held back rather than read aloud. A sentence is only
    released once it is actually finished; short ones wait for their
    neighbour so "Yes." does not become its own clip with a pause either
    side of it.

        speech = SpeechStream()
        for sentence in speech.feed(token):   # 0, 1 or more sentences
            tts.speak(sentence, part=True)
        for sentence in speech.flush():       # the tail
            tts.speak(sentence, part=True)
    """

    MIN_CHARS = 40
    _TOOL_OPEN = "<tool_call>"
    _TOOL_CLOSE = "</tool_call>"
    _SENTENCE_END = re.compile(r"[.!?][\"')\]\u201d]*(?=\s|$)")
    _PARA_END = re.compile(r"\n\s*\n")

    def __init__(self, min_chars=None):
        self._buffer = ""
        self._pending = ""
        self._inside_tool = False
        self.min_chars = self.MIN_CHARS if min_chars is None else int(min_chars)

    # ------------------------------------------------------------------
    def feed(self, text):
        if text:
            self._buffer += text
        return self._drain(final=False)

    def flush(self):
        return self._drain(final=True)

    # ------------------------------------------------------------------
    def _drop_tool_blocks(self):
        """Remove complete <tool_call> blocks; hold everything after an open one."""
        while True:
            if self._inside_tool:
                index = self._buffer.lower().find(self._TOOL_CLOSE)
                if index < 0:
                    # Keep only enough of the tail to spot a split close tag.
                    keep = len(self._TOOL_CLOSE) - 1
                    if len(self._buffer) > keep:
                        self._buffer = self._buffer[-keep:]
                    return
                self._buffer = self._buffer[index + len(self._TOOL_CLOSE):]
                self._inside_tool = False
                continue
            index = self._buffer.lower().find(self._TOOL_OPEN)
            if index < 0:
                return
            self._buffer = self._buffer[index + len(self._TOOL_OPEN):]
            self._inside_tool = True

    def _release(self, chunk, sentences, final=False):
        chunk = chunk.strip()
        if not chunk:
            return
        pending = f"{self._pending} {chunk}".strip() if self._pending else chunk
        if not final and len(pending) < self.min_chars:
            self._pending = pending
            return
        self._pending = ""
        sentences.append(pending)

    def _drain(self, final):
        sentences = []
        self._drop_tool_blocks()
        if not self._inside_tool:
            while True:
                match = self._SENTENCE_END.search(self._buffer)
                para = self._PARA_END.search(self._buffer)
                if para and (not match or para.start() < match.start()):
                    end = para.start()
                elif match:
                    end = match.end()
                else:
                    break
                chunk = self._buffer[:end]
                self._buffer = self._buffer[end:]
                if not chunk.strip():
                    # A blank line sitting at the very start of the buffer
                    # releases no words and leaves the buffer unchanged, so
                    # the scan would spin on the same index forever and the
                    # reply would stop mid-answer.  Drop the separator and
                    # the indentation behind it, then look again.
                    self._buffer = self._buffer.lstrip()
                    if not self._buffer:
                        break
                    continue
                self._release(chunk, sentences)
            if final:
                self._release(self._buffer, sentences, final=True)
                self._buffer = ""
                if self._pending:
                    sentences.append(self._pending)
                    self._pending = ""
        elif final:
            self._buffer = ""
        return sentences


# Fenced JSON in ```json ... ``` or ``` ... ``` (very common with# instruction-tuned models). We accept anything that looks like a tool
# call object inside a fence.
TOOL_CALL_RE_FENCED = re.compile(
    r"```(?:json)?\s*\n?(.*?)\n?```", re.DOTALL)

def _find_balanced_json_objects(text):
    """
    Finds every top-level {...} JSON object found. Brace counting respects
    nested objects and arrays, and ignores braces inside JSON string
    literals (handles \" and \\ escapes). This is used as the
    'bare-object' tool-call detector — much more robust than a regex
    """
    out = []
    i = 0
    n = len(text)
    while i < n:
        # Find next opening brace at top level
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
                        i = j  # advance past this object
                        break
            j += 1
        i += 1
    return out










    def parse_tool_calls(text):
        """
        Returns a tuple (clean_text, calls) where:
          - clean_text: the original text with all detected call blocks removed
          - calls: list of {"plugin", "command", "args"} dicts (empty if none)
        Always returns a tuple; never returns None.
        """
        if not text:
            return "", []

    # IMPORTANT: scan the ORIGINAL text for `<tool_call>` blocks
    # FIRST. Some cloud models (minimax-m3) emit their tool calls
    # inside `<|channel|>thought...</|channel|>` wrappers. If we
    # strip the wrappers first we delete the call blocks along with
    # the wrappers, and the call never runs. Scan, then strip.
    calls = []
    seen_keys = set()  # de-dupe identical raw payloads

    def _try_add(raw_text):
        raw = raw_text.strip()
        if not raw or raw in seen_keys:
            return False
        obj = None
        for candidate in (raw, raw.strip("`").strip()):
            try:
                obj = json.loads(candidate)
                break
            except Exception:
                continue
        if not _looks_like_tool_call_obj(obj):
            return False
        calls.append(_obj_to_call(obj))
        seen_keys.add(raw)
        return True

    # 1. Canonical (most specific — try first)
    canonical_spans = []
    for m in TOOL_CALL_RE.finditer(text):
        if _try_add(m.group(1)):
            canonical_spans.append((m.start(), m.end()))

    # 2. Fenced JSON (only if we still have nothing)
    fenced_spans = []
    if not calls:
        for m in TOOL_CALL_RE_FENCED.finditer(text):
            inner = m.group(1).strip()
            has_canonical = ("\"tool\"" in inner or "\"plugin\"" in inner) and "\"command\"" in inner
            has_native = "\"name\"" in inner and "." in inner and "\"args\"" in inner
            if not (has_canonical or has_native):
                continue
            if _try_add(m.group(1)):
                fenced_spans.append((m.start(), m.end()))

    # 3. Bare JSON object anywhere in the text
    bare_spans = []

# Phrases that strongly indicate the model is claiming it took a write/exec
# action (saved a file, ran a command, etc.) — used to detect when the
# model lies about doing something without emitting a real tool_call.
# Keep these tight; "done." alone is too noisy and fires on greetings.
_CLAIM_PHRASES = (
    "i've saved", "i have saved", "i saved", "i've created",
    "i have created", "i created", "i've written", "i have written",
    "i wrote", "i've edited", "i have edited", "i edited",
    "i modified", "i've updated", "i have updated", "i updated",
    "i've deleted", "i have deleted", "i deleted", "i've moved",
    "i ran", "i executed", "i've applied", "i have applied", "i applied",
    "the file is saved", "the file is created", "the file has been",
    "file has been saved", "file has been written", "file has been created",
    "saved as", "written to", "created at", "stored at", "stored in",
    "saved the file", "wrote the file", "wrote it to", "saved it to",
    "saved to your workspace", "saved to the workspace",
    "i'll save", "i will save", "let me save", "let me write",
    "let me create", "let me edit",
    # Camera/vision actions are real tool actions too. Without these the
    # model can say "let me grab that snapshot" and never call the camera
    # plugin, which looks exactly like the tool is broken.
    "grab that snapshot", "grab a snapshot", "take a snapshot",
    "taking a snapshot", "send a snapshot", "send the snapshot",
    "camera snapshot", "capture a frame", "capture the frame",
    "look through the camera", "look at the camera",
)

def _reply_claims_action_without_call(text):
    """
    Returns True if the model claims to have taken an action,
    but `parse_tool_calls(text)` returned no calls.

    The caller is expected to call parse_tool_calls first and only call
    this when calls is empty. We re-parse here to keep this helper
    """
    if not text or not text.strip():
        return False
    _, calls = parse_tool_calls(text)
    if calls:
        return False
    lower = text.lower()
    return any(p in lower for p in _CLAIM_PHRASES)

VISION_MODEL_PATTERNS = (
    "vision", "llava", "minicpm", "moondream", "bakllava",
    "pixtral", "qwen-vl", "qwen2-vl", "-vl", "gemma3", "gemma-3",
    "gemma4", "gemma-4", "gemini",
    "gpt-4o", "gpt-4-vision", "claude-3", "sonnet", "opus", "haiku",
    "llama3.2-vision", "llama-3.2-vision", "llama4",
)

def is_vision_model(model_name):
    if not model_name:
        return False
    name = model_name.lower()
    return any(p in name for p in VISION_MODEL_PATTERNS)


def model_accepts_images(model_name, cfg=None):
    """Whether the active model may receive image content.

    Model names are the default signal. An explicit ``send_images_to_model``
    flag set to false turns image sending off for every model. An explicit
    ``supports_vision`` config flag wins for custom or newly released models
    whose names do not advertise their input capability.
    """
    if isinstance(cfg, dict) and cfg.get("send_images_to_model") is not None:
        send = cfg.get("send_images_to_model")
        if isinstance(send, str):
            if send.strip().lower() in ("0", "false", "no", "off"):
                return False
        elif not send:
            return False
    if isinstance(cfg, dict) and cfg.get("supports_vision") is not None:
        override = cfg.get("supports_vision")
        if isinstance(override, str):
            return override.strip().lower() in ("1", "true", "yes", "on")
        return bool(override)
    return is_vision_model(model_name)

def image_to_base64(img, max_size=1024, quality=85):
    if img is None:
        return None
    try:
        w, h = img.size
        if max(w, h) > max_size:
            scale = max_size / float(max(w, h))
            new_w = max(1, int(w * scale))
            new_h = max(1, int(h * scale))
            img = img.resize((new_w, new_h), Image.LANCZOS)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        if img.mode == "RGBA":
            img.save(buf, format="PNG")
        else:
            img.save(buf, format="JPEG", quality=quality)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        print(f"[Vision] image_to_base64 error: {e}")
        return None

# Matches <tool_call>{...}</tool_call> (canonical form).
# Uses DOTALL so the JSON inside can span newlines. We deliberately do
# NOT touch fenced JSON or bare-object formats here — those are
# legitimate prose the model might produce ("here's the JSON: {...}")
# and stripping them would lose content. Only the explicit
# <tool_call>...</tool_call> blocks are pure tool-call syntax.
_TOOL_CALL_STRIP_RE = re.compile(
    r"<\s*tool_call\s*>\s*\{.*?\}\s*<\s*/\s*tool_call\s*>",
    re.DOTALL,
)

# After valid blocks are removed, any remaining marker is malformed (for
# example the bare `<tool_call>` some models emit when the JSON is missing).
# Remove the whole marker so it cannot poison later model turns.
_TOOL_CALL_LEFTOVER_RE = re.compile(
    r"<\s*tool_call\s*>.*?(?:<\s*/\s*tool_call\s*>|$)",
    re.IGNORECASE | re.DOTALL,
)
_TOOL_CALL_TAG_RE = re.compile(r"<\s*/?\s*tool_call\s*>", re.IGNORECASE)

def _strip_tool_calls_from_message(content):
    if not isinstance(content, str):
        return content, 0
    content = content.translate(_INVISIBLE_TAG_CHARS)
    # Strip cloud-model reasoning wrappers like
    # `<|channel|>thought...</|channel|>`. Without this, a
    # previous turn that saved the model's reasoning as the
    # assistant reply gets fed back into the model
    # on the next turn, and the model then hallucinates that it
    # already called a tool.
    content = _strip_reasoning_wrappers(content)
    # Also drop the
    # `"[No content stream; using thinking field (Nc)]\n\n..."`
    # preamble that older (pre-fix) turns saved. We replace it
    # with a short marker so the conversation keeps continuity
    # but the 4KB of model reasoning does not re-enter the
    # context window.
    content = re.sub(
        r"\[No content stream; using thinking field \(\d+c\)\]\n\n.*",
        "[model returned reasoning only; suppressed for history]",
        content, flags=re.DOTALL,
    )
    # Use the same parser the live turn uses so nested/doubled wrappers
    # (the vision model emits two opening and two closing tags per call)
    # are removed here too. The old single-block regex left the outer tags
    # behind, and those stale tags taught the model to keep doubling them.
    tag_count = len(re.findall(r"<\s*/?\s*tool_call\s*>", content,
                               re.IGNORECASE))
    # The parser also understands the text dialect a native chat template
    # writes (`<|open|>call tool=... command=... args={...}<|close|>`). It
    # has to run even without a <tool_call> tag: otherwise the malformed
    # shape stays in history and teaches the model to keep using it.
    clean, calls = parse_tool_calls(content)
    clean = re.sub(r"<\|\w+\|>", "", clean)
    clean, expr_names = split_expression_tags(clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    if calls or tag_count or expr_names:
        return clean, max(1, len(calls), tag_count // 2)
    if clean != content.strip():
        # Special tokens were cleaned away even though no call survived.
        return clean, 1
    return content, 0

def _strip_tool_calls_from_messages(messages):
    if not messages:
        return messages
    out = []
    total_removed = 0
    for m in messages:
        if m.get("role") == "assistant":
            new_m = dict(m)
            clean, n = _strip_tool_calls_from_message(new_m.get("content", ""))
            if n:
                new_m["content"] = clean
                total_removed += n
                # A turn can contain only a tool call and no prose. If the
                # process dies before the tool result is written, stripping
                # that call on the next load leaves an empty assistant turn
                # that makes the model think a tool is still pending.
                if not clean.strip() and not new_m.get("images"):
                    continue
            out.append(new_m)
        elif (m.get("role") == "system"
              and str(m.get("content", "")).startswith("Your previous reply ")):
            # The app's own retry prompt from an earlier broken tool call.
            # Kept, it tells every later request that the last action was
            # invalid -- and the model answers it again.
            continue
        elif (m.get("role") == "user"
              and str(m.get("content", "")).strip().lower()
              in ("tool was incomplete", "incomplete call")):
            # Synthetic user turn paired with that retry prompt.
            continue
        else:
            out.append(m)
    if total_removed:
        print(
            f"[LLM] Stripped {total_removed} stale <tool_call> block(s) "
            f"from assistant history.",
            flush=True,
        )
    return out

# ---------------------------------------------------------------------------
# Tool-result truncation
# ---------------------------------------------------------------------------
#
# Some SelfDevPlugin commands (read_file, search_code) can return results
# tens or hundreds of KB long. Persisting the full result to disk and
# re-sending it on every subsequent turn burns through the context window
# and grows the history file without bound.
#
# We summarise large results when SAVING to disk. The raw result stays in
# self.messages during the active turn (the model needs it to synthesise
# its answer), but the persisted copy is compact. Next session loads the
# compact version.
#
# Thresholds:
#   - Under _TOOL_RESULT_SOFT_LIMIT chars: passthrough.
#   - Over _TOOL_RESULT_HARD_LIMIT chars: aggressive truncation.
#   - In between: light truncation.
_TOOL_RESULT_SOFT_LIMIT = 5_000_000    # ~2 KB of typical content — keep whole

_TOOL_RESULT_HARD_LIMIT = 5_000_000   # ~10 KB — definitely trim

# For content fields we keep head + tail around these line counts:
_READ_FILE_HEAD_LINES = 80

_READ_FILE_TAIL_LINES = 20

def _summarise_read_file(obj):
    if not isinstance(obj, dict):
        return None
    if "content" not in obj or "path" not in obj:
        return None
    content = obj.get("content") or ""
    if not isinstance(content, str):
        return None
    lines = content.splitlines()
    if len(lines) <= _READ_FILE_HEAD_LINES + _READ_FILE_TAIL_LINES + 5:
        # Already small enough; just leave it.
        return None
    head = lines[:_READ_FILE_HEAD_LINES]
    tail = lines[-_READ_FILE_TAIL_LINES:] if _READ_FILE_TAIL_LINES else []
    omitted = len(lines) - len(head) - len(tail)
    snippet = "\n".join(head)
    if tail:
        snippet += (
            f"\n\n... [truncated: {omitted} more lines omitted; "
            f"showing last {_READ_FILE_TAIL_LINES} below] ...\n\n"
            + "\n".join(tail)
        )
    new_obj = dict(obj)
    new_obj["content"] = snippet
    new_obj["_truncated"] = {
        "reason": "read_file too large to persist",
        "original_lines": len(lines),
        "kept_head_lines": len(head),
        "kept_tail_lines": len(tail),
        "omitted_lines": omitted,
    }
    return new_obj

def _truncate_tool_result_content(content, name=""):
    try:
        if not isinstance(content, str) or not content:
            return content, False
        if len(content) <= _TOOL_RESULT_SOFT_LIMIT:
            return content, False

        # Try to parse as JSON object and apply field-aware truncation
        try:
            obj = json.loads(content)
        except Exception:
            obj = None

        if isinstance(obj, dict):
            # Special-case read_file-style payloads
            new_obj = _summarise_read_file(obj)
            if new_obj is not None:
                return json.dumps(new_obj), True
            # For dict-shaped results, drop very large string fields by
            # head/tail truncation but keep structure.
            changed = False
            for k, v in list(obj.items()):
                if isinstance(v, str) and len(v) > _TOOL_RESULT_SOFT_LIMIT:
                    obj[k] = _head_tail(v, max_head=4000, max_tail=2000)
                    obj[f"_{k}_truncated"] = {
                        "reason": "tool result field too large",
                        "original_chars": len(v),
                    }
                    changed = True
            if changed:
                return json.dumps(obj), True
            # Dict but nothing oversized — fall through to generic.
            return content, False

        # Not a dict (e.g. list, scalar). Generic head/tail on the text.
        return _head_tail(content, max_head=6000, max_tail=2000), True
    except Exception as e:
        print(f"[LLM] _truncate_tool_result_content failed: {e}", flush=True)
        return content, False

def _head_tail(text, max_head, max_tail):
    if len(text) <= max_head + max_tail + 200:
        return text
    omitted = len(text) - max_head - max_tail
    return (
        text[:max_head]
        + f"\n\n... [truncated: {omitted} more characters omitted] ...\n\n"
        + text[-max_tail:]
    )

def _truncate_tool_results_in_messages(messages):
    """
    Truncates oversized tool results within the `messages` list.
    Returns a NEW list (does not mutate input). Logs once
    """
    if not messages:
        return messages
    out = []
    total_orig = 0
    total_new = 0
    truncated_count = 0
    for m in messages:
        if m.get("role") != "tool":
            out.append(m)
            continue
        new_m = dict(m)
        orig_content = new_m.get("content", "")
        total_orig += len(orig_content) if isinstance(orig_content, str) else 0
        new_content, did = _truncate_tool_result_content(
            orig_content, new_m.get("name", "")
        )
        if did:
            new_m["content"] = new_content
            truncated_count += 1
            total_new += len(new_content) if isinstance(new_content, str) else 0
        else:
            total_new += len(orig_content) if isinstance(orig_content, str) else 0
        out.append(new_m)
    if truncated_count:
        print(
            f"[LLM] Truncated {truncated_count} tool result(s) for persistence: "
            f"{total_orig} -> {total_new} chars "
            f"({100.0 * (1 - total_new / max(total_orig, 1)):.0f}% smaller).",
            flush=True,
        )
    return out

def convert_messages_for_server(messages, server_type, cap_config=None):
    """
    Converts a list of messages for a specific server type.

    `cap_config` is an optional dict with keys:
      - enable_context_capping (bool): default True
      - max_history_messages (int):   keep at most this many recent entries
      - max_history_chars (int):      walk back further if total chars exceed this
    When enable_context_capping is True (default) and cap_config is None,
    sensible defaults are used (24 messages / 50,000 chars).
    """
    # Some cloud models return done=load (no content) if the conversation
    # starts with assistant/tool instead of user/system. Trim those off
    # before any per-server conversion so both streaming and non-streaming
    # paths benefit.
    messages = _trim_leading_non_user(messages)

    # Bound the slice we send to the LLM so long histories don't overflow
    # the context window. The full history stays in self.messages and on
    # disk; we only shrink what's sent over the wire.


    if server_type == "ollama":
        # Ollama accepts 'images' field directly in user messages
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
