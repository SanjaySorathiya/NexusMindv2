"""LLM gateway: one LiteLLM Router (in-process) with fallback models.

Feature code never builds a provider class. It calls `create_chat_model`.
LiteLLM stays inside this file. To drop it later, only this file changes.

Order: `LLM_PRIMARY_MODEL`, then `LLM_FALLBACK_MODELS`. Each model gets
`LLM_MAX_RETRIES` retries and `LLM_TIMEOUT_SECONDS` before the next model runs.
"""

import logging
from collections.abc import Mapping
from typing import Any

from langchain_litellm import ChatLiteLLMRouter
from litellm.router import Router

from nexusmind.core.config import Settings

logger = logging.getLogger("nexusmind.llm")

# A model name without a prefix (for example `gpt-4o-mini`) is an OpenAI model.
_DEFAULT_PROVIDER = "openai"


def _provider(model: str) -> str:
    return model.split("/", 1)[0] if "/" in model else _DEFAULT_PROVIDER


def _api_keys(settings: Settings) -> dict[str, str]:
    """Provider name to API key. Providers with an empty key are left out."""
    keys = {
        "openai": settings.openai_api_key.get_secret_value(),
        "anthropic": settings.anthropic_api_key.get_secret_value(),
    }
    return {name: key for name, key in keys.items() if key}


def _model_chain(settings: Settings) -> list[str]:
    """Primary then fallbacks, without repeats."""
    chain: list[str] = []
    for model in [settings.llm_primary_model, *settings.llm_fallback_models]:
        if model not in chain:
            chain.append(model)
    return chain


def build_router(
    settings: Settings,
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> Router:
    """Build the Router for the configured model chain.

    `overrides` maps a model name to extra LiteLLM params (for example `api_base`
    or, in tests, `mock_response`). Models whose provider has no API key are
    skipped with a warning. Raises `RuntimeError` if no model is left.
    """
    keys = _api_keys(settings)
    overrides = overrides or {}
    model_list: list[dict[str, Any]] = []
    chain = _model_chain(settings)
    extra_models = [m for m in settings.llm_chat_models if m not in chain]
    for model in [*chain, *extra_models]:
        extra = dict(overrides.get(model, {}))
        api_key = keys.get(_provider(model))
        if api_key is None and not extra:
            logger.warning("Skipping LLM model %s: no API key for its provider", model)
            continue
        params: dict[str, Any] = {"model": model, "timeout": settings.llm_timeout_seconds}
        if api_key is not None:
            params["api_key"] = api_key
        params.update(extra)
        model_list.append({"model_name": model, "litellm_params": params})

    usable = [entry["model_name"] for entry in model_list]
    main = [model for model in chain if model in usable]
    if not main:
        raise RuntimeError("No usable LLM model: check LLM_PRIMARY_MODEL and the API keys")

    first, *rest = main
    starts = [first, *(model for model in extra_models if model in usable)]
    router: Router = Router(
        model_list=model_list,
        # Retry the same model first, then move to the next model in order.
        num_retries=settings.llm_max_retries,
        timeout=settings.llm_timeout_seconds,
        fallbacks=[{model: rest} for model in starts] if rest else [],
    )
    return router


def create_chat_model(router: Router, **kwargs: Any) -> ChatLiteLLMRouter:
    """The one way to get a chat model. Starts at `model`, or at the first model in the chain."""
    return ChatLiteLLMRouter(router=router, **kwargs)


def pick_model(router: Router, wanted: str | None) -> str:
    """The wanted model, or the default one when it is unknown or has no API key."""
    names = [str(entry["model_name"]) for entry in router.registry().all()]
    return wanted if wanted in names else names[0]
