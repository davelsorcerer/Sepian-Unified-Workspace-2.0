#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch pages for Sepian's sandboxed compatibility browser.

An iframe cannot show a site that sends ``X-Frame-Options`` or a restrictive
``frame-ancestors`` CSP.  The server can still fetch the document and hand
its HTML to a sandboxed ``srcdoc`` frame.  Target scripts run in an opaque
origin, so they can paint the page but cannot read Sepian's DOM, cookies or
API.  This is deliberately a compatibility view, not a login-capable proxy:
cookies, CORS-bound APIs and service workers still belong in a normal tab.
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import re
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import aiohttp

MAX_BYTES = 8 * 1024 * 1024
MAX_URL = 4096
MAX_REDIRECTS = 5
DNS_TIMEOUT = 5.0
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=25, connect=10, sock_read=15)
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=600, connect=15, sock_read=60)
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 Sepian/2.0"
)
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
HTML_TYPES = {"text/html", "application/xhtml+xml"}
TEXT_TYPES = {"text/plain", "application/json", "application/xml", "text/xml"}

_META = re.compile(r"<meta\b[^>]*>", re.I)
_BASE = re.compile(r"<base\b[^>]*>", re.I)
_META_HTTP_EQUIV = re.compile(
    r"http-equiv\s*=\s*[\"']?\s*"
    r"(?:content-security-policy(?:-report-only)?|refresh)\b",
    re.I,
)
_HTML_HINT = re.compile(r"<(?:!doctype\s+html|html|head|body)\b", re.I)


class BrowseError(Exception):
    """A page cannot be safely fetched or is not a readable document."""


def _parse_target(raw: str) -> tuple[str, str, int]:
    """Validate the shape of a public http(s) URL without doing DNS."""
    if not isinstance(raw, str):
        raise BrowseError("Enter an http or https web address.")
    value = raw.strip()
    if not value or len(value) > MAX_URL:
        raise BrowseError("That web address is missing or too long.")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise BrowseError("That web address is not valid.") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise BrowseError("Only http and https addresses can be opened.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise BrowseError("That web address has no host.")
    if parts.username or parts.password:
        raise BrowseError("Addresses with embedded usernames are not allowed.")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise BrowseError("Local addresses are not available in the browser panel.")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise BrowseError("That web address has an invalid port.") from exc
    if not 1 <= port <= 65535:
        raise BrowseError("That web address has an invalid port.")
    normalized = urlunsplit((scheme, parts.netloc, parts.path or "/", parts.query, ""))
    return normalized, host, port


async def ensure_public(raw: str) -> str:
    """Return a normalized URL only when every resolved address is public.

    This blocks loopback, LAN, link-local and other non-global targets so the
    panel cannot be used to reach Sepian itself or other local services.
    """
    url, host, port = _parse_target(raw)
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
            timeout=DNS_TIMEOUT,
        )
    except (asyncio.TimeoutError, socket.gaierror, OSError) as exc:
        raise BrowseError("That address could not be looked up.") from exc
    if not infos:
        raise BrowseError("That address did not resolve.")
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise BrowseError("That address resolved to something unusable.") from exc
        if not ip.is_global:
            raise BrowseError(
                "Private, local and reserved addresses are not available "
                "in the browser panel."
            )
    return url


def _decode(response: aiohttp.ClientResponse, body: bytes) -> str:
    charset = response.charset or "utf-8"
    try:
        text = body.decode(charset, "replace")
    except LookupError:
        text = body.decode("utf-8", "replace")
    return text.lstrip("\ufeff")


def _drop_meta(match: re.Match[str]) -> str:
    tag = match.group(0)
    return "" if _META_HTTP_EQUIV.search(tag) else tag


def _compat_prefix(target: str) -> str:
    return (
        f'<base href="{html.escape(target, quote=True)}">'
        '<meta name="referrer" content="no-referrer">'
        + BOOTSTRAP
    )


