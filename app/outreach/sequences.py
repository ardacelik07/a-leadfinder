"""Outreach orchestration: draft -> approve -> send -> follow-up.

Ties together personalization, compliance and the Smartlead provider while
persisting state in the DB. Respects human-in-the-loop approval and daily caps.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import func, select

from app.compliance import apply_footer, can_send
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
from app.agent import personalization
from app.outreach import smartlead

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


def _send_one(message_id: int) -> bool:
    with session_scope() as s:
        msg = s.get(OutreachMessage, message_id)
        if msg is None or msg.status != MessageStatus.approved:
            return False
        lead = msg.lead

        allowed, reason = can_send(lead.email)
        if not allowed:
            logger.info("Skipping lead %s: %s", lead.id, reason)
            msg.status = MessageStatus.failed
            return False

        result = smartlead.add_lead_to_campaign(
            settings.smartlead_campaign_id,
            email=lead.email,
            subject=msg.subject,
            body=apply_footer(msg.body),
            first_name=(lead.contact_name or "").split(" ")[0],
            company=lead.company_name,
        )
        if not result.get("ok"):
            msg.status = MessageStatus.failed
            return False

        msg.status = MessageStatus.sent
        msg.sent_at = utcnow()
        msg.provider_message_id = result.get("provider_message_id", "")
        lead.status = LeadStatus.sent
        return True


def send_approved(limit: int | None = None) -> int:
    """Send all approved (first-touch + follow-up) messages up to the daily cap."""
    cap = settings.daily_send_limit
    remaining = cap - _sent_today()
    if limit is not None:
        remaining = min(remaining, limit)
    if remaining <= 0:
        logger.info("Daily send cap reached.")
        return 0

    with session_scope() as s:
        ids = list(
            s.scalars(
                select(OutreachMessage.id)
                .where(OutreachMessage.status == MessageStatus.approved)
                .order_by(OutreachMessage.created_at)
                .limit(remaining)
            )
        )

    sent = 0
    for mid in ids:
        if _send_one(mid):
            sent += 1
    logger.info("Sent %s messages.", sent)
    return sent


def schedule_followups() -> int:
    """Create follow-up drafts for sent leads that haven't replied."""
    cutoff = utcnow() - timedelta(days=settings.followup_delay_days)
    created = 0
    with session_scope() as s:
        leads = list(
            s.scalars(select(Lead).where(Lead.status == LeadStatus.sent))
        )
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
