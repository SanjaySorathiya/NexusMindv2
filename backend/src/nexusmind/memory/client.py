"""Mem0 client over httpx.

The official SDK is not used: it sends usage data with the account email to PostHog by default,
blocks at startup, and installs packages this app does not need.
Response shapes were checked against the live API on 2026-12-29.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx

from nexusmind.core.errors import AppError

logger = logging.getLogger("nexusmind.memory")

MEM0_URL = "https://api.mem0.ai"
LIST_LIMIT = 100
SEARCH_LIMIT = 8
SEARCH_THRESHOLD = 0.1
MAX_QUERY_CHARS = 4000
CHAT_CANDIDATES = 16  # more than needed, because the workspace rule drops some
CHAT_TIMEOUT_SECONDS = 3.0  # the user is waiting for the answer


class MemoryServiceError(AppError):
    """Mem0 failed. The message is safe to show. Trying again can help."""

    status_code = 502
    default_message = "The memory service is not available. Please retry."


@dataclass(frozen=True)
class Memory:
    id: str
    memory: str
    created_at: str
    updated_at: str
    metadata: dict[str, Any] | None
    categories: list[str]

    @property
    def source(self) -> str:
        """`manual` if the user wrote it, `learned` if it was taken from a chat."""
        return "manual" if (self.metadata or {}).get("source") == "manual" else "learned"


def _to_memory(record: dict[str, Any]) -> Memory:
    return Memory(
        id=record["id"],
        memory=record["memory"],
        created_at=record["created_at"],
        updated_at=record["updated_at"],
        metadata=record.get("metadata"),
        categories=record.get("categories") or [],
    )


def _allowed_in(memory: Memory, workspace_id: str) -> bool:
    tag = (memory.metadata or {}).get("workspaceId")
    return tag == workspace_id if tag else memory.source == "manual"


def _is_uuid(value: str) -> bool:
    try:
        return str(UUID(value)) == value.lower()
    except ValueError:
        return False


class MemoryStore:
    """Every method takes the user id, so one user never reaches another user's memory."""

    def __init__(self, http: httpx.AsyncClient, *, api_key: str, timeout: float) -> None:
        self._http = http
        self._api_key = api_key
        self._timeout = timeout

    async def list_all(self, user_id: str) -> list[Memory]:
        """The newest 100."""
        body = await self._call(
            "list",
            "POST",
            "/v3/memories/",
            params={"page": 1, "page_size": LIST_LIMIT},
            json={"filters": {"user_id": user_id}},
        )
        return self._records("list", body, user_id)

    async def search(self, user_id: str, query: str, *, limit: int = SEARCH_LIMIT) -> list[Memory]:
        """Best match first."""
        body = await self._call(
            "search",
            "POST",
            "/v3/memories/search/",
            json={
                "query": query[:MAX_QUERY_CHARS],
                "filters": {"user_id": user_id},
                "top_k": limit,
                "threshold": SEARCH_THRESHOLD,
            },
        )
        return self._records("search", body, user_id)

    async def for_chat(self, user_id: str, workspace_id: str, question: str) -> list[str]:
        """Memory texts for the system prompt. Best effort: on a failure the chat goes on without.

        Learned memories can hold facts from a workspace's sources, so only those of this
        workspace count. The user's own notes count everywhere.
        """
        if not question.strip():
            return []
        try:
            async with asyncio.timeout(CHAT_TIMEOUT_SECONDS):
                found = await self.search(user_id, question, limit=CHAT_CANDIDATES)
        except MemoryServiceError:  # already logged
            return []
        except TimeoutError:
            logger.warning("Mem0 search took too long, the chat continues without memory")
            return []
        allowed = [m.memory for m in found if _allowed_in(m, workspace_id)]
        return allowed[:SEARCH_LIMIT]

    async def learn(
        self,
        user_id: str,
        *,
        workspace_id: str,
        conversation_id: str,
        question: str,
        answer: str,
    ) -> None:
        """Let Mem0 find lasting facts in one chat turn (it does so in the background).

        Best effort. Always tagged with the workspace, see `for_chat`.
        """
        with contextlib.suppress(MemoryServiceError):  # already logged
            await self._call(
                "learn",
                "POST",
                "/v3/memories/add/",
                json={
                    "messages": [
                        {"role": "user", "content": question},
                        {"role": "assistant", "content": answer},
                    ],
                    "user_id": user_id,
                    "infer": True,
                    "metadata": {
                        "source": "learned",
                        "workspaceId": workspace_id,
                        "conversationId": conversation_id,
                    },
                },
            )

    async def get(self, user_id: str, memory_id: str) -> Memory | None:
        """None if it does not exist or belongs to another user."""
        if not _is_uuid(memory_id):  # Mem0 ids are UUIDs. This also keeps odd ids out of the URL.
            return None
        body = await self._call("get", "GET", f"/v1/memories/{memory_id}/", missing_ok=True)
        if body is None or (isinstance(body, dict) and body.get("user_id") != user_id):
            return None
        return self._record("get", body)

    async def create(self, user_id: str, text: str, metadata: dict[str, Any]) -> Memory:
        """Save the text as it is (`infer=False`), without a model rewriting it."""
        body = await self._call(
            "create",
            "POST",
            "/v3/memories/add/",
            json={
                "messages": [{"role": "user", "content": text}],
                "user_id": user_id,
                "infer": False,
                "metadata": metadata,
            },
        )
        # Built here, not read back: if a second call failed, the user would retry and save twice.
        now = datetime.now(UTC).isoformat()
        try:
            memory_id = body["results"][0]["id"]
        except (KeyError, IndexError, TypeError) as exc:
            raise self._bad_response("create", exc) from exc
        return Memory(memory_id, text, now, now, metadata, [])

    async def update(self, user_id: str, memory_id: str, text: str) -> Memory | None:
        """None if it does not exist or belongs to another user."""
        if await self.get(user_id, memory_id) is None:
            return None
        body = await self._call(
            "update", "PUT", f"/v1/memories/{memory_id}/", json={"text": text}, missing_ok=True
        )
        return None if body is None else self._record("update", body)

    async def delete(self, user_id: str, memory_id: str) -> bool:
        """False if it does not exist or belongs to another user."""
        if await self.get(user_id, memory_id) is None:
            return False
        path = f"/v1/memories/{memory_id}/"
        return await self._call("delete", "DELETE", path, missing_ok=True) is not None

    def _records(self, action: str, body: Any, user_id: str) -> list[Memory]:
        try:
            return [_to_memory(r) for r in body["results"] if r["user_id"] == user_id]
        except (KeyError, TypeError) as exc:
            raise self._bad_response(action, exc) from exc

    def _record(self, action: str, body: Any) -> Memory:
        try:
            return _to_memory(body)
        except (KeyError, TypeError) as exc:
            raise self._bad_response(action, exc) from exc

    def _bad_response(self, action: str, exc: Exception) -> MemoryServiceError:
        logger.warning("Mem0 %s: unexpected response (%s)", action, type(exc).__name__)
        return MemoryServiceError()

    async def _call(
        self,
        action: str,
        method: str,
        path: str,
        *,
        missing_ok: bool = False,
        **kwargs: Any,
    ) -> Any:
        """The JSON body, or None for a 404 when `missing_ok` is set."""
        try:
            response = await self._http.request(
                method,
                MEM0_URL + path,
                headers={"Authorization": f"Token {self._api_key}"},
                timeout=self._timeout,
                **kwargs,
            )
            if missing_ok and response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            # Type and status only: the body can repeat the memory text.
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else ""
            logger.warning("Mem0 %s failed: %s %s", action, type(exc).__name__, status)
            raise MemoryServiceError() from exc
