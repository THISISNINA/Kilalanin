"""
Outbound notifications (email invitations).

Kept deliberately transport-agnostic: if SMTP settings are present in the
environment the invite is sent for real; otherwise it is logged and the caller
still receives the registration link to hand over out-of-band. This means the
System Admin provisioning flow never *fails* just because email isn't wired up
in a demo/offline deployment.
"""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

log = logging.getLogger("kilalanin.notify")


def send_admin_invite(*, to_email: str, company_name: str, registration_link: str,
                      activation_code: str) -> bool:
    """Email a provisioned Company Admin their activation link. Returns True if a
    real message was dispatched, False if it was only logged (dev/offline)."""
    subject = f"You're invited to administer {company_name} on Kilalanin"
    body = (
        f"Hello,\n\n"
        f"A Kilalanin workspace has been provisioned for {company_name}.\n"
        f"You have been designated its Company Administrator.\n\n"
        f"Activate your account and set a password here:\n"
        f"  {registration_link}\n\n"
        f"Activation code: {activation_code}\n\n"
        f"This link is single-use. If you did not expect this, ignore this email.\n"
    )

    host = os.environ.get("SMTP_HOST")
    if not host:
        log.info("[invite] (no SMTP configured) %s -> %s | link=%s",
                 company_name, to_email, registration_link)
        return False

    try:
        msg = EmailMessage()
        msg["From"] = os.environ.get("SMTP_FROM", "no-reply@kilalanin.local")
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(body)
        port = int(os.environ.get("SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=15) as s:
            if os.environ.get("SMTP_STARTTLS", "1") == "1":
                s.starttls()
            user = os.environ.get("SMTP_USER")
            if user:
                s.login(user, os.environ.get("SMTP_PASSWORD", ""))
            s.send_message(msg)
        log.info("[invite] sent to %s for %s", to_email, company_name)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("[invite] SMTP send failed (%s) - link still returned to admin", exc)
        return False
