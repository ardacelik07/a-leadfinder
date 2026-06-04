"""Personalized outreach copywriting using Groq (Turkish, campaign-aware sender)."""
from __future__ import annotations

import logging
import re

from app.config import settings
from app.llm.groq_client import chat_json
from app.models import Campaign, Lead

logger = logging.getLogger(__name__)

# Common English leaks → Turkish (post-process safety net).
_ANGLICISM_FIXES: list[tuple[str, str]] = [
    (r"\bprocessesi\b", "süreci"),
    (r"\bprocess\b", "süreç"),
    (r"\bcall center\b", "çağrı merkezi"),
    (r"\bsupport\b", "destek"),
    (r"\bautomatic\b", "otomatik"),
    (r"\bassistant\b", "asistan"),
    (r"\bmanual\b", "manuel"),
]

_WEAK_PHRASES = (
    "karşılaşıyor olabilirsiniz",
    "yaşayabilirsiniz",
    "olabilirsiniz",
)

_SYSTEM = """
Sen bir B2B satış maili yazarısın. Yalnızca Türkçe yaz; İngilizce kelime veya
-tion/-ing ekli anglicism kullanma (process, support, call center → Türkçe karşılık).
Marka adları (Aspalo AI) ve URL hariç Latin kelime yok.

DİL VE CÜMLE:
- Akıcı, tam Türkçe cümleler; "processesi", "manual" gibi karışık kelimeler yasak
- "karşılaşıyor olabilirsiniz" gibi belirsiz kalıplar yerine net ifade kullan
  (ör. "telefon ve randevu yoğunluğu resepsiyonu zorlayabiliyor")
- Selamlamada sadece company_name veya first_name; adres parçalarını selamlamaya ekleme

E-POSTA BİÇİMİ (body JSON içinde):
- Paragraflar arasında boş satır: \\n\\n
- Selamlama tek satır, sonra boş satır
- Problem + çözüm ayrı paragraflar (2–4 paragraf toplam)
- CTA kendi satırında / kısa paragraf
- İmza en altta; her bilgi ayrı satır (ad, şirket, e-posta, telefon, site)
- Satır başında boşluk yok; tek satıra tüm maili sıkıştırma

ÜRÜN KURALI (en önemli):
- Çözüm ve ürün anlatımı YALNIZCA verilen product_pitch metninden türetilir.
- product_pitch'te yazmayan özellik (çok dil, 7/24, call center vb.) pitch'te geçiyorsa yaz;
  pitch'te yoksa uydurma.
- Tek tip diş kliniği / otel şablonu kopyalama; her kampanyanın product_pitch'i farklıdır.
- Reklam sloganı değil; pitch'teki somut faydaları 2–4 cümleyle anlat.

SELAMLAMA:
- first_name varsa → Merhaba {first_name} Bey/Hanım, veya sadece Merhaba {first_name},
- yoksa company_name → Merhaba {company_name} ekibi,
- yoksa → Merhaba,
Asla "Sayın Yetkili", "Değerli Yetkili" yazma.

YAPI:
1. Selamlama
2. Kısa açılış (1 cümle) — neden yazıyorsun
3. Problem (max 2 cümle) — icp_description + sector + company_name'e göre;
   başka sektörün dilini kullanma (otel ICP'si → otel problemi, klinik → klinik)
4. Çözüm (2–4 cümle) — product_pitch'ten; özellikleri net anlat
5. Opsiyonel: reference_clients verilmişse 1 kısa cümle; alıcı sektörüyle alakasız
   referansı (otel adı → güzellik maili) zorlama — genel güven cümlesi yeter
6. CTA — "15 dakikalık bir demo görüşmesi yapabilir miyiz?" veya doğal Türkçe eşdeğeri
7. İmza bloğu (her satır ayrı):
   sender_name
   sender_company
   sender_email (verilmişse)
   sender_phone (verilmişse)
   website

UZUNLUK: yaklaşık 100–150 kelime. Çok kısa tek paragraf değil; akıcı ve dolu.

UYDURMA YASAK:
- Verilmeyen şehir, rakam, referans, müşteri adı
- "Gözlemledik", "Fark ettik", "Araştırdık"
- reference_clients boşsa referans cümlesi yazma

YASAK: potansiyel, kazanç kaybı, gözlemledik, Sayın, Değerli, lütfen yanıt verin,
İlgilendiğiniz takdirde, faaliyete geçen.

TON: Kurucu/satışçı gibi samimi; yardımcı olmak isteyen; abartılı pazarlama dili yok.

Yanıt: sıkı JSON {"subject": str, "body": str}
body içinde \\n\\n ile paragraf ayır.
"""


