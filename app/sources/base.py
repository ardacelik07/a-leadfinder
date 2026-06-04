"""Shared schema for lead candidates returned by every source adapter."""
from __future__ import annotations

from pydantic import BaseModel, Field


class LeadCandidate(BaseModel):
    """Normalized lead produced by any discovery source.

    Every adapter (Firecrawl web agent, Apollo, Maps, Hunter) maps its raw
    response into this shape so the rest of the pipeline stays source-agnostic.
    """

    company_name: str = ""
    website: str = ""
    contact_name: str = ""
    title: str = ""
    email: str = ""
    linkedin_url: str = ""
    industry: str = ""
    location: str = ""
    source: str = ""
    # Free-form context gathered during discovery (snippets, descriptions...).
    research: dict = Field(default_factory=dict)

    def dedupe_key(self) -> str:
        """Key used to merge duplicates across sources."""
        if self.email:
            return self.email.strip().lower()
        if self.website:
            return self.website.strip().lower().rstrip("/")
        return f"{self.company_name.strip().lower()}|{self.contact_name.strip().lower()}"

    def domain_key(self) -> str:
        """Registrable domain for cross-source dedupe (maps vs tavily)."""
        site = (self.website or "").strip().lower()
        for p in ("https://", "http://", "www."):
            if site.startswith(p):
                site = site[len(p) :]
        host = site.split("/")[0].split("?")[0]
        if host.startswith("instagram.com") or not host:
            return self.dedupe_key()
        parts = host.split(".")
        if len(parts) >= 2:
            return ".".join(parts[-2:])
        return host
