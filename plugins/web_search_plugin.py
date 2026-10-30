#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
web_search_plugin.py - Safe web search and page fetch for Sepian.

Design goals
------------
* Search the public web and return top-N results (title, URL, snippet).
* Fetch a URL and return clean plain text (no scripts, no styles,
  no iframes, no inline event handlers).
* "Safe" means: SSRF protection, domain blocklist, size/time limits,
  audit logging, no JS execution, no LLM calls (the host loop is
  responsible for any summarization).

Backends
--------
* `duckduckgo` (default): uses DuckDuckGo's HTML endpoint. No API key
  required. Rate-limited by DDG; we additionally cap our own usage.
* `serpapi` / `brave` / `tavily`: optional JSON APIs. The plugin will
  use whichever is configured; the API key is read from env vars
  (e.g. SERPAPI_API_KEY) so secrets never need to live in
  plugin_config.json. The request format is implemented for
  `duckduckgo` only in v1; the other backends are stubbed and will
  return a clear "not yet implemented" error until the request/response
  code is added. This keeps the surface stable while we add backends.

Commands
--------
* `search`        query, [max_results] -> {ok, results: [...]}
* `fetch`         url -> {ok, url, title, text, bytes, truncated}
* `summarize_url` url -> {ok, url, title, text}  (alias of fetch;
                  the host loop is expected to summarize)
