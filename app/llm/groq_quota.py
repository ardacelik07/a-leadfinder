"""Groq quota probe + rule-based scoring fallback."""
from __future__ import annotations

import logging

from groq import APIStatusError, Groq, RateLimitError

from app.config import settings
from app.icp_targets import parse_icp
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

_CITIES = ["istanbul", "ankara", "izmir", "bursa", "antalya", "adana"]


def check_groq_quota_tight() -> bool:
    """True if Groq is likely exhausted (TPD/429) — use rule-based scoring."""
    if not settings.groq_api_key:
        return True
    try:
        client = Groq(api_key=settings.groq_api_key)
        client.chat.completions.create(
            model=settings.groq_fallback_model,
            messages=[{"role": "user", "content": "ok"}],
            max_tokens=5,
        )
        return False
    except (RateLimitError, APIStatusError) as exc:
        msg = str(exc).lower()
        if "tokens per day" in msg or "rate limit" in msg:
            logger.warning("Groq quota tight: %s", exc)
            return True
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning("Groq probe failed: %s", exc)
        return True


def rule_based_score(candidate: LeadCandidate, icp_description: str) -> tuple[float, str]:
    """ICP keyword + contact signals without LLM."""
    blob = " ".join(
        [
            candidate.company_name,
            candidate.industry,
            candidate.location,
            candidate.title,
            (candidate.research or {}).get("description", ""),
        ]
    ).lower()
    icp = (icp_description or "").lower()
    v = parse_icp(icp_description)
    score = 0.0
    reasons: list[str] = []

    sector_hints: list[str] = []
    if v["clinic"]:
        sector_hints.extend(["klinik", "diş", "hastane", "dental", "medical"])
    if v["beauty"]:
        sector_hints.extend(["güzellik", "estetik", "salon", "beauty"])
    if v["education"]:
        sector_hints.extend(["okul", "eğitim", "kolej", "education"])

    if any(h in blob or h in icp for h in sector_hints):
        score += 30
        reasons.append("sektör")

    if any(c in blob for c in _CITIES):
        score += 20
        reasons.append("şehir")

    if candidate.email:
        score += 20
        reasons.append("email")
    if candidate.website:
        score += 15
        reasons.append("site")
    if (candidate.research or {}).get("phone"):
        score += 15
        reasons.append("telefon")

    score = min(100.0, score)
    reason = "kural: " + ",".join(reasons) if reasons else "kural: düşük eşleşme"
    return score, reason
