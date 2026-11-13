# -*- coding: utf-8 -*-
"""Media types HoMo Vision can play.

Kept separate from the web server so the approval-gated plugin and the
streaming endpoint agree on exactly what counts as playable media.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".webm", ".ogv", ".mkv", ".mov", ".avi", ".wmv",
    ".flv", ".mpg", ".mpeg", ".3gp", ".m2ts",
}
AUDIO_EXTENSIONS = {
    ".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".oga", ".opus",
    ".wma", ".aiff", ".aif",
}
IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".ico",
    ".tif", ".tiff",
}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | IMAGE_EXTENSIONS
MEDIA_KINDS = frozenset({"video", "audio", "image"})

MEDIA_MIME_FALLBACKS = {
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".m2ts": "video/mp2t",
    ".3gp": "video/3gpp",
    ".wmv": "video/x-ms-wmv",
    ".flv": "video/x-flv",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".flac": "audio/flac",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
    ".avif": "image/avif",
}


def media_kind_for(path) -> str | None:
    """Return ``video``, ``audio`` or ``image`` for a known suffix."""
    suffix = Path(str(path or "")).suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    return None


def media_mime_for(path) -> str | None:
    """Best content type for a media file, with fallbacks for sparse MIME DBs."""
    try:
        mime, _encoding = mimetypes.guess_type(Path(str(path or "")).name)
    except (TypeError, ValueError):
        mime = None
    if mime:
        mime = mime.lower()
        if mime.startswith(("audio/", "video/", "image/")):
            return mime
    suffix = Path(str(path or "")).suffix.lower()
    return MEDIA_MIME_FALLBACKS.get(suffix)
