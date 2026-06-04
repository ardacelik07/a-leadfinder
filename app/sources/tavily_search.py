"""Tavily web search adapter for business discovery."""
from __future__ import annotations

import logging

import httpx

from app.config import settings
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

_SEARCH = "https://api.tavily.com/search"


def discover(queries: list[str], *, limit: int = 20) -> list[LeadCandidate]:
    if not settings.tavily_api_key:
        logger.info("TAVILY_API_KEY not set, skipping Tavily source.")
        return []

    per_query = max(1, limit // max(1, len(queries)))
    out: list[LeadCandidate] = []
    for q in queries:
        out.extend(_search_once(q, limit=per_query))
        if len(out) >= limit:
            break
    return out[:limit]


def _search_once(query: str, *, limit: int) -> list[LeadCandidate]:
    payload = {
        "api_key": settings.tavily_api_key,
        "query": query,
        "search_depth": "basic",
        "max_results": max(5, min(20, limit)),
        "include_answer": False,
    }
    try:
        r = httpx.post(_SEARCH, json=payload, timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Tavily search failed for %r: %s", query, exc)
        return []

    out: list[LeadCandidate] = []
    for item in data.get("results", [])[:limit]:
        url = (item.get("url") or "").strip()
        title = (item.get("title") or "").strip()
        snippet = (item.get("content") or "").strip()
        if not url or not title:
            continue
        company = title.split(" - ")[0].split(" | ")[0].strip()[:120]
        out.append(
            LeadCandidate(
                company_name=company,
                website=url,
                source="tavily",
                research={"description": snippet[:300], "query": query},
            )
        )
    return out
