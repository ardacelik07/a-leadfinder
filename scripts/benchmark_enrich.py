"""Quick email enrichment benchmark on SerpAPI leads."""
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from app.config import refresh_settings
from app.agent import enrichment
from app.sources import serpapi

refresh_settings()
batch = serpapi.search_businesses("güzellik merkezi ankara", limit=5)
with_site = [c for c in batch if c.website]
print(f"SerpAPI: {len(batch)} lead, {len(with_site)} sitede")
found = 0
for c in with_site[:4]:
    t0 = time.perf_counter()
    enrichment.enrich(c)
    dt = round(time.perf_counter() - t0, 1)
    crawl = (c.research or {}).get("crawl_via") or "-"
    em = c.email or "-"
    print(f"  {c.company_name[:32]:32} | {dt}s | email={em[:40]} | crawl={crawl}")
    if c.email:
        found += 1
print(f"E-posta: {found}/{len(with_site[:4])} test edilen")
