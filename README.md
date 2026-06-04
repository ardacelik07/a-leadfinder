# B2B Lead AI Agent

Gün boyu otonom çalışan bir B2B lead-generation agent'i. Web'de gezinerek
(agentic keşif) ve yapısal kaynakları (Apollo, Google Maps, Hunter) kullanarak
potansiyel müşteri bulur, Groq ile uygunluk skoru verir, her lead'e özel
kişiselleştirilmiş demo maili yazar, onay kuyruğundan geçirir ve Smartlead
üzerinden gönderip takip eder.

## Mimari

```
ICP -> [LangGraph Keşif: Firecrawl web + Apollo/Maps] -> Lead DB
    -> Enrichment + Hunter doğrulama -> Groq skorlama
    -> Groq kişiselleştirme -> Onay Kuyruğu (insan onayı)
    -> Smartlead gönderim -> Webhook (open/click/reply) -> Takip sekansı
```

Tasarım ilkeleri:
- **Deliverability platforma devredildi:** Kendi SMTP'mizle blast yapmıyoruz;
  SPF/DKIM/DMARC, domain warmup ve inbox rotation'ı Smartlead yönetiyor.
- **Human-in-the-loop:** Mailler taslak olarak kuyruğa düşer, panelden
  onaylanınca gönderilir (`REQUIRE_APPROVAL=true`). Güven oturunca otomatiğe alın.
- **Katmanlı model:** Yüksek hacimli skorlama için `llama-3.1-8b-instant`,
  kaliteli kopya için `llama-3.3-70b-versatile` (otomatik fallback'li).
- **Compliance baştan içeride:** suppression listesi + opt-out footer zorunlu.

## Kurulum

Python 3.11+ gerekir (Windows'ta `py -3.12` kullanın).

```bash
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium   # sadece browser-use fallback'i kullanacaksanız
```

## Yapılandırma

`.env.example` dosyasını `.env` olarak kopyalayıp doldurun:

```bash
copy .env.example .env
```

En azından `GROQ_API_KEY` gerekli. Diğer anahtarlar (Firecrawl, Apollo, Maps,
Hunter, Smartlead) ilgili kaynak/gönderim devreye girsin diye eklenir; boş
bırakılan kaynaklar otomatik atlanır. Smartlead anahtarı yoksa gönderim
**dry-run** modunda çalışır (gerçek mail atılmaz, sadece loglanır) - uçtan uca
test için idealdir.

## Kullanım

```bash
# 1) Veritabanını oluştur
python -m app.cli init-db

# 2) Bir kampanya (ICP) tanımla
python -m app.cli create-campaign --name "SaaS Turkiye" ^
  --icp "Turkiye'de 10-200 calisanli B2B SaaS sirketleri; hedef: kurucu, CTO, buyume muduru"

# 3) Keşif + zenginleştirme + skorlama + taslak üretimi
python -m app.cli run --campaign 1 --limit 20

# 4) Paneli aç (onay kuyruğu + metrikler)
uvicorn app.api.main:app --reload
#  -> http://127.0.0.1:8000

# 5) Onaylanan taslakları gönder (dry-run veya gerçek)
python -m app.cli send
```

Gün boyu otomatik çalıştırmak için zamanlayıcı:

```bash
python -m app.scheduler
```

Smartlead webhook'unu `POST /webhook/email` adresine yönlendirin; open/click/
reply/bounce/unsubscribe olayları panele yansır ve unsubscribe otomatik
suppression listesine eklenir.

## MVP Doğrulama

1. `GROQ_API_KEY` ile `.env` doldur (diğerleri opsiyonel).
2. `init-db` -> `create-campaign` -> `run` çalıştır.
3. Panelde skorlanmış lead'leri ve onay kuyruğundaki kişiselleştirilmiş
   taslakları gör.
4. Bir taslağı onayla, `send` ile dry-run gönderimini gözlemle.
5. Smartlead anahtarını ekleyince aynı akış gerçek gönderime döner.

## Proje Yapısı

| Yol | Görev |
| --- | --- |
| `app/config.py` | Ayarlar (.env) |
| `app/models.py`, `app/db.py` | Veri modeli + DB |
| `app/llm/groq_client.py` | Groq istemci (fallback + retry) |
| `app/sources/` | Firecrawl, Apollo, Maps, Hunter adaptörleri |
| `app/agent/discovery_agent.py` | LangGraph keşif akışı |
| `app/agent/enrichment.py` | Zenginleştirme + skorlama |
| `app/agent/personalization.py` | Kişiselleştirilmiş kopya |
| `app/agent/pipeline.py` | Uçtan uca orkestrasyon |
| `app/compliance.py` | Suppression + KVKK/GDPR/CAN-SPAM |
| `app/outreach/` | Smartlead + takip sekansları |
| `app/api/main.py`, `app/web/` | FastAPI + dashboard |
| `app/scheduler.py` | Gün boyu otomasyon |
| `app/cli.py` | Komut satırı yönetimi |

## Sonraki Adımlar (MVP dışı)

- LinkedIn outreach kanalı (resmi/araç tabanlı, ban riski yönetimli)
- A/B test, gelişmiş analytics, HubSpot CRM senkronu
- Postgres + Celery/Redis ile ölçekleme
- Cevaplara human-in-the-loop AI yanıtı

## Yasal Not

Soğuk e-posta ve veri toplama; KVKK (TR), GDPR (AB) ve CAN-SPAM (ABD) gibi
düzenlemelere tabidir. Gönderimden önce hedef pazarınızın kurallarına uyduğunuzdan
emin olun. LinkedIn'i doğrudan otomatik kazımak ToS ihlalidir; resmi API/araçları
tercih edin.
