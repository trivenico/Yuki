"""Bounded, page-aware text extraction for owner-approved documents.

PDF parsing is optional: install requirements-documents.txt to enable it.
This module never performs OCR and never silently drops pages or text.
"""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Iterable


MAX_DOCUMENT_BYTES = 50_000_000
MAX_PDF_PAGES = 500
MAX_PAGE_TEXT_CHARS = 50_000
MAX_DOCUMENT_TEXT_CHARS = 1_500_000
DEFAULT_CHUNK_CHARS = 3_000
MAX_DOCUMENT_CHUNKS = 600


class DocumentExtractionError(ValueError):
    """A document cannot be extracted within the declared safety limits."""


@dataclass(frozen=True)
class DocumentPage:
    page_number: int
    text: str


@dataclass(frozen=True)
class DocumentChunk:
    text: str
    page_start: int
    page_end: int
    chunk_index: int


@dataclass(frozen=True)
class ExtractedDocument:
    pages: tuple[DocumentPage, ...]
    text_chars: int
    page_count: int
    pages_without_text: tuple[int, ...] = ()


def _validate_limits(*, max_bytes: int, max_pages: int, max_chars: int) -> None:
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_DOCUMENT_BYTES:
        raise ValueError("max_bytes must be between 1 and 50000000.")
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_PDF_PAGES:
        raise ValueError("max_pages must be between 1 and 500.")
    if type(max_chars) is not int or not 1 <= max_chars <= MAX_DOCUMENT_TEXT_CHARS:
        raise ValueError("max_chars must be between 1 and 1500000.")


def extract_document_bytes(
    raw: bytes,
    *,
    suffix: str,
    max_bytes: int = MAX_DOCUMENT_BYTES,
    max_pages: int = MAX_PDF_PAGES,
    max_chars: int = MAX_DOCUMENT_TEXT_CHARS,
) -> ExtractedDocument:
    """Extract UTF-8 text or text-layer PDF pages with strict all-or-nothing bounds."""
    _validate_limits(max_bytes=max_bytes, max_pages=max_pages, max_chars=max_chars)
    if not isinstance(raw, bytes):
        raise TypeError("raw document content must be bytes.")
    if len(raw) > max_bytes:
        raise DocumentExtractionError("Document exceeds the configured byte limit; nothing was indexed.")
    normalized_suffix = suffix.lower() if isinstance(suffix, str) else ""
    if normalized_suffix in {".txt", ".md", ".rst", ".py", ".json", ".yaml", ".yml"}:
        text = raw.decode("utf-8", errors="strict").strip()
        if not text:
            raise DocumentExtractionError("Document contains no extractable text.")
        if len(text) > max_chars:
            raise DocumentExtractionError("Document exceeds the extracted-text limit; nothing was indexed.")
        return ExtractedDocument((DocumentPage(1, text),), len(text), 1)
    if normalized_suffix != ".pdf":
        raise DocumentExtractionError("Unsupported document type.")

    if not raw.startswith(b"%PDF-"):
        raise DocumentExtractionError("File does not have a valid PDF header.")
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentExtractionError(
            "PDF extraction is unavailable. Install the optional requirements-documents.txt dependencies."
        ) from exc
    try:
        reader = PdfReader(BytesIO(raw), strict=True)
        if reader.is_encrypted:
            raise DocumentExtractionError("Encrypted PDFs are not supported; no content was indexed.")
        page_count = len(reader.pages)
        if page_count < 1:
            raise DocumentExtractionError("PDF contains no pages.")
        if page_count > max_pages:
            raise DocumentExtractionError(
                f"PDF has {page_count} pages; the configured limit is {max_pages}. Nothing was indexed."
            )
        pages: list[DocumentPage] = []
        pages_without_text: list[int] = []
        total_chars = 0
        for number, page in enumerate(reader.pages, start=1):
            extracted = page.extract_text()
            page_text = (extracted or "").replace("\x00", "").strip()
            if len(page_text) > MAX_PAGE_TEXT_CHARS:
                raise DocumentExtractionError(
                    f"PDF page {number} exceeds the per-page text limit; nothing was indexed."
                )
            if not page_text:
                pages_without_text.append(number)
            total_chars += len(page_text)
            if total_chars > max_chars:
                raise DocumentExtractionError(
                    "PDF exceeds the extracted-text limit; nothing was indexed."
                )
            pages.append(DocumentPage(number, page_text))
    except DocumentExtractionError:
        raise
    except Exception as exc:
        raise DocumentExtractionError("PDF parsing failed; no content was indexed.") from exc
    if not any(page.text for page in pages):
        raise DocumentExtractionError(
            "PDF has no extractable text layer. Scanned PDFs require an OCR pipeline, which is not enabled."
        )
    return ExtractedDocument(tuple(pages), total_chars, page_count, tuple(pages_without_text))


def chunk_document_pages(
    pages: Iterable[DocumentPage],
    *,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
    max_chunks: int = MAX_DOCUMENT_CHUNKS,
) -> tuple[DocumentChunk, ...]:
    """Split pages independently so every chunk retains exact source-page provenance."""
    if type(chunk_chars) is not int or not 256 <= chunk_chars <= 8_000:
        raise ValueError("chunk_chars must be between 256 and 8000.")
    if type(max_chunks) is not int or not 1 <= max_chunks <= MAX_DOCUMENT_CHUNKS:
        raise ValueError("max_chunks must be between 1 and 600.")
    chunks: list[DocumentChunk] = []
    previous_page = 0
    for page_count, page in enumerate(pages, start=1):
        if page_count > MAX_PDF_PAGES:
            raise DocumentExtractionError("Document exceeds the 500-page extraction limit; nothing was indexed.")
        if (not isinstance(page, DocumentPage)
                or type(page.page_number) is not int
                or not 1 <= page.page_number <= MAX_PDF_PAGES
                or page.page_number <= previous_page
                or not isinstance(page.text, str)
                or len(page.text) > MAX_PAGE_TEXT_CHARS):
            raise ValueError("pages must contain valid, ordered DocumentPage values.")
        previous_page = page.page_number
        text = page.text.strip()
        for offset in range(0, len(text), chunk_chars):
            if len(chunks) >= max_chunks:
                raise DocumentExtractionError(
                    f"Document exceeds the {max_chunks}-chunk indexing limit; nothing was indexed."
                )
            chunks.append(DocumentChunk(
                text=text[offset:offset + chunk_chars],
                page_start=page.page_number,
                page_end=page.page_number,
                chunk_index=len(chunks),
            ))
    if not chunks:
        raise DocumentExtractionError("Document contains no indexable text.")
    return tuple(chunks)
