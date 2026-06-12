"""SQLAlchemy ORM models for the lead pipeline."""
from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class LeadStatus(str, enum.Enum):
    discovered = "discovered"
    enriched = "enriched"
    scored = "scored"
    personalized = "personalized"
    queued = "queued"          # waiting for human approval
    approved = "approved"
    sent = "sent"
    replied = "replied"
    bounced = "bounced"
    unsubscribed = "unsubscribed"
    rejected = "rejected"


class MessageStatus(str, enum.Enum):
    draft = "draft"
    approved = "approved"
    sent = "sent"
    failed = "failed"


class CampaignRun(Base):
    """Per-campaign pipeline run lock + last summary."""

    __tablename__ = "campaign_runs"

    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(32), default="idle")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[dict] = mapped_column(JSON, default=dict)


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    # Ideal Customer Profile description (free text + structured criteria)
    icp_description: Mapped[str] = mapped_column(Text, default="")
    icp_criteria: Mapped[dict] = mapped_column(JSON, default=dict)
    # Sender / product (used in outreach copy for this campaign)
    sender_company: Mapped[str] = mapped_column(String(255), default="")
    sender_website: Mapped[str] = mapped_column(String(512), default="")
    sender_name: Mapped[str] = mapped_column(String(255), default="")
    sender_email: Mapped[str] = mapped_column(String(320), default="")
    sender_phone: Mapped[str] = mapped_column(String(64), default="")
    product_pitch: Mapped[str] = mapped_column(Text, default="")
    # Optional social proof — only mention in mail when non-empty (no fabrication).
    reference_clients: Mapped[str] = mapped_column(Text, default="")
    # Optional per-campaign Smartlead campaign ID (falls back to SMARTLEAD_CAMPAIGN_ID in .env)
    smartlead_campaign_id: Mapped[str] = mapped_column(String(64), default="")
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    leads: Mapped[list["Lead"]] = relationship(back_populates="campaign")


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int | None] = mapped_column(
        ForeignKey("campaigns.id"), nullable=True
    )

    company_name: Mapped[str] = mapped_column(String(255), default="")
    website: Mapped[str] = mapped_column(String(512), default="")
    contact_name: Mapped[str] = mapped_column(String(255), default="")
    first_name: Mapped[str] = mapped_column(String(128), default="")
    last_name: Mapped[str] = mapped_column(String(128), default="")
    title: Mapped[str] = mapped_column(String(255), default="")
    email: Mapped[str] = mapped_column(String(320), default="", index=True)
    emails: Mapped[str] = mapped_column(Text, default="")
    linkedin_url: Mapped[str] = mapped_column(String(512), default="")
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    industry: Mapped[str] = mapped_column(String(255), default="")
    location: Mapped[str] = mapped_column(String(255), default="")

    source: Mapped[str] = mapped_column(String(64), default="")
    email_verified: Mapped[bool] = mapped_column(default=False)

    # AI scoring
    score: Mapped[float] = mapped_column(Float, default=0.0)
    score_reason: Mapped[str] = mapped_column(Text, default="")

    # Raw enrichment context gathered from web/sources (fed to personalization)
    research: Mapped[dict] = mapped_column(JSON, default=dict)

    status: Mapped[LeadStatus] = mapped_column(
        Enum(LeadStatus), default=LeadStatus.discovered
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )

    campaign: Mapped["Campaign"] = relationship(back_populates="leads")
    messages: Mapped[list["OutreachMessage"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )


class OutreachMessage(Base):
    __tablename__ = "outreach_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"))

    # step 0 = first touch, 1+ = follow-ups
    step: Mapped[int] = mapped_column(Integer, default=0)
    channel: Mapped[str] = mapped_column(String(32), default="email")
    subject: Mapped[str] = mapped_column(String(512), default="")
    body: Mapped[str] = mapped_column(Text, default="")

    status: Mapped[MessageStatus] = mapped_column(
        Enum(MessageStatus), default=MessageStatus.draft
    )
    provider_message_id: Mapped[str] = mapped_column(String(255), default="")
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    lead: Mapped["Lead"] = relationship(back_populates="messages")


class Event(Base):
    """Tracking events from the email provider (open/click/reply/bounce)."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id"), nullable=True)
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("outreach_messages.id"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(32))  # open|click|reply|bounce|unsubscribe
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Suppression(Base):
    """Opt-out / do-not-contact list (compliance)."""

    __tablename__ = "suppressions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    reason: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
