"""Dev tool: index one source in the real Pinecone index, search it, then delete it.

Run from `backend/` after `scripts/create_index.py` (reads `backend/.env`):

    uv run python scripts/try_index.py text "some text" "a question"
    uv run python scripts/try_index.py pdf path/to/file.pdf "a question"

Uses a few embedding tokens. Works in its own namespace and removes it at the end.
"""

import asyncio
import sys
import time
import uuid

from pinecone import Pinecone
from try_extract import TYPES, build_source

from nexusmind.core.config import get_settings
from nexusmind.core.errors import AppError
from nexusmind.ingestion.chunking import chunk_content
from nexusmind.ingestion.extract import extract_source
from nexusmind.llm.embeddings import create_embedding_model, embed_texts
from nexusmind.vectorstore import VectorStore
from nexusmind.vectorstore.index import DENSE_FIELD, TEXT_FIELD

WAIT_SECONDS = 60


async def main() -> int:
    if len(sys.argv) != 4 or sys.argv[1] not in TYPES:
        print(__doc__)
        return 2
    settings = get_settings()
    question = sys.argv[3]
    namespace, source_id = f"dev-check-{uuid.uuid4()}", str(uuid.uuid4())
    pinecone = Pinecone(api_key=settings.pinecone_api_key.get_secret_value())
    store = VectorStore(pinecone, settings.pinecone_index)
    try:
        content = await extract_source(build_source(sys.argv[1], sys.argv[2]), settings)
        chunks = chunk_content(content)
        passages = create_embedding_model(settings, purpose="document")
        vectors = (await embed_texts(passages, [c.content for c in chunks], settings)).vectors
        queries = create_embedding_model(settings, purpose="query")
        query_vector = (await embed_texts(queries, [question], settings)).vectors[0]

        index = pinecone.index(settings.pinecone_index)
        dense = {"type": "dense_vector", "fields": [DENSE_FIELD], "values": query_vector}
        sparse = {"type": "sparse_embed", "fields": [TEXT_FIELD], "query": question}

        def search(*clauses: dict[str, object]) -> list[str]:
            result = index.documents.search(
                namespace=namespace,
                top_k=3,
                score_by=list(clauses),
                include_fields=["page"],
                fusion={"type": "rrf"} if len(clauses) > 1 else None,
            )
            return [f"#{m.id.split('#')[1]} ({m.score:.3f})" for m in result.matches]

        async def wait(want_results: bool) -> bool:
            deadline = time.monotonic() + WAIT_SECONDS
            while time.monotonic() < deadline:
                if bool(await asyncio.to_thread(search, dense)) == want_results:
                    return True
                await asyncio.sleep(2)
            return False

        await store.replace_source(namespace, source_id, chunks, vectors)
        print(f"saved: {len(chunks)} chunks")
        if not await wait(want_results=True):
            print(f"FAILED: chunks not searchable after {WAIT_SECONDS} s")
            return 1
        print(f"dense search:  {search(dense)}")
        print(f"sparse search: {search(sparse)}")
        print(f"hybrid search: {search(dense, sparse)}")

        await store.delete_sources(namespace, [source_id])
        if not await wait(want_results=False):
            print(f"FAILED: deleted chunks still found after {WAIT_SECONDS} s")
            return 1
        print("after delete:  no chunks found")
        return 0
    except (AppError, RuntimeError) as exc:
        print(f"FAILED: {exc}")
        return 1
    finally:
        await store.delete_workspace(namespace)
        store.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
