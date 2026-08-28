import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import refresh_settings
from app.icp_targets import (
    apollo_locations_for_icp,
    cities_from_icp,
    maps_queries_for_icp,
    parse_icp,
    sector_city_pairs_for_icp,
)

ICP = (
    "Antalya'daki özel diş klinikleri, estetik ve güzellik merkezleri, poliklinikler. "
    "Hedef karar verici: klinik sahibi, başhekim veya işletme müdürü."
)
print("limit:", refresh_settings().discovery_run_limit)
print("parse_icp:", parse_icp(ICP))
print("cities:", cities_from_icp(ICP))
print("maps queries:", maps_queries_for_icp(ICP))
print("web pairs:", sector_city_pairs_for_icp(ICP)[:4])
print("apollo loc:", apollo_locations_for_icp(ICP))
