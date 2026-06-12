"""Enrichment + ICP fit + signal-based scoring."""
from __future__ import annotations

import logging

from app.config import settings
from app.llm.groq_client import chat_json
from app.llm.groq_quota import check_groq_quota_tight, rule_based_score
from app.sources.base import LeadCandidate
from app.sources.email_scraper import extract_all_emails_from_site, find_email

logger = logging.getLogger(__name__)

_SCORE_SYSTEM = (
    "You score how well a B2B lead matches an Ideal Customer Profile (ICP). "
    "Return strict JSON: {\"score\": <int 0-100>, \"reason\": <short string>}."
)

_BATCH_SCORE_SYSTEM = (
    "You score how well B2B leads match an Ideal Customer Profile (ICP). "
    "Return strict JSON: {\"results\": [{\"score\": <int 0-100>, \"reason\": <short string>}, ...]} "
    "with one entry per lead IN THE SAME ORDER."
)


def enrich(candidate: LeadCandidate) -> LeadCandidate:
    """Fill missing email from website (multi-page httpx)."""
    if not candidate.email and candidate.website:
        emails = extract_all_emails_from_site(candidate.website)
        if not emails:
            one = find_email(candidate.website)
            emails = [one] if one else []
        if emails:
            candidate.email = emails[0]
            if len(emails) > 1:
                candidate.research = {
                    **(candidate.research or {}),
                    "emails_all": emails,
                }
            logger.info("Found email(s) %s for %s", emails[0], candidate.company_name)

    if not candidate.email and candidate.website and settings.hunter_api_key:
        from app.sources import hunter as hunter_src

        hit = hunter_src.find_email(
            candidate.website,
            full_name=candidate.contact_name or "",
        )
        if hit.get("email"):
            candidate.email = hit["email"]
            candidate.research = {
                **(candidate.research or {}),
                "email_source": "hunter",
                "hunter_score": hit.get("score", 0),
            }
            logger.info("[SOURCE: hunter] %s for %s", hit["email"], candidate.company_name)

    from app.sources.crawl4ai_enrich import enrich_lead

    if enrich_lead(candidate):
        logger.info("[SOURCE: crawl4ai] email for %s", candidate.company_name)

    candidate.research = {**(candidate.research or {}), "email_verified": bool(candidate.email)}
    return candidate


def score(candidate: LeadCandidate, icp_description: str) -> tuple[float, str]:
    return score_batch([candidate], icp_description)[0]


def _signal_score_from_research(research: dict) -> float:
    ai = research.get("ai_research") if isinstance(research, dict) else None
    if not isinstance(ai, dict):
        return 0.0
    try:
        return max(0.0, min(100.0, float(ai.get("intent_score", 0))))
    except (TypeError, ValueError):
        return 0.0


def combine_scores(icp_score: float, signal_score: float) -> float:
    w_icp = settings.score_icp_weight
    w_sig = settings.score_signal_weight
    total = w_icp + w_sig
    if total <= 0:
        return icp_score
    combined = (w_icp * icp_score + w_sig * signal_score) / total
    return max(0.0, min(100.0, round(combined, 1)))


def build_score_reason(icp_score: float, signal_score: float, icp_reason: str) -> str:
    parts = [icp_reason.strip()] if icp_reason else []
    if signal_score >= 60:
        parts.append(f"intent:{int(signal_score)}")
    return " | ".join(parts)[:200] if parts else "scored"


def score_batch(
    candidates: list[LeadCandidate], icp_description: str
) -> list[tuple[float, str]]:
    if not candidates:
        return []

    use_rules = check_groq_quota_tight()
    if use_rules:
        logger.info("groq_fallback: true — kural tabanlı skorlama")
        return [rule_based_score(c, icp_description) for c in candidates]

    BATCH = 10
    all_scores: list[tuple[float, str]] = []
    for i in range(0, len(candidates), BATCH):
        chunk = candidates[i : i + BATCH]
        leads_payload = []
        for j, c in enumerate(chunk):
            ai = (c.research or {}).get("ai_research", {})
            leads_payload.append(
                {
                    "i": j,
                    "company": c.company_name[:60],
                    "industry": c.industry[:40],
                    "location": c.location[:40],
                    "title": c.title[:40],
                    "ai_summary": (ai.get("business_summary", "") if isinstance(ai, dict) else "")[:120],
                    "pain_signals": (ai.get("pain_signals", []) if isinstance(ai, dict) else [])[:3],
                }
            )
        try:
            result = chat_json(
                [
                    {"role": "system", "content": _BATCH_SCORE_SYSTEM},
                    {
                        "role": "user",
                        "content": f"ICP:\n{icp_description[:300]}\n\nLeads:\n{leads_payload}",
                    },
                ],
                model=settings.groq_fallback_model,
                default={"results": []},
                max_tokens=min(60 * len(chunk), 800),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Groq scoring failed (%s) — rule fallback", exc)
            all_scores.extend(rule_based_score(c, icp_description) for c in chunk)
            continue

        raw = (result or {}).get("results", [])
        for k, c in enumerate(chunk):
            entry = raw[k] if k < len(raw) else {}
            try:
                icp_s = float(entry.get("score", 0))
            except (TypeError, ValueError):
                icp_s = 0.0
            icp_s = max(0.0, min(100.0, icp_s))
            sig_s = _signal_score_from_research(c.research)
            final = combine_scores(icp_s, sig_s)
            reason = build_score_reason(icp_s, sig_s, str(entry.get("reason", "")))
            all_scores.append((final, reason))
    return all_scores


def score_batch_with_signals(
    candidates: list[LeadCandidate], icp_description: str
) -> list[tuple[float, str]]:
    return score_batch(candidates, icp_description)
