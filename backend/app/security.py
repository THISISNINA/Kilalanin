"""
Authentication: scrypt password hashing + compact HMAC-signed bearer tokens.

Uses only the standard library (hashlib.scrypt, hmac) so there is no dependency
on passlib/python-jose. Tokens are JWT-shaped (header.payload.signature,
HS256-equivalent via HMAC-SHA256) and carry the analyst identity used as the
`actor` on every audit-ledger entry.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

from . import config


# --- Password hashing (scrypt) ----------------------------------------------

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, expected)
    except Exception:  # noqa: BLE001
        return False


# --- Bearer tokens (JWT-shaped, HMAC-SHA256) --------------------------------

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def issue_token(email: str, display_name: str, role: str,
                company_id: str | None = None, status: str = "active",
                is_system_admin: bool = False,
                extra: dict | None = None) -> str:
    """`extra` merges additional claims into the payload (it cannot override the
    reserved identity/expiry claims). Used for the public demo's session id
    ("demo": <sid>), which binds the token to one in-memory workspace."""
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    payload = dict(extra or {})
    payload.update({
        "sub": email,
        "name": display_name,
        "role": role,
        "cid": company_id,
        "status": status,
        "sys": bool(is_system_admin),
        "iat": now,
        "exp": now + config.JWT_TTL_SECONDS,
    })
    segments = [
        _b64url(json.dumps(header, separators=(",", ":")).encode()),
        _b64url(json.dumps(payload, separators=(",", ":")).encode()),
    ]
    signing_input = ".".join(segments).encode()
    sig = hmac.new(config.JWT_SECRET.encode(), signing_input, hashlib.sha256).digest()
    segments.append(_b64url(sig))
    return ".".join(segments)


def verify_token(token: str) -> dict | None:
    try:
        h_b64, p_b64, sig_b64 = token.split(".")
        signing_input = f"{h_b64}.{p_b64}".encode()
        expected = hmac.new(config.JWT_SECRET.encode(), signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(sig_b64)):
            return None
        payload = json.loads(_b64url_decode(p_b64))
        if payload.get("exp", 0) < int(time.time()):
            return None
        return payload
    except Exception:  # noqa: BLE001
        return None
