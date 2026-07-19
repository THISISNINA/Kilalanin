"""
Seed a couple of 'pending' coworkers under the first (demo) company so the Admin
Terminal has something to review out of the box.

Idempotent — safe to run repeatedly. Run from the backend/ directory:

    python3 seed_demo_users.py
"""

from __future__ import annotations

import secrets

from app import db
from app.security import hash_password

DEMO_PENDING = [
    ("pending.rivera@demo-co.com", "R. Rivera"),
    ("pending.okafor@demo-co.com", "C. Okafor"),
]


def run() -> None:
    db.init_db()
    with db.cursor() as conn:
        company = conn.execute(
            "SELECT * FROM companies ORDER BY created_at LIMIT 1"
        ).fetchone()
    if not company:
        print("No company exists yet — sign up an admin first, then re-run.")
        return
    company = dict(company)
    print(f"Seeding pending coworkers into company '{company['name']}' (code {company['code']})")

    added = 0
    for email, name in DEMO_PENDING:
        if db.get_user(email):
            print(f"  · {email} already exists — skipping")
            continue
        db.create_user(
            email=email, display_name=name, company=company["name"],
            # These fixtures exist only to populate the Admin Terminal's pending
            # queue — nobody ever logs in as them, so the password is a random
            # throwaway rather than a publishable literal.
            password_hash=hash_password(secrets.token_urlsafe(24)),
            role="analyst", company_id=company["id"], status="pending",
        )
        db.append_audit("SIGNUP_PENDING", email, "user", email,
                        {"company_id": company["id"], "seeded": True})
        added += 1
        print(f"  ✓ added pending user {name} <{email}>")

    pending = db.list_company_users(company["id"], "pending")
    print(f"Done. {added} added; {len(pending)} pending in the Admin Terminal.")


if __name__ == "__main__":
    run()
