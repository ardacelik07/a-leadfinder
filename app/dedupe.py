"""Global deduplication: email, site, phone, fuzzy company name."""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from app.db import session_scope
from app.models import Lead
from app.sources.base import LeadCandidate
from sqlalchemy import select

_FUZZY_THRESHOLD = 85


def normalize_phone(phone: str) -> str:
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if digits.startswith("90") and len(digits) >= 12:
        return "+" + digits
    if digits.startswith("0") and len(digits) >= 10:
        return "+90" + digits[1:]
    if len(digits) == 10 and digits[0] in "23456789":
        return "+90" + digits
    if digits:
        return "+" + digits if not phone.strip().startswith("+") else phone.strip()
    return ""


def normalize_company_key(name: str) -> str:
    n = (name or "").lower().strip()
    for suffix in (
        " ltd",
        " ltd.",
        " limited",
        " şti",
        " şti.",
        " a.ş",
        " a.ş.",
        " as",
        " inc",
        " gmbh",
        " şirketi",
    ):
        if n.endswith(suffix):
            n = n[: -len(suffix)].strip()
    return re.sub(r"[^\w\s]", "", n).strip()


def load_dedupe_index(campaign_id: int | None = None) -> dict[str, set[str]]:
    """Load dedupe keys. Default: same campaign only (more new leads per run)."""
    emails: set[str] = set()
    sites: set[str] = set()
    phones: set[str] = set()
    companies: list[str] = []

    with session_scope() as s:
        q = select(Lead)
        if campaign_id is not None:
            q = q.where(Lead.campaign_id == campaign_id)
        for lead in s.scalars(q).all():
            em = (lead.email or "").strip().lower()
            if em:
                for part in em.split(","):
                    p = part.strip()
                    if p:
                        emails.add(p)
            site = (lead.website or "").strip().lower().rstrip("/")
            if site:
                sites.add(site)
                probe = LeadCandidate(website=lead.website, company_name=lead.company_name)
                dk = probe.domain_key()
                if dk and "." in dk:
                    sites.add(dk)
            ph = normalize_phone((lead.research or {}).get("phone", ""))
            if ph:
                phones.add(ph)
            cn = normalize_company_key(lead.company_name)
            if cn:
                companies.append(cn)

    return {
        "emails": emails,
        "sites": sites,
        "phones": phones,
        "companies": companies,
    }


def load_global_dedupe_index() -> dict[str, set[str]]:
    """All campaigns — use when cross-campaign dedupe is required."""
    return load_dedupe_index(campaign_id=None)


def is_global_duplicate(cand: LeadCandidate, index: dict[str, set | list]) -> bool:
    emails = index["emails"]
    sites = index["sites"]
    phones = index["phones"]
    companies: list[str] = index["companies"]  # type: ignore[assignment]

    for em in (cand.email or "").split(","):
        if em.strip().lower() in emails:
            return True

    site = (cand.website or "").strip().lower().rstrip("/")
    if site and site in sites:
        return True
    dk = cand.domain_key()
    if dk and dk in sites:
        return True

    ph = normalize_phone((cand.research or {}).get("phone", ""))
    if ph and ph in phones:
        return True

    key = normalize_company_key(cand.company_name)
    if key and len(key) >= 4:
        for existing in companies:
            if fuzz.ratio(key, existing) >= _FUZZY_THRESHOLD:
                return True
    return False


def register_candidate(cand: LeadCandidate, index: dict[str, set | list]) -> None:
    emails: set[str] = index["emails"]  # type: ignore[assignment]
    sites: set[str] = index["sites"]  # type: ignore[assignment]
    phones: set[str] = index["phones"]  # type: ignore[assignment]
    companies: list[str] = index["companies"]  # type: ignore[assignment]

    for em in (cand.email or "").split(","):
        p = em.strip().lower()
        if p:
            emails.add(p)
    site = (cand.website or "").strip().lower().rstrip("/")
    if site:
        sites.add(site)
    dk = cand.domain_key()
    if dk:
        sites.add(dk)
    ph = normalize_phone((cand.research or {}).get("phone", ""))
    if ph:
        phones.add(ph)
    key = normalize_company_key(cand.company_name)
    if key:
        companies.append(key)
