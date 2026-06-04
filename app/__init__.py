"""B2B Lead AI Agent application package."""

import warnings

# Silence a noisy pydantic field-shadow warning emitted by firecrawl's types.
warnings.filterwarnings(
    "ignore",
    message=r'Field name "json" in .* shadows an attribute',
    category=UserWarning,
)

__version__ = "0.1.0"
