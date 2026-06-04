"""Multi-step AI research agent (Claygent-style, token-efficient).

For each lead we gather lightweight web context, then ONE structured Groq call
returns business summary, phone/booking pain signals, and buying intent — tuned
for AI voice-agent / call-center outreach (OFB-style ICP).
"""
from __future__ import annotations

import logging

import httpx

from app.config import settings
from app.llm.groq_client import chat_json
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

_RESEARCH_SYSTEM = (
    "You are a B2B sales research analyst for companies selling AI phone agents "
    "(inbound/outbound calls, appointment booking, reception). "
    "Given company context, return strict JSON with keys: "
    "business_summary (1 sentence, what they do), "
    "uses_phone_booking (boolean: likely takes appointments/calls by phone), "
    "pain_signals (array of short strings, e.g. missed calls, manual booking, "
    "no 24/7 coverage — empty if unknown), "
    "intent_score (0-100: how strong a fit for AI call automation NOW), "
    "personalization_hook (1 sentence opener referencing a real signal). "
    "intent_score above 75 only if clear phone-heavy service business in Turkey. "
    "Be evidence-based; if unsure, lower intent_score."
)


def _fetch_site_snippet(website: str, max_chars: int = 2500) -> str:
    """Pull readable text from homepage (Firecrawl first, httpx fallback)."""
    if not website:
        return ""

    url = website.strip()
    if not url.startswith("http"):
        url = "https://" + url

    if settings.firecrawl_api_key:
        try:
            from firecrawl import Firecrawl

            fc = Firecrawl(api_key=settings.firecrawl_api_key)
            doc = fc.scrape(url, formats=["markdown"])
            md = getattr(doc, "markdown", None) or ""
            if md:
                return md[:max_chars]
        except Exception as exc:  # noqa: BLE001
            logger.debug("Firecrawl scrape failed for %s: %s", url, exc)

    try:
        resp = httpx.get(
            url,
            timeout=6,
            follow_redirects=True,
            verify=False,
            headers={"User-Agent": "Mozilla/5.0 (compatible; leadbot/1.0)"},
        )
        if resp.status_code == 200:
            # crude tag strip — enough for LLM context
            text = resp.text
            for tag in ("<script", "<style"):
                while tag in text.lower():
                    start = text.lower().find(tag)
                    end = text.find(">", start)
                    close = text.find("</", end)
                    if close == -1:
                        break
                    text = text[:start] + text[close + 1 :]
            import re

            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
            return text[:max_chars]
    except Exception:  # noqa: BLE001
        pass

    return ""


def research_lead(
    candidate: LeadCandidate,
    *,
    icp_description: str = "",
    product_pitch: str = "",
) -> LeadCandidate:
    """Run AI research and merge results into candidate.research."""
    prior = dict(candidate.research or {})
    site_text = _fetch_site_snippet(candidate.website) if candidate.website else ""

    context = {
        "company_name": candidate.company_name,
        "website": candidate.website,
        "industry": candidate.industry,
        "location": candidate.location,
        "phone": prior.get("phone", ""),
        "rating": prior.get("rating"),
        "reviews_count": prior.get("user_ratings_total"),
        "discovery_note": prior.get("description", prior.get("summary", "")),
        "site_excerpt": site_text[:2000] if site_text else "",
    }

    payload = chat_json(
        [
            {"role": "system", "content": _RESEARCH_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"ICP:\n{(icp_description or '')[:400]}\n\n"
                    f"Product we sell:\n{(product_pitch or settings.product_pitch)[:300]}\n\n"
                    f"Lead:\n{context}"
                ),
            },
        ],
        model=settings.groq_fallback_model,
        default={
            "business_summary": "",
            "uses_phone_booking": False,
            "pain_signals": [],
            "intent_score": 0,
            "personalization_hook": "",
        },
        max_tokens=400,
        temperature=0.2,
    )

    try:
        intent = float(payload.get("intent_score", 0))
    except (TypeError, ValueError):
        intent = 0.0
    intent = max(0.0, min(100.0, intent))

    pains = payload.get("pain_signals", [])
    if not isinstance(pains, list):
        pains = []

    candidate.research = {
        **prior,
        "ai_research": {
            "business_summary": str(payload.get("business_summary", ""))[:500],
            "uses_phone_booking": bool(payload.get("uses_phone_booking")),
            "pain_signals": [str(p)[:120] for p in pains[:5]],
            "intent_score": intent,
            "personalization_hook": str(payload.get("personalization_hook", ""))[:300],
            "had_site_scrape": bool(site_text),
        },
    }
    return candidate


def research_batch(
    candidates: list[LeadCandidate],
    *,
    icp_description: str = "",
    product_pitch: str = "",
    max_leads: int | None = None,
) -> list[LeadCandidate]:
    """Research up to max_leads candidates (website-first), preserve input order."""
    cap = max_leads or len(candidates)
    priority = sorted(
        range(len(candidates)),
        key=lambda i: (0 if candidates[i].website else 1, -len(candidates[i].company_name)),
    )
    to_research = set(priority[:cap])

    for i in to_research:
        cand = candidates[i]
        try:
            research_lead(
                cand,
                icp_description=icp_description,
                product_pitch=product_pitch,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Research failed for %s: %s", cand.company_name, exc)
            cand.research = {
                **(cand.research or {}),
                "ai_research": {"intent_score": 0, "error": str(exc)[:200]},
            }

    return candidates
