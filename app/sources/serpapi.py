"""SerpAPI adapter for Google local/maps + web business discovery."""
from __future__ import annotations

import logging

import httpx

from app.config import settings
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

_SEARCH = "https://serpapi.com/search"


def search_businesses(query: str, *, limit: int = 20) -> list[LeadCandidate]:
    """Search local businesses via SerpAPI (google_maps first, then google local)."""
    if not settings.serpapi_api_key:
        logger.info("SERPAPI_API_KEY not set, skipping SerpAPI source.")
        return []

    out: list[LeadCandidate] = []
    seen: set[str] = set()

    for engine in ("google_maps", "google"):
        if len(out) >= limit:
            break
        params: dict = {
            "engine": engine,
            "q": query,
            "hl": "tr",
            "api_key": settings.serpapi_api_key,
        }
        if engine == "google":
            params["google_domain"] = "google.com.tr"
            params["gl"] = "tr"
        else:
            params["type"] = "search"

        try:
            resp = httpx.get(_SEARCH, params=params, timeout=30)
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.warning("SerpAPI %s failed: %s", engine, exc)
            continue
        except ValueError:
            logger.warning("SerpAPI %s returned non-JSON.", engine)
            continue

        items = _extract_local_items(data)
        if engine == "google_maps":
            items = items or _extract_maps_places(data)

        for item in items:
            if len(out) >= limit:
                break
            title = (item.get("title") or item.get("name") or "").strip()
            if not title:
                continue
            key = title.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(
                LeadCandidate(
                    company_name=title,
                    website=(item.get("website") or "").strip(),
                    location=(item.get("address") or "").strip(),
                    industry=(item.get("type") or "").strip(),
                    source="serpapi_maps",
                    research={
                        "rating": item.get("rating"),
                        "reviews": item.get("reviews"),
                        "phone": item.get("phone"),
                        "query": query,
                        "serpapi_place_id": item.get("place_id"),
                        "serpapi_engine": engine,
                    },
                )
            )
    return out[:limit]


def _domain_from_url(url: str) -> str:
    site = (url or "").strip().lower()
    for p in ("https://", "http://", "www."):
        if site.startswith(p):
            site = site[len(p) :]
    host = site.split("/")[0].split("?")[0]
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def build_icp_web_queries(sector: str, city: str) -> list[str]:
    """Enriched SerpAPI web query templates per sector + city."""
    s, c = sector.strip(), city.strip()
    return [
        f"{s} {c} site:linkedin.com/company",
        f"{s} {c} CEO iletişim",
        f"{s} {c} hakkımızda",
    ]


def search_web_enriched(
    sector_city_pairs: list[tuple[str, str]],
    *,
    limit: int = 30,
) -> list[LeadCandidate]:
    """Run enriched query set; dedupe by domain; max 10 results per query."""
    if not settings.serpapi_api_key:
        return []

    out: list[LeadCandidate] = []
    seen_domains: set[str] = set()

    for sector, city in sector_city_pairs:
        if len(out) >= limit:
            break
        for query in build_icp_web_queries(sector, city):
            if len(out) >= limit:
                break
            try:
                batch = search_web(query, limit=10)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[SOURCE: serpapi_web] query failed %r: %s", query, exc)
                continue
            new_domains = 0
            for c in batch:
                dom = _domain_from_url(c.website)
                if dom and dom in seen_domains:
                    continue
                if dom:
                    seen_domains.add(dom)
                    new_domains += 1
                out.append(c)
                if len(out) >= limit:
                    break
            if batch:
                logger.info(
                    "[SOURCE: serpapi_web] %r -> %s sonuç, %s yeni domain",
                    query[:60],
                    len(batch),
                    new_domains,
                )
    return out[:limit]


def search_web(query: str, *, limit: int = 10) -> list[LeadCandidate]:
    """Google organic search via SerpAPI for web discovery."""
    if not settings.serpapi_api_key:
        logger.info("SERPAPI_API_KEY not set, skipping SerpAPI web.")
        return []

    params = {
        "engine": "google",
        "q": query,
        "google_domain": "google.com.tr",
        "gl": "tr",
        "hl": "tr",
        "num": max(5, min(10, limit)),
        "api_key": settings.serpapi_api_key,
    }
    try:
        resp = httpx.get(_SEARCH, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("SerpAPI web search failed: %s", exc)
        return []

    out: list[LeadCandidate] = []
    for item in data.get("organic_results", [])[:limit]:
        url = (item.get("link") or "").strip()
        title = (item.get("title") or "").strip()
        snippet = (item.get("snippet") or "").strip()
        if not url or not title:
            continue
        company = title.split(" - ")[0].split(" | ")[0].strip()[:120]
        out.append(
            LeadCandidate(
                company_name=company,
                website=url,
                source="serpapi_web",
                research={"description": snippet[:300], "query": query},
            )
        )
    return out


def _extract_maps_places(payload: dict) -> list[dict]:
    places = payload.get("places_results") or payload.get("local_results")
    if isinstance(places, list):
        return [x for x in places if isinstance(x, dict)]
    if isinstance(places, dict):
        inner = places.get("places")
        if isinstance(inner, list):
            return [x for x in inner if isinstance(x, dict)]
    return []


def _extract_local_items(payload: dict) -> list[dict]:
    """Support several SerpAPI response shapes for local business blocks."""
    candidates = payload.get("local_results")
    if isinstance(candidates, list):
        return [x for x in candidates if isinstance(x, dict)]

    if isinstance(candidates, dict):
        places = candidates.get("places")
        if isinstance(places, list):
            return [x for x in places if isinstance(x, dict)]

    places_results = payload.get("places_results")
    if isinstance(places_results, list):
        return [x for x in places_results if isinstance(x, dict)]

    inline = payload.get("inline_local_results")
    if isinstance(inline, list):
        return [x for x in inline if isinstance(x, dict)]

    return []
