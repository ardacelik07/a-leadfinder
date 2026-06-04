"""Optional Crawl4AI helper for richer web snippets.

Runs only when CRAWL4AI_ENABLED=true and crawl4ai is installed.
"""
from __future__ import annotations

import asyncio
import logging

from app.config import settings

logger = logging.getLogger(__name__)


def fetch_markdown(url: str) -> str:
    """Return markdown for URL, or empty string when unavailable."""
    if not settings.crawl4ai_enabled:
        return ""
    try:
        from crawl4ai import AsyncWebCrawler  # type: ignore
    except Exception:
        logger.warning("crawl4ai not installed; skipping crawl4ai enrichment")
        return ""

    async def _run() -> str:
        async with AsyncWebCrawler() as crawler:
            result = await crawler.arun(url=url)
            return (result.markdown or "")[:1200]

    try:
        return asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        logger.warning("crawl4ai failed for %s: %s", url, exc)
        return ""
