"""End-to-end pipeline: discover -> enrich -> score -> persist -> draft."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable

from sqlalchemy import func, select

from app.agent import enrichment
from app.agent.discovery_agent import run_discovery
from app.agent.research_agent import research_batch
from app.config import refresh_settings
from app.dedupe import is_global_duplicate, load_dedupe_index, register_candidate
from app.lead_quality import is_valid_lead_candidate, normalize_company_name
from app.db import session_scope
from app.models import Campaign, Lead, LeadStatus
from app.outreach import sequences
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

ProgressFn = Callable[[str, int, int | None], None]


def _source_breakdown(candidates: list[LeadCandidate]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for c in candidates:
        src = c.source or "unknown"
        counts[src] = counts.get(src, 0) + 1
    return counts


def _estimate_eta_sec(fresh_count: int) -> int:
    return min(1800, 60 + fresh_count * 10)


def run_for_campaign(
    campaign_id: int,
    *,
    limit: int | None = None,
    on_progress: ProgressFn | None = None,
    run_id: int | None = None,
) -> dict:
    cfg = refresh_settings()
    cap = cfg.discovery_run_limit
    limit = min(limit or cfg.daily_discovery_limit, cap)
    run_id = run_id or int(time.time())

    with session_scope() as s:
        campaign = s.get(Campaign, campaign_id)
        if campaign is None or not campaign.active:
            return {"error": "campaign not found or inactive"}
        icp = campaign.icp_description
        product_pitch = campaign.product_pitch or cfg.product_pitch

    def prog(stage: str, pct: int, eta: int | None = None) -> None:
        if on_progress:
            on_progress(stage, pct, eta)

    t0 = time.time()
    prog("Keşif (Maps, SerpAPI, Apollo, Tavily)", 10, min(900, 120 + limit * 4))
    candidates = run_discovery(icp, limit=limit)
    disc_breakdown = _source_breakdown(candidates)
    logger.info(
        "Discovered %s (limit=%s) sources=%s",
        len(candidates),
        limit,
        disc_breakdown,
    )

    prog(f"Dedupe (kampanya #{campaign_id})", 30, 90)
    dedupe_index = load_dedupe_index(campaign_id)
    fresh: list[LeadCandidate] = []
    dupes = 0
    junk = 0
    for cand in candidates:
        normalize_company_name(cand)
        if not is_valid_lead_candidate(cand):
            junk += 1
            continue
        if is_global_duplicate(cand, dedupe_index):
            dupes += 1
            continue
        fresh.append(cand)
        register_candidate(cand, dedupe_index)

    logger.info(
        "Fresh after dedupe (campaign=%s): %s new, %s dup, %s junk",
        campaign_id,
        len(fresh),
        dupes,
        junk,
    )
    eta = _estimate_eta_sec(len(fresh))
    prog(f"E-posta zenginleştirme ({len(fresh)} lead)", 45, eta)

    emails_found = 0
    crawl_hits = 0
    for i, cand in enumerate(fresh):
        enrichment.enrich(cand)
        if cand.email:
            emails_found += 1
        if (cand.research or {}).get("crawl_via") == "crawl4ai":
            crawl_hits += 1
        if fresh and i % 2 == 0:
            prog("E-posta zenginleştirme", 45 + int(15 * (i + 1) / len(fresh)), eta)

    logger.info(
        "[SOURCE: crawl4ai] %s/%s site sonrası email bulundu",
        crawl_hits,
        sum(1 for c in fresh if c.source not in {"google_maps", "serpapi_maps"}),
    )

    prog("AI araştırma ve skorlama", 65, max(30, eta - 30))
    groq_fallback = False
    try:
        from app.llm.groq_quota import check_groq_quota_tight

        if not check_groq_quota_tight():
            research_batch(
                fresh,
                icp_description=icp,
                product_pitch=product_pitch,
                max_leads=cfg.max_research_per_run,
            )
        else:
            groq_fallback = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Research batch failed (%s)", exc)
        groq_fallback = True

    try:
        scores = enrichment.score_batch_with_signals(fresh, icp)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Scoring failed (%s)", exc)
        scores = [(0.0, "scoring unavailable")] * len(fresh)

    new_leads = 0
    qualified = 0
    drafted = 0
    score_sum = 0.0

    prog("Kayıt ve taslak oluşturma", 85, 15)
    for cand, (fit, reason) in zip(fresh, scores):
        research = dict(cand.research or {})
        if groq_fallback:
            research["groq_fallback"] = True
        fn = (research.get("first_name") or "").strip()
        ln = (research.get("last_name") or "").strip()
        emails_extra = research.get("emails_all") or []
        emails_str = cand.email
        if emails_extra and len(emails_extra) > 1:
            emails_str = ",".join(emails_extra)

        with session_scope() as s:
            lead = Lead(
                campaign_id=campaign_id,
                company_name=cand.company_name,
                website=cand.website,
                contact_name=cand.contact_name,
                first_name=fn,
                last_name=ln,
                title=cand.title,
                email=cand.email,
                emails=emails_str if "," in str(emails_str) else "",
                linkedin_url=cand.linkedin_url,
                industry=cand.industry,
                location=cand.location,
                source=cand.source,
                run_id=run_id,
                email_verified=bool(cand.email),
                score=fit,
                score_reason=reason,
                research=research,
                status=LeadStatus.scored,
            )
            s.add(lead)
            s.flush()
            lead_id = lead.id
        new_leads += 1
        score_sum += fit

        if fit >= cfg.min_score_to_send and cand.email:
            qualified += 1
            mid = sequences.create_draft(lead_id, step=0)
            if mid is not None:
                drafted += 1

    avg_score = round(score_sum / new_leads, 1) if new_leads else 0.0
    elapsed = int(time.time() - t0)
    summary = {
        "discovered": len(candidates),
        "discovery_limit": limit,
        "deduped": dupes,
        "junk_filtered": junk,
        "new_leads": new_leads,
        "qualified": qualified,
        "drafted": drafted,
        "by_source": disc_breakdown,
        "by_source_new": _source_breakdown(fresh),
        "run_id": run_id,
        "emails_found": emails_found,
        "avg_score": avg_score,
        "groq_fallback": groq_fallback,
        "elapsed_sec": elapsed,
    }
    logger.info("=== RUN ÖZET campaign=%s === %s", campaign_id, summary)
    prog("Tamamlandı", 100, 0)
    return summary