def inject_compat(document: str, target: str) -> str:
    """Inject the target base and link router into a fetched HTML document.

    The target's own base tag, CSP meta tags and refreshes are removed first:
    they would otherwise make the page resolve against the wrong origin,
    block the router, or navigate away from the compatibility frame.
    """
    document = document.lstrip("\ufeff")
    document = _BASE.sub("", document)
    document = _META.sub(_drop_meta, document)
    prefix = _compat_prefix(target)

    head = re.search(r"<head\b[^>]*>", document, re.I)
    if head:
        return document[:head.end()] + prefix + document[head.end():]
    html_tag = re.search(r"<html\b[^>]*>", document, re.I)
    if html_tag:
        return document[:html_tag.end()] + prefix + document[html_tag.end():]
    doctype = re.match(r"\s*<!doctype\b[^>]*>", document, re.I)
    if doctype:
        return document[:doctype.end()] + prefix + document[doctype.end():]
    return prefix + document


def text_document(text: str, target: str) -> str:
    """Render a non-HTML text response without interpreting it as markup."""
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f'<base href="{html.escape(target, quote=True)}">'
        '<meta name="referrer" content="no-referrer">'
        "<style>"
        "html,body{margin:0;background:#0a0f1c;color:#eef2ff}"
        "body{padding:18px}"
        "pre{font:14px/1.55 ui-monospace,DejaVu Sans Mono,monospace;"
        "white-space:pre-wrap;overflow-wrap:anywhere}"
        "</style></head><body><pre>"
        + html.escape(text)
        + "</pre></body></html>"
    )


def download_name(url: str, disposition: str = "") -> str:
    """Choose a safe local filename for a downloaded response."""
    name = ""
    if disposition:
        match = re.search(
            r"filename\*\s*=\s*(?:UTF-8'')?([^;]+)", disposition, re.I)
        if match:
            name = unquote(match.group(1).strip().strip('"'))
        if not name:
            match = re.search(r'filename\s*=\s*"?([^";]+)"?', disposition, re.I)
            if match:
                name = match.group(1).strip()
    if not name:
        name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    name = re.sub(r"[\x00-\x1f\x7f/\\]+", "_", name).strip(" .")
    return (name[:160] or "download")


@asynccontextmanager
async def open_download(
    session: aiohttp.ClientSession, raw: str,
) -> AsyncIterator[tuple[aiohttp.ClientResponse, str, str, str]]:
    """Open a public download while preserving the browser SSRF guard.

    Redirects are resolved one hop at a time and every target is checked by
    :func:`ensure_public`.  The caller owns the response only while inside the
    context; it is released on exit so a cancelled download cannot leak a
    connection.
    """
    current = raw
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.8",
    }
    for _ in range(MAX_REDIRECTS + 1):
        current = await ensure_public(current)
        try:
            response = await session.get(
                current,
                allow_redirects=False,
                headers=headers,
                timeout=DOWNLOAD_TIMEOUT,
            )
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise BrowseError("That download could not be started.") from exc

        try:
            if response.status in REDIRECT_STATUSES:
                location = response.headers.get("Location")
                if not location:
                    raise BrowseError(
                        "The site redirected without a destination.")
                current = urljoin(current, location)
                continue
            if response.status >= 400:
                raise BrowseError(
                    f"The file returned HTTP {response.status}.")
            if not 200 <= response.status < 300:
                raise BrowseError(
                    f"The file returned HTTP {response.status}.")
            content_type = (
                (response.headers.get("Content-Type") or "")
                .strip()
                or "application/octet-stream"
            )
            filename = download_name(
                current, response.headers.get("Content-Disposition") or "")
            yield response, current, filename, content_type
        finally:
            response.release()
        return
    raise BrowseError("Too many redirects.")


