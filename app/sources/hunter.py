"""Hunter.io adapter - find and verify email addresses for a domain."""
from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_BASE = "https://api.hunter.io/v2"


def _domain_from_website(website: str) -> str:
    site = website.strip().lower()
    for prefix in ("https://", "http://", "www."):
        if site.startswith(prefix):
            site = site[len(prefix) :]
    return site.split("/")[0].lstrip("www.")


def find_email(website: str, *, full_name: str = "") -> dict:
    """Find the most likely email for a person at a company domain.

    Returns {email, score, verified} or {} if nothing found / no key.
    """
    if not settings.hunter_api_key or not website:
        return {}

    domain = _domain_from_website(website)
    params: dict = {"domain": domain, "api_key": settings.hunter_api_key}
    if full_name:
        parts = full_name.split()
        if len(parts) >= 2:
            params["first_name"] = parts[0]
            params["last_name"] = parts[-1]

    endpoint = "email-finder" if full_name else "domain-search"
    try:
        resp = httpx.get(f"{_BASE}/{endpoint}", params=params, timeout=30)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Hunter %s failed for %s: %s", endpoint, domain, exc)
        return {}

    data = resp.json().get("data", {})
    if endpoint == "email-finder":
        email = data.get("email", "")
        return {"email": email, "score": data.get("score", 0)} if email else {}

    emails = data.get("emails", [])
    if emails:
        top = emails[0]
        return {"email": top.get("value", ""), "score": top.get("confidence", 0)}
    return {}


def verify_email(email: str) -> bool:
    """Verify an email's deliverability via Hunter."""
    if not settings.hunter_api_key or not email:
        return False
    try:
        resp = httpx.get(
            f"{_BASE}/email-verifier",
            params={"email": email, "api_key": settings.hunter_api_key},
            timeout=30,
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Hunter verify failed for %s: %s", email, exc)
        return False

    status = resp.json().get("data", {}).get("status", "")
    return status in {"valid", "accept_all"}
