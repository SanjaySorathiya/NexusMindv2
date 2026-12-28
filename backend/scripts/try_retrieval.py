"""Dev tool: ask one question about a real workspace, without the chat endpoint.

Run from `backend/` while the Docker stack is up (reads `backend/.env`):

    uv run python scripts/try_retrieval.py                              list the workspaces
    uv run python scripts/try_retrieval.py <workspace id> "a question"
    uv run python scripts/try_retrieval.py <workspace id> "a question" --no-rerank

Prints the passages with their scores, then the answer. It saves nothing. Uses a few OpenAI
and Jina tokens, not charged to the user quota.
"""

import asyncio
import sys

import httpx
from pinecone import Pinecone
from pydantic import SecretStr
from sqlalchemy import func, select

from nexusmind.core.config import get_settings
from nexusmind.core.errors import AppError
from nexusmind.db.models import Source, SourceStatus, Workspace
from nexusmind.db.session import create_engine, create_session_factory
from nexusmind.llm import build_router, create_chat_model
from nexusmind.llm.tokens import count_tokens
from nexusmind.rag.prompt import build_system_prompt
from nexusmind.rag.retrieve import create_retriever, source_overview
from nexusmind.vectorstore import VectorStore


async def main(args: list[str]) -> int:
    rerank = "--no-rerank" not in args
    args = [arg for arg in args if arg != "--no-rerank"]
    if len(args) not in (0, 2):
        print(__doc__)
        return 2
    settings = get_settings()
    if not rerank:
        settings = settings.model_copy(update={"jina_api_key": SecretStr("")})
    engine = create_engine(settings.database_url)
    sessions = create_session_factory(engine)
    vectors = VectorStore(
        Pinecone(api_key=settings.pinecone_api_key.get_secret_value()), settings.pinecone_index
    )
    try:
        async with sessions() as db, httpx.AsyncClient() as http:
            if not args:
                ready = func.count(Source.id).filter(Source.status == SourceStatus.READY)
                rows = await db.execute(
                    select(Workspace.id, Workspace.title, ready)
                    .outerjoin(Source)
                    .group_by(Workspace.id)
                )
                for workspace_id, title, count in rows:
                    print(f"{workspace_id}  {title}  ({count} READY sources)")
                return 0

            workspace_id, question = args
            retriever = create_retriever(settings, sessions=sessions, vectors=vectors, http=http)
            chunks = await retriever.retrieve(workspace_id, question)
            for number, chunk in enumerate(chunks, start=1):
                page = f", page {chunk.page}" if chunk.page else ""
                start = " ".join(chunk.text[:90].split())
                print(f"[{number}] {chunk.score:.3f}  {chunk.source_title}{page}: {start}")
            overview = [] if chunks else await source_overview(db, workspace_id)
            if not chunks:
                print(f"no passages, using the overview of {len(overview)} sources")

            prompt = build_system_prompt(chunks=chunks, overview=overview)
            print(f"system prompt: {count_tokens(prompt)} tokens")
            model = create_chat_model(build_router(settings))
            answer = await model.ainvoke([("system", prompt), ("user", question)])
            print(f"\n{answer.content}")
            return 0
    except (AppError, RuntimeError) as exc:
        print(f"FAILED: {exc}")
        return 1
    finally:
        vectors.close()
        await engine.dispose()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(asyncio.run(main(sys.argv[1:])))
