"""OpenAI moderation: harmful content such as violence or self-harm. Free, no quota tokens."""

import logging

import httpx

logger = logging.getLogger("nexusmind.safety.moderation")

MODERATION_URL = "https://api.openai.com/v1/moderations"
MODEL = "omni-moderation-latest"


class Moderator:
    def __init__(self, http: httpx.AsyncClient, *, api_key: str, timeout: float) -> None:
        self._http = http
        self._api_key = api_key
        self._timeout = timeout

    async def flagged_categories(self, text: str) -> list[str]:
        """Empty if the text is fine.

        Also empty when the service fails (decision 2026-12-29): the prompt-injection guard
        still runs, and an OpenAI outage must not stop a chat that uses the fallback model.
        """
        if not text.strip():
            return []
        try:
            response = await self._http.post(
                MODERATION_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": MODEL, "input": text},
                timeout=self._timeout,
            )
            response.raise_for_status()
            result = response.json()["results"][0]
            if not result["flagged"]:
                return []
            return [name for name, flagged in result["categories"].items() if flagged] or ["other"]
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            ValueError,
        ) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else ""
            logger.warning("Moderation skipped: %s %s", type(exc).__name__, status)
            return []
