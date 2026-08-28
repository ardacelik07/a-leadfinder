"""ICP-aware query building and vertical filtering for discovery."""
from __future__ import annotations

import re

from app.sources.base import LeadCandidate

_CITIES = ["istanbul", "ankara", "izmir", "bursa", "antalya", "adana", "gaziantep", "konya"]
_MAX_MAPS_QUERIES = 14

_CLINIC_HINTS = ("klinik", "diş", "dis ", "hastane", "tıp", "tip ", "sağlık", "saglik", "medical", "dental")
_BEAUTY_HINTS = ("güzellik", "guzellik", "estetik", "salon", "spa", "cilt", "beauty", "kuaför")
_EDU_HINTS = (
    "okul", "kolej", "üniversite", "universite", "eğitim", "egitim", "kurs", "anaokul",
    "lise", "academy", "education",
)
_EDU_ONLY = ("eğitim kurumu", "kolej", "üniversite", "okul", "meb", "k12")


def parse_icp(icp: str) -> dict[str, bool]:
    t = (icp or "").lower()
    return {
        "clinic": any(h in t for h in _CLINIC_HINTS),
        "beauty": any(h in t for h in _BEAUTY_HINTS),
        "education": any(h in t for h in _EDU_HINTS),
    }


def cities_from_icp(icp: str) -> list[str]:
    """Cities named in ICP first; otherwise all supported TR cities."""
    t = (icp or "").lower()
    found = [c for c in _CITIES if c in t]
    return found if found else list(_CITIES)


def _title_city(city: str) -> str:
    return city.strip().title()


def maps_queries_for_icp(icp: str) -> list[str]:
    """Maps/SerpAPI queries — ICP cities + verticals."""
    v = parse_icp(icp)
    cities = cities_from_icp(icp)
    queries: list[str] = []

    if v["clinic"]:
        for city in cities:
            queries.append(f"özel diş kliniği {city}")
            queries.append(f"ağız diş sağlığı {city}")
            if len(queries) < _MAX_MAPS_QUERIES:
                queries.append(f"estetik diş kliniği {city}")

    if v["beauty"]:
        for city in cities:
            queries.append(f"güzellik merkezi {city}")
            if len(queries) < _MAX_MAPS_QUERIES:
                queries.append(f"lazer epilasyon {city}")

    if v["education"]:
        for city in cities[:4]:
            queries.append(f"özel okul {city}")
            queries.append(f"özel kolej {city}")

    if not queries:
        for city in cities[:4]:
            queries.append(f"diş kliniği {city}")
            queries.append(f"güzellik merkezi {city}")

    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        key = q.lower().strip()
        if key not in seen:
            seen.add(key)
            out.append(q)
    return out[:_MAX_MAPS_QUERIES]


def sector_city_pairs_for_icp(icp: str) -> list[tuple[str, str]]:
    """Sector + city pairs for enriched SerpAPI web queries."""
    v = parse_icp(icp)
    cities = [_title_city(c) for c in cities_from_icp(icp)]
    pairs: list[tuple[str, str]] = []
    if v["clinic"]:
        for city in cities:
            pairs.append(("özel diş kliniği", city))
    if v["beauty"]:
        for city in cities:
            pairs.append(("güzellik merkezi", city))
    if v["education"]:
        for city in cities[:4]:
            pairs.append(("özel okul", city))
    if not pairs:
        pairs = [("diş kliniği", cities[0]), ("güzellik merkezi", cities[min(1, len(cities) - 1)])]
    return pairs[:12]


def apollo_locations_for_icp(icp: str) -> list[str]:
    """Narrow Apollo to ICP cities when mentioned."""
    cities = cities_from_icp(icp)
    icp_lower = (icp or "").lower()
    if any(c in icp_lower for c in _CITIES):
        return [f"{_title_city(c)}, Turkey" for c in cities[:5]]
    return ["Turkey"]