def _is_signature_line(line: str) -> bool:
    ll = line.lower()
    return (
        "@" in line
        or "http" in ll
        or ll.startswith("+")
        or bool(re.match(r"^\+?[\d\s\-()]{10,}$", line.strip()))
    )


def _polish_body(body: str) -> str:
    """Normalize Turkish copy and professional paragraph breaks."""
    if not body:
        return body
    text = body.replace("\r\n", "\n")
    for pattern, repl in _ANGLICISM_FIXES:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)
    for weak in _WEAK_PHRASES:
        text = text.replace(weak, "zorlayabiliyor")

    if "\n\n" in text:
        parts = [p.strip() for p in text.split("\n\n") if p.strip()]
        return "\n\n".join(parts)

    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if not lines:
        return ""

    main: list[str] = []
    sig: list[str] = []
    for ln in lines:
        if _is_signature_line(ln) or sig:
            sig.append(ln)
        else:
            main.append(ln)

    paragraphs: list[str] = []
    buf: list[str] = []
    for ln in main:
        buf.append(ln)
        if ln.endswith((".", "?", "!")):
            paragraphs.append(" ".join(buf))
            buf = []
    if buf:
        paragraphs.append(" ".join(buf))

    if sig:
        paragraphs.append("\n".join(sig))
    return "\n\n".join(paragraphs).strip()


def _followup_system(step: int) -> str:
    return (
        "Sen B2B satış temsilcisisin. Bu bir takip e-postası "
        f"(#{step}). Yalnızca TÜRKÇE, kibar (en fazla 90 kelime). "
        "product_pitch'teki ürüne kısa atıf, demo teklifi. "
        'JSON: {"subject": str, "body": str}. İmza ekleme.'
    )


def _campaign_fields(campaign: Campaign | None) -> dict:
    if campaign:
        return {
            "name": campaign.sender_name or settings.sender_name,
            "company": campaign.sender_company or settings.sender_company,
            "website": campaign.sender_website or settings.sender_website,
            "email": campaign.sender_email or settings.sender_email,
            "phone": campaign.sender_phone or getattr(settings, "sender_phone", "") or "",
            "pitch": campaign.product_pitch or settings.product_pitch,
            "references": (campaign.reference_clients or "").strip(),
            "icp": campaign.icp_description or "",
        }
    return {
        "name": settings.sender_name,
        "company": settings.sender_company,
        "website": settings.sender_website,
        "email": settings.sender_email,
        "phone": getattr(settings, "sender_phone", "") or "",
        "pitch": settings.product_pitch,
        "references": "",
        "icp": "",
    }


def _first_name(lead: Lead) -> str:
    fn = (lead.first_name or "").strip()
    if fn:
        return fn
    research = lead.research or {}
    fn = str(research.get("first_name") or "").strip()
    if fn:
        return fn
    contact = (lead.contact_name or "").strip()
    if contact:
        return contact.split()[0]
    return ""


