"""Deep diagnosis: API quota/errors + pipeline funnel + DB stats."""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import refresh_settings
from app.icp_targets import matches_apollo_icp
from app.llm.groq_quota import check_groq_quota_tight
from app.sources import apollo, maps, serpapi, tavily_search

ICP = (
    "Türkiye: özel diş kliniği, güzellik merkezi, özel okul. "
    "Hedef: sahip, genel müdür, kurucu."
)
Q = "özel diş kliniği istanbul"


def probe(name: str, fn) -> dict:
    t0 = time.perf_counter()
    try:
        out = fn()
        return {
            "name": name,
            "ok": True,
            "count": len(out) if isinstance(out, list) else 0,
            "sec": round(time.perf_counter() - t0, 2),
            "detail": out if isinstance(out, dict) else "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "name": name,
            "ok": False,
            "count": 0,
            "sec": round(time.perf_counter() - t0, 2),
            "detail": f"{type(exc).__name__}: {exc}",
        }


def probe_google_maps_raw() -> dict:
    cfg = refresh_settings()
    r = httpx.get(
        "https://maps.googleapis.com/maps/api/place/textsearch/json",
        params={"query": Q, "key": cfg.google_maps_api_key},
        timeout=30,
    )
    data = r.json()
    status = data.get("status", "UNKNOWN")
    err = data.get("error_message", "")
    n = len(data.get("results", []) or [])
    return {"status": status, "error": err, "results": n, "http": r.status_code}


def probe_serpapi_account() -> dict:
    cfg = refresh_settings()
    r = httpx.get(
        "https://serpapi.com/account",
        params={"api_key": cfg.serpapi_api_key},
        timeout=20,
    )
    if r.status_code != 200:
        return {"http": r.status_code, "body": r.text[:200]}
    d = r.json()
    return {
        "plan": d.get("plan_name"),
        "searches_left": d.get("total_searches_left"),
        "this_month_usage": d.get("this_month_usage"),
        "account_rate_limit": d.get("account_rate_limit_per_hour"),
    }


def probe_apollo_raw() -> dict:
    cfg = refresh_settings()
    headers = {"Content-Type": "application/json", "X-Api-Key": cfg.apollo_api_key}
    r = httpx.post(
        "https://api.apollo.io/api/v1/organizations/search",
        json={"page": 1, "per_page": 5, "organization_locations": ["Turkey"]},
        headers=headers,
        timeout=30,
    )
    body = {}
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:300]}
    orgs = body.get("organizations", []) or []
    return {
        "http": r.status_code,
        "orgs": len(orgs),
        "error": body.get("error") or body.get("message") or "",
        "sample": [o.get("name") for o in orgs[:3]],
    }


def probe_apollo_icp_filter() -> dict:
    batch = apollo.search_people(
        industries=["dental clinic", "beauty salon"],
        locations=["Turkey"],
        limit=50,
    )
    passed = [c for c in batch if matches_apollo_icp(c, ICP)]
    return {
        "raw": len(batch),
        "after_icp": len(passed),
        "dropped": len(batch) - len(passed),
        "samples_dropped": [
            c.company_name for c in batch if not matches_apollo_icp(c, ICP)
        ][:5],
    }


def probe_tavily_raw() -> dict:
    cfg = refresh_settings()
    r = httpx.post(
        "https://api.tavily.com/search",
        json={
            "api_key": cfg.tavily_api_key,
            "query": Q,
            "max_results": 3,
        },
        timeout=30,
    )
    detail = {}
    try:
        detail = r.json()
    except ValueError:
        detail = {"raw": r.text[:200]}
    return {
        "http": r.status_code,
        "results": len(detail.get("results", []) or []),
        "error": detail.get("error") or detail.get("detail") or "",
    }


