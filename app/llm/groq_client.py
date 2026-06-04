"""Groq LLM client with model fallback, retry/backoff and JSON helpers.

Groq's speed makes it easy to hit per-minute rate limits, so every call is
wrapped with exponential backoff and falls back from the primary (quality)
model to the fast/cheap instant model on 429/5xx errors.

Free tier limit: 30 RPM. We enforce a minimum inter-call delay so we never
hit 429 in the first place, which is faster than retrying after the fact.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from groq import APIStatusError, Groq, RateLimitError
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings

logger = logging.getLogger(__name__)

_client: Groq | None = None

# Minimum seconds between Groq API calls (free tier = 30 RPM → 2s/call).
# Set to 0 to disable if you have a paid plan with higher limits.
_MIN_INTERVAL: float = 2.1
_last_call_lock = threading.Lock()
_last_call_time: float = 0.0


def _rate_limit_wait() -> None:
    global _last_call_time
    with _last_call_lock:
        now = time.monotonic()
        wait = _MIN_INTERVAL - (now - _last_call_time)
        if wait > 0:
            time.sleep(wait)
        _last_call_time = time.monotonic()


def _get_client() -> Groq:
    global _client
    if _client is None:
        if not settings.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not set. Fill it in your .env file.")
        _client = Groq(api_key=settings.groq_api_key)
    return _client


def _is_tpd_exhausted_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return ("tokens per day" in msg) or ("tpd" in msg and "rate limit" in msg)


def _should_retry(exc: Exception) -> bool:
    if not isinstance(exc, (RateLimitError, APIStatusError)):
        return False
    # Daily token cap errors do not recover quickly; fail fast instead of waiting minutes.
    return not _is_tpd_exhausted_error(exc)


@retry(
    retry=retry_if_exception(_should_retry),
    wait=wait_exponential(multiplier=1, min=4, max=60),
    stop=stop_after_attempt(5),
    reraise=True,
)
def _create_completion(model: str, messages: list[dict], **kwargs: Any):
    _rate_limit_wait()
    return _get_client().chat.completions.create(
        model=model, messages=messages, **kwargs
    )


def chat(
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float = 0.4,
    max_tokens: int = 1024,
    json_mode: bool = False,
) -> str:
    """Run a chat completion. Tries primary model, falls back to instant model.

    Returns the assistant message content as a string.
    """
    primary = model or settings.groq_primary_model
    fallback = settings.groq_fallback_model
    kwargs: dict[str, Any] = {"temperature": temperature, "max_tokens": max_tokens}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    for candidate in (primary, fallback):
        try:
            resp = _create_completion(candidate, messages, **kwargs)
            return resp.choices[0].message.content or ""
        except (RateLimitError, APIStatusError) as exc:
            if _is_tpd_exhausted_error(exc):
                logger.warning("Groq daily token quota exhausted for model %s", candidate)
            logger.warning("Groq model %s failed (%s), trying fallback", candidate, exc)
            continue
    raise RuntimeError("Groq unavailable: both primary and fallback models failed.")


def chat_json(
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    default: Any = None,
) -> Any:
    """Chat completion that returns parsed JSON. Returns `default` on parse error."""
    raw = chat(
        messages,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=True,
    )
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.error("Failed to parse JSON from Groq response: %s", raw[:500])
        return default
