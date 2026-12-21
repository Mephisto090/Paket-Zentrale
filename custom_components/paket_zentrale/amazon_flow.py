"""Amazon authenticator-code helpers."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import time


def generate_totp(secret: str, timestamp: float | None = None) -> str:
    """Generate the current RFC 6238 six-digit code."""
    normalized = "".join(secret.split()).upper()
    padding = "=" * (-len(normalized) % 8)
    try:
        key = base64.b32decode(normalized + padding, casefold=True)
    except (ValueError, binascii.Error) as err:
        raise ValueError("Invalid Amazon authenticator secret") from err
    counter = int(timestamp if timestamp is not None else time.time()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 1_000_000:06d}"
