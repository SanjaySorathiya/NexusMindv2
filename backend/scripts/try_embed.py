"""Dev tool: extract, chunk and embed one source with the real services.

Run from `backend/` (reads `backend/.env`):

    uv run python scripts/try_embed.py text "some text"
    uv run python scripts/try_embed.py pdf path/to/file.pdf
    uv run python scripts/try_embed.py youtube "https://www.youtube.com/watch?v=<id>"
    uv run python scripts/try_embed.py website "https://example.com"

Uses a few embedding tokens (website: also one Firecrawl credit). Nothing is saved.
"""

import asyncio
import sys

from try_extract import TYPES, build_source

from nexusmind.core.config import get_settings
from nexusmind.core.errors import AppError
from nexusmind.ingestion.chunking import chunk_content
from nexusmind.ingestion.extract import extract_source
from nexusmind.llm.embeddings import create_embedding_model, embed_texts


async def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in TYPES:
        print(__doc__)
        return 2
    settings = get_settings()
    try:
        content = await extract_source(build_source(sys.argv[1], sys.argv[2]), settings)
        chunks = chunk_content(content)
        model = create_embedding_model(settings, purpose="document")
        result = await embed_texts(model, [c.content for c in chunks], settings)
    except (AppError, RuntimeError) as exc:
        print(f"FAILED: {exc}")
        return 1
    print(f"chunks: {len(chunks)}")
    for chunk in chunks[:10]:
        preview = chunk.content[:60].replace("\n", " ")
        page = f"page {chunk.page}" if chunk.page else "no page"
        print(f"  #{chunk.index} {chunk.token_count} tokens, {page}: {preview}")
    if len(chunks) > 10:
        print(f"  ... {len(chunks) - 10} more")
    print(f"vectors: {len(result.vectors)}, size {len(result.vectors[0])}")
    print(f"metadata: {result.metadata}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
