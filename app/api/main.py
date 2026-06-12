"""FastAPI app: dashboard, approval queue, metrics and provider webhook."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from app.compliance import add_suppression
from app.db import init_db, session_scope
from app.models import (
    Campaign,
    Event,
    Lead,
    LeadStatus,
    MessageStatus,
    OutreachMessage,
)
from app.outreach import sequences

logger = logging.getLogger(__name__)

# Background campaign runs (avoid blocking the web server).
_run_lock = threading.Lock()
_run_jobs: dict[int, dict] = {}
_RUN_STALE_SECONDS = 45 * 60

app = FastAPI(title="B2B Lead AI Agent")
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "web"))

# Ensure tables exist as soon as the module is imported (idempotent), so the
# dashboard never hits a missing-table error even outside the startup event.
init_db()


@app.on_event("startup")
def _startup() -> None:
    from app.config import refresh_settings

    refresh_settings()
    init_db()


def _parse_campaign_id(raw: str | int | None) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    s = str(raw).strip()
    if not s or s.lower() in ("none", "null", "undefined"):
        return None
    try:
        return int(s)
    except ValueError:
        return None


@app.get("/", response_class=HTMLResponse)
def dashboard(
    request: Request,
    campaign_id: str | int | None = None,
    last_run: bool = False,
    source: str | None = None,
):
    from datetime import datetime, timedelta

    from app import run_lock

    campaign_id = _parse_campaign_id(campaign_id)
    if source is not None and not str(source).strip():
        source = None

    with session_scope() as s:
        campaigns = list(s.scalars(select(Campaign).order_by(Campaign.id.desc())))
        campaigns_view = [
            {
                "id": c.id,
                "name": c.name,
                "active": c.active,
                "icp": c.icp_description,
                "sender_company": c.sender_company or "",
                "sender_website": c.sender_website or "",
            }
            for c in campaigns
        ]

        last_run_id = None
        run_stats = {}
        if campaign_id:
            last_run_id = s.scalar(
                select(func.max(Lead.run_id)).where(Lead.campaign_id == campaign_id)
            )
            run_row = run_lock.get_run(campaign_id)
            if run_row and run_row.summary:
                run_stats = run_row.summary

        lead_q = select(Lead).order_by(Lead.id.desc()).limit(200)
        if campaign_id:
            lead_q = select(Lead).where(Lead.campaign_id == campaign_id)
            if last_run and last_run_id:
                lead_q = lead_q.where(Lead.run_id == last_run_id)
            elif last_run:
                since = datetime.utcnow() - timedelta(hours=24)
                lead_q = lead_q.where(Lead.created_at >= since)
            if source:
                lead_q = lead_q.where(Lead.source == source)
            lead_q = lead_q.order_by(Lead.id.desc()).limit(200)

        total_leads = s.scalar(select(func.count(Lead.id))) or 0
        sent = s.scalar(
            select(func.count(OutreachMessage.id)).where(
                OutreachMessage.status == MessageStatus.sent
            )
        ) or 0
        replies = s.scalar(
            select(func.count(Lead.id)).where(Lead.status == LeadStatus.replied)
        ) or 0
        opens = s.scalar(
            select(func.count(Event.id)).where(Event.event_type.in_(("open", "opened")))
        ) or 0
        clicks = s.scalar(
            select(func.count(Event.id)).where(Event.event_type.in_(("click", "clicked")))
        ) or 0
        bounces = s.scalar(
            select(func.count(Event.id)).where(Event.event_type.in_(("bounce", "bounced")))
        ) or 0
        approved_count = s.scalar(
            select(func.count(OutreachMessage.id)).where(
                OutreachMessage.status == MessageStatus.approved
            )
        ) or 0

        selected_campaign_data = None
        if campaign_id:
            camp = s.get(Campaign, campaign_id)
            if camp:
                selected_campaign_data = {
                    "id": camp.id,
                    "name": camp.name,
                    "icp_description": camp.icp_description,
                    "sender_company": camp.sender_company or "",
                    "sender_website": camp.sender_website or "",
                    "sender_name": camp.sender_name or "",
                    "sender_email": camp.sender_email or "",
                    "sender_phone": camp.sender_phone or "",
                    "product_pitch": camp.product_pitch or "",
                    "reference_clients": camp.reference_clients or "",
                    "smartlead_campaign_id": camp.smartlead_campaign_id or "",
                }

        queue = list(
            s.scalars(
                select(OutreachMessage)
                .where(OutreachMessage.status == MessageStatus.draft)
                .order_by(OutreachMessage.created_at.desc())
                .limit(50)
            )
        )
        queue_view = [
            {
                "message_id": m.id,
                "lead_id": m.lead_id,
                "company": m.lead.company_name,
                "email": m.lead.email,
                "score": round(m.lead.score, 1),
                "score_reason": m.lead.score_reason,
                "step": m.step,
                "subject": m.subject,
                "body": m.body,
            }
            for m in queue
        ]

        leads = list(s.scalars(lead_q))
        leads_view = []
        for l in leads:
            ai = (l.research or {}).get("ai_research", {})
            intent = ai.get("intent_score", "") if isinstance(ai, dict) else ""
            alt = (l.research or {}).get("alt_sources") or []
            src_parts = [l.source] if l.source else []
            for a in alt:
                if a and a not in src_parts:
                    src_parts.append(a)
            leads_view.append(
                {
                    "id": l.id,
                    "company": l.company_name,
                    "contact": l.contact_name,
                    "email": l.email,
                    "no_email": not (l.email or "").strip(),
                    "phone": (l.research or {}).get("phone", ""),
                    "score": round(l.score, 1),
                    "intent_score": intent,
                    "status": l.status.value,
                    "source": l.source,
                    "source_label": " · ".join(src_parts) if src_parts else "—",
                    "campaign_id": l.campaign_id,
                    "run_id": l.run_id,
                }
            )

    from app.outreach import smartlead

    outreach = smartlead.outreach_status()
    metrics = {
        "total_leads": total_leads,
        "sent": sent,
        "replies": replies,
        "queue": len(queue_view),
        "approved": approved_count,
        "opens": opens,
        "clicks": clicks,
        "bounces": bounces,
    }
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "metrics": metrics,
            "queue": queue_view,
            "leads": leads_view,
            "campaigns": campaigns_view,
            "selected_campaign": campaign_id,
            "selected_campaign_data": selected_campaign_data,
            "last_run": last_run,
            "filter_source": source or "",
            "run_stats": run_stats,
            "last_run_id": last_run_id,
            "outreach": outreach,
        },
    )


@app.post("/campaigns/create")
def create_campaign(
    name: str = Form(...),
    icp_description: str = Form(...),
    sender_company: str = Form(""),
    sender_website: str = Form(""),
    sender_name: str = Form(""),
    sender_email: str = Form(""),
    sender_phone: str = Form(""),
    product_pitch: str = Form(""),
    reference_clients: str = Form(""),
    smartlead_campaign_id: str = Form(""),
):
    with session_scope() as s:
        c = Campaign(
            name=name,
            icp_description=icp_description,
            sender_company=sender_company.strip(),
            sender_website=sender_website.strip(),
            sender_name=sender_name.strip(),
            sender_email=sender_email.strip(),
            sender_phone=sender_phone.strip(),
            product_pitch=product_pitch.strip(),
            reference_clients=reference_clients.strip(),
            smartlead_campaign_id=smartlead_campaign_id.strip(),
        )
        s.add(c)
        s.flush()
        cid = c.id
    return RedirectResponse(f"/?campaign_id={cid}", status_code=303)


@app.post("/campaigns/{campaign_id}/edit")
def edit_campaign(
    campaign_id: int,
    name: str = Form(...),
    icp_description: str = Form(...),
    sender_company: str = Form(""),
    sender_website: str = Form(""),
    sender_name: str = Form(""),
    sender_email: str = Form(""),
    sender_phone: str = Form(""),
    product_pitch: str = Form(""),
    reference_clients: str = Form(""),
    smartlead_campaign_id: str = Form(""),
):
    with session_scope() as s:
        c = s.get(Campaign, campaign_id)
        if c is None:
            raise HTTPException(404, "campaign not found")
        c.name = name.strip()
        c.icp_description = icp_description.strip()
        c.sender_company = sender_company.strip()
        c.sender_website = sender_website.strip()
        c.sender_name = sender_name.strip()
        c.sender_email = sender_email.strip()
        c.sender_phone = sender_phone.strip()
        c.product_pitch = product_pitch.strip()
        c.reference_clients = reference_clients.strip()
        c.smartlead_campaign_id = smartlead_campaign_id.strip()
    return RedirectResponse(f"/?campaign_id={campaign_id}", status_code=303)


@app.get("/api/leads/{lead_id}/preview-draft")
def preview_draft(lead_id: int):
    from app.agent import personalization
    from app.config import get_settings

    with session_scope() as s:
        lead = s.get(Lead, lead_id)
        if lead is None:
            raise HTTPException(404, "lead not found")
        campaign = s.get(Campaign, lead.campaign_id) if lead.campaign_id else None
        copy = personalization.write_message(lead, campaign=campaign)
        draft = s.scalar(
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
        sent = s.scalar(
            select(OutreachMessage.id).where(
                OutreachMessage.lead_id == lead_id,
                OutreachMessage.step == 0,
                OutreachMessage.status == MessageStatus.sent,
            )
        )
        min_score = get_settings().min_score_to_send
    return JSONResponse(
        {
            **copy,
            "lead_id": lead_id,
            "company": lead.company_name,
            "email": (lead.email or "").strip(),
            "score": round(float(lead.score or 0), 1),
            "min_score_to_send": min_score,
            "below_auto_threshold": float(lead.score or 0) < min_score,
            "message_id": draft.id if draft else None,
            "already_sent": bool(sent),
        }
    )


@app.post("/api/leads/{lead_id}/send-from-preview")
async def send_from_preview(lead_id: int, request: Request):
    payload = await request.json()
    email = (payload.get("email") or "").strip()
    subject = (payload.get("subject") or "").strip()
    body = (payload.get("body") or "").strip()
    result = sequences.send_from_preview(
        lead_id, email=email, subject=subject, body=body
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error") or "send failed")
    return JSONResponse(result)


@app.get("/api/campaigns/{campaign_id}/run-status")
def campaign_run_status(campaign_id: int):
    from app import run_lock

    run_lock.maybe_clear_stale(campaign_id)
    with _run_lock:
        job = dict(_run_jobs.get(campaign_id) or {})
    db_run = run_lock.get_run(campaign_id)
    if db_run and db_run.status == "running" and not job:
        job = {"status": "running", "started_at": db_run.started_at.timestamp() if db_run.started_at else time.time()}
    if not job and db_run and db_run.summary and db_run.status == "idle":
        return {"status": "done", "summary": db_run.summary}
    if not job:
        return {"status": "idle"}
    if job.get("status") == "running":
        started_at = float(job.get("started_at", 0.0) or 0.0)
        if started_at <= 0:
            # Legacy in-memory job format from older code: unblock it.
            with _run_lock:
                _run_jobs[campaign_id] = {
                    "status": "error",
                    "summary": None,
                    "error": "Önceki çalışma bilgisi eksik kaldı. Tekrar deneyin.",
                }
            return _run_jobs[campaign_id]
        running_for = max(0.0, time.time() - started_at)
        job["running_for_sec"] = int(running_for)
        if running_for > _RUN_STALE_SECONDS:
            # Auto-unblock stuck runs so user can retry.
            with _run_lock:
                _run_jobs[campaign_id] = {
                    "status": "error",
                    "summary": None,
                    "error": "Önceki çalışma zaman aşımına uğradı. Tekrar deneyin.",
                }
            return _run_jobs[campaign_id]
    return job


@app.post("/campaigns/{campaign_id}/reset-lock")
def reset_campaign_lock(campaign_id: int):
    from app import run_lock

    run_lock.force_reset(campaign_id)
    with _run_lock:
        _run_jobs.pop(campaign_id, None)
    return JSONResponse({"ok": True})


@app.post("/campaigns/{campaign_id}/run")
def run_campaign(campaign_id: int, force: bool = False):
    """Start discovery pipeline in background; poll run-status for result."""
    from app import run_lock
    from app.agent.pipeline import run_for_campaign

    with session_scope() as s:
        campaign = s.get(Campaign, campaign_id)
        if campaign is None:
            raise HTTPException(404, "campaign not found")
        if not campaign.active:
            raise HTTPException(400, "campaign is inactive")

    if not force:
        ok, msg = run_lock.try_start(campaign_id)
        if not ok:
            return JSONResponse({"ok": False, "message": msg}, status_code=409)
    else:
        run_lock.force_reset(campaign_id)
        run_lock.try_start(campaign_id)

    with _run_lock:
        _run_jobs[campaign_id] = {
            "status": "running",
            "summary": None,
            "error": None,
            "stage": "Başlatılıyor",
            "progress": 0,
            "eta_sec": 120,
            "started_at": time.time(),
        }

    def _progress(stage: str, pct: int, eta: int | None = None) -> None:
        with _run_lock:
            cur = dict(_run_jobs.get(campaign_id) or {})
            cur.update(
                status="running",
                stage=stage,
                progress=pct,
                eta_sec=eta,
                started_at=cur.get("started_at", time.time()),
            )
            _run_jobs[campaign_id] = cur

    def _run():
        try:
            logger.info("Pipeline starting for campaign %s", campaign_id)
            _progress("Başlatılıyor", 5, 120)
            from app.config import refresh_settings

            refresh_settings()
            summary = run_for_campaign(
                campaign_id,
                limit=refresh_settings().discovery_run_limit,
                on_progress=_progress,
            )
            logger.info("Pipeline finished for campaign %s: %s", campaign_id, summary)
            run_lock.finish(campaign_id, summary=summary if isinstance(summary, dict) else {})
            with _run_lock:
                _run_jobs[campaign_id] = {
                    "status": "done",
                    "summary": summary,
                    "stage": "Tamamlandı",
                    "progress": 100,
                    "eta_sec": 0,
                    "error": summary.get("error") if isinstance(summary, dict) else None,
                }
        except Exception as exc:  # noqa: BLE001
            logger.exception("Pipeline failed for campaign %s", campaign_id)
            run_lock.finish(campaign_id, error=str(exc))
            with _run_lock:
                _run_jobs[campaign_id] = {
                    "status": "error",
                    "summary": None,
                    "error": str(exc),
                }

    threading.Thread(target=_run, daemon=True).start()
    return JSONResponse({"ok": True, "status": "running"})


@app.post("/approve-bulk")
async def approve_bulk(request: Request):
    body = await request.json()
    ids = body.get("lead_ids") or []
    message_ids: list[int] = []
    with session_scope() as s:
        for lid in ids:
            msgs = s.scalars(
                select(OutreachMessage).where(
                    OutreachMessage.lead_id == int(lid),
                    OutreachMessage.status == MessageStatus.draft,
                )
            ).all()
            message_ids.extend(m.id for m in msgs)
    approved = sum(1 for mid in message_ids if sequences.approve_message(mid))
    return JSONResponse({"approved": approved})


@app.post("/approve")
def approve(message_id: int = Form(...), campaign_id: int | None = Form(None)):
    ok = sequences.approve_message(message_id)
    if not ok:
        raise HTTPException(400, "could not approve message")
    url = f"/?campaign_id={campaign_id}" if campaign_id else "/"
    return RedirectResponse(url, status_code=303)


@app.post("/approve-and-send")
def approve_and_send(message_id: int = Form(...)):
    result = sequences.approve_and_send(message_id)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error") or "send failed")
    return JSONResponse(result)


@app.post("/reject")
def reject(lead_id: int = Form(...)):
    ok = sequences.reject_lead(lead_id)
    if not ok:
        raise HTTPException(400, "could not reject lead")
    return RedirectResponse("/", status_code=303)


@app.post("/send-approved")
def send_approved(campaign_id: int | None = None, limit: int | None = None):
    result = sequences.send_approved(limit=limit, campaign_id=campaign_id)
    return JSONResponse(result)


@app.get("/api/outreach/status")
def outreach_status():
    from app.outreach import smartlead

    return JSONResponse(smartlead.outreach_status())


@app.post("/webhook/email")
async def email_webhook(request: Request):
    """Receive open/click/reply/bounce/unsubscribe events from the provider."""
    payload = await request.json()
    event_type = (payload.get("event_type") or payload.get("type") or "").lower()
    email = (payload.get("to_email") or payload.get("email") or "").strip().lower()

    with session_scope() as s:
        lead = s.scalar(select(Lead).where(Lead.email == email)) if email else None
        s.add(
            Event(
                lead_id=lead.id if lead else None,
                event_type=event_type or "unknown",
                payload=payload,
            )
        )
        if lead:
            if event_type in {"reply", "replied"}:
                lead.status = LeadStatus.replied
            elif event_type in {"bounce", "bounced"}:
                lead.status = LeadStatus.bounced
            elif event_type in {"unsubscribe", "unsubscribed"}:
                lead.status = LeadStatus.unsubscribed

    if event_type in {"unsubscribe", "unsubscribed"} and email:
        add_suppression(email, reason="provider_unsubscribe")

    return JSONResponse({"ok": True})


@app.get("/api/leads")
def api_leads(min_score: float = 0.0):
    with session_scope() as s:
        leads = list(
            s.scalars(
                select(Lead).where(Lead.score >= min_score).order_by(Lead.score.desc())
            )
        )
        return [
            {
                "id": l.id,
                "company": l.company_name,
                "email": l.email,
                "score": l.score,
                "status": l.status.value,
            }
            for l in leads
        ]


@app.get("/api/version")
def api_version():
    from app.config import refresh_settings

    cfg = refresh_settings()
    return {
        "version": "pipeline-v5",
        "discovery_run_limit": cfg.discovery_run_limit,
        "crawl4ai_enabled": cfg.crawl4ai_enabled,
        "tavily": bool(cfg.tavily_api_key),
        "zerobounce": bool(cfg.zerobounce_api_key),
        "hunter": bool(cfg.hunter_api_key),
        "smartlead": bool(cfg.smartlead_api_key),
        "smartlead_campaign": bool(cfg.smartlead_campaign_id),
    }
