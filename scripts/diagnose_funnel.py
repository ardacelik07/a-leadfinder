"""Simulate pipeline funnel: discovery -> dedupe -> email -> qualify."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent.discovery_agent import run_discovery
from app.agent import enrichment
from app.config import refresh_settings
from app.dedupe import is_global_duplicate, load_global_dedupe_index, register_candidate
from app.lead_quality import is_valid_lead_candidate, normalize_company_name

ICP = (
    "Türkiye'deki özel diş klinikleri, güzellik merkezleri, estetik klinikler, "
    "hastane dışı sağlık işletmeleri ve özel okullar. Hedef: sahip, genel müdür, kurucu."
)


def main() -> None:
    cfg = refresh_settings()
    limit = cfg.discovery_run_limit
    print(f"Keşif limiti: {limit}\n")

    candidates = run_discovery(ICP, limit=limit)
    by_src: dict[str, int] = {}
    for c in candidates:
        by_src[c.source or "?"] = by_src.get(c.source or "?", 0) + 1
    print(f"1) Keşif: {len(candidates)} aday")
    for s, n in sorted(by_src.items(), key=lambda x: -x[1]):
        print(f"     {s}: {n}")

    dedupe_index = load_global_dedupe_index()
    fresh = []
    dup = 0
    junk = 0
    for cand in candidates:
        normalize_company_name(cand)
        if not is_valid_lead_candidate(cand):
            junk += 1
            continue
        if is_global_duplicate(cand, dedupe_index):
            dup += 1
            continue
        fresh.append(cand)
        register_candidate(cand, dedupe_index)

    print(f"\n2) Dedupe + kalite: {len(fresh)} yeni, {dup} tekrar (DB'de var), {junk} çöp")

    emails = 0
    for c in fresh[:40]:  # sample first 40 for speed
        enrichment.enrich(c)
        if c.email:
            emails += 1
    sample_n = min(40, len(fresh))
    rate = round(100 * emails / sample_n, 1) if sample_n else 0
    print(f"\n3) E-posta (ilk {sample_n} lead örneği): {emails}/{sample_n} = %{rate}")
    print(f"   Hunter API: {'VAR' if cfg.hunter_api_key else 'YOK'}")

    qualified_est = 0
    for c in fresh:
        if c.email:
            qualified_est += 1  # rough — real needs score>=60
    print(f"\n4) E-postası olan yeni lead (tahmini üst sınır): {qualified_est}/{len(fresh)}")
    print(f"   min_score_to_send: {cfg.min_score_to_send}")


if __name__ == "__main__":
    main()
