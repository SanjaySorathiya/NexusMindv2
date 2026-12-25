"""Website text with the Firecrawl Python SDK (scrape to markdown)."""

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from firecrawl import AsyncFirecrawl
from firecrawl.v2.utils.error_handler import (
    BadRequestError,
    DNSResolutionError,
    PaymentRequiredError,
    TLSError,
    UnauthorizedError,
    WebsiteNotSupportedError,
)

from nexusmind.ingestion.extractors.errors import ExtractionError, TemporaryExtractionError
from nexusmind.ingestion.extractors.pdf import clean_text

logger = logging.getLogger("nexusmind.ingestion.website")

# Firecrawl's own page timeout, in milliseconds.
SCRAPE_TIMEOUT_MS = 60_000

# The same request fails again, so the worker does not retry these.
_PERMANENT_ERRORS = (
    BadRequestError,
    DNSResolutionError,
    PaymentRequiredError,
    TLSError,
    UnauthorizedError,
    WebsiteNotSupportedError,
)


class Scraper(Protocol):
    async def scrape(self, url: str, **options: Any) -> Any: ...


@dataclass(frozen=True)
class WebsiteContent:
    markdown: str
    title: str | None
    source_url: str


def make_scraper(api_key: str) -> Scraper:
    """Firecrawl client. Raises `ExtractionError` when no key is configured."""
    if not api_key:
        raise ExtractionError("Firecrawl is not configured on the server")
    scraper: Scraper = AsyncFirecrawl(api_key=api_key)
    return scraper


async def scrape_website(scraper: Scraper, url: str) -> WebsiteContent:
    """Scrape one page. Raises `ExtractionError` with a user-safe message on any failure."""
    try:
        doc = await scraper.scrape(
            url, formats=["markdown"], only_main_content=True, timeout=SCRAPE_TIMEOUT_MS
        )
    except Exception as exc:
        # Log the real reason (blocked site, timeout, credits); show a plain message.
        logger.warning("Firecrawl scrape failed for %s: %s", url, exc)
        error = ExtractionError if isinstance(exc, _PERMANENT_ERRORS) else TemporaryExtractionError
        raise error("Could not fetch this website. Please try again later.") from exc

    markdown = clean_text(getattr(doc, "markdown", None) or "").strip()
    if not markdown:
        raise ExtractionError("Could not extract content from this URL")

    metadata = getattr(doc, "metadata", None)
    title = (getattr(metadata, "title", None) or "").strip() or None
    source_url = getattr(metadata, "source_url", None) or url
    return WebsiteContent(markdown=markdown, title=title, source_url=source_url)
