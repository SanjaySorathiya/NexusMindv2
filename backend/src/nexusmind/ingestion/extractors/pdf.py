"""PDF text extraction with pypdf, page by page (replaces `unpdf` in the old server)."""

import io
import logging
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from nexusmind.core.errors import BadRequestError

logger = logging.getLogger("nexusmind.ingestion.pdf")


class ScannedPdfError(BadRequestError):
    """No text layer: the PDF is made of images. OCR is not supported."""

    default_message = "Scanned PDF not supported, please try with Normal text PDF"


@dataclass(frozen=True)
class PdfText:
    pages: list[str]
    page_count: int

    @property
    def text(self) -> str:
        """Non-empty pages joined by a blank line (same as the old server)."""
        return "\n\n".join(page for page in self.pages if page)


def clean_text(value: str) -> str:
    """Remove NUL characters. Postgres text columns reject them."""
    return value.replace("\x00", "")


def extract_pdf(data: bytes) -> PdfText:
    """Extract the text of every page. Blocking: call it in a thread.

    Raises `ScannedPdfError` when no page has text, and `BadRequestError` for an
    unreadable or password-protected file.
    """
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise BadRequestError("Password-protected PDFs are not supported")
        pages = [clean_text(page.extract_text() or "").strip() for page in reader.pages]
    except BadRequestError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError) as exc:
        logger.warning("PDF could not be read: %s", exc)
        raise BadRequestError("Could not read this PDF file") from exc

    result = PdfText(pages=pages, page_count=len(pages))
    if not result.text:
        raise ScannedPdfError()
    return result