def apollo_keywords_for_icp(icp: str) -> list[str]:
    """Apollo keyword tags — narrow tags; broad ones pull hospital chains."""
    v = parse_icp(icp)
    tags: list[str] = []
    if v["clinic"]:
        tags.extend(["dental clinic", "dental practice", "cosmetic dentistry", "oral health"])
    if v["beauty"]:
        tags.extend(["beauty salon", "aesthetic clinic", "medical spa", "hair salon"])
    if v["education"]:
        tags.extend(["private school", "k-12", "preschool", "language school"])
    if not tags:
        tags = ["dental clinic", "beauty salon"]
    return tags[:5]


# Apollo org names often match "healthcare" / "university" but are not our SMB ICP.
_APOLLO_EXCLUDE = (
    "üniversite",
    "universite",
    "university",
    "faculty",
    "fakülte",
    "acıbadem",
    "acibadem",
    "memorial",
    "medical park",
    "liv hospital",
    "liv hastane",
    "florence nightingale",
    "koç holding",
    "sabancı holding",
    "anadolu university",
    "istanbul university",
    "belediye",
    "municipality",
    "ministry",
    "bankası",
    " bank ",
    "sigorta",
    "insurance",
    "pharmaceutical",
    "ilaç sanayi",
    "holding a.ş",
    "holding as",
    "group inc",
    "healthcare group",
    "hospital chain",
    "devlet hastanesi",
    "public hospital",
    "nhs ",
    "who ",
)

_APOLLO_EDU_ALLOW = (
    "özel okul",
    "private school",
    "kolej",
    "anaokul",
    "ana okul",
    "ilkokul",
    "lise",
    "k12",
    "k-12",
    "preschool",
    "montessori",
    "dil okulu",
    "language school",
)

# Local clinic / beauty / school targets — skip national chains.
_APOLLO_MAX_EMPLOYEES = 350


def _apollo_blob(candidate: LeadCandidate) -> str:
    research = candidate.research or {}
    return " ".join(
        [
            candidate.company_name or "",
            candidate.industry or "",
            candidate.website or "",
            str(research.get("description", "")),
            str(research.get("keywords", "")),
        ]
    ).lower()


def matches_apollo_icp(candidate: LeadCandidate, icp: str) -> bool:
    """Stricter than matches_icp_vertical — for Apollo org search results."""
    blob = _apollo_blob(candidate)

    if any(ex in blob for ex in _APOLLO_EXCLUDE):
        return False

    v = parse_icp(icp)
    if v["education"]:
        edu_block = any(
            h in blob for h in ("üniversite", "universite", "university", "fakülte", "faculty")
        )
        edu_ok = any(a in blob for a in _APOLLO_EDU_ALLOW)
        if edu_block and not edu_ok:
            return False

    try:
        emp = (candidate.research or {}).get("employees")
        if emp is not None and int(emp) > _APOLLO_MAX_EMPLOYEES:
            return False
    except (TypeError, ValueError):
        pass

    return matches_icp_vertical(candidate, icp)


def matches_icp_vertical(candidate: LeadCandidate, icp: str) -> bool:
    """Drop Apollo/Firecrawl rows that don't match requested verticals."""
    v = parse_icp(icp)
    if not any(v.values()):
        return True

    blob = " ".join(
        [
            candidate.company_name or "",
            candidate.industry or "",
            candidate.website or "",
            (candidate.research or {}).get("description", ""),
        ]
    ).lower()

    is_clinic = any(h in blob for h in _CLINIC_HINTS)
    is_beauty = any(h in blob for h in _BEAUTY_HINTS)
    is_edu = any(h in blob for h in _EDU_HINTS)

    allowed = False
    if v["clinic"] and is_clinic:
        allowed = True
    if v["beauty"] and is_beauty:
        allowed = True
    if v["education"] and is_edu:
        allowed = True

    if v["clinic"] or v["beauty"] or v["education"]:
        return allowed

    return True
