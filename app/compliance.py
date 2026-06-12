"""Compliance gate: suppression list + KVKK/GDPR/CAN-SPAM safeguards.

Every outbound message MUST pass `can_send` and have a compliant footer
(physical address + unsubscribe) appended before sending.
"""
from __future__ import annotations

import re

from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models import Suppression

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_suppressed(email: str) -> bool:
    email = (email or "").strip().lower()
    if not email:
        return True
    with session_scope() as s:
        found = s.scalar(select(Suppression).where(Suppression.email == email))
        return found is not None


def add_suppression(email: str, reason: str = "unsubscribe") -> None:
    email = (email or "").strip().lower()
    if not email:
        return
    with session_scope() as s:
        exists = s.scalar(select(Suppression).where(Suppression.email == email))
        if not exists:
            s.add(Suppression(email=email, reason=reason))


def valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match((email or "").strip()))


def can_send(email: str) -> tuple[bool, str]:
    """Return (allowed, reason_if_blocked)."""
    if not valid_email(email):
        return False, "invalid email format"
    if is_suppressed(email):
        return False, "email is on suppression list"
    return True, ""


def compliance_footer(
    *,
    sender_name: str = "",
    sender_company: str = "",
    sender_email: str = "",
) -> str:
    """CAN-SPAM/KVKK footer: sender identity, physical address, opt-out."""
    name = sender_name or settings.sender_name
    company = sender_company or settings.sender_company or name or "Our company"
    address = settings.sender_address or ""
    email = sender_email or settings.sender_email or "[your email]"
    lines = ["", "--"]
    if name:
        lines.append(name)
    lines.append(company)
    if address:
        lines.append(address)
    lines.extend(
        [
            "",
            "Bu mesajı işletmeniz için uygun olabileceğini düşündüğümüz için "
            "gönderiyoruz. İletişim almak istemezseniz \"unsubscribe\" yazarak "
            f"veya {email} adresine yazarak listeden çıkabilirsiniz.",
        ]
    )
    return "\n".join(lines)


def apply_footer(
    body: str,
    *,
    sender_name: str = "",
    sender_company: str = "",
    sender_email: str = "",
) -> str:
    return body.rstrip() + compliance_footer(
        sender_name=sender_name,
        sender_company=sender_company,
        sender_email=sender_email,
    )
