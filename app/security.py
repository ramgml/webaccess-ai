"""Security primitives: token hashing and secret encryption."""

import hashlib
from binascii import Error as BinasciiError

from cryptography.fernet import Fernet

from app.config import settings


def hash_token(token: str) -> str:
    """SHA-256 hex digest used to store agent tokens (raw tokens are never stored)."""
    return hashlib.sha256(token.encode()).hexdigest()


def _fernet() -> Fernet:
    if not settings.fernet_key:
        raise RuntimeError("FERNET_KEY is not configured (see .env.example)")
    try:
        return Fernet(settings.fernet_key)
    except (ValueError, BinasciiError) as exc:
        raise RuntimeError("FERNET_KEY is invalid: expected url-safe base64 of 32 bytes") from exc


def encrypt_secret(value: str) -> str:
    """Encrypt a provider API key for storage in Postgres."""
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    """Decrypt a provider API key read from Postgres."""
    return _fernet().decrypt(value.encode()).decode()


def mask_secret(value: str) -> str:
    """Short human-readable key form, e.g. 'tvly…f4a2'."""
    if len(value) <= 8:
        return "…"
    return f"{value[:4]}…{value[-4:]}"
