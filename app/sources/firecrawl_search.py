"""Web discovery via Firecrawl search results only.

This module intentionally avoids sending web page bodies to LLMs to keep
quality predictable and costs/rate-limits low.
"""
from __future__ import annotations

import logging

from app.config import settings
from app.lead_quality import is_junk_company_name
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

try:  # firecrawl is optional until the key is configured
    from firecrawl import Firecrawl
except ImportError:  # pragma: no cover
    Firecrawl = None  # type: ignore


def _client() -> "Firecrawl":
    if Firecrawl is None:
        raise RuntimeError("firecrawl-py is not installed. Run pip install firecrawl-py.")
    if not settings.firecrawl_api_key:
        raise RuntimeError("FIRECRAWL_API_KEY is not set.")
    return Firecrawl(api_key=settings.firecrawl_api_key)


def discover(queries: list[str], limit: int = 20) -> list[LeadCandidate]:
    """Run web search for each query and extract lead candidates."""
    app = _client()
    candidates: list[LeadCandidate] = []
    per_query = max(1, limit // max(1, len(queries)))

    for query in queries:
        try:
            # No scrape_options → only metadata returned, no page content
            results = app.search(query, limit=per_query)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Firecrawl search failed for %r: %s", query, exc)
            continue

        for item in _iter_search_items(results):
            cand = _item_to_candidate(item, query)
            if cand:
                candidates.append(cand)
            if len(candidates) >= limit:
                return candidates[:limit]

    return candidates[:limit]


_JUNK_KEYWORDS = [
    "nasıl seçilir", "rehber", "nedir", "listesi", "fiyat", "fiyatları",
    "blog", "makale", "haber", "pdf", "gov.tr", "saglik.gov", "mhrs",
    "vikipedi", "wikipedia", "youtube", "instagram", "facebook", "twitter",
    "linkedin.com/posts", "alo 182", "randevu sistemi", "bordro", "sgk",
    "how to", "guide", "best ", "top 10", "forum", "reddit", "ekşi",
    "eksisozluk", "stack overflow", "quora", "apple app store", "play.google",
    "list of", "liste", "directory", "rehberi", "en iyi", "karşılaştırma",
    "vs ", "yorumları", "şikayet", "wikipedia",
]

_JUNK_DOMAINS = [
    "wikipedia.org", "youtube.com", "instagram.com", "facebook.com",
    "twitter.com", "hurriyetemlak", "sahibinden.com", "gittigidiyor",
    "trendyol.com", "hepsiburada.com", "n11.com", "amazon.",
    "gov.tr", "saglik.gov.tr", "mhrs.gov.tr", "reddit.com", "eksisozluk.com",
    "apps.apple.com", "play.google.com",
]

_SERVICE_HINTS = [
    "clinic",
    "klinik",
    "hospital",
    "hastane",
    "dental",
    "diş",
    "güzellik",
    "beauty",
    "salon",
    "okul",
    "school",
    "education",
    "eğitim",
]

_TR_HINTS = ["turkey", "türkiye", "istanbul", "ankara", "izmir", "bursa", "antalya", ".tr"]


def _item_to_candidate(item, query: str) -> LeadCandidate | None:
    """Convert a Firecrawl search result to a LeadCandidate, filtering junk."""
    if hasattr(item, "url"):
        url = item.url or ""
        title = getattr(item, "title", "") or ""
        description = getattr(item, "description", "") or ""
    elif isinstance(item, dict):
        url = item.get("url", "")
        title = item.get("title", "")
        description = item.get("description", "")
    else:
        return None

    if not url or not title:
        return None

    url_lower = url.lower()
    title_lower = title.lower()

    # Filter out non-business pages.
    if any(d in url_lower for d in _JUNK_DOMAINS):
        return None
    if any(k in title_lower for k in _JUNK_KEYWORDS):
        return None
    if url_lower.endswith(".pdf"):
        return None
    # Keep only service/business-like results.
    if not any(h in (title_lower + " " + url_lower) for h in _SERVICE_HINTS):
        return None
    # Keep Turkey-relevant results only.
    if not any(h in (title_lower + " " + url_lower) for h in _TR_HINTS):
        return None

    company_name = title.split(" - ")[0].split(" | ")[0].strip()[:120]
    if len(company_name) < 3 or is_junk_company_name(company_name, url):
        return None

    return LeadCandidate(
        company_name=company_name,
        website=url,
        source="firecrawl",
        research={"description": description[:300], "query": query},
    )


def _iter_search_items(results) -> list:
    """Normalize Firecrawl search response (v4 SearchData -> web results)."""
    if results is None:
        return []
    # v4: SearchData object with .web / .news / .images lists
    web = getattr(results, "web", None)
    if web is not None:
        return list(web)
    if isinstance(results, dict):
        return results.get("web", []) or results.get("data", []) or []
    if isinstance(results, list):
        return results
    return []
