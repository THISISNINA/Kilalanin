# Field-level encryption at rest (AES-256-GCM) for PII; falls back to a loud plaintext passthrough if `cryptography` is absent.

from __future__ import annotations

import base64
import os
import warnings

try:  # pragma: no cover - exercised by environment, not tests
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    _HAVE_CRYPTO = True
except Exception:  # noqa: BLE001
    _HAVE_CRYPTO = False

_PREFIX = "enc:v1:"


def _load_key() -> bytes:
    # a random per-process key would make data unreadable after restart, so the dev fallback is a fixed key, not a random one
    raw = os.environ.get("KILALA_DATA_KEY")
    if raw:
        key = base64.b64decode(raw)
        if len(key) != 32:
            raise ValueError("KILALA_DATA_KEY must be a base64-encoded 32-byte key (AES-256).")
        return key
    warnings.warn(
        "KILALA_DATA_KEY is not set — using an insecure static dev key. "
        "Set a base64 32-byte key from your KMS before handling real data.",
        stacklevel=2,
    )
    return b"kilalanin-dev-insecure-key-32byte"[:32].ljust(32, b"0")


_KEY = _load_key() if _HAVE_CRYPTO else None


def encrypt_field(plaintext: str | None) -> str | None:
    """Encrypt a single field value. Returns a self-describing token."""
    if plaintext is None or plaintext == "":
        return plaintext
    if not _HAVE_CRYPTO:
        warnings.warn(
            "cryptography not installed — storing field WITHOUT encryption. "
            "Install requirements.txt before production use.",
            stacklevel=2,
        )
        return plaintext
    nonce = os.urandom(12)
    ct = AESGCM(_KEY).encrypt(nonce, plaintext.encode("utf-8"), None)
    blob = base64.b64encode(nonce + ct).decode("ascii")
    return _PREFIX + blob


def decrypt_field(token: str | None) -> str | None:
    """Reverse encrypt_field(). Passes through non-encrypted values unchanged."""
    if token is None or not isinstance(token, str) or not token.startswith(_PREFIX):
        return token
    if not _HAVE_CRYPTO:
        return token
    raw = base64.b64decode(token[len(_PREFIX):])
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(_KEY).decrypt(nonce, ct, None).decode("utf-8")


def encryption_status() -> dict:
    return {
        "at_rest_algorithm": "AES-256-GCM" if _HAVE_CRYPTO else "NONE (dev passthrough)",
        "provider": "cryptography" if _HAVE_CRYPTO else "unavailable",
        "key_source": "KILALA_DATA_KEY" if os.environ.get("KILALA_DATA_KEY") else "dev-fallback",
    }
