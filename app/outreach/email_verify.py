"""Pre-send email verification (ZeroBounce primary, Hunter fallback)."""
from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_ZB_BASE = "https://api.zerobounce.net/v2/validate"
_HUNTER_BASE = "https://api.hunter.io/v2/email-verifier"

# ZeroBounce statuses we allow sending to.
_ZB_OK = {"valid", "catch-all"}
# Hunter statuses.
_HUNTER_OK = {"valid", "accept_all"}


def _zerobounce_ok(email: str) -> tuple[bool, str]:
    if not settings.zerobounce_api_key:
        return True, "zerobounce skipped"
    try:
        resp = httpx.get(
            _ZB_BASE,
            params={"api_key": settings.zerobounce_api_key, "email": email},
            timeout=25,
        )
        resp.raise_for_status()
        status = (resp.json().get("status") or "").lower()
        if status in _ZB_OK:
            return True, f"zerobounce:{status}"
        return False, f"zerobounce:{status or 'invalid'}"
    except httpx.HTTPError as exc:
        logger.warning("ZeroBounce failed for %s: %s", email, exc)
        return True, "zerobounce error — skipped"


def _hunter_ok(email: str) -> tuple[bool, str]:
    if not settings.hunter_api_key:
        return True, "hunter skipped"
    try:
        resp = httpx.get(
            _HUNTER_BASE,
            params={"email": email, "api_key": settings.hunter_api_key},
            timeout=25,
        )
        resp.raise_for_status()
        status = (resp.json().get("data", {}).get("status") or "").lower()
        if status in _HUNTER_OK:
            return True, f"hunter:{status}"
        return False, f"hunter:{status or 'invalid'}"
    except httpx.HTTPError as exc:
        logger.warning("Hunter verify failed for %s: %s", email, exc)
        return True, "hunter error — skipped"


def verify_for_send(email: str) -> tuple[bool, str]:
    """Return (ok_to_send, reason). Skips if no verifier keys configured."""
    email = (email or "").strip().lower()
    if not email:
        return False, "empty email"

    if settings.zerobounce_api_key:
        ok, reason = _zerobounce_ok(email)
        if not ok:
            return False, reason
        return True, reason

    if settings.hunter_api_key:
        ok, reason = _hunter_ok(email)
        if not ok:
            return False, reason
        return True, reason

    return True, "no verifier configured"
