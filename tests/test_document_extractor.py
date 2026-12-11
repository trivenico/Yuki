"""Regression coverage for bounded page-aware document extraction."""
from __future__ import annotations

import pytest

from knowledge.document_extractor import (
    DocumentExtractionError,
    DocumentPage,
    chunk_document_pages,
    extract_document_bytes,
)


def test_text_document_is_extracted_as_one_page():
    result = extract_document_bytes(b"alpha\nbeta", suffix=".txt")
    assert result.page_count == 1
    assert result.pages[0].page_number == 1
    assert result.pages[0].text == "alpha\nbeta"


def test_text_document_over_limit_is_rejected_without_truncation():
    with pytest.raises(DocumentExtractionError, match="nothing was indexed"):
        extract_document_bytes(b"x" * 20, suffix=".txt", max_chars=10)


def test_unsupported_type_is_rejected():
    with pytest.raises(DocumentExtractionError, match="Unsupported"):
        extract_document_bytes(b"data", suffix=".docx")


def test_pdf_without_optional_dependency_reports_clear_error(monkeypatch):
    import builtins

    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "pypdf":
            raise ImportError("simulated missing optional dependency")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    with pytest.raises(DocumentExtractionError, match="requirements-documents.txt"):
        extract_document_bytes(b"%PDF-1.7\n", suffix=".pdf")


def test_invalid_pdf_header_is_rejected_before_parser():
    with pytest.raises(DocumentExtractionError, match="valid PDF header"):
        extract_document_bytes(b"not a pdf", suffix=".pdf")


def test_pdf_extraction_reports_pages_without_text(monkeypatch):
    import sys
    import types

    class Page:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    class Reader:
        is_encrypted = False

        def __init__(self, _stream, strict=True):
            self.pages = [Page("visible text"), Page("")]

    fake = types.ModuleType("pypdf")
    fake.PdfReader = Reader
    monkeypatch.setitem(sys.modules, "pypdf", fake)
    result = extract_document_bytes(b"%PDF-1.7\\n", suffix=".pdf")
    assert result.page_count == 2
    assert result.pages_without_text == (2,)
    assert result.pages[0].text == "visible text"


def test_page_aware_chunking_never_merges_page_provenance():
    chunks = chunk_document_pages(
        [DocumentPage(1, "a" * 600), DocumentPage(2, "b" * 300)],
        chunk_chars=300,
    )
    assert [(item.page_start, item.page_end) for item in chunks] == [
        (1, 1), (1, 1), (2, 2),
    ]
    assert [item.chunk_index for item in chunks] == [0, 1, 2]


def test_chunk_limit_rejects_instead_of_returning_partial_document():
    with pytest.raises(DocumentExtractionError, match="nothing was indexed"):
        chunk_document_pages(
            [DocumentPage(1, "x" * 600)],
            chunk_chars=300,
            max_chunks=1,
        )


def test_chunking_rejects_invalid_page_metadata():
    with pytest.raises(ValueError, match="DocumentPage"):
        chunk_document_pages([{"page_number": 1, "text": "bad"}])
