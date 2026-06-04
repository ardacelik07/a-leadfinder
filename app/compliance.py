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


def compliance_footer() -> str:
    """CAN-SPAM/KVKK footer: sender identity, physical address, opt-out."""
    company = settings.sender_company or settings.sender_name or "Our company"
    address = settings.sender_address or "[your business address]"
    sender_email = settings.sender_email or "[your email]"
    return (
        f"\n\n--\n{settings.sender_name}\n{company}\n{address}\n\n"
        f"You are receiving this because we believe it may be relevant to your "
        f"business. If you'd rather not hear from us, simply reply with "
        f"\"unsubscribe\" or email {sender_email} and we'll remove you immediately."
    )


def apply_footer(body: str) -> str:
    return body.rstrip() + compliance_footer()
