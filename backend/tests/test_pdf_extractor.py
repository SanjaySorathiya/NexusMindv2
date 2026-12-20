"""PDF extraction with pypdf: pages, scanned files, broken and protected files."""

import io

import pytest
from pypdf import PdfWriter

from nexusmind.core.errors import BadRequestError
from nexusmind.ingestion.extractors import ScannedPdfError, extract_pdf
from pdf_helpers import blank_pdf, text_pdf


def test_extracts_text_per_page() -> None:
    result = extract_pdf(text_pdf("Route 53 is DNS.", "Alias records work at the apex."))
    assert result.page_count == 2
    assert result.pages == ["Route 53 is DNS.", "Alias records work at the apex."]
    assert result.text == "Route 53 is DNS.\n\nAlias records work at the apex."


def test_empty_pages_are_kept_but_not_joined() -> None:
    result = extract_pdf(text_pdf("first", "", "third"))
    assert result.pages == ["first", "", "third"]
    assert result.text == "first\n\nthird"


def test_scanned_pdf_is_refused() -> None:
    with pytest.raises(ScannedPdfError) as info:
        extract_pdf(blank_pdf(2))
    assert info.value.status_code == 400
    assert info.value.message == "Scanned PDF not supported, please try with Normal text PDF"


def test_broken_file_is_refused() -> None:
    with pytest.raises(BadRequestError) as info:
        extract_pdf(b"%PDF-1.4 this is not really a pdf")
    assert info.value.message == "Could not read this PDF file"


def test_password_protected_pdf_is_refused() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt(user_password="secret", owner_password="owner")  # noqa: S106
    out = io.BytesIO()
    writer.write(out)
    with pytest.raises(BadRequestError) as info:
        extract_pdf(out.getvalue())
    assert info.value.message == "Password-protected PDFs are not supported"


def test_nul_characters_are_removed() -> None:
    result = extract_pdf(text_pdf("a\x00b"))
    assert "\x00" not in result.text
