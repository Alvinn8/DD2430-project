"""The one place that knows which LLM provider the backend talks to.

The provider can be changed in the .env file without touching code.
"""

from __future__ import annotations

import asyncio
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.config import settings

GOOGLE_PROVIDERS = ("google_genai", "google_vertexai")


def _provider_kwargs() -> dict[str, Any]:
    """Connection settings for the configured provider."""
    provider = settings.LLM_PROVIDER
    if provider == "google_genai":
        return {
            "vertexai": True,
            "project": settings.GCP_PROJECT_ID or None,
            "location": settings.GCP_LOCATION,
        }
    if provider == "google_vertexai":
        return {
            "project": settings.GCP_PROJECT_ID or None,
            "location": settings.GCP_LOCATION,
        }

    kwargs: dict[str, Any] = {}
    if settings.LLM_BASE_URL:
        kwargs["base_url"] = settings.LLM_BASE_URL
    if settings.LLM_API_KEY:
        kwargs["api_key"] = settings.LLM_API_KEY
    return kwargs


def get_chat_model(model: str | None = None, **overrides: Any) -> BaseChatModel:
    """Build a LangChain chat model for ``model`` (default: ``DEFAULT_MODEL``)."""
    return init_chat_model(
        model or settings.DEFAULT_MODEL,
        model_provider=settings.LLM_PROVIDER,
        **{**_provider_kwargs(), **overrides},
    )


def _list_google_models() -> list[str]:
    # LangChain has no API for listing models, so ask Google GenAI directly.
    # Only import the package here to avoid requiring it for other providers.
    import google.genai  # pylint: disable=import-outside-toplevel

    client = google.genai.Client(
        vertexai=True,
        project=settings.GCP_PROJECT_ID or None,
        location=settings.GCP_LOCATION,
    )
    excluded_model_tokens = ("embedding", "segmentation", "tts", "live", "audio")
    models: list[str] = []
    for model in client.models.list():
        if model.name is None:
            continue
        model_name = model.name.lower()
        if any(token in model_name for token in excluded_model_tokens):
            continue
        supported_actions = model.supported_actions or []
        if supported_actions and "generateContent" not in supported_actions:
            continue
        models.append(model.name)
    return models


async def list_models() -> list[str]:
    """Models the user can pick from, with ``DEFAULT_MODEL`` first.

    ``LLM_MODELS`` in the settings wins when set. Otherwise Google providers are
    asked for their catalogue, and any other provider offers only ``DEFAULT_MODEL``.
    """
    if settings.LLM_MODELS:
        models = list(settings.LLM_MODELS)
    elif settings.LLM_PROVIDER in GOOGLE_PROVIDERS:
        models = await asyncio.to_thread(_list_google_models)
    else:
        models = []

    default = settings.DEFAULT_MODEL
    # Vertex lists names like "publishers/google/models/gemini-2.5-flash".
    return [
        default,
        *(name for name in models if name.rsplit("/", 1)[-1] != default),
    ]
