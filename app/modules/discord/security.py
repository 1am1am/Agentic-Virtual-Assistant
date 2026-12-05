"""Validate Discord's signed request body before inspecting any interaction data."""

import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.core import timeutil

MAX_BODY_BYTES = 32 * 1024


def snowflake(value: object) -> bool:
    """Discord transmits IDs as decimal strings representing unsigned 64-bit values."""
    return (
        isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,19}", value) is not None
        and int(value) < 2**64
    )


def valid_signature(public_key: str, timestamp: str, signature: str, body: bytes) -> bool:
    """Verify the original bytes and reject requests outside a five-minute window."""
    if not re.fullmatch(r"[0-9]{1,12}", timestamp) or not re.fullmatch(
        r"[0-9a-fA-F]{128}", signature
    ):
        return False
    if abs(timeutil.now().timestamp() - int(timestamp)) > 300:
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))
        key.verify(bytes.fromhex(signature), timestamp.encode("ascii") + body)
    except (InvalidSignature, ValueError):
        return False
    return True
