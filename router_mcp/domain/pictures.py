"""What a picture's own bytes say it is.

A file name or a declared type is the sender's word: OpenAI's client sends a
picture read from memory as `application/octet-stream`, and an image server
that was asked for JPEG answers with bare base64. The first bytes settle it.
"""

from __future__ import annotations


def picture_mime(data: bytes) -> str | None:
    """The MIME type of a raster picture, or None when it is not one we know."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None
