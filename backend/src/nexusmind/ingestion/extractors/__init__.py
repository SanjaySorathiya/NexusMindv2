"""Text extractors, one per source type."""

from nexusmind.ingestion.extractors.errors import ExtractionError
from nexusmind.ingestion.extractors.pdf import PdfText, ScannedPdfError, extract_pdf
from nexusmind.ingestion.extractors.text import extract_text
from nexusmind.ingestion.extractors.website import WebsiteContent, make_scraper, scrape_website
from nexusmind.ingestion.extractors.youtube import YoutubeTranscript, fetch_transcript

__all__ = [
    "ExtractionError",
    "PdfText",
    "ScannedPdfError",
    "WebsiteContent",
    "YoutubeTranscript",
    "extract_pdf",
    "extract_text",
    "fetch_transcript",
    "make_scraper",
    "scrape_website",
]
