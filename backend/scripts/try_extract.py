"""Dev tool: run one extractor against the real service and print a short result.

Run from `backend/` (reads `backend/.env`):

    uv run python scripts/try_extract.py youtube "https://www.youtube.com/watch?v=<id>"
    uv run python scripts/try_extract.py website "https://example.com"
    uv run python scripts/try_extract.py pdf path/to/file.pdf
    uv run python scripts/try_extract.py text "some text"

Website uses one Firecrawl credit. Nothing is saved to the database.
"""

import asyncio
import sys
from pathlib import Path

from nexusmind.core.config import get_settings
from nexusmind.db.models import Source, SourceType
from nexusmind.ingestion.extract import extract_source
from nexusmind.ingestion.extractors import ExtractionError, extract_pdf
from nexusmind.sources.schemas import youtube_video_id

TYPES = {"youtube", "website", "pdf", "text", "markdown"}


def build_source(kind: str, value: str) -> Source:
    if kind == "youtube":
        return Source(
            type=SourceType.YOUTUBE,
            title="try",
            url=value,
            meta={"videoId": youtube_video_id(value)},
        )
    if kind == "website":
        return Source(type=SourceType.WEBSITE, title=value, url=value, meta={"autoTitle": True})
    if kind == "pdf":
        pdf = extract_pdf(Path(value).read_bytes())
        return Source(type=SourceType.PDF, title="try", content=pdf.text, meta={"pages": pdf.pages})
    return Source(type=SourceType(kind.upper()), title="try", content=value)


async def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in TYPES:
        print(__doc__)
        return 2
    kind, value = sys.argv[1], sys.argv[2]
    try:
        result = await extract_source(build_source(kind, value), get_settings())
    except ExtractionError as exc:
        print(f"FAILED: {exc.message}")
        return 1
    print(f"chars: {len(result.text)}")
    print(f"pages: {len(result.pages) if result.pages is not None else '-'}")
    print(f"title: {result.title or '-'}")
    print(f"metadata: {result.metadata or '-'}")
    print("preview:", result.text[:300].replace("\n", " "))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