def _lead_context(lead: Lead, *, campaign: Campaign | None) -> dict:
    research = lead.research or {}
    ai = research.get("ai_research", {}) if isinstance(research, dict) else {}
    hook = str(ai.get("personalization_hook", "") if isinstance(ai, dict) else "").strip()
    pains = ai.get("pain_signals", []) if isinstance(ai, dict) else []
    pains = [str(p).strip() for p in pains if str(p).strip()]
    summary = str(ai.get("business_summary", "") if isinstance(ai, dict) else "").strip()

    camp = _campaign_fields(campaign)
    sector = (lead.industry or "").strip()
    if not sector and camp["icp"]:
        sector = camp["icp"][:160]

    ctx = {
        "company_name": lead.company_name,
        "first_name": _first_name(lead),
        "sector": sector,
        "location": lead.location,
    }
    if hook:
        ctx["ai_hook"] = hook
    if pains:
        ctx["pain_signals"] = pains
    if summary:
        ctx["business_summary"] = summary
    return ctx


def _build_user_prompt(lead: Lead, *, campaign: Campaign | None) -> str:
    camp = _campaign_fields(campaign)
    prospect = _lead_context(lead, campaign=campaign)
    lines = [
        "Bu kampanya için TEK soğuk mail yaz.",
        "",
        "=== KAMPANYA (ürün ve imza buradan) ===",
        f"product_pitch (çözüm paragrafının TEK kaynağı):\n{camp['pitch']}",
        "",
        f"icp_description (problem paragrafı buna göre):\n{camp['icp']}",
        f"reference_clients: {camp['references'] or '(yok — referans yazma)'}",
        "",
        "Gönderen imza:",
        f"  sender_name: {camp['name']}",
        f"  sender_company: {camp['company']}",
        f"  sender_email: {camp['email'] or '(yok)'}",
        f"  sender_phone: {camp['phone'] or '(yok)'}",
        f"  website: {camp['website']}",
        "",
        "=== ALICI (lead) ===",
        f"  company_name: {prospect.get('company_name', '')}",
        f"  first_name: {prospect.get('first_name', '') or '(yok)'}",
        f"  sector: {prospect.get('sector', '')}",
        f"  location: {prospect.get('location', '') or '(yok — şehir yazma)'}",
    ]
    if prospect.get("ai_hook"):
        lines.append(f"  ai_hook: {prospect['ai_hook']}")
    if prospect.get("pain_signals"):
        lines.append(f"  pain_signals: {prospect['pain_signals']}")
    lines.extend(
        [
            "",
            "Talimat:",
            "- Problem: bu lead'in sektörü + icp_description (diş şablonu sadece ICP klinik ise)",
            "- Çözüm: product_pitch'teki TÜM önemli özellikleri doğal cümlelerle anlat; kısa reklam değil",
            "- product_pitch otel ise otel; klinik ise klinik; pitch ne diyorsa onu yaz",
            "- reference_clients doluysa kullan; alıcı güzellik/klinik ise otel adını "
            "zorla geçirme — gerekirse 'farklı sektörlerde kurumsal müşterilerimiz'",
            "- İmza: dolu olan sender_email ve sender_phone ayrı satır",
            "- body: paragraflar \\n\\n ile; sadece Türkçe; profesyonel e-posta düzeni",
        ]
    )
    return "\n".join(lines)


def write_message(
    lead: Lead,
    *,
    step: int = 0,
    campaign: Campaign | None = None,
) -> dict:
    """Return {subject, body} personalized for the lead (Turkish)."""
    system = _SYSTEM if step == 0 else _followup_system(step)
    user = _build_user_prompt(lead, campaign=campaign)
    result = chat_json(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        model=settings.groq_primary_model,
        default={"subject": "", "body": ""},
        temperature=0.52,
        max_tokens=900,
    )
    body = _polish_body(str(result.get("body", "")).strip())
    subject = str(result.get("subject", "")).strip()
    for pattern, repl in _ANGLICISM_FIXES:
        subject = re.sub(pattern, repl, subject, flags=re.IGNORECASE)
    return {"subject": subject, "body": body}
