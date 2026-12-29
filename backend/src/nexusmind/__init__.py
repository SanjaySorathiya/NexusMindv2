"""NexusMind backend package."""

import os

# In DEV mode, importing litellm loads `.env` into `os.environ`. Our settings class
# reads `.env` itself, so switch that off. Set here, because this file runs
# before any module of the package can import litellm.
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
# Use the model price list bundled with the pinned release. Without this, litellm
# downloads it from GitHub at startup (slow, and an outside dependency).
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
# NeMo Guardrails sends usage data to NVIDIA by default.
os.environ["NEMO_GUARDRAILS_NO_USAGE_STATS"] = "1"
