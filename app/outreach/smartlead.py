"""Smartlead API client.

Deliverability (SPF/DKIM/DMARC, domain warmup, inbox rotation) is delegated to
Smartlead. We push leads into a campaign and let Smartlead handle sending.
If no API key is configured the client runs in dry-run mode (logs only) so the
pipeline is fully testable end-to-end without external dependencies.
"""
from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_BASE = "https://server.smartlead.ai/api/v1"


def _enabled() -> bool:
    return bool(settings.smartlead_api_key)


def _params(extra: dict | None = None) -> dict:
    p = {"api_key": settings.smartlead_api_key}
    if extra:
        p.update(extra)
    return p


def add_lead_to_campaign(
    campaign_id: str,
    *,
    email: str,
    subject: str,
    body: str,
    first_name: str = "",
    company: str = "",
) -> dict:
    """Push a single lead with its personalized copy into a Smartlead campaign.

    Returns {ok, provider_message_id, dry_run}.
    """
    if not _enabled():
        logger.info("[DRY-RUN] would send to %s | subject=%r", email, subject)
        return {"ok": True, "provider_message_id": "", "dry_run": True}

    payload = {
        "lead_list": [
            {
                "email": email,
                "first_name": first_name,
                "company_name": company,
                # custom fields used by the campaign sequence template
                "custom_fields": {"subject": subject, "body": body},
            }
        ]
    }
    try:
        resp = httpx.post(
            f"{_BASE}/campaigns/{campaign_id}/leads",
            params=_params(),
            json=payload,
            timeout=30,
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.error("Smartlead add_lead failed for %s: %s", email, exc)
        return {"ok": False, "provider_message_id": "", "dry_run": False}

    data = resp.json()
    return {
        "ok": True,
        "provider_message_id": str(data.get("upload_count", "")),
        "dry_run": False,
    }


def configure_warmup(email_account_id: str) -> bool:
    """Enable conservative warmup for a connected mailbox."""
    if not _enabled():
        logger.info("[DRY-RUN] would enable warmup for %s", email_account_id)
        return True
    try:
        resp = httpx.post(
            f"{_BASE}/email-accounts/{email_account_id}/warmup",
            params=_params(),
            json={
                "warmup_enabled": True,
                "total_warmup_per_day": 15,
                "daily_rampup": 5,
                "reply_rate_percentage": 30,
                "auto_adjust_warmup": True,
                "is_rampup_enabled": True,
            },
            timeout=30,
        )
        resp.raise_for_status()
        return True
    except httpx.HTTPError as exc:
        logger.error("Smartlead warmup config failed: %s", exc)
        return False
