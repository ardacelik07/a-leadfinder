"""Lead quality filters: reject blog/listicle junk, normalize company names."""
from __future__ import annotations

import re

from app.sources.base import LeadCandidate

# Title looks like article/listicle, not a business
_JUNK_TITLE_PATTERNS = [
    r"\d+\s*yol",
    r"\d+\s*adım",
    r"nasıl\s",
    r"nedir\??",
    r"rehber",
    r"stratejik",
    r"maliyet\s+düşür",
    r"personel\s+gider",
    r"en\s+iyi\s",
    r"karşılaştırma",
    r"vs\s",
    r"list\s+of",
    r"liste",
    r"blog",
    r"makale",
    r"pdf",
    r"randevu\s+bazında\s+çalışan",  # SaaS landing pages
    r"çevrimiçi\s+randevu\s+planlama",
    r"online\s+scheduling",
    r"işletmeler\s+için\s+",
]

_JUNK_DOMAINS = [
    "reddit.com", "medium.com", "eksisozluk", "wikipedia", "youtube",
    "apple.com", "play.google", "apps.apple", "idurum.com/blog",
    "ankaramuhasebecim", "businesscoach", "kolayrandevu", "fibemed.com/blog",
    "instagram.com", "facebook.com", "twitter.com", "x.com",
    "mhrs.gov.tr", "saglik.gov.tr", "e-nabiz.gov.tr",
]


def _domain_label(website: str) -> str:
    site = (website or "").lower().strip()
    for p in ("https://", "http://", "www."):
        if site.startswith(p):
            site = site[len(p) :]
    host = site.split("/")[0].split("?")[0]
    name = host.split(".")[0]
    if name in {"www", "blog", "shop"} and "." in host:
        parts = host.split(".")
        name = parts[-2] if len(parts) >= 2 else name
    return name.replace("-", " ").title() if name else ""


def is_junk_company_name(name: str, website: str = "") -> bool:
    n = (name or "").strip().lower()
    if len(n) < 3:
        return True
    if len(n) > 90:
        return True
    if n.count(" ") >= 8:
        return True
    for pat in _JUNK_TITLE_PATTERNS:
        if re.search(pat, n, re.I):
            return True
    url = (website or "").lower()
    if any(d in url for d in _JUNK_DOMAINS):
        return True
    return False


def normalize_company_name(candidate: LeadCandidate) -> LeadCandidate:
    """Fix Firecrawl titles; prefer Maps/Apollo names or domain-derived label."""
    if not is_junk_company_name(candidate.company_name, candidate.website):
        return candidate

    if candidate.source in {"google_maps", "apollo"} and candidate.company_name:
        return candidate

    from_domain = _domain_label(candidate.website)
    if from_domain and not is_junk_company_name(from_domain, candidate.website):
        candidate.company_name = from_domain
        candidate.research = {**(candidate.research or {}), "name_normalized": True}
    return candidate


def is_valid_lead_candidate(candidate: LeadCandidate) -> bool:
    """Drop leads that are clearly not real businesses."""
    normalize_company_name(candidate)
    name = (candidate.company_name or "").strip()

    if is_junk_company_name(name, candidate.website):
        return False

    # Real business should have name + (website or phone or email) for outreach
    has_contact = bool(candidate.email or (candidate.research or {}).get("phone"))
    local_sources = {"google_maps", "serpapi_maps"}
    has_identity = bool(name) and (
        bool(candidate.website)
        or candidate.source in local_sources
        or (candidate.research or {}).get("phone")
    )
    if not has_identity:
        return False
    if candidate.source == "firecrawl" and not candidate.website and not has_contact:
        return False

    return True