async def fetch_page(session: aiohttp.ClientSession, raw: str) -> dict[str, Any]:
    """Fetch one public HTML document and return its sandbox-ready markup."""
    current = raw
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.5,*/*;q=0.1",
        "Accept-Language": "en-US,en;q=0.8",
    }
    for _ in range(MAX_REDIRECTS + 1):
        current = await ensure_public(current)
        try:
            async with session.get(
                current,
                allow_redirects=False,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                if response.status in REDIRECT_STATUSES:
                    location = response.headers.get("Location")
                    if not location:
                        raise BrowseError("The site redirected without a destination.")
                    current = urljoin(current, location)
                    continue
                if response.status >= 400:
                    raise BrowseError(f"The site returned HTTP {response.status}.")
                if not 200 <= response.status < 300:
                    raise BrowseError(f"The site returned HTTP {response.status}.")

                content_type = (
                    (response.headers.get("Content-Type") or "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if content_type and content_type not in HTML_TYPES | TEXT_TYPES:
                    raise BrowseError(
                        "That address is not a web page; open it in a tab."
                    )
                length = response.headers.get("Content-Length")
                if length and length.isdigit() and int(length) > MAX_BYTES:
                    raise BrowseError(
                        "That page is too large for the compatibility view."
                    )
                body = await response.content.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise BrowseError(
                        "That page is too large for the compatibility view."
                    )
                text = _decode(response, body)
                is_text = content_type in TEXT_TYPES
                is_html = content_type in HTML_TYPES
                if is_text or (not is_html and not _HTML_HINT.search(text[:4096])):
                    return {"url": current, "html": text_document(text, current)}
                return {"url": current, "html": inject_compat(text, current)}
        except BrowseError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise BrowseError("The site did not respond.") from exc
    raise BrowseError("Too many redirects.")


# The page-side router.  It is injected before the target's own scripts and
# uses postMessage only, never direct access to Sepian's parent document.
BOOTSTRAP = r"""<script>(function () {
  "use strict";
  function post(message) {
    try { parent.postMessage(message, "*"); } catch (e) {}
  }
  function absolute(value) {
    try {
      var url = new URL(value, document.baseURI);
      if (url.protocol !== "http:" && url.protocol !== "https:") return null;
      return url.href;
    } catch (e) { return null; }
  }
  document.addEventListener("click", function (event) {
    var node = event.target;
    if (!node || !node.closest) return;
    var link = node.closest("a[href]");
    if (!link) return;
    if (event.defaultPrevented || event.button !== 0 ||
        event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var raw = link.getAttribute("href");
    if (!raw || raw.charAt(0) === "#") return;
    if (/^(?:mailto|tel|javascript|data|vbscript):/i.test(raw)) {
      event.preventDefault();
      return;
    }
    var url = absolute(raw);
    if (!url) return;
    var download = link.hasAttribute("download")
      || /\.(?:pdf|zip|tar|gz|tgz|bz2|xz|7z|rar|docx?|xlsx?|pptx?|odt|ods|odp|csv|epub|mp3|mp4|webm|mov|mkv|avi|wav|flac|iso|dmg|exe|msi|deb|rpm|apk|jar|bin|img)(?:$|[?#])/i.test(url);
    if (download) {
      event.preventDefault();
      event.stopPropagation();
      post({
        type: "sepian-web-download",
        url: url,
        name: link.getAttribute("download") || ""
      });
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    post({type: "sepian-web-open", url: url, newTab: link.target === "_blank"});
  }, true);
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || String(form.method || "get").toLowerCase() !== "get") return;
    var action = absolute(form.getAttribute("action") || document.baseURI);
    if (!action) return;
    try {
      var params = new URLSearchParams(new FormData(form));
      var url = new URL(action);
      params.forEach(function (value, key) { url.searchParams.append(key, value); });
      event.preventDefault();
      post({type: "sepian-web-open", url: url.href,
            newTab: form.target === "_blank"});
    } catch (e) {}
  }, true);
  try { void window.localStorage; } catch (e) {
    var memory = Object.create(null);
    var storage = {
      getItem: function (key) {
        return Object.prototype.hasOwnProperty.call(memory, key) ? memory[key] : null;
      },
      setItem: function (key, value) { memory[key] = String(value); },
      removeItem: function (key) { delete memory[key]; },
      clear: function () { memory = Object.create(null); },
      key: function (index) { return Object.keys(memory)[index] || null; }
    };
    Object.defineProperty(storage, "length", {
      get: function () { return Object.keys(memory).length; }
    });
    for (var i = 0; i < 2; i++) {
      try {
        Object.defineProperty(window, i ? "sessionStorage" : "localStorage",
          { configurable: true, value: storage });
      } catch (e2) {}
    }
  }
  try { void document.cookie; } catch (e) {
    try {
      Object.defineProperty(document, "cookie", {
        configurable: true,
        get: function () { return ""; },
        set: function () {}
      });
    } catch (e2) {}
  }
})();</script>"""
