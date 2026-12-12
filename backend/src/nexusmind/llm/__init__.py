"""LLM gateway. Every feature gets its chat model from here."""

import os

# In DEV mode, importing litellm loads `.env` into `os.environ`. Our settings class
# reads `.env` itself, so switch that off. This must run before litellm is imported.
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
# Use the model price list bundled with the pinned release. Without this, litellm
# downloads it from GitHub at startup (slow, and an outside dependency).
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

from nexusmind.llm.gateway import build_router, create_chat_model  # noqa: E402

__all__ = ["build_router", "create_chat_model"]
