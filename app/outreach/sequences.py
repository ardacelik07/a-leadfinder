"""Outreach orchestration: draft -> approve -> send -> follow-up."""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import func, select

from app.agent import personalization
from app.compliance import add_suppression, apply_footer, can_send
from app.config import settings
from app.db import session_scope
from app.models import (
    Campaign,
    Lead,
    LeadStatus,
    MessageStatus,
    OutreachMessage,
    utcnow,
)
from app.outreach import smartlead
from app.outreach.email_verify import verify_for_send

logger = logging.getLogger(__name__)


def create_draft(lead_id: int, *, step: int = 0) -> int | None:
    """Generate a personalized draft message for a lead. Returns message id."""
    with session_scope() as s:
        lead = s.get(Lead, lead_id)
        if lead is None:
            return None
        campaign = s.get(Campaign, lead.campaign_id)
        copy = personalization.write_message(lead, step=step, campaign=campaign)
        if not copy["subject"] or not copy["body"]:
            logger.warning("Empty draft generated for lead %s", lead_id)
            return None

        msg = OutreachMessage(
            lead_id=lead.id,
            step=step,
            channel="email",
            subject=copy["subject"],
            body=copy["body"],
            status=MessageStatus.draft,
        )
        s.add(msg)
        if step == 0:
            lead.status = (
                LeadStatus.queued if settings.require_approval else LeadStatus.approved
            )
        s.flush()
        return msg.id


def approve_message(message_id: int) -> bool:
    with session_scope() as s:
        msg = s.get(OutreachMessage, message_id)
        if msg is None or msg.status != MessageStatus.draft:
            return False
        msg.status = MessageStatus.approved
        if msg.lead:
            msg.lead.status = LeadStatus.approved
        return True


def reject_lead(lead_id: int) -> bool:
    with session_scope() as s:
        lead = s.get(Lead, lead_id)
        if lead is None:
            return False
        lead.status = LeadStatus.rejected
        for m in lead.messages:
            if m.status == MessageStatus.draft:
                m.status = MessageStatus.failed
        return True


def _sent_today() -> int:
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    with session_scope() as s:
        return (
            s.scalar(
                select(func.count(OutreachMessage.id)).where(
                    OutreachMessage.status == MessageStatus.sent,
                    OutreachMessage.sent_at >= start,
                )
            )
            or 0
        )


def _campaign_for_lead(lead: Lead) -> Campaign | None:
    if not lead.campaign_id:
        return None
    with session_scope() as s:
        return s.get(Campaign, lead.campaign_id)


def _smartlead_id_for_lead(lead: Lead) -> str:
    camp = _campaign_for_lead(lead)
    if camp and camp.smartlead_campaign_id:
        return camp.smartlead_campaign_id.strip()
    return settings.smartlead_campaign_id


def _send_one(message_id: int) -> dict:
    """Send one approved message. Returns {ok, dry_run, error}."""
    with session_scope() as s:
        msg = s.get(OutreachMessage, message_id)
        if msg is None or msg.status != MessageStatus.approved:
            return {"ok": False, "dry_run": False, "error": "not approved"}
        lead = msg.lead
        if lead is None:
            return {"ok": False, "dry_run": False, "error": "no lead"}

        allowed, reason = can_send(lead.email)
        if not allowed:
            logger.info("Skipping lead %s: %s", lead.id, reason)
            msg.status = MessageStatus.failed
            return {"ok": False, "dry_run": False, "error": reason}

        v_ok, v_reason = verify_for_send(lead.email)
        if not v_ok:
            logger.info("Email verify blocked lead %s: %s", lead.id, v_reason)
            add_suppression(lead.email, reason=f"verify:{v_reason}")
            msg.status = MessageStatus.failed
            lead.status = LeadStatus.bounced
            return {"ok": False, "dry_run": False, "error": v_reason}

        camp = s.get(Campaign, lead.campaign_id) if lead.campaign_id else None
        fn = (lead.first_name or "").strip()
        ln = (lead.last_name or "").strip()
        if not fn and lead.contact_name:
            parts = lead.contact_name.split()
            fn = parts[0]
            ln = parts[-1] if len(parts) > 1 else ""
        phone = ""
        if lead.research and isinstance(lead.research, dict):
            phone = str(lead.research.get("phone") or "")
        if camp and camp.sender_phone:
            pass  # sender phone is for signature only

        body_with_footer = apply_footer(
            msg.body,
            sender_name=(camp.sender_name if camp else "") or settings.sender_name,
            sender_company=(camp.sender_company if camp else "") or settings.sender_company,
            sender_email=(camp.sender_email if camp else "") or settings.sender_email,
        )

        sl_id = _smartlead_id_for_lead(lead)
        result = smartlead.add_lead_to_campaign(
            sl_id,
            email=lead.email,
            subject=msg.subject,
            body=body_with_footer,
            first_name=fn,
            last_name=ln,
            company=lead.company_name,
            phone=phone,
        )
        if not result.get("ok"):
            msg.status = MessageStatus.failed
            return {
                "ok": False,
                "dry_run": result.get("dry_run", False),
                "error": result.get("error") or "smartlead failed",
            }

        msg.status = MessageStatus.sent
        msg.sent_at = utcnow()
        msg.provider_message_id = result.get("provider_message_id", "")
        lead.status = LeadStatus.sent
        return {
            "ok": True,
            "dry_run": result.get("dry_run", False),
            "error": "",
        }


