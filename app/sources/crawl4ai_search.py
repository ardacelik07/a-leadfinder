"""Crawl4AI web discovery — parallel URL crawl for emails and company context."""
from __future__ import annotations

import asyncio
import logging

from app.config import settings
from app.sources import serpapi
from app.sources.base import LeadCandidate
from app.sources.email_scraper import extract_best_email_from_text

logger = logging.getLogger(__name__)

_CONTACT_SUFFIXES = ("/iletisim", "/contact", "/contact-us", "/hakkimizda", "/about")


async def _crawl_one(crawler, url: str) -> tuple[str, str]:
    """Return (url, markdown) for homepage + optional contact paths."""
    base = url.rstrip("/")
    chunks: list[str] = []
    for target in [base, *(base + p for p in _CONTACT_SUFFIXES[:2])]:
        try:
            result = await crawler.arun(url=target)
            if result and result.markdown:
                chunks.append(result.markdown)
        except Exception:  # noqa: BLE001
            continue
    return base, "\n".join(chunks)[:4000]


async def _crawl_urls(urls: list[str]) -> dict[str, str]:
    try:
        from crawl4ai import AsyncWebCrawler  # type: ignore
    except Exception:
        logger.warning("crawl4ai package not available")
        return {}

    sem = asyncio.Semaphore(4)

    async def _guarded(crawler, url: str) -> tuple[str, str]:
        async with sem:
            return await _crawl_one(crawler, url)

    async with AsyncWebCrawler() as crawler:
        pairs = await asyncio.gather(
            *[_guarded(crawler, u) for u in urls],
            return_exceptions=True,
        )

    out: dict[str, str] = {}
    for item in pairs:
        if isinstance(item, tuple) and len(item) == 2:
            out[item[0]] = item[1]
    return out


def discover(queries: list[str], *, limit: int = 15) -> list[LeadCandidate]:
    """Find leads by web search seeds + deep Crawl4AI page fetch (parallel)."""
    if not settings.crawl4ai_enabled:
        return []
    if not queries:
        return []

    seed_query = " OR ".join(queries[:3])
    seeds = serpapi.search_web(seed_query, limit=min(limit * 2, 50))
    if not seeds:
        logger.info("Crawl4AI: no seed URLs from SerpAPI web.")
        return []

    urls: list[str] = []
    seed_by_url: dict[str, LeadCandidate] = {}
    for s in seeds:
        site = (s.website or "").strip()
        if not site or site in seed_by_url:
            continue
        seed_by_url[site.rstrip("/").lower()] = s
        urls.append(site)
        if len(urls) >= min(limit, 12):
            break

    if not urls:
        return []

    try:
        md_by_url = asyncio.run(_crawl_urls(urls))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crawl4AI batch crawl failed: %s", exc)
        return []

    out: list[LeadCandidate] = []
    for url, md in md_by_url.items():
        key = url.rstrip("/").lower()
        seed = seed_by_url.get(key) or seed_by_url.get(url)
        if not seed:
            continue
        email = extract_best_email_from_text(md, url)
        out.append(
            LeadCandidate(
                company_name=seed.company_name,
                website=url,
                email=email,
                source="crawl4ai",
                research={
                    "description": (md or seed.research.get("description", ""))[:400],
                    "query": seed.research.get("query", seed_query),
                    "crawl4ai": True,
                },
            )
        )
    logger.info("Crawl4AI discovered %s leads from %s URLs", len(out), len(urls))
    return out[:limit]
