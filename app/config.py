"""Application settings loaded from environment / .env file."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # LLM (Groq)
    groq_api_key: str = ""
    groq_primary_model: str = "llama-3.3-70b-versatile"
    groq_fallback_model: str = "llama-3.1-8b-instant"

    # Web discovery
    firecrawl_api_key: str = ""
    tavily_api_key: str = ""
    use_firecrawl_web: bool = False
    crawl4ai_enabled: bool = False
    browser_use_enabled: bool = False

    # Structured sources
    apollo_api_key: str = ""
    hunter_api_key: str = ""
    zerobounce_api_key: str = ""
    google_maps_api_key: str = ""
    serpapi_api_key: str = ""

    # Outreach
    email_provider: str = "smartlead"
    smartlead_api_key: str = ""
    smartlead_campaign_id: str = ""
    instantly_api_key: str = ""

    # Lead qualification: minimum ICP score required to enter outreach
    min_score_to_send: float = 60.0
    # AI research: max leads per pipeline run (Groq + optional Firecrawl scrape)
    max_research_per_run: int = 40
    # Max candidates discovered per run (panel + CLI)
    discovery_run_limit: int = 100
    # Final score = icp_weight * ICP fit + signal_weight * intent_score from research
    score_icp_weight: float = 0.55
    score_signal_weight: float = 0.45
    # Days to wait with no reply before the next follow-up
    followup_delay_days: int = 3
    # Max follow-ups after the first touch
    max_followups: int = 2

    # App
    database_url: str = "sqlite:///./leadagent.db"
    require_approval: bool = True
    daily_discovery_limit: int = 100
    daily_send_limit: int = 50

    # Sender identity
    sender_name: str = ""
    sender_company: str = ""
    sender_website: str = ""
    sender_email: str = ""
    sender_phone: str = ""
    sender_address: str = ""
    product_pitch: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


def refresh_settings() -> Settings:
    """Reload .env (needed after edits; uvicorn reload does not clear this cache)."""
    get_settings.cache_clear()
    return get_settings()


settings = get_settings()
