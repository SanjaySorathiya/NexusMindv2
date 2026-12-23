"""Text and Markdown sources: the text comes from the create request."""

from nexusmind.ingestion.extractors.errors import ExtractionError
from nexusmind.ingestion.extractors.pdf import clean_text


def extract_text(content: str | None) -> str:
    """Return the stored content, cleaned. Raises `ExtractionError` when it is empty."""
    text = clean_text(content or "").strip()
    if not text:
        raise ExtractionError("This source has no content")
    return text
