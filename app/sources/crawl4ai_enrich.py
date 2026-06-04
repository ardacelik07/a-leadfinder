"""Crawl4AI / httpx enrichment — only for selected non-Maps leads without email."""
from __future__ import annotations

import asyncio
import logging

import httpx

from app.config import settings
from app.sources.base import LeadCandidate
from app.sources.email_scraper import extract_all_emails_from_site

logger = logging.getLogger(__name__)

_CRAWL_SOURCES = {"apollo", "serpapi_web", "tavily", "crawl4ai", "firecrawl"}
_HTTP_TIMEOUT = 8.0
_CONTACT_SUFFIXES = ("/iletisim", "/contact", "/about", "/hakkimizda", "/team")


def should_crawl(candidate: LeadCandidate) -> bool:
    if not settings.crawl4ai_enabled:
        return False
    if candidate.source in {"google_maps", "serpapi_maps"}:
        return False
    if candidate.source not in _CRAWL_SOURCES:
        return False
    if candidate.email:
        return False
    return bool(candidate.website)


def enrich_lead(candidate: LeadCandidate) -> bool:
    """Try httpx paths first (8s), then optional Crawl4AI. Returns True if email found."""
    if not should_crawl(candidate):
        return False

    site = candidate.website.strip()
    if not site.startswith("http"):
        site = "https://" + site

    emails = extract_all_emails_from_site(site, timeout=_HTTP_TIMEOUT)
    if emails:
        _apply_emails(candidate, emails)
        candidate.research = {**(candidate.research or {}), "crawl_via": "httpx"}
        return True

    if not settings.crawl4ai_enabled:
        return False

    try:
        md = _crawl4ai_markdown(site)
        if md:
            from app.sources.email_scraper import extract_best_email_from_text

            one = extract_best_email_from_text(md, site)
            if one:
                _apply_emails(candidate, [one])
                candidate.research = {**(candidate.research or {}), "crawl_via": "crawl4ai"}
                return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("Crawl4AI enrich failed for %s: %s", site, exc)
    return False


def _apply_emails(candidate: LeadCandidate, emails: list[str]) -> None:
    candidate.email = emails[0]
    if len(emails) > 1:
        candidate.research = {
            **(candidate.research or {}),
            "emails_all": emails,
        }


async def _crawl_one(crawler, url: str) -> str:
    base = url.rstrip("/")
    chunks: list[str] = []
    for target in [base, *(base + p for p in _CONTACT_SUFFIXES[:3])]:
        try:
            result = await asyncio.wait_for(crawler.arun(url=target), timeout=_HTTP_TIMEOUT)
            if result and result.markdown:
                chunks.append(result.markdown)
        except Exception:  # noqa: BLE001
            continue
    return "\n".join(chunks)[:5000]


def _crawl4ai_markdown(url: str) -> str:
    try:
        from crawl4ai import AsyncWebCrawler  # type: ignore
    except ImportError:
        return ""

    async def _run() -> str:
        async with AsyncWebCrawler() as crawler:
            return await _crawl_one(crawler, url)

    try:
        return asyncio.run(_run())
    except RuntimeError:
        # Nested event loop (e.g. inside async context) — skip Crawl4AI
        return ""
