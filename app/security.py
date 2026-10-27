"""Security primitives shared by API auth and CLI."""

import hashlib


def hash_token(token: str) -> str:
    """SHA-256 hex digest used to store agent tokens (raw tokens are never stored)."""
    return hashlib.sha256(token.encode()).hexdigest()
