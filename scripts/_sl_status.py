import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from app.outreach.smartlead import _params

base = "https://server.smartlead.ai/api/v1"
p = _params()
cid = "3483904"

c = httpx.get(f"{base}/campaigns/{cid}", params=p, timeout=30).json()
seqs = httpx.get(f"{base}/campaigns/{cid}/sequences", params=p, timeout=30).json()
seq = seqs[0] if seqs else {}
eas = httpx.get(f"{base}/campaigns/{cid}/email-accounts", params=p, timeout=30).json()
ea = eas[0] if eas else {}

print("=== KAMPANYA AYARLARI ===")
print("Durum:", c.get("status"))
print("Gonderim saati:", c.get("scheduler_cron_value"))
print("Adimlar arasi min dakika:", c.get("min_time_btwn_emails"))
print("Gunluk max lead:", c.get("max_leads_per_day"))
print("Sequence Step1 delay:", seq.get("seq_delay_details"))
if ea:
    print(
        "Mailbox:",
        ea.get("from_email"),
        "| bugun gonderilen:",
        ea.get("daily_sent_count"),
        "/",
        ea.get("message_per_day"),
    )

print("\n=== LEADLER ===")
r = httpx.get(f"{base}/campaigns/{cid}/leads", params={**p, "limit": 10}, timeout=30)
for item in r.json().get("data", []):
    lead = item["lead"]
    lid = lead["id"]
    print(lead["email"])
    print("  durum:", item.get("status"))
    print("  eklendi:", item.get("created_at"))
    h = httpx.get(
        f"{base}/campaigns/{cid}/leads/{lid}/message-history", params=p, timeout=30
    ).json().get("history", [])
    sent = any(x.get("type") == "SENT" for x in h)
    print("  gonderildi mi:", "EVET" if sent else "HAYIR")
