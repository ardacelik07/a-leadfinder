"""Benchmark discovery API sources (no secrets printed)."""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field

# project root on path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from app.config import refresh_settings
from app.icp_targets import maps_queries_for_icp, sector_city_pairs_for_icp
from app.sources import apollo, maps, serpapi, tavily_search

ICP = (
    "Türkiye: özel diş kliniği, güzellik merkezi, özel okul. "
    "Hedef: sahip, genel müdür, kurucu."
)
PER_SOURCE_LIMIT = 12
TEST_QUERY = "özel diş kliniği istanbul"


@dataclass
class Result:
    name: str
    configured: bool
    ok: bool
    count: int = 0
    with_email: int = 0
    with_website: int = 0
    elapsed_sec: float = 0.0
    error: str = ""
    sample: list[str] = field(default_factory=list)


def _run(name: str, configured: bool, fn) -> Result:
    r = Result(name=name, configured=configured, ok=False)
    if not configured:
        r.error = "API anahtarı yok"
        return r
    t0 = time.perf_counter()
    try:
        batch = fn()
        r.elapsed_sec = round(time.perf_counter() - t0, 2)
        r.count = len(batch)
        r.with_email = sum(1 for c in batch if (c.email or "").strip())
        r.with_website = sum(1 for c in batch if (c.website or "").strip())
        r.sample = [
            f"{c.company_name[:40] or '—'} | {c.source} | email={'✓' if c.email else '—'}"
            for c in batch[:3]
        ]
        r.ok = True
    except Exception as exc:  # noqa: BLE001
        r.elapsed_sec = round(time.perf_counter() - t0, 2)
        r.error = f"{type(exc).__name__}: {exc}"[:120]
    return r


def main() -> None:
    cfg = refresh_settings()
    keys = {
        "google_maps": bool(cfg.google_maps_api_key),
        "serpapi": bool(cfg.serpapi_api_key),
        "apollo": bool(cfg.apollo_api_key),
        "tavily": bool(cfg.tavily_api_key),
        "firecrawl": bool(cfg.firecrawl_api_key and cfg.use_firecrawl_web),
        "crawl4ai": cfg.crawl4ai_enabled,
        "hunter": bool(cfg.hunter_api_key),
        "groq": bool(cfg.groq_api_key),
    }

    web_queries = ["özel diş kliniği türkiye", "güzellik merkezi ankara"][:2]
    pairs = sector_city_pairs_for_icp(ICP)[:2]

    results: list[Result] = []

    results.append(
        _run(
            "google_maps",
            keys["google_maps"],
            lambda: maps.search_businesses(TEST_QUERY, limit=PER_SOURCE_LIMIT),
        )
    )
    results.append(
        _run(
            "serpapi_maps",
            keys["serpapi"],
            lambda: serpapi.search_businesses(TEST_QUERY, limit=PER_SOURCE_LIMIT),
        )
    )
    results.append(
        _run(
            "serpapi_web",
            keys["serpapi"],
            lambda: serpapi.search_web_enriched(pairs, limit=PER_SOURCE_LIMIT),
        )
    )
    results.append(
        _run(
            "tavily",
            keys["tavily"],
            lambda: tavily_search.discover(web_queries, limit=PER_SOURCE_LIMIT),
        )
    )
    results.append(
        _run(
            "apollo",
            keys["apollo"],
            lambda: apollo.search_people(
                industries=["dental", "healthcare", "education"],
                locations=["Turkey"],
                limit=PER_SOURCE_LIMIT,
            ),
        )
    )

    # Mini discovery merge (same as production path)
    t0 = time.perf_counter()
    merge_ok = False
    merge_count = 0
    merge_err = ""
    try:
        from app.agent.discovery_agent import run_discovery

        merged = run_discovery(ICP, limit=30)
        merge_count = len(merged)
        merge_ok = True
        by_src: dict[str, int] = {}
        for c in merged:
            by_src[c.source or "unknown"] = by_src.get(c.source or "unknown", 0) + 1
        merge_by_source = by_src
    except Exception as exc:  # noqa: BLE001
        merge_err = str(exc)[:120]
        merge_by_source = {}
    merge_sec = round(time.perf_counter() - t0, 2)

    print("\n=== API anahtarları (dolu/boş) ===")
    for k, v in keys.items():
        print(f"  {k}: {'EVET' if v else 'HAYIR'}")

    print(f"\n=== Tek kaynak testi (limit={PER_SOURCE_LIMIT}, sorgu: {TEST_QUERY!r}) ===\n")
    print(f"{'Kaynak':<16} {'Ayarlı':<8} {'OK':<6} {'Adet':<6} {'Email':<7} {'Site':<7} {'Süre':<8} Not")
    print("-" * 85)
    for r in results:
        status = "OK" if r.ok else "FAIL"
        note = r.error or ("; ".join(r.sample[:1]) if r.sample else "")
        print(
            f"{r.name:<16} {'evet' if r.configured else 'hayır':<8} {status:<6} "
            f"{r.count:<6} {r.with_email:<7} {r.with_website:<7} {r.elapsed_sec}s{'':<4} {note[:40]}"
        )
        if r.ok and len(r.sample) > 1:
            for s in r.sample[1:]:
                print(f"{'':16} {'':8} {'':6} {'':6} {'':7} {'':7} {'':8}   {s[:60]}")

    print(f"\n=== Birleşik keşif (run_discovery, limit=30) ===")
    print(f"  Süre: {merge_sec}s | Toplam: {merge_count} | OK: {merge_ok}")
    if merge_err:
        print(f"  Hata: {merge_err}")
    for src, n in sorted(merge_by_source.items(), key=lambda x: -x[1]):
        print(f"    {src}: {n}")

    ok_n = sum(1 for r in results if r.ok and r.count > 0)
    print(f"\n=== Özet ===")
    print(f"  Başarılı ve sonuç dönen: {ok_n}/{len(results)} kaynak")
    failed = [r.name for r in results if r.configured and (not r.ok or r.count == 0)]
    if failed:
        print(f"  Sorunlu/boş (anahtar var ama 0 sonuç veya hata): {', '.join(failed)}")
    skipped = [r.name for r in results if not r.configured]
    if skipped:
        print(f"  Atlanan (anahtar yok): {', '.join(skipped)}")


if __name__ == "__main__":
    main()
