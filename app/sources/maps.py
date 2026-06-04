"""Google Maps Places adapter - great for discovering local B2B businesses."""
from __future__ import annotations

import logging
import time

import httpx

from app.config import settings
from app.sources.base import LeadCandidate

logger = logging.getLogger(__name__)

_TEXT_SEARCH = "https://maps.googleapis.com/maps/api/place/textsearch/json"
_DETAILS = "https://maps.googleapis.com/maps/api/place/details/json"


def search_businesses(query: str, *, limit: int = 20) -> list[LeadCandidate]:
    """Text search for businesses, e.g. 'dental clinics in Istanbul'."""
    if not settings.google_maps_api_key:
        logger.info("GOOGLE_MAPS_API_KEY not set, skipping Maps source.")
        return []
    out: list[LeadCandidate] = []
    page_token = ""

    while len(out) < limit:
        params = {"key": settings.google_maps_api_key}
        if page_token:
            # next_page_token becomes valid a short time after first response
            time.sleep(2.0)
            params["pagetoken"] = page_token
        else:
            params["query"] = query

        try:
            resp = httpx.get(_TEXT_SEARCH, params=params, timeout=30)
            resp.raise_for_status()
            payload = resp.json()
        except httpx.HTTPError as exc:
            logger.warning("Maps text search failed: %s", exc)
            break

        results = payload.get("results", []) or []
        if not results:
            break

        for idx, place in enumerate(results):
            # Details API is 1 call per place; cap to keep discovery fast.
            details = (
                _place_details(place.get("place_id", ""))
                if idx < 5
                else {}
            )
            out.append(
                LeadCandidate(
                    company_name=place.get("name", ""),
                    website=details.get("website", ""),
                    location=place.get("formatted_address", ""),
                    industry=", ".join(place.get("types", [])[:3]),
                    source="google_maps",
                    research={
                        "rating": place.get("rating"),
                        "user_ratings_total": place.get("user_ratings_total"),
                        "phone": details.get("phone", ""),
                        "query": query,
                    },
                )
            )
            if len(out) >= limit:
                break

        page_token = payload.get("next_page_token", "")
        if not page_token:
            break

    return out[:limit]


def _place_details(place_id: str) -> dict:
    """Fetch website + phone for a place in one API call."""
    if not place_id:
        return {}
    try:
        resp = httpx.get(
            _DETAILS,
            params={
                "place_id": place_id,
                "fields": "website,formatted_phone_number",
                "key": settings.google_maps_api_key,
            },
            timeout=20,
        )
        resp.raise_for_status()
        result = resp.json().get("result", {})
        return {
            "website": result.get("website", ""),
            "phone": result.get("formatted_phone_number", ""),
        }
    except httpx.HTTPError:
        return {}
