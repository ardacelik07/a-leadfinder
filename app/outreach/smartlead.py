"""Smartlead API client.

Deliverability (SPF/DKIM/DMARC, warmup, inbox rotation) is delegated to Smartlead.
Push approved leads into a Smartlead campaign; the sequence template must use:
  Subject: {{custom_subject}}
  Body:    {{email_body}}
"""
from __future__ import annotations

import logging

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


def _cfg():
    """Read settings at call time — module-level import can stay stale after .env edits."""
    return get_settings()

_BASE = "https://server.smartlead.ai/api/v1"

# Custom field keys — must match Smartlead sequence template placeholders.
CF_SUBJECT = "custom_subject"
CF_BODY = "email_body"


def _enabled() -> bool:
    return bool(_cfg().smartlead_api_key)


def _params(extra: dict | None = None) -> dict:
    p = {"api_key": _cfg().smartlead_api_key}
    if extra:
        p.update(extra)
    return p


def resolve_campaign_id(override: str | None = None) -> str:
    cid = (override or "").strip() or (_cfg().smartlead_campaign_id or "").strip()
    return cid


def outreach_status() -> dict:
    """Summary for dashboard / API."""
    enabled = _enabled()
    cid = resolve_campaign_id()
    return {
        "configured": enabled and bool(cid),
        "dry_run": not enabled,
        "api_key_set": enabled,
        "campaign_id": cid,
        "campaign_id_set": bool(cid),
        "hint": (
            "Smartlead sequence şablonu: Konu={{custom_subject}}, Gövde={{email_body}}"
            if enabled and cid
            else "SMARTLEAD_API_KEY ve SMARTLEAD_CAMPAIGN_ID .env dosyasına ekleyin"
        ),
    }


def list_campaigns() -> list[dict]:
    if not _enabled():
        return []
    try:
        resp = httpx.get(f"{_BASE}/campaigns", params=_params(), timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return data
        return data.get("campaigns", []) or []
    except httpx.HTTPError as exc:
        logger.warning("Smartlead list campaigns failed: %s", exc)
        return []


def add_lead_to_campaign(
    campaign_id: str,
    *,
    email: str,
    subject: str,
    body: str,
    first_name: str = "",
    last_name: str = "",
    company: str = "",
    phone: str = "",
) -> dict:
    """Push a lead with personalized copy into Smartlead.

    Returns {ok, dry_run, added, skipped, error, provider_message_id}.
    """
    cid = resolve_campaign_id(campaign_id)
    if not _enabled():
        logger.info("[DRY-RUN] would send to %s | subject=%r", email, subject[:60])
        return {
            "ok": True,
            "dry_run": True,
            "added": 1,
            "skipped": 0,
            "error": "",
            "provider_message_id": "",
        }
    if not cid:
        return {
            "ok": False,
            "dry_run": False,
            "added": 0,
            "skipped": 0,
            "error": "SMARTLEAD_CAMPAIGN_ID eksik",
            "provider_message_id": "",
        }

    payload = {
        "lead_list": [
            {
                "email": email,
                "first_name": first_name,
                "last_name": last_name,
                "company_name": company,
                "phone_number": phone,
                "custom_fields": {
                    CF_SUBJECT: subject,
                    CF_BODY: body,
                },
            }
        ],
        "settings": {
            "ignore_global_block_list": False,
            "ignore_unsubscribe_list": False,
            "ignore_duplicate_leads_in_other_campaign": False,
        },
    }
    try:
        resp = httpx.post(
            f"{_BASE}/campaigns/{cid}/leads",
            params=_params(),
            json=payload,
            timeout=45,
        )
        if resp.status_code >= 400:
            err = resp.text[:300]
            logger.error("Smartlead add_lead %s for %s: %s", resp.status_code, email, err)
            return {
                "ok": False,
                "dry_run": False,
                "added": 0,
                "skipped": 0,
                "error": err,
                "provider_message_id": "",
            }
        data = resp.json() if resp.content else {}
        added = int(data.get("added_count") or data.get("upload_count") or 1)
        skipped = int(data.get("skipped_count") or 0)
        ok = added > 0 or skipped == 0
        return {
            "ok": ok,
            "dry_run": False,
            "added": added,
            "skipped": skipped,
            "error": "" if ok else "lead skipped by Smartlead",
            "provider_message_id": str(data.get("upload_count", added)),
        }
    except httpx.HTTPError as exc:
        logger.error("Smartlead add_lead failed for %s: %s", email, exc)
        return {
            "ok": False,
            "dry_run": False,
            "added": 0,
            "skipped": 0,
            "error": str(exc),
            "provider_message_id": "",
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
