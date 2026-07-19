"""
Tamper-evident audit ledger.

Every action against the API (screen performed, analyst note, status change,
override, settings change) is appended to a hash-chained ledger. Each entry
stores:

    entry_hash = SHA-256( prev_hash || canonical_json(payload) )

Because each hash binds the previous hash, changing or deleting any historical
row invalidates every subsequent hash — making tampering detectable via
`verify_chain()`. This is a data-integrity control, not a substitute for
access control or encryption.

The module is storage-agnostic and pure-stdlib: `append()` computes the hash
given the previous hash; the DB layer persists the row. `verify_chain()` walks
an ordered sequence of rows and returns the first break (if any).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone

GENESIS_HASH = "0" * 64


def _canonical(payload: dict) -> str:
    """Deterministic JSON: sorted keys, no whitespace, stable separators.

    Determinism is essential — the hash must be reproducible byte-for-byte when
    the chain is re-verified later.
    """
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_hash(prev_hash: str, payload: dict) -> str:
    material = f"{prev_hash}{_canonical(payload)}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


@dataclass
class LedgerEntry:
    seq: int
    action: str
    actor: str
    resource_type: str
    resource_id: str
    payload: dict
    recorded_at: str
    prev_hash: str
    entry_hash: str

    def to_row(self) -> dict:
        return {
            "seq": self.seq,
            "action": self.action,
            "actor": self.actor,
            "resource_type": self.resource_type,
            "resource_id": self.resource_id,
            "payload": _canonical(self.payload),
            "recorded_at": self.recorded_at,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


def build_entry(
    *,
    seq: int,
    action: str,
    actor: str,
    resource_type: str,
    resource_id: str,
    payload: dict,
    prev_hash: str,
    recorded_at: str | None = None,
) -> LedgerEntry:
    """Construct (but do not persist) the next ledger entry."""
    recorded_at = recorded_at or datetime.now(timezone.utc).isoformat()
    # The hashed material includes the chain-relevant metadata so it can't be
    # swapped between rows without detection.
    hashed_payload = {
        "seq": seq,
        "action": action,
        "actor": actor,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "recorded_at": recorded_at,
        "payload": payload,
    }
    entry_hash = compute_hash(prev_hash, hashed_payload)
    return LedgerEntry(
        seq=seq,
        action=action,
        actor=actor,
        resource_type=resource_type,
        resource_id=resource_id,
        payload=payload,
        recorded_at=recorded_at,
        prev_hash=prev_hash,
        entry_hash=entry_hash,
    )


def verify_chain(rows: list[dict]) -> dict:
    """Verify an ordered list of ledger rows.

    Each row is a dict with keys: seq, action, actor, resource_type,
    resource_id, payload (JSON string), recorded_at, prev_hash, entry_hash.

    Returns {"valid": bool, "checked": int, "broken_at": seq|None, "reason": str}.
    """
    prev = GENESIS_HASH
    for i, row in enumerate(rows):
        if row["prev_hash"] != prev:
            return {
                "valid": False,
                "checked": i,
                "broken_at": row["seq"],
                "reason": f"prev_hash mismatch at seq {row['seq']}: chain link broken (row inserted/removed/reordered).",
            }
        try:
            payload = json.loads(row["payload"])
        except (json.JSONDecodeError, TypeError):
            payload = row["payload"]
        recomputed = compute_hash(
            prev,
            {
                "seq": row["seq"],
                "action": row["action"],
                "actor": row["actor"],
                "resource_type": row["resource_type"],
                "resource_id": row["resource_id"],
                "recorded_at": row["recorded_at"],
                "payload": payload,
            },
        )
        if recomputed != row["entry_hash"]:
            return {
                "valid": False,
                "checked": i,
                "broken_at": row["seq"],
                "reason": f"entry_hash mismatch at seq {row['seq']}: row contents were altered after recording.",
            }
        prev = row["entry_hash"]
    return {
        "valid": True,
        "checked": len(rows),
        "broken_at": None,
        "reason": "All entries verified; hash chain intact.",
    }
