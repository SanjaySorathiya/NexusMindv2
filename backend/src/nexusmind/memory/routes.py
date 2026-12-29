"""Memory routes. Every route needs a signed-in user. Paths match the old Express server.

Without `MEM0_API_KEY` memory is off: lists are empty, ids are not found, create gives 503.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from nexusmind.auth.deps import CurrentUser, require_auth
from nexusmind.core.errors import AppError, NotFoundError
from nexusmind.memory.client import MemoryStore
from nexusmind.memory.schemas import MemoryCreate, MemoryOut, MemoryUpdate, SearchText

router = APIRouter(prefix="/api/memories", tags=["memories"], dependencies=require_auth)

_NOT_FOUND = "Memory not found"


def _get_store(request: Request) -> MemoryStore | None:
    store: MemoryStore | None = request.app.state.resources.memory
    return store


Store = Annotated[MemoryStore | None, Depends(_get_store)]


@router.get("", response_model=list[MemoryOut])
async def list_memories(user: CurrentUser, store: Store) -> list[MemoryOut]:
    rows = await store.list_all(user.id) if store else []
    return [MemoryOut.model_validate(row) for row in rows]


@router.get("/search", response_model=list[MemoryOut])
async def search_memories(q: SearchText, user: CurrentUser, store: Store) -> list[MemoryOut]:
    rows = await store.search(user.id, q) if store else []
    return [MemoryOut.model_validate(row) for row in rows]


@router.post("", status_code=status.HTTP_201_CREATED, response_model=MemoryOut)
async def create_memory(body: MemoryCreate, user: CurrentUser, store: Store) -> MemoryOut:
    if store is None:
        raise AppError("Memory is not configured", status_code=503)
    metadata = {**(body.metadata or {}), "source": "manual"}
    return MemoryOut.model_validate(await store.create(user.id, body.memory, metadata))


@router.get("/{memory_id}", response_model=MemoryOut)
async def get_memory(memory_id: str, user: CurrentUser, store: Store) -> MemoryOut:
    memory = await store.get(user.id, memory_id) if store else None
    if memory is None:
        raise NotFoundError(_NOT_FOUND)
    return MemoryOut.model_validate(memory)


@router.patch("/{memory_id}", response_model=MemoryOut)
async def update_memory(
    memory_id: str, body: MemoryUpdate, user: CurrentUser, store: Store
) -> MemoryOut:
    memory = await store.update(user.id, memory_id, body.memory) if store else None
    if memory is None:
        raise NotFoundError(_NOT_FOUND)
    return MemoryOut.model_validate(memory)


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(memory_id: str, user: CurrentUser, store: Store) -> Response:
    if store is None or not await store.delete(user.id, memory_id):
        raise NotFoundError(_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
