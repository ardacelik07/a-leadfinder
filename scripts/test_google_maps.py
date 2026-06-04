"""Google Maps API only — raw + adapter test."""
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

import httpx

from app.config import refresh_settings
from app.sources import maps

cfg = refresh_settings()
print("GOOGLE_MAPS_API_KEY:", "EVET" if cfg.google_maps_api_key else "HAYIR")
print()

queries = [
    "özel diş kliniği istanbul",
    "güzellik merkezi ankara",
]

for q in queries:
    r = httpx.get(
        "https://maps.googleapis.com/maps/api/place/textsearch/json",
        params={"key": cfg.google_maps_api_key, "query": q},
        timeout=30,
    )
    data = r.json()
    print(f"Sorgu: {q!r}")
    print(f"  HTTP: {r.status_code}")
    print(f"  status: {data.get('status')}")
    err = data.get("error_message")
    if err:
        print(f"  error_message: {err}")
    results = data.get("results") or []
    print(f"  ham sonuç: {len(results)}")
    for i, p in enumerate(results[:3]):
        addr = (p.get("formatted_address") or "")[:55]
        print(f"    [{i+1}] {p.get('name')} | {addr}")
    print()

print("=== maps.search_businesses() (adapter) ===")
q = "özel diş kliniği istanbul"
t0 = time.perf_counter()
batch = maps.search_businesses(q, limit=8)
dt = round(time.perf_counter() - t0, 2)
print(f"Sorgu: {q!r}")
print(f"  lead: {len(batch)} | süre: {dt}s")
for c in batch:
    phone = (c.research or {}).get("phone", "")
    rating = (c.research or {}).get("rating", "")
    print(f"  - {c.company_name}")
    print(f"    kaynak: {c.source} | site: {c.website or '-'}")
    print(f"    tel: {phone or '-'} | puan: {rating or '-'}")
    loc = (c.location or "")[:60]
    if loc:
        print(f"    adres: {loc}")

if not batch and cfg.google_maps_api_key:
    print("\n>>> Sonuç 0: Google Cloud'da Places API (Text Search) etkin mi kontrol edin.")