def db_stats() -> dict:
    db = ROOT / "leadagent.db"
    if not db.exists():
        return {"error": "leadagent.db yok"}
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    out: dict = {}
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    out["tables"] = tables
    if "leads" in tables:
        out["leads_total"] = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        by_src = conn.execute(
            "SELECT source, COUNT(*) n FROM leads GROUP BY source ORDER BY n DESC"
        ).fetchall()
        out["leads_by_source"] = {r["source"]: r["n"] for r in by_src}
        by_camp = conn.execute(
            "SELECT campaign_id, COUNT(*) n FROM leads GROUP BY campaign_id"
        ).fetchall()
        out["leads_by_campaign"] = {r["campaign_id"]: r["n"] for r in by_camp}
        recent = conn.execute(
            "SELECT run_id, COUNT(*) n, AVG(score) avg_score, "
            "SUM(CASE WHEN email IS NOT NULL AND email != '' THEN 1 ELSE 0 END) with_email "
            "FROM leads GROUP BY run_id ORDER BY run_id DESC LIMIT 5"
        ).fetchall()
        out["recent_runs"] = [dict(r) for r in recent]
        out["qualified_60"] = conn.execute(
            "SELECT COUNT(*) FROM leads WHERE score >= 60 AND email IS NOT NULL AND email != ''"
        ).fetchone()[0]
    if "campaigns" in tables:
        camps = conn.execute("SELECT id, name, icp_description FROM campaigns").fetchall()
        out["campaigns"] = [
            {"id": c["id"], "name": c["name"], "icp": (c["icp_description"] or "")[:80]}
            for c in camps
        ]
    conn.close()
    return out


def main() -> None:
    cfg = refresh_settings()
    print("=== API ANAHTARLARI ===")
    for k in [
        "google_maps_api_key",
        "serpapi_api_key",
        "apollo_api_key",
        "tavily_api_key",
        "firecrawl_api_key",
        "hunter_api_key",
        "groq_api_key",
        "zerobounce_api_key",
    ]:
        v = getattr(cfg, k, "")
        extra = ""
        if k == "firecrawl_api_key":
            extra = f" (use_firecrawl_web={cfg.use_firecrawl_web})"
        if k == "hunter_api_key":
            extra = " — e-posta enrichment"
        print(f"  {k}: {'VAR' if v else 'YOK'}{extra}")

    print("\n=== KOTA / HATA PROBES ===")
    print("Google Maps:", json.dumps(probe_google_maps_raw(), ensure_ascii=False))
    print("SerpAPI hesap:", json.dumps(probe_serpapi_account(), ensure_ascii=False))
    print("Apollo org:", json.dumps(probe_apollo_raw(), ensure_ascii=False))
    print("Apollo ICP filtresi:", json.dumps(probe_apollo_icp_filter(), ensure_ascii=False))
    print("Tavily:", json.dumps(probe_tavily_raw(), ensure_ascii=False))
    print("Groq kota sıkı mı:", check_groq_quota_tight())

    print("\n=== KAYNAK SAYIM (limit=15) ===")
    for name, fn in [
        ("google_maps", lambda: maps.search_businesses(Q, limit=15)),
        ("serpapi_maps", lambda: serpapi.search_businesses(Q, limit=15)),
        ("tavily", lambda: tavily_search.discover([Q], limit=15)),
        ("apollo", lambda: apollo.search_people(locations=["Turkey"], limit=15)),
    ]:
        r = probe(name, fn)
        print(f"  {r['name']}: {r['count']} adet, {r['sec']}s" + (f" — {r['detail']}" if not r['ok'] else ""))

    print("\n=== VERİTABANI ===")
    print(json.dumps(db_stats(), ensure_ascii=False, indent=2))

    print("\n=== BİRLEŞİK KEŞİF (limit=100) ===")
    from app.agent.discovery_agent import run_discovery

    t0 = time.perf_counter()
    merged = run_discovery(ICP, limit=100)
    sec = round(time.perf_counter() - t0, 2)
    by_src: dict[str, int] = {}
    for c in merged:
        by_src[c.source or "?"] = by_src.get(c.source or "?", 0) + 1
    print(f"  Toplam: {len(merged)} / 100 hedef, {sec}s")
    for s, n in sorted(by_src.items(), key=lambda x: -x[1]):
        print(f"    {s}: {n}")


if __name__ == "__main__":
    main()
