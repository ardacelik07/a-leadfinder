"""LangGraph discovery agent — ICP-aware maps/SerpAPI + filtered Apollo."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Annotated, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from app.icp_targets import (
    _MAX_MAPS_QUERIES,
    apollo_keywords_for_icp,
    apollo_locations_for_icp,
    cities_from_icp,
    maps_queries_for_icp,
    matches_apollo_icp,
    matches_icp_vertical,
    parse_icp,
    sector_city_pairs_for_icp,
)
from app.lead_quality import is_valid_lead_candidate, normalize_company_name
from app.llm.groq_client import chat_json
from app.config import settings
from app.sources import apollo, firecrawl_search, maps, serpapi, tavily_search
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

_SOURCE_PRIORITY = {
    "google_maps": 0,
    "serpapi_maps": 1,
    "apollo": 2,
    "serpapi_web": 3,
    "tavily": 4,
    "crawl4ai": 5,
    "firecrawl": 6,
}
_LOCAL_SOURCES = {"google_maps", "serpapi_maps"}
_WEB_SOURCES = {"tavily", "crawl4ai", "serpapi_web", "firecrawl"}
_WEB_SOURCE_RANK = {"crawl4ai": 0, "tavily": 1, "serpapi_web": 2, "firecrawl": 3}


class DiscoveryState(TypedDict, total=False):
    icp_description: str
    limit: int
    web_queries: list[str]
    maps_queries: list[str]
    apollo_titles: list[str]
    apollo_industries: list[str]
    apollo_locations: list[str]
    web_candidates: list[LeadCandidate]
    structured_candidates: list[LeadCandidate]
    candidates: Annotated[list[LeadCandidate], "final deduped list"]


def _normalize_query_item(item) -> str:
    """Accept planner query as str or dict; return search-ready string."""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        bt = str(item.get("business_type") or item.get("type") or "").strip()
        city = str(item.get("city") or item.get("location") or "").strip()
        q = " ".join(x for x in [bt, city] if x)
        return q.strip()
    return str(item or "").strip()


def _normalize_queries(items: list) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for it in items or []:
        q = _normalize_query_item(it)
        if not q:
            continue
        key = q.lower()
        if key not in seen:
            seen.add(key)
            out.append(q)
    return out


def _plan_from_icp(icp: str) -> dict:
    """Rule-based plan (no LLM) — reliable when Groq quota is tight."""
    v = parse_icp(icp)
    web_bits: list[str] = []
    cities = cities_from_icp(icp)
    if v["clinic"]:
        for city in cities[:4]:
            web_bits.append(f"özel diş kliniği {city}")
    if v["beauty"]:
        for city in cities[:4]:
            web_bits.append(f"güzellik merkezi {city}")
    if v["education"]:
        for city in cities[:3]:
            web_bits.append(f"özel okul {city}")
    if not web_bits:
        web_bits = [f"diş kliniği {cities[0]}", f"güzellik merkezi {cities[min(1, len(cities)-1)]}"]

    return {
        "web_queries": web_bits[:6],
        "maps_queries": maps_queries_for_icp(icp),
        "apollo_titles": ["owner", "manager", "director", "genel müdür"],
        "apollo_industries": apollo_keywords_for_icp(icp),
        "apollo_locations": apollo_locations_for_icp(icp),
    }


_PLAN_SYSTEM = (
    "B2B prospecting strategist. Return strict JSON: web_queries, maps_queries "
    "(business type + Turkish city), apollo_industries, apollo_locations. "
    "If ICP includes multiple verticals (for example clinic + school), include all in the plan."
)


def _plan(state: DiscoveryState) -> DiscoveryState:
    icp = state["icp_description"]
    limit = state.get("limit", 100)
    plan = _plan_from_icp(icp)
    try:
        llm = chat_json(
            [
                {"role": "system", "content": _PLAN_SYSTEM},
                {"role": "user", "content": f"ICP:\n{icp[:500]}"},
            ],
            default={},
            max_tokens=500,
        )
        if llm:
            if llm.get("maps_queries"):
                llm_maps = _normalize_queries(llm["maps_queries"])
                plan["maps_queries"] = (llm_maps + plan["maps_queries"])[:_MAX_MAPS_QUERIES]
            if llm.get("web_queries"):
                icp = state["icp_description"]
                llm_web = [
                    q
                    for q in _normalize_queries(llm["web_queries"])
                    if _web_query_ok(q, icp)
                ]
                plan["web_queries"] = _normalize_queries(
                    plan.get("web_queries", []) + llm_web
                )[:6]
            if llm.get("apollo_industries"):
                plan["apollo_industries"] = apollo_keywords_for_icp(icp)
            if llm.get("apollo_locations"):
                plan["apollo_locations"] = llm["apollo_locations"][:3]
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM plan skipped (%s) — using rule-based plan", exc)

    plan["maps_queries"] = _normalize_queries(plan.get("maps_queries", []))
    plan["web_queries"] = _normalize_queries(plan.get("web_queries", []))
    if not plan["maps_queries"]:
        plan["maps_queries"] = maps_queries_for_icp(icp)

    return {
        "icp_description": icp,
        "limit": limit,
        "web_queries": plan.get("web_queries", []) or [],
        "maps_queries": plan.get("maps_queries", [])[:_MAX_MAPS_QUERIES],
        "apollo_titles": plan.get("apollo_titles", []) or [],
        "apollo_industries": plan.get("apollo_industries", []) or apollo_keywords_for_icp(icp),
        "apollo_locations": plan.get("apollo_locations", []) or apollo_locations_for_icp(icp),
    }


def _discover_web(state: DiscoveryState) -> DiscoveryState:
    limit = state.get("limit", 100)
    queries = state.get("web_queries", [])
    icp = state.get("icp_description", "")
    if not queries:
        return {"web_candidates": []}
    per_source = max(20, limit // 5)
    cands: list[LeadCandidate] = []

    tasks: dict[str, Callable[[], list[LeadCandidate]]] = {}
    if settings.serpapi_api_key:
        pairs = sector_city_pairs_for_icp(icp)
        tasks["serpapi_web"] = lambda: serpapi.search_web_enriched(
            pairs, limit=min(per_source * 2, max(60, limit // 4))
        )
    if settings.tavily_api_key:
        tasks["tavily"] = lambda: tavily_search.discover(queries, limit=per_source)
    if settings.use_firecrawl_web and settings.firecrawl_api_key:
        tasks["firecrawl"] = lambda: firecrawl_search.discover(queries, limit=per_source)

    with ThreadPoolExecutor(max_workers=min(4, len(tasks) or 1)) as executor:
        futures = {executor.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                batch = future.result(timeout=90)
                cands.extend(batch)
                if batch:
                    logger.info("[SOURCE: %s] %s aday (paralel)", name, len(batch))
            except Exception as exc:  # noqa: BLE001
                logger.warning("[SOURCE: %s] atlandı: %s", name, exc)

    filtered = [c for c in cands if matches_icp_vertical(c, icp)]
    return {"web_candidates": filtered}


def _discover_structured(state: DiscoveryState) -> DiscoveryState:
    limit = state.get("limit", 100)
    icp = state.get("icp_description", "")
    out: list[LeadCandidate] = []
    maps_queries = state.get("maps_queries", []) or maps_queries_for_icp(icp)
    apollo_limit = min(300, max(40, limit // 2))
    per_maps = max(15, min(30, limit // max(1, len(maps_queries) // 2 or 1)))

    def _apollo():
        # Over-fetch: many Apollo rows fail strict ICP (hospitals, universities).
        fetch_limit = min(300, max(apollo_limit * 3, apollo_limit + 40))
        batch = apollo.search_people(
            titles=state.get("apollo_titles"),
            industries=state.get("apollo_industries"),
            locations=state.get("apollo_locations"),
            limit=fetch_limit,
        )
        filtered = [c for c in batch if matches_apollo_icp(c, icp)]
        dropped = len(batch) - len(filtered)
        if dropped:
            logger.info(
                "[SOURCE: apollo] ICP filtresi: %s/%s org elendi (kalan %s)",
                dropped,
                len(batch),
                len(filtered),
            )
        return filtered[:apollo_limit]

    def _maps(query: str):
        return maps.search_businesses(query, limit=per_maps)

    def _serpapi_maps(query: str):
        return serpapi.search_businesses(query, limit=per_maps)

    tasks: dict[str, Callable] = {}
    for q in maps_queries:
        tasks[f"maps:{q}"] = lambda q=q: _maps(q)
        tasks[f"serpapi:{q}"] = lambda q=q: _serpapi_maps(q)
    if apollo_limit > 0:
        tasks["apollo"] = _apollo

    with ThreadPoolExecutor(max_workers=min(10, len(tasks) or 1)) as executor:
        futures = {executor.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                batch = future.result()
                out.extend(batch)
                if batch:
                    logger.info("Discovery %s -> %s leads", name, len(batch))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Structured discovery failed [%s]: %s", name, exc)

    return {"structured_candidates": out}


def _merge_fields(base: LeadCandidate, other: LeadCandidate) -> None:
    for field in base.model_fields:
        if not getattr(base, field) and getattr(other, field):
            setattr(base, field, getattr(other, field))
    if other.research:
        base.research = {**(base.research or {}), **other.research}
    alt = list((base.research or {}).get("alt_sources") or [])
    for src in (base.source, other.source):
        if src and src not in alt:
            alt.append(src)
    base.research = {**(base.research or {}), "alt_sources": alt}
    # Crawl4AI that found an email should win the visible source label
    if other.source == "crawl4ai" and other.email and not base.email:
        base.source = "crawl4ai"
    elif _SOURCE_PRIORITY.get(other.source, 9) < _SOURCE_PRIORITY.get(base.source, 9):
        base.source = other.source


def _web_query_ok(query: str, icp: str) -> bool:
    """Reject SaaS/telephony queries; keep clinic/beauty/edu + city searches."""
    ql = (query or "").lower()
    bad = (
        "randevu sistemi",
        "çağrı merkezi",
        "cagri merkezi",
        "müşteri hizmetleri yazılım",
        "telefonla randevu",
        "call center software",
        "scheduling software",
    )
    if any(b in ql for b in bad):
        return False
    v = parse_icp(icp)
    hints: list[str] = []
    if v["clinic"]:
        hints.extend(["klinik", "diş", "dis ", "hastane", "dental", "medical"])
    if v["beauty"]:
        hints.extend(["güzellik", "guzellik", "estetik", "salon", "beauty"])
    if v["education"]:
        hints.extend(["okul", "kolej", "eğitim", "egitim", "education"])
    cities = ["istanbul", "ankara", "izmir", "bursa", "antalya", "türkiye", "turkiye"]
    return any(h in ql for h in hints) or any(c in ql for c in cities)


def _pick_web_mix(web: list[LeadCandidate], quota: int) -> list[LeadCandidate]:
    """Reserve slots so Tavily/Crawl4AI are not always dropped for SerpAPI web."""
    if quota <= 0 or not web:
        return []
    buckets: dict[str, list[LeadCandidate]] = {}
    for c in web:
        buckets.setdefault(c.source, []).append(c)
    order = ["crawl4ai", "tavily", "serpapi_web", "firecrawl"]
    active = [s for s in order if buckets.get(s)]
    per_src = max(1, quota // max(1, len(active)))
    picked: list[LeadCandidate] = []
    seen: set[str] = set()
    for src in order:
        for c in buckets.get(src, []):
            k = c.dedupe_key()
            if k in seen:
                continue
            picked.append(c)
            seen.add(k)
            if sum(1 for x in picked if x.source == src) >= per_src:
                break
        if len(picked) >= quota:
            return picked[:quota]
    for c in web:
        if len(picked) >= quota:
            break
        k = c.dedupe_key()
        if k not in seen:
            picked.append(c)
            seen.add(k)
    return picked[:quota]


def _dedupe_pool(cands: list[LeadCandidate], icp: str) -> list[LeadCandidate]:
    merged: dict[str, LeadCandidate] = {}
    for cand in cands:
        normalize_company_name(cand)
        if not is_valid_lead_candidate(cand):
            continue
        if cand.source not in _LOCAL_SOURCES and not matches_icp_vertical(cand, icp):
            continue
        if not cand.company_name and not cand.website and not cand.email:
            continue
        key = cand.dedupe_key()
        if key in merged:
            existing = merged[key]
            if cand.source in _WEB_SOURCES and existing.source in _WEB_SOURCES:
                prefer_cand = _WEB_SOURCE_RANK.get(
                    cand.source, 9
                ) < _WEB_SOURCE_RANK.get(existing.source, 9)
            elif cand.source == "crawl4ai" and cand.email and not existing.email:
                prefer_cand = True
            else:
                prefer_cand = (
                    _SOURCE_PRIORITY.get(cand.source, 9)
                    < _SOURCE_PRIORITY.get(existing.source, 9)
                )
            if prefer_cand:
                _merge_fields(cand, existing)
                merged[key] = cand
            else:
                _merge_fields(existing, cand)
        else:
            merged[key] = cand
    return list(merged.values())


def _merge(state: DiscoveryState) -> DiscoveryState:
    limit = state.get("limit", 100)
    icp = state.get("icp_description", "")

    local_raw = [
        c
        for c in state.get("structured_candidates", [])
        if c.source in _LOCAL_SOURCES
    ]
    apollo_raw = [
        c for c in state.get("structured_candidates", []) if c.source == "apollo"
    ]
    web_raw = state.get("web_candidates", [])

    local = _dedupe_pool(local_raw, icp)
    apollo = _dedupe_pool(apollo_raw, icp)
    web = _dedupe_pool(web_raw, icp)

    local.sort(
        key=lambda c: (
            _SOURCE_PRIORITY.get(c.source, 9),
            -float((c.research or {}).get("rating") or 0.0),
        )
    )
    apollo.sort(key=lambda c: -len(c.company_name or ""))
    web.sort(key=lambda c: _SOURCE_PRIORITY.get(c.source, 9))

    # Merge quotas (limit=100 → ~40 local, ~30 Apollo, ~30 web incl. Tavily)
    local_quota = min(len(local), max(8, int(limit * 0.40)))
    apollo_quota = min(len(apollo), max(5, int(limit * 0.30)))
    web_quota = min(len(web), max(5, limit - local_quota - apollo_quota))
    if settings.tavily_api_key or settings.crawl4ai_enabled:
        web_quota = max(web_quota, int(limit * 0.20))

    final: list[LeadCandidate] = []
    seen: set[str] = set()

    def _add_batch(batch: list[LeadCandidate]) -> None:
        for c in batch:
            if len(final) >= limit:
                return
            k = c.dedupe_key()
            if k in seen:
                continue
            seen.add(k)
            final.append(c)

    tavily_pool = [c for c in web if c.source == "tavily"]
    min_tavily = min(len(tavily_pool), max(8, int(limit * 0.12)))
    _add_batch(tavily_pool[:min_tavily])

    _add_batch(local[:local_quota])
    _add_batch(apollo[:apollo_quota])
    _add_batch(_pick_web_mix(web, web_quota))

    if len(final) < limit:
        rest = (
            tavily_pool[min_tavily:]
            + local[local_quota:]
            + apollo[apollo_quota:]
            + web
        )
        for c in rest:
            if len(final) >= limit:
                break
            k = c.dedupe_key()
            if k not in seen:
                seen.add(k)
                final.append(c)

    maps_n = sum(1 for c in final if c.source == "google_maps")
    serp_n = sum(1 for c in final if c.source == "serpapi_maps")
    ap_n = sum(1 for c in final if c.source == "apollo")
    crawl_n = sum(1 for c in final if c.source == "crawl4ai")
    tav_n = sum(1 for c in final if c.source == "tavily")
    logger.info(
        "Merge: %s total (maps=%s serpapi_maps=%s apollo=%s crawl4ai=%s tavily=%s)",
        len(final),
        maps_n,
        serp_n,
        ap_n,
        crawl_n,
        tav_n,
    )
    return {"candidates": final[:limit]}


def _build_graph():
    g = StateGraph(DiscoveryState)
    g.add_node("plan", _plan)
    g.add_node("discover_web", _discover_web)
    g.add_node("discover_structured", _discover_structured)
    g.add_node("merge", _merge)

    g.add_edge(START, "plan")
    g.add_edge("plan", "discover_web")
    g.add_edge("plan", "discover_structured")
    g.add_edge("discover_web", "merge")
    g.add_edge("discover_structured", "merge")
    g.add_edge("merge", END)
    return g.compile()


def run_discovery(icp_description: str, *, limit: int = 100) -> list[LeadCandidate]:
    """Sequential discovery (LangGraph fan-in could merge before web sources finished)."""
    state: DiscoveryState = {
        "icp_description": icp_description,
        "limit": limit,
    }
    state.update(_plan(state))
    logger.info("Discovery plan: limit=%s web_queries=%s maps_queries=%s", limit, state.get("web_queries"), len(state.get("maps_queries", [])))
    state.update(_discover_structured(state))
    state.update(_discover_web(state))
    state.update(_merge(state))
    return state.get("candidates", [])