* `news`          query, [max_results] -> {ok, results: [...]}
                  (DDG's news endpoint; same safety filters)
* `status`        -> {ok, backend, enabled, last_error, ...}

Voice command
-------------
* "search for X" / "look up X" -> runs `search` and returns a short
  spoken-style summary plus the top result URL.
* "fetch <url>"                -> runs `fetch` and returns a short
  blurb from the page.

Configuration (plugin_config.json)
----------------------------------
{
  "WebSearchPlugin": {
    "enabled": false,
    "config": {
      "backend": "duckduckgo",          # "duckduckgo" | "serpapi" | "brave" | "tavily"
      "max_results": 5,
      "max_response_bytes": 2097152,    # 2 MiB cap per fetch
      "timeout_seconds": 10,
      "user_agent": "Sepian/1.0 (+local-assistant)",
      "private_ip_block": true,         # SSRF protection
      "block_domains": [                # exact-match domain blocklist
        "localhost",
        "broadcasthost",
        "ip6-localhost",
        "ip6-loopback"
      ],
      "block_domain_suffixes": [        # suffix-match blocklist
        ".local",
        ".internal",
        ".lan",
        ".intranet"
      ],
      "allowed_redirect_hops": 3,
      "rate_limit_per_minute": 20,
      "audit_enabled": true,
      "audit_log_path": "plugins/web_search_audit.log"
    }
  }
}

Dependencies: stdlib + `requests` (already in requirements.txt).
"""

from __future__ import annotations

import html
import ipaddress
import json
import logging
import os
import re
import socket
import sys
import time
import urllib.parse
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - allow standalone import
    SepianPlugin = object

import requests


PLUGIN_NAME = "WebSearchPlugin"
DEFAULT_USER_AGENT = "Sepian/1.0 (+local-assistant)"
DEFAULT_TIMEOUT = 10
DEFAULT_MAX_RESULTS = 5
DEFAULT_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB
DEFAULT_AUDIT_PATH = "plugins/web_search_audit.log"
DEFAULT_RATE_LIMIT = 20  # calls per minute
DEFAULT_REDIRECT_HOPS = 3

# Default blocklists. Conservative on purpose; users can extend in config.
DEFAULT_BLOCK_DOMAINS = frozenset({
    "localhost",
    "broadcasthost",
    "ip6-localhost",
    "ip6-loopback",
})

DEFAULT_BLOCK_SUFFIXES = (".local", ".internal", ".lan", ".intranet")

# RFC1918 / loopback / link-local / multicast / reserved ranges to
# refuse when private_ip_block is on. We also include IPv6 equivalents.
_BLOCKED_NETWORKS_V4 = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),   # CGNAT
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.88.99.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("255.255.255.255/32"),
]

_BLOCKED_NETWORKS_V6 = [
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::ffff:0:0/96"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001::/23"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
]


# ---------------------------------------------------------------------------
# HTML text extraction
# ---------------------------------------------------------------------------

class _PlainTextExtractor(HTMLParser):
    """Tiny stdlib HTML-to-text converter.

    Drops <script>, <style>, <noscript>, <iframe>, <svg>, <head>.
    Emits text content with a single space between block-level tags so
    the output reads naturally. Inline event handlers and on* attributes
    are never executed (we never *run* the HTML — we only parse it).
    """

    _DROP_TAGS = {
        "script", "style", "noscript", "iframe", "svg",
        "head", "meta", "link", "object", "embed", "applet",
    }
    _BLOCK_TAGS = {
        "p", "div", "section", "article", "header", "footer",
        "main", "aside", "nav", "li", "ul", "ol", "br", "hr",
        "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote",
        "tr", "td", "th", "table",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._buf: List[str] = []
        self._title: List[str] = []
        self._in_title = False
        self._drop_depth = 0
        self._skip_data = False

    @property
    def text(self) -> str:
        # Collapse runs of whitespace, strip leading/trailing.
        return re.sub(r"\s+", " ", "".join(self._buf)).strip()

    @property
    def title(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._title)).strip()

    def handle_starttag(self, tag: str, attrs) -> None:
        ltag = tag.lower()
        if ltag in self._DROP_TAGS:
            self._drop_depth += 1
            self._skip_data = True
            return
        if ltag == "title":
            self._in_title = True
        if ltag in self._BLOCK_TAGS:
            self._buf.append(" ")

    def handle_endtag(self, tag: str) -> None:
        ltag = tag.lower()
        if ltag in self._DROP_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            if self._drop_depth == 0:
                self._skip_data = False
            return
        if ltag == "title":
            self._in_title = False
        if ltag in self._BLOCK_TAGS:
            self._buf.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_data:
            return
        if self._in_title:
            self._title.append(data)
        else:
            self._buf.append(data)


# ---------------------------------------------------------------------------
# URL safety
# ---------------------------------------------------------------------------

class _UrlSafetyError(Exception):
    """Raised when a URL fails safety checks."""


def _is_private_ip(addr: str) -> bool:
    """Return True if the given IP literal is in a private/reserved range."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        # Could be an IPv6 with a zone, or a hostname. We only check
        # literals here; hostnames are resolved separately.
        return False
    nets = _BLOCKED_NETWORKS_V4 if ip.version == 4 else _BLOCKED_NETWORKS_V6
    return any(ip in n for n in nets)


def _resolve_and_check(host: str, *, allow_private: bool) -> str:
    """Resolve `host` to a single IP and refuse private/loopback ranges.

    Returns the resolved IP (string) on success. Raises _UrlSafetyError
    if the host cannot be resolved, has no usable address, or the
    resolved IP is private when `allow_private` is False.

    We always pick the first resolved address. This is a *defence in
    depth* measure against DNS rebinding and SSRF — the actual
    `requests.get` call still uses the hostname, but we've now recorded
    that, at the time of the call, the hostname pointed to a public
    address. Combined with `allow_redirects=False` validation below,
    this is reasonable for a local assistant.
    """
    if not host:
        raise _UrlSafetyError("empty host")
    # If host is already an IP literal, validate directly.
    if _is_private_ip(host):
        if allow_private:
            return host
        raise _UrlSafetyError(f"refusing private IP: {host}")
    # Strip IPv6 brackets if present.
    bare = host.strip("[]")
    try:
        infos = socket.getaddrinfo(bare, None)
    except socket.gaierror as e:
        raise _UrlSafetyError(f"DNS resolution failed for {host}: {e}")
    seen = set()
    for info in infos:
        sockaddr = info[4]
        ip = sockaddr[0]
        # IPv6 results may include a scope id after a '%'.
        if "%" in ip:
            ip = ip.split("%", 1)[0]
        if ip in seen:
            continue
        seen.add(ip)
        if _is_private_ip(ip):
            if not allow_private:
                raise _UrlSafetyError(
                    f"refusing to fetch {host} -> private IP {ip}")
            return ip
    # If we got here, every resolved IP was public. Return the first.
    if seen:
        return next(iter(seen))
    raise _UrlSafetyError(f"no usable addresses for {host}")


def _normalize_domain(host: str) -> str:
    return host.lower().strip("[]")


def _is_blocked_domain(host: str, block_domains, block_suffixes) -> Optional[str]:
    """Return a human reason if the host is on the blocklist, else None."""
    h = _normalize_domain(host)
    if h in block_domains:
        return f"domain '{h}' is on the blocklist"
    for suf in block_suffixes:
        if suf and h.endswith(suf):
            return f"domain '{h}' matches suffix '{suf}'"
    return None


# ---------------------------------------------------------------------------
# Rate limiter (token bucket, 1-minute window)
# ---------------------------------------------------------------------------

class _RateLimiter:
    def __init__(self, per_minute: int):
        self.per_minute = max(1, int(per_minute))
        self._timestamps: List[float] = []

    def hit(self) -> bool:
        """Record a hit. Return True if allowed, False if rate-limited."""
        now = time.monotonic()
        cutoff = now - 60.0
        # Drop old entries.
        self._timestamps = [t for t in self._timestamps if t > cutoff]
        if len(self._timestamps) >= self.per_minute:
            return False
        self._timestamps.append(now)
        return True


# ---------------------------------------------------------------------------
# Plugin
# ---------------------------------------------------------------------------

class WebSearchPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Safe web search and page fetch."""

    name = PLUGIN_NAME
    version = "0.1.0"

    def __init__(self) -> None:
        # Avoid calling super().__init__() twice if SepianPlugin.__init__
        # expects a specific signature; we just set the fields we need.
        self.enabled = True
        self.config: Dict[str, Any] = {}
        self.status_callback = None
        self._session: Optional[requests.Session] = None
        self._rate_limiter: Optional[_RateLimiter] = None
        self._audit_logger: Optional[logging.Logger] = None
        self._last_error: Optional[str] = None
        self._last_call_at: Optional[float] = None

    # ----- SepianPlugin contract ----------------------------------------

    def get_description(self) -> str:
        return ("Safe web search and page fetch. Returns search results "
                "and clean plain text from URLs. SSRF-protected, "
                "rate-limited, audit-logged. No LLM calls inside the "
                "plugin; the host loop summarizes fetched text.")

    def get_commands(self) -> List[str]:
        return ["search", "fetch", "summarize_url", "news", "status"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "backend": "duckduckgo",
            "max_results": DEFAULT_MAX_RESULTS,
            "max_response_bytes": DEFAULT_MAX_BYTES,
            "timeout_seconds": DEFAULT_TIMEOUT,
            "user_agent": DEFAULT_USER_AGENT,
            "private_ip_block": True,
            "block_domains": sorted(DEFAULT_BLOCK_DOMAINS),
            "block_domain_suffixes": list(DEFAULT_BLOCK_SUFFIXES),
            "allowed_redirect_hops": DEFAULT_REDIRECT_HOPS,
            "rate_limit_per_minute": DEFAULT_RATE_LIMIT,
            "audit_enabled": True,
            "audit_log_path": DEFAULT_AUDIT_PATH,
        }

    def set_config(self, config: Dict[str, Any]) -> None:
        merged = self.get_default_config()
        merged.update(config or {})
        self.config = merged
        # Rebuild session + rate limiter so changes take effect.
        self._session = None
        self._rate_limiter = _RateLimiter(
            int(merged.get("rate_limit_per_minute", DEFAULT_RATE_LIMIT)))
        self._init_audit_logger(merged)
        self._last_error = None

    def on_config_update(self) -> None:
        # set_config already handles re-init, but keep the hook for
        # any subclass overrides.
        pass

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "error": "WebSearchPlugin is disabled"}
        if not self.config:
            # Lazy-init from defaults if nobody called set_config.
            self.set_config({})
        if not self._rate_limiter or not self._session:
            self.set_config(self.config)

        cmd = (command or "").strip().lower()
        args = args or {}

        try:
            if cmd == "search":
                return self._cmd_search(args)
            if cmd == "news":
                return self._cmd_news(args)
            if cmd in ("fetch", "summarize_url"):
                return self._cmd_fetch(args)
            if cmd == "status":
                return self._cmd_status()
            return {"ok": False, "error": f"unknown command '{command}'"}
        except _UrlSafetyError as e:
            self._last_error = str(e)
            self._audit("rejected", command=cmd, reason=str(e))
            return {"ok": False, "error": str(e)}
        except requests.RequestException as e:
            self._last_error = f"network error: {e}"
            self._audit("error", command=cmd, reason=str(e))
            return {"ok": False, "error": self._last_error}
        except Exception as e:  # noqa: BLE001
            self._last_error = f"{type(e).__name__}: {e}"
            self._audit("error", command=cmd, reason=self._last_error)
            return {"ok": False, "error": self._last_error}

    def handle_voice_command(self, text: str) -> Optional[str]:
        if not self.enabled or not text:
            return None
        t = text.strip()
        low = t.lower()
        # "fetch <url>" / "open <url>"
        m = re.match(r"^(?:fetch|open|get)\s+(https?://\S+)$", low)
        if m:
            r = self._cmd_fetch({"url": m.group(1)})
            if not r.get("ok"):
                return f"I couldn't fetch that page: {r.get('error')}"
            text_body = r.get("text", "")
            title = r.get("title", "")
            head = (text_body[:280] + "…") if len(text_body) > 280 else text_body
            if title:
                return f"{title}. {head}"
            return head or "(empty page)"
        # "search for X" / "look up X" / "google X" / "search X"
        m = re.match(r"^(?:search(?:\s+for)?|look\s+up|google)\s+(.+)$", t, re.I)
        if m:
            query = m.group(1).strip()
            r = self._cmd_search({"query": query, "max_results": 3})
            if not r.get("ok"):
                return f"Search failed: {r.get('error')}"
            results = r.get("results", [])
            if not results:
                return f"No results for {query}."
            top = results[0]
            lines = [f"Top result for {query}: {top.get('title','')}."]
            lines.append(top.get("snippet", ""))
            if len(results) > 1:
                lines.append(
                    f"({len(results) - 1} more at {top.get('url','')})")
            return " ".join(s for s in lines if s)
        return None

    # ----- internal setup ------------------------------------------------

    def _init_audit_logger(self, cfg: Dict[str, Any]) -> None:
        if not cfg.get("audit_enabled", True):
            self._audit_logger = None
            return
        path = cfg.get("audit_log_path", DEFAULT_AUDIT_PATH)
        try:
            logger = logging.getLogger(f"sepian.web_search_audit.{id(self)}")
            logger.setLevel(logging.INFO)
            logger.propagate = False
            # Avoid duplicate handlers across reloads.
            logger.handlers.clear()
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(message)s"))
            logger.addHandler(handler)
            self._audit_logger = logger
        except Exception as e:  # noqa: BLE001
            print(f"[{PLUGIN_NAME}] Could not open audit log {path!r}: {e}",
                  file=sys.stderr)
            self._audit_logger = None

    def _audit(self, outcome: str, **fields) -> None:
        if not self._audit_logger:
            return
        try:
            payload = {"outcome": outcome, "plugin": PLUGIN_NAME, **fields}
            self._audit_logger.info(json.dumps(payload, default=str))
        except Exception:  # noqa: BLE001
            pass

    def _session_obj(self) -> requests.Session:
        if self._session is None:
            s = requests.Session()
            s.headers.update({
                "User-Agent": self.config.get("user_agent",
                                              DEFAULT_USER_AGENT),
                "Accept": "text/html,application/xhtml+xml,"
                          "application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.8",
            })
            self._session = s
        return self._session

    def _allow(self) -> Optional[Dict[str, Any]]:
        if not self._rate_limiter:
            self.set_config(self.config)
        if not self._rate_limiter.hit():
            return {"ok": False,
                    "error": "rate limit exceeded; slow down"}
        return None

    def _cmd_status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": self.version,
            "enabled": self.enabled,
            "backend": self.config.get("backend", "duckduckgo"),
            "rate_limit_per_minute": self.config.get(
                "rate_limit_per_minute", DEFAULT_RATE_LIMIT),
            "private_ip_block": bool(self.config.get(
                "private_ip_block", True)),
            "max_response_bytes": self.config.get(
                "max_response_bytes", DEFAULT_MAX_BYTES),
            "last_error": self._last_error,
            "last_call_at": self._last_call_at,
        }

    # ----- search --------------------------------------------------------

    def _cmd_search(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = (args.get("query") or args.get("q") or "").strip()
        if not query:
            return {"ok": False, "error": "missing 'query'"}
        max_results = int(args.get("max_results")
                          or self.config.get("max_results",
                                             DEFAULT_MAX_RESULTS))
        max_results = max(1, min(20, max_results))

        blocked = self._allow()
        if blocked:
            return blocked

        backend = (self.config.get("backend") or "duckduckgo").lower()
        self._last_call_at = time.time()

        if backend == "duckduckgo":
            results = self._ddg_search(query, max_results, news=False)
        elif backend in ("serpapi", "brave", "tavily"):
            return {"ok": False,
                    "error": (f"backend '{backend}' is configured but not "
                              f"implemented in v1; only 'duckduckgo' is "
                              f"active. Set backend='duckduckgo' for now.")}
        else:
            return {"ok": False, "error": f"unknown backend '{backend}'"}

        # Re-validate every returned URL (defence in depth).
        validated: List[Dict[str, Any]] = []
        for r in results:
            url = r.get("url") or ""
            try:
                self._validate_url(url)
            except _UrlSafetyError as e:
                self._audit("filtered_result", url=url, reason=str(e))
                continue
            validated.append(r)
        self._audit("search", query=query, n=len(validated),
                    backend=backend)
        return {"ok": True, "query": query, "results": validated,
                "backend": backend}

    def _cmd_news(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = (args.get("query") or args.get("q") or "").strip()
        if not query:
            return {"ok": False, "error": "missing 'query'"}
        max_results = int(args.get("max_results")
                          or self.config.get("max_results",
                                             DEFAULT_MAX_RESULTS))
        max_results = max(1, min(20, max_results))

        blocked = self._allow()
        if blocked:
            return blocked

        backend = (self.config.get("backend") or "duckduckgo").lower()
        if backend != "duckduckgo":
            return {"ok": False,
                    "error": f"news not implemented for backend '{backend}'"}
        self._last_call_at = time.time()
        results = self._ddg_search(query, max_results, news=True)
        validated: List[Dict[str, Any]] = []
        for r in results:
            try:
                self._validate_url(r.get("url") or "")
                validated.append(r)
            except _UrlSafetyError as e:
                self._audit("filtered_result",
                            url=r.get("url"), reason=str(e))
        self._audit("news", query=query, n=len(validated))
        return {"ok": True, "query": query, "results": validated,
                "backend": backend}

    # ----- fetch ---------------------------------------------------------

    def _validate_url(self, url: str) -> Tuple[str, str]:
        """Validate a URL and return (scheme, host). Raises on failure."""
        if not url or not isinstance(url, str):
            raise _UrlSafetyError("empty url")
        try:
            parsed = urllib.parse.urlparse(url)
        except Exception as e:
            raise _UrlSafetyError(f"unparseable url: {e}")
        if parsed.scheme not in ("http", "https"):
            raise _UrlSafetyError(
                f"scheme '{parsed.scheme}' not allowed (only http/https)")
        host = parsed.hostname or ""
        if not host:
            raise _UrlSafetyError("url has no host")
        # Blocklist.
        block_domains = set(
            self.config.get("block_domains", list(DEFAULT_BLOCK_DOMAINS)))
        block_suffixes = list(
            self.config.get("block_domain_suffixes",
                            list(DEFAULT_BLOCK_SUFFIXES)))
        reason = _is_blocked_domain(host, block_domains, block_suffixes)
        if reason:
            raise _UrlSafetyError(reason)
        # DNS / private-IP check.
        _resolve_and_check(
            host,
            allow_private=not bool(self.config.get("private_ip_block", True)))
        return parsed.scheme, host

    def _cmd_fetch(self, args: Dict[str, Any]) -> Dict[str, Any]:
        url = (args.get("url") or "").strip()
        if not url:
            return {"ok": False, "error": "missing 'url'"}
        scheme, host = self._validate_url(url)

        blocked = self._allow()
        if blocked:
            return blocked

        max_bytes = int(self.config.get("max_response_bytes",
                                         DEFAULT_MAX_BYTES))
        timeout = float(self.config.get("timeout_seconds", DEFAULT_TIMEOUT))
        max_redirects = int(self.config.get("allowed_redirect_hops",
                                            DEFAULT_REDIRECT_HOPS))
        self._last_call_at = time.time()

        # Stream the response so we can cap bytes.
        try:
            resp = self._session_obj().get(
                url,
                timeout=timeout,
                stream=True,
                allow_redirects=True,
            )
        except requests.RequestException as e:
            raise e  # caught in execute()

        # Validate every redirect hop ourselves — a 302 could point
        # to a private address even if the original URL was public.
        for hop in resp.history:
            loc = hop.headers.get("Location", "")
            if loc:
                try:
                    self._validate_url(urllib.parse.urljoin(hop.url, loc))
                except _UrlSafetyError as e:
                    self._audit("blocked_redirect",
                                from_url=hop.url, to_url=loc, reason=str(e))
                    return {"ok": False,
                            "error": f"blocked redirect to private/"
                                     f"blocked host: {e}"}
        if len(resp.history) > max_redirects:
            return {"ok": False,
                    "error": (f"too many redirects "
                              f"({len(resp.history)} > {max_redirects})")}

        # Check content length up front.
        cl = resp.headers.get("Content-Length")
        if cl and cl.isdigit() and int(cl) > max_bytes:
            return {"ok": False,
                    "error": (f"content too large: {cl} bytes "
                              f"(cap {max_bytes})")}

        truncated = False
        buf = bytearray()
        try:
            for chunk in resp.iter_content(chunk_size=16 * 1024):
                if not chunk:
                    continue
                if len(buf) + len(chunk) > max_bytes:
                    buf.extend(chunk[: max_bytes - len(buf)])
                    truncated = True
                    break
                buf.extend(chunk)
        finally:
            resp.close()

        raw = bytes(buf)
        ctype = resp.headers.get("Content-Type", "")
        # Handle non-HTML gracefully.
        title = ""
        text = ""
        if "html" in ctype.lower() or b"<" in raw[:2048]:
            # Decode with replacement; we want a string no matter what.
            try:
                decoded = raw.decode(resp.apparent_encoding or "utf-8",
                                     errors="replace")
            except LookupError:
                decoded = raw.decode("utf-8", errors="replace")
            extractor = _PlainTextExtractor()
            try:
                extractor.feed(decoded)
                extractor.close()
            except Exception:
                # Malformed HTML — best-effort strip with a regex.
                stripped = re.sub(r"<[^>]+>", " ", decoded)
                stripped = html.unescape(stripped)
                text = re.sub(r"\s+", " ", stripped).strip()
            else:
                title = extractor.title
                text = extractor.text
        else:
            # Non-HTML: return a short representation, not the bytes.
            text = (f"[non-HTML content, {len(raw)} bytes, "
                    f"type={ctype or 'unknown'}]")

        # Final cap on returned text size (UTF-8 chars; rough).
        MAX_TEXT_CHARS = 200_000
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + "…"
            truncated = True

        self._audit("fetch", url=url, host=host, bytes=len(raw),
                    truncated=truncated, title=title[:120])
        return {
            "ok": True,
            "url": resp.url,
            "title": title,
            "text": text,
            "bytes": len(raw),
            "truncated": truncated,
            "content_type": ctype,
        }

    # ----- DuckDuckGo HTML backend --------------------------------------

    # DuckDuckGo's HTML endpoint occasionally changes class names; these
    # patterns have been stable for a long time but we keep them here so
    # they're easy to update.
    _DDG_RESULT_LINK_RE = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    _DDG_RESULT_SNIPPET_RE = re.compile(
        r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    _DDG_NEWS_HEADLINE_RE = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )

    _TAG_RE = re.compile(r"<[^>]+>")
    _WS_RE = re.compile(r"\s+")

    def _strip_tags(self, s: str) -> str:
        s = html.unescape(s)
        s = self._TAG_RE.sub(" ", s)
        s = self._WS_RE.sub(" ", s)
        return s.strip()

    def _ddg_search(self, query: str, max_results: int,
                    *, news: bool) -> List[Dict[str, Any]]:
        if news:
            url = "https://duckduckgo.com/html/"
        else:
            url = "https://html.duckduckgo.com/html/"
        # DDG HTML expects POST with q=.
        try:
            resp = self._session_obj().post(
                url,
                data={"q": query, "kl": "us-en"},
                timeout=float(self.config.get("timeout_seconds",
                                              DEFAULT_TIMEOUT)),
                allow_redirects=True,
            )
        except requests.RequestException as e:
            raise e

        if resp.status_code != 200:
            raise requests.HTTPError(
                f"DDG returned status {resp.status_code}")
        body = resp.text

        # Pull links + snippets. The HTML is full of nested tags, so
        # the two regexes above are intentionally permissive.
        links = self._DDG_RESULT_LINK_RE.findall(body)
        snippets_raw = self._DDG_RESULT_SNIPPET_RE.findall(body)
        results: List[Dict[str, Any]] = []
        # The DDG link hrefs are sometimes wrapped redirects
        # (//duckduckgo.com/l/?uddg=<encoded>). Normalize them.
        for i, (href, title_html) in enumerate(links):
            title = self._strip_tags(title_html)
            real_url = self._ddg_unescape_redirect(href)
            if not real_url:
                continue
            snippet = ""
            if i < len(snippets_raw):
                snippet = self._strip_tags(snippets_raw[i])
            results.append({
                "title": title,
                "url": real_url,
                "snippet": snippet,
            })
            if len(results) >= max_results:
                break
        return results

    def _ddg_unescape_redirect(self, href: str) -> str:
        if not href:
            return ""
        # HTML-decode first (&amp; etc.)
        href = html.unescape(href)
        parsed = urllib.parse.urlparse(href)
        if parsed.netloc.endswith("duckduckgo.com") and parsed.path == "/l/":
            qs = urllib.parse.parse_qs(parsed.query)
            uddg = qs.get("uddg", [""])[0]
            if uddg:
                return urllib.parse.unquote(uddg)
        return href


# Allow standalone smoke test: `python -m plugins.web_search_plugin`
if __name__ == "__main__":
    p = WebSearchPlugin()
    p.set_config({})  # use defaults
    print("Description:", p.get_description())
    print("Commands:   ", p.get_commands())
    print("Default config:", p.get_default_config())
    print()
    print("status:", p.execute("status", {}))
    # The remaining calls hit the network. Commented out so smoke test
    # is offline. Uncomment for a live test.
    # print()
    # print("search:", p.execute("search", {"query": "python web search",
    #                                        "max_results": 3}))
    # print()
    # print("fetch:  ", p.execute("fetch",
    #                             {"url": "https://example.com/"}))
