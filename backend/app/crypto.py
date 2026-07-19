"""
Encryption-at-rest helper (AES-256-GCM) for sensitive PII fields.

Regulatory requirement: back-end data encrypted at rest (AES-256) and in
transit (TLS 1.3). Transit is handled by the reverse proxy / ASGI server
(see README); this module handles selective field-level encryption at rest for
identifiers such as passport number, national ID and date of birth before they
touch the database.

Uses the `cryptography` package (AES-256-GCM, authenticated encryption) when it
is installed. If it is not available, it falls back to a clearly-marked, LOUD
plaintext passthrough so the app still boots in a dev sandbox — never rely on
the fallback in production.
"""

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
    """Load a 32-byte (AES-256) key from KILALA_DATA_KEY (base64) or derive a
    dev key. In production the key must come from a KMS / secrets manager and be
    rotated; a random per-process key would make data unreadable after restart,
    so a dev fallback key is used only when none is configured."""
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
    # Force exactly 32 bytes (AES-256): truncate/zero-pad so the literal length
    # can never drift into an invalid AES key size.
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
