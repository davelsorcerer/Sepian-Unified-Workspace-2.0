# -*- coding: utf-8 -*-
"""Transcribe a clip on another machine or a hosted service.

The box running the UI is a shared 4-core laptop where Whisper costs
several seconds per utterance and competes with the browser for CPU. Three
places can do the work instead, chosen by ``stt_url``:

* a private ``adam_whisper_server.py`` (the default protocol), reached when
  the URL is not a known cloud host;
* Groq's free tier, which runs ``whisper-large-v3-turbo`` at about 216x real
  time and needs no card;
* Deepgram, which gives $200 of signup credit and answers with ``nova-3``.

Both cloud services are free to start and both are called in the same way
as the private server: one short WAV, one reply, and ``None`` when anything
fails. The local model then takes over, so a missing key, a rate limit or a
machine that is asleep degrades to the old behaviour instead of losing the
turn.

Config keys (all optional):
  stt_url          service root; the only key that switches this on
  stt_mode         "openai", "deepgram" or "server"; guessed from the host
  stt_model        default whisper-large-v3-turbo (Groq) / nova-3 (Deepgram)
  stt_language     default "en"
  stt_timeout_s    default 20
  stt_api_key      the key itself, if you insist on keeping it in config
  stt_api_key_env  env var holding the key (GROQ_API_KEY / DEEPGRAM_API_KEY)
  stt_api_key_file private key file (see defaults below)
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_OPENAI_MODEL = "whisper-large-v3-turbo"
DEFAULT_OPENAI_KEY_ENV = "GROQ_API_KEY"
DEFAULT_OPENAI_KEY_FILE = "~/sepian_server_mount/groq_api_key"
DEFAULT_DEEPGRAM_MODEL = "nova-3"
DEFAULT_DEEPGRAM_KEY_ENV = "DEEPGRAM_API_KEY"
DEFAULT_DEEPGRAM_KEY_FILE = "~/sepian_server_mount/deepgram_api_key"
DEFAULT_TIMEOUT_S = 20.0
MAX_KEY_BYTES = 8192


def endpoint(cfg):
    """The configured service root, or "" when transcription is local."""
    return str((cfg or {}).get("stt_url") or "").strip().rstrip("/")


def enabled(cfg):
    return bool(endpoint(cfg))


def _host(url):
    try:
        return (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def mode(cfg):
    """Return "openai", "deepgram" or "server" for the configured URL.

    An explicit ``stt_mode`` wins. Otherwise a known cloud host is detected,
    so pointing ``stt_url`` at Groq is enough, and an unknown URL keeps the
    private whisper-server protocol that already worked.
    """
    base = endpoint(cfg)
    if not base:
        return "server"
    explicit = str((cfg or {}).get("stt_mode") or "").strip().lower()
    if explicit in ("openai", "openai_audio", "groq", "whisper"):
        return "openai"
    if explicit in ("deepgram", "nova"):
        return "deepgram"
    if explicit in ("server", "whisper_server", "private"):
        return "server"
    host = _host(base)
    if host == "deepgram.com" or host.endswith(".deepgram.com"):
        return "deepgram"
    if host in ("api.groq.com", "api.openai.com") or host.endswith(".groq.com"):
        return "openai"
    return "server"


def default_model(cfg):
    """The model name that the configured service will run."""
    if mode(cfg) == "deepgram":
        return _configured(cfg, "stt_model", DEFAULT_DEEPGRAM_MODEL)
    if mode(cfg) == "openai":
        return _configured(cfg, "stt_model", DEFAULT_OPENAI_MODEL)
    return _configured(cfg, "stt_model", "")


def _configured(cfg, key, fallback=""):
    value = (cfg or {}).get(key)
    if value is None:
        return fallback
    value = str(value).strip()
    return value or fallback


def _read_key_file(path):
    try:
        path = os.path.expanduser(str(path or "").strip())
        if not path or not os.path.isfile(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            raw = handle.read(MAX_KEY_BYTES + 1)
    except OSError:
        return ""
    if len(raw) > MAX_KEY_BYTES:
        return ""
    return raw.strip()


def api_key(cfg, env_name, file_name):
    """Find the hosted key. The value is never printed or logged."""
    explicit = str((cfg or {}).get("stt_api_key") or "").strip()
    if explicit:
        return explicit
    env = _configured(cfg, "stt_api_key_env", env_name)
    if env:
        key = os.environ.get(env, "").strip()
        if key:
            return key
    path = _configured(cfg, "stt_api_key_file", file_name)
    return _read_key_file(path) if path else ""


def cloud_ready(cfg):
    """True when a cloud service is set up and its key is already here."""
    how = mode(cfg)
    if how == "deepgram":
        return bool(api_key(cfg, DEFAULT_DEEPGRAM_KEY_ENV,
                             DEFAULT_DEEPGRAM_KEY_FILE))
    if how == "openai":
        return bool(api_key(cfg, DEFAULT_OPENAI_KEY_ENV,
                             DEFAULT_OPENAI_KEY_FILE))
    return True


def _timeout(cfg, timeout):
    if timeout is not None:
        try:
            return float(timeout)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT_S
    try:
        return float((cfg or {}).get("stt_timeout_s") or DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S


def _multipart(fields, file_name, file_bytes, content_type="audio/wav"):
    """Build an OpenAI-style multipart body without adding a dependency."""
    boundary = "----sepianstt" + uuid.uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(
            ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
             % (boundary, name, value)).encode("utf-8"))
    chunks.append(
        ("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
         "filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
         % (boundary, file_name, content_type)).encode("utf-8"))
    chunks.append(file_bytes)
    chunks.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(chunks), "multipart/form-data; boundary=" + boundary


def _post(url, body, headers, timeout, label):
    """POST the clip. Returns (reply bytes, elapsed seconds) or None."""
    request = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST")
    started = time.time()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read() or b"{}"
    except urllib.error.HTTPError as exc:
        # 429 means the free tier is spent for now; the local model is about
        # to make the turn slower, so say which service said no.
        try:
            detail = exc.read()[:200].decode("utf-8", "replace")
        except Exception:
            detail = str(exc.reason)
        print(f"[STT] {label} answered {exc.code} ({detail}); "
              f"falling back to the local model", flush=True)
        return None
    except Exception as exc:
        print(f"[STT] {label} failed ({type(exc).__name__}: {exc}); "
              f"falling back to the local model", flush=True)
        return None
    return raw, time.time() - started


def _openai(base, body, cfg, timeout):
    """Groq and OpenAI: POST /audio/transcriptions, read {"text": ...}."""
    model = _configured(cfg, "stt_model", DEFAULT_OPENAI_MODEL)
    key = api_key(cfg, DEFAULT_OPENAI_KEY_ENV, DEFAULT_OPENAI_KEY_FILE)
    if not key:
        print("[STT] cloud: no speech key (GROQ_API_KEY or "
              f"{os.path.expanduser(DEFAULT_OPENAI_KEY_FILE)}); "
              "transcribing locally", flush=True)
        return None
    url = (base if base.endswith("/audio/transcriptions")
           else base + "/audio/transcriptions")
    fields = {"model": model, "response_format": "json", "temperature": "0"}
    language = _configured(cfg, "stt_language", "en")
    if language:
        fields["language"] = language
    payload, content_type = _multipart(fields, "clip.wav", body)
    label = "groq" if "groq" in url else "cloud stt"
    reply = _post(url, payload, {"Content-Type": content_type,
                                 "Authorization": "Bearer " + key},
                  timeout, label)
    if reply is None:
        return None
    raw, elapsed = reply
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        print(f"[STT] {label} reply was not JSON; transcribing locally",
              flush=True)
        return None
    text = str(data.get("text") or "").strip()
    print(f"[STT] {model} ({elapsed:.2f}s): {text[:80]!r}", flush=True)
    return text


def _listen_url(base):
    if "/listen" in base:
        return base
    path = urllib.parse.urlparse(base).path.rstrip("/")
    return base + ("/listen" if path.endswith("/v1") else "/v1/listen")


def _deepgram(base, body, cfg, timeout):
    """Deepgram: POST the WAV to /v1/listen and read the transcript."""
    model = _configured(cfg, "stt_model", DEFAULT_DEEPGRAM_MODEL)
    key = api_key(cfg, DEFAULT_DEEPGRAM_KEY_ENV, DEFAULT_DEEPGRAM_KEY_FILE)
    if not key:
        print("[STT] cloud: no Deepgram key (DEEPGRAM_API_KEY or "
              f"{os.path.expanduser(DEFAULT_DEEPGRAM_KEY_FILE)}); "
              "transcribing locally", flush=True)
        return None
    url = _listen_url(base)
    query = {"model": model, "smart_format": "true", "punctuate": "true"}
    language = _configured(cfg, "stt_language", "en")
    if language:
        query["language"] = language
    url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
    reply = _post(url, body, {"Content-Type": "audio/wav",
                              "Authorization": "Token " + key},
                  timeout, "deepgram")
    if reply is None:
        return None
    raw, elapsed = reply
    try:
        data = json.loads(raw or b"{}")
        alternative = data["results"]["channels"][0]["alternatives"][0]
        text = str(alternative.get("transcript") or "").strip()
    except (ValueError, KeyError, IndexError, TypeError):
        print("[STT] deepgram reply held no transcript; transcribing locally",
              flush=True)
        return None
    print(f"[STT] {model} ({elapsed:.2f}s): {text[:80]!r}", flush=True)
    return text


def _server(base, body, cfg, timeout):
    """The private whisper server: POST /transcribe, read {"ok": ...}."""
    headers = {"Content-Type": "audio/wav"}
    token = str((cfg or {}).get("stt_token") or "")
    if token:
        headers["X-Whisper-Token"] = token
    request = urllib.request.Request(base + "/transcribe", data=body,
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        # 503 is the documented "the GPU is busy with an image" answer; say
        # so, because the local model is about to make the turn slower.
        try:
            detail = json.loads(exc.read() or b"{}").get("error") or exc.reason
        except Exception:
            detail = exc.reason
        print(f"[STT] remote {base} answered {exc.code} ({detail}); "
              f"transcribing locally", flush=True)
        return None
    except Exception as exc:
        print(f"[STT] remote {base} failed ({type(exc).__name__}: {exc}); "
              f"falling back to the local model", flush=True)
        return None
    if not payload.get("ok"):
        print(f"[STT] remote {base} refused: {payload.get('error')}; "
              f"falling back to the local model", flush=True)
        return None
    text = str(payload.get("text") or "").strip()
    print(f"[STT] remote {payload.get('model') or ''} "
          f"({payload.get('elapsed_s')}s): {text[:80]!r}", flush=True)
    return text


def transcribe(wav_path, cfg, timeout=None):
    """Transcribe one 16 kHz mono WAV and return the text, or None.

    None is the only failure signal: an empty string is a real answer (the
    clip held no speech), which is what the local model would also return.
    """
    base = endpoint(cfg)
    if not base:
        return None
    timeout = _timeout(cfg, timeout)
    try:
        with open(wav_path, "rb") as fh:
            body = fh.read()
    except OSError as exc:
        print(f"[STT] remote: cannot read the clip: {exc}", flush=True)
        return None
    how = mode(cfg)
    if how == "openai":
        return _openai(base, body, cfg, timeout)
    if how == "deepgram":
        return _deepgram(base, body, cfg, timeout)
    return _server(base, body, cfg, timeout)
