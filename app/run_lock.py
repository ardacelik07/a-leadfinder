"""DB-backed campaign run lock (replaces fragile in-memory-only lock)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db import session_scope
from app.models import CampaignRun

STALE_MINUTES = 10


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def get_run(campaign_id: int) -> CampaignRun | None:
    with session_scope() as s:
        return s.get(CampaignRun, campaign_id)


def maybe_clear_stale(campaign_id: int) -> bool:
    """Return True if was stale and cleared."""
    with session_scope() as s:
        row = s.get(CampaignRun, campaign_id)
        if not row or row.status != "running":
            return False
        started = _naive_utc(row.started_at)
        if utcnow().replace(tzinfo=None) - started > timedelta(minutes=STALE_MINUTES):
            row.status = "idle"
            row.error = "Zaman aşımı — otomatik sıfırlandı"
            return True
    return False


def try_start(campaign_id: int) -> tuple[bool, str]:
    maybe_clear_stale(campaign_id)
    with session_scope() as s:
        row = s.get(CampaignRun, campaign_id)
        if row is None:
            row = CampaignRun(campaign_id=campaign_id, status="idle")
            s.add(row)
            s.flush()
        if row.status == "running":
            return False, "Bu kampanya zaten çalışıyor."
        row.status = "running"
        row.started_at = utcnow().replace(tzinfo=None)
        row.finished_at = None
        row.error = ""
        row.summary = {}
        return True, ""


def finish(campaign_id: int, *, summary: dict | None = None, error: str = "") -> None:
    with session_scope() as s:
        row = s.get(CampaignRun, campaign_id)
        if row is None:
            row = CampaignRun(campaign_id=campaign_id)
            s.add(row)
        row.status = "error" if error else "idle"
        row.finished_at = utcnow().replace(tzinfo=None)
        row.summary = summary or {}
        row.error = error


def force_reset(campaign_id: int) -> None:
    with session_scope() as s:
        row = s.get(CampaignRun, campaign_id)
        if row is None:
            row = CampaignRun(campaign_id=campaign_id, status="idle")
            s.add(row)
        else:
            row.status = "idle"
            row.error = ""
            row.finished_at = utcnow().replace(tzinfo=None)


def is_running(campaign_id: int) -> bool:
    maybe_clear_stale(campaign_id)
    with session_scope() as s:
        row = s.get(CampaignRun, campaign_id)
        return bool(row and row.status == "running")