def approve_and_send(message_id: int) -> dict:
    """Approve draft then send immediately."""
    with session_scope() as s:
        msg = s.get(OutreachMessage, message_id)
        if msg is None:
            return {"ok": False, "sent": False, "error": "mesaj bulunamadı"}
        if msg.status == MessageStatus.sent:
            return {"ok": False, "sent": False, "error": "zaten gönderildi"}
        if msg.status == MessageStatus.approved:
            out = _send_one(message_id)
            return {
                "ok": out["ok"],
                "sent": out["ok"],
                "dry_run": out.get("dry_run", False),
                "error": out.get("error", ""),
            }
    if not approve_message(message_id):
        return {"ok": False, "sent": False, "error": "onaylanamadı (taslak değil?)"}
    out = _send_one(message_id)
    return {
        "ok": out["ok"],
        "sent": out["ok"],
        "dry_run": out.get("dry_run", False),
        "error": out.get("error", ""),
    }


def send_from_preview(
    lead_id: int,
    *,
    email: str,
    subject: str,
    body: str,
) -> dict:
    """Create/update draft from preview and send — ignores min_score_to_send."""
    email = email.strip()
    if not email or "@" not in email:
        return {"ok": False, "sent": False, "error": "Geçerli bir e-posta adresi girin"}
    if not (subject or "").strip() or not (body or "").strip():
        return {"ok": False, "sent": False, "error": "Konu veya mail gövdesi boş"}

    message_id: int | None = None
    with session_scope() as s:
        lead = s.get(Lead, lead_id)
        if lead is None:
            return {"ok": False, "sent": False, "error": "Lead bulunamadı"}

        already_sent = s.scalar(
            select(OutreachMessage.id).where(
                OutreachMessage.lead_id == lead_id,
                OutreachMessage.step == 0,
                OutreachMessage.status == MessageStatus.sent,
            )
        )
        if already_sent:
            return {"ok": False, "sent": False, "error": "Bu lead'e zaten mail gönderildi"}

        lead.email = email
        lead.email_verified = True

        msg = s.scalar(
            select(OutreachMessage)
            .where(
                OutreachMessage.lead_id == lead_id,
                OutreachMessage.step == 0,
                OutreachMessage.status.in_(
                    (MessageStatus.draft, MessageStatus.approved)
                ),
            )
            .order_by(OutreachMessage.id.desc())
        )
        if msg is None:
            msg = OutreachMessage(
                lead_id=lead_id,
                step=0,
                channel="email",
                subject=subject.strip(),
                body=body.strip(),
                status=MessageStatus.draft,
            )
            s.add(msg)
            lead.status = LeadStatus.queued
        else:
            msg.subject = subject.strip()
            msg.body = body.strip()
        s.flush()
        message_id = msg.id

    if message_id is None:
        return {"ok": False, "sent": False, "error": "Mesaj oluşturulamadı"}
    return approve_and_send(message_id)


def send_approved(
    limit: int | None = None,
    *,
    campaign_id: int | None = None,
) -> dict:
    """Send approved messages up to daily cap. Returns summary dict."""
    cap = settings.daily_send_limit
    remaining = cap - _sent_today()
    if limit is not None:
        remaining = min(remaining, limit)
    if remaining <= 0:
        return {
            "sent": 0,
            "failed": 0,
            "dry_run": smartlead.outreach_status()["dry_run"],
            "errors": ["Günlük gönderim limiti doldu"],
        }

    with session_scope() as s:
        q = (
            select(OutreachMessage.id)
            .join(Lead, OutreachMessage.lead_id == Lead.id)
            .where(OutreachMessage.status == MessageStatus.approved)
            .order_by(OutreachMessage.created_at)
            .limit(remaining)
        )
        if campaign_id:
            q = q.where(Lead.campaign_id == campaign_id)
        ids = list(s.scalars(q))

    sent = 0
    failed = 0
    dry_run = False
    errors: list[str] = []
    for mid in ids:
        out = _send_one(mid)
        if out["ok"]:
            sent += 1
            dry_run = dry_run or out.get("dry_run", False)
        else:
            failed += 1
            if out.get("error"):
                errors.append(out["error"][:120])

    logger.info("Send batch: sent=%s failed=%s", sent, failed)
    return {
        "sent": sent,
        "failed": failed,
        "dry_run": dry_run,
        "errors": errors[:5],
    }


def schedule_followups() -> int:
    """Create follow-up drafts for sent leads that haven't replied."""
    cutoff = utcnow() - timedelta(days=settings.followup_delay_days)
    created = 0
    with session_scope() as s:
        leads = list(s.scalars(select(Lead).where(Lead.status == LeadStatus.sent)))
        targets = []
        for lead in leads:
            sent_steps = [m for m in lead.messages if m.status == MessageStatus.sent]
            if not sent_steps:
                continue
            last = max(sent_steps, key=lambda m: m.step)
            if last.step >= settings.max_followups:
                continue
            if last.sent_at and last.sent_at <= cutoff:
                targets.append((lead.id, last.step + 1))

    for lead_id, next_step in targets:
        mid = create_draft(lead_id, step=next_step)
        if mid is not None:
            created += 1
            if not settings.require_approval:
                approve_message(mid)
    return created
