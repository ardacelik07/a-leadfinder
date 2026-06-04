"""Extract contact emails from company websites (multi-page httpx scrape)."""
from __future__ import annotations

import logging
import re

import httpx

try:
    from firecrawl import Firecrawl as _FC
except ImportError:
    _FC = None  # type: ignore

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(
    r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", re.IGNORECASE
)
_OBFUSCATED_RE = re.compile(
    r"([a-zA-Z0-9._%+\-]+)\s*(?:@|\[at\]|\(at\))\s*([a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})",
    re.IGNORECASE,
)

_JUNK_DOMAINS = {
    "example.com", "test.com", "domain.com", "yourdomain.com",
    "email.com", "mail.com", "sentry.io", "wixpress.com",
    "squarespace.com", "wordpress.com", "schemas.org", "w3.org",
}

_JUNK_LOCAL = ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon")

_JUNK_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
                    ".css", ".js", ".ico", ".pdf", ".xml", ".json"}

_CONTACT_PATHS = [
    "/iletisim", "/contact", "/contact-us", "/hakkimizda",
    "/about", "/about-us", "/team", "/bize-ulasin",
    "/iletisim.html", "/contact.html",
]


def find_email(website: str) -> str:
    emails = extract_all_emails_from_site(website)
    return emails[0] if emails else ""


def extract_all_emails_from_site(website: str, *, timeout: float = 8.0) -> list[str]:
    if not website:
        return []
    base = website.rstrip("/")
    if not base.startswith("http"):
        base = "https://" + base

    collected: list[str] = []
    for url in [base] + [base + p for p in _CONTACT_PATHS]:
        try:
            resp = httpx.get(
                url,
                timeout=timeout,
                follow_redirects=True,
                verify=False,
                headers={"User-Agent": "Mozilla/5.0 (compatible; LeadBot/1.0)"},
            )
            if resp.status_code == 200:
                collected.extend(_extract_emails_from_text(resp.text, base))
        except Exception:  # noqa: BLE001
            continue

    if not collected and _FC:
        from app.config import settings
        if settings.firecrawl_api_key:
            collected.extend(_firecrawl_emails(base))

    return _dedupe_emails(collected)


def extract_best_email_from_text(html: str, base_url: str = "") -> str:
    emails = _extract_emails_from_text(html, base_url)
    return emails[0] if emails else ""


def _firecrawl_emails(base: str) -> list[str]:
    from app.config import settings

    if not _FC or not settings.firecrawl_api_key:
        return []
    try:
        fc = _FC(api_key=settings.firecrawl_api_key)
        out: list[str] = []
        for path in _CONTACT_PATHS[:3] + [""]:
            result = fc.scrape(base + path, formats=["markdown"])
            md = getattr(result, "markdown", None) or ""
            if md:
                out.extend(_extract_emails_from_text(md, base))
        return out
    except Exception:  # noqa: BLE001
        return []


def _extract_emails_from_text(html: str, base_url: str) -> list[str]:
    domain = _domain_of(base_url)
    found = _EMAIL_RE.findall(html)
    for m in _OBFUSCATED_RE.finditer(html):
        found.append(f"{m.group(1)}@{m.group(2)}")

    cleaned: list[str] = []
    for raw in found:
        e = raw.lower().strip(".")
        if not _is_valid_email(e, domain):
            continue
        cleaned.append(e)
    return _dedupe_emails(cleaned)


def _is_valid_email(email: str, site_domain: str) -> bool:
    if "@" not in email:
        return False
    local, dom = email.rsplit("@", 1)
    if any(email.endswith(ext) for ext in _JUNK_EXTENSIONS):
        return False
    if any(j in dom for j in _JUNK_DOMAINS):
        return False
    if any(local.startswith(p) for p in _JUNK_LOCAL):
        return False
    if "." not in dom:
        return False
    return True


def _dedupe_emails(emails: list[str]) -> list[str]:
    domain = ""
    same_domain: list[str] = []
    other: list[str] = []
    seen: set[str] = set()
    for e in emails:
        if e in seen:
            continue
        seen.add(e)
        preferred = ("info@", "contact@", "hello@", "iletisim@", "destek@", "office@")
        if any(e.startswith(p) for p in preferred):
            same_domain.insert(0, e)
        else:
            other.append(e)
    return list(dict.fromkeys(same_domain + other))


def _domain_of(url: str) -> str:
    try:
        host = url.split("//")[-1].split("/")[0].lower()
        return host.lstrip("www.")
    except Exception:  # noqa: BLE001
        return ""
