"""
Provision (or reset) the platform System (Super) Admin account.

Idempotent — re-running updates the password/flag. Run from the backend/ dir:

    python3 seed_system_admin.py                       # uses config defaults / env
    KILALA_SYSADMIN_EMAIL=root@acme.com \
    KILALA_SYSADMIN_PASSWORD='S3cure-Pass!' python3 seed_system_admin.py

The System Admin is bound to the reserved sentinel tenant
(config.SYSTEM_TENANT_ID = "SYSTEM_0000_GLOBAL_ADMIN") rather than a NULL
company_id, and carries is_system_admin=1 — so it is fully separated from
Company Admin / Company User accounts while never creating an "unowned" row that
a mistaken tenant filter could expose.

Secrets policy: with KILALA_ENV=production this REFUSES to seed an account using
the known-default password, exiting non-zero. Provisioning the platform's most
privileged account with a password published in the source tree would hand the
console to anyone who reads it.
"""

from __future__ import annotations

import sys

from app import config, db
from app.security import hash_password


def run() -> int:
    try:
        findings = config.assert_secure_config()
    except config.InsecureConfigError as exc:
        print(f"\n[REFUSED] {exc}\n", file=sys.stderr)
        return 1

    db.init_db()
    email = config.SYSTEM_ADMIN_EMAIL.lower().strip()
    admin = db.create_system_admin(
        email=email,
        display_name=config.SYSTEM_ADMIN_NAME,
        password_hash=hash_password(config.SYSTEM_ADMIN_PASSWORD),
    )
    print(f"System Admin ready: {admin['email']} (is_system_admin={admin['is_system_admin']}, "
          f"company_id={admin['company_id']!r})")
    for f in findings:
        print(f"  ! {f}")
    if findings:
        print("  ! Set these before deploying, and run with KILALA_ENV=production to enforce them.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
