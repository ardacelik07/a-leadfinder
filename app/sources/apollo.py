"""Apollo.io organizations + optional people search."""
from __future__ import annotations

import logging
import time

import httpx

from app.config import settings
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

_BASE = "https://api.apollo.io/api/v1"
MAX_ORG_PER_RUN = 300
MAX_PAGES = 12
PER_PAGE = 25
PAGE_DELAY_SEC = 0.5

_PEOPLE_TITLES = [
    "CEO",
    "Founder",
    "Owner",
    "General Manager",
    "Genel Müdür",
    "Kurucu",
]


def search_people(
    *,
    titles: list[str] | None = None,
    industries: list[str] | None = None,
    locations: list[str] | None = None,
    keywords: str = "",
    limit: int = MAX_ORG_PER_RUN,
) -> list[LeadCandidate]:
    """Search Apollo organizations (paginated) and enrich with people when allowed."""
    if not settings.apollo_api_key:
        logger.info("APOLLO_API_KEY not set, skipping Apollo source.")
        return []

    org_limit = min(limit, MAX_ORG_PER_RUN)
    orgs = _search_organizations(
        industries=industries,
        locations=locations,
        keywords=keywords,
        limit=org_limit,
    )
    if not orgs:
        return []

    people_added = _attach_people(orgs, titles=titles or _PEOPLE_TITLES)
    logger.info(
        "[SOURCE: apollo] %s org bulundu, %s kişi eklendi",
        len(orgs),
        people_added,
    )
    return orgs


def _search_organizations(
    *,
    industries: list[str] | None,
    locations: list[str] | None,
    keywords: str,
    limit: int,
) -> list[LeadCandidate]:
    keyword_tags: list[str] = list(industries or [])
    if keywords:
        keyword_tags.append(keywords)

    headers = {
        "Content-Type": "application/json",
        "Cache-Control": "no-cache",
        "X-Api-Key": settings.apollo_api_key,
    }

    out: list[LeadCandidate] = []
    page = 1
    max_pages = min(MAX_PAGES, max(1, (limit + PER_PAGE - 1) // PER_PAGE))

    while len(out) < limit and page <= max_pages:
        payload: dict = {"page": page, "per_page": PER_PAGE}
        if keyword_tags:
            payload["q_organization_keyword_tags"] = keyword_tags[:5]
        if locations:
            payload["organization_locations"] = locations[:3]

        try:
            resp = httpx.post(
                f"{_BASE}/organizations/search",
                json=payload,
                headers=headers,
                timeout=30,
            )
            if resp.status_code == 429:
                logger.warning("[SOURCE: apollo] rate limit page %s — mevcut %s org ile devam", page, len(out))
                break
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("[SOURCE: apollo] org search page %s failed: %s", page, exc)
            break

        orgs = resp.json().get("organizations", []) or []
        if not orgs:
            break

        for org in orgs:
            if len(out) >= limit:
                break
            out.append(_org_to_candidate(org))

        if page < max_pages and len(out) < limit:
            time.sleep(PAGE_DELAY_SEC)
        page += 1

    return out[:limit]


def _org_to_candidate(org: dict) -> LeadCandidate:
    return LeadCandidate(
        company_name=org.get("name", "") or "",
        website=str(org.get("website_url") or ""),
        industry=org.get("industry", "") or "",
        location=", ".join(
            filter(None, [org.get("city", ""), org.get("country", "")])
        ),
        source="apollo",
        research={
            "apollo_org_id": org.get("id"),
            "employees": org.get("estimated_num_employees"),
            "linkedin": org.get("linkedin_url", ""),
            "phone": org.get("phone", ""),
            "description": (org.get("short_description") or org.get("seo_description") or "")[:500],
            "keywords": ", ".join(org.get("keywords") or [])[:300],
        },
    )


def _attach_people(candidates: list[LeadCandidate], *, titles: list[str]) -> int:
    """Try /people/search per org domain; skip silently on 403/429."""
    if not settings.apollo_api_key:
        return 0

    headers = {
        "Content-Type": "application/json",
        "X-Api-Key": settings.apollo_api_key,
    }
    added = 0
    people_blocked = False

    for cand in candidates:
        if people_blocked:
            break
        domain = _website_domain(cand.website)
        org_id = (cand.research or {}).get("apollo_org_id")
        if not domain and not org_id:
            continue

        payload: dict = {
            "page": 1,
            "per_page": 1,
            "person_titles": titles[:6],
        }
        if org_id:
            payload["organization_ids"] = [org_id]
        elif domain:
            payload["q_organization_domains"] = domain

        try:
            resp = httpx.post(
                f"{_BASE}/people/search",
                json=payload,
                headers=headers,
                timeout=20,
            )
            if resp.status_code in (403, 402):
                logger.info("[SOURCE: apollo] people/search not available on plan — org only")
                people_blocked = True
                break
            if resp.status_code == 429:
                logger.warning("[SOURCE: apollo] people rate limit — org only")
                break
            if resp.status_code >= 400:
                continue
            people = resp.json().get("people", []) or []
            if not people:
                continue
            p = people[0]
            first = (p.get("first_name") or "").strip()
            last = (p.get("last_name") or "").strip()
            name = f"{first} {last}".strip() or (p.get("name") or "").strip()
            if name:
                cand.contact_name = name
                cand.research = {
                    **(cand.research or {}),
                    "first_name": first,
                    "last_name": last,
                }
            cand.title = (p.get("title") or cand.title or "").strip()
            cand.linkedin_url = (p.get("linkedin_url") or cand.linkedin_url or "").strip()
            email = (p.get("email") or "").strip()
            if email and not cand.email:
                cand.email = email
            added += 1
            time.sleep(0.35)
        except httpx.HTTPError:
            continue

    return added


def _website_domain(website: str) -> str:
    site = (website or "").strip().lower()
    for p in ("https://", "http://", "www."):
        if site.startswith(p):
            site = site[len(p) :]
    return site.split("/")[0]
