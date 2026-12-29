"""PDF text extraction + chunking for document QA (Part C).

Pure functions, no DB/network — `document_ingest` (via `parser.ingest_file`)
and `vector_store` orchestrate storage.
Fails loud on genuinely unreadable PDFs (caller/route already catches and
sets FileUpload.status="failed", matching the existing CSV/XLSX contract);
degrades gracefully on partial extraction (some pages readable, some not)
by skipping unreadable pages rather than failing the whole file.
"""
import io
import logging
from typing import List

from pypdf import PdfReader

from app.config import get_settings

logger = logging.getLogger(__name__)


def extract_pdf_text(contents: bytes) -> str:
    return "\n\n".join(text for _, text in _pages(contents))[:get_settings().MAX_DOCUMENT_CHARS]


def extract_pdf_chunks(contents: bytes) -> List[str]:
    """Store the original PDF page with each chunk, including after blank pages."""
    limit = get_settings().MAX_CHUNKS_PER_FILE
    chunks = []
    for page, text in _pages(contents):
        for chunk in chunk_text(text):
            chunks.append(f"[PDF page {page}]\n{chunk}")
            if len(chunks) >= limit:
                return chunks
    return chunks


def _pages(contents: bytes):
    """Extract running text from every readable page, capped by settings.

    Scanned/image-only PDFs yield little or no text — this is a known
    limitation (OCR is out of scope), surfaced honestly: a PDF that
    extracts to near-empty text should fail ingestion with a clear reason,
    not silently create zero chunks.
    """
    settings = get_settings()
    reader = PdfReader(io.BytesIO(contents))
    total = 0
    for number, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception as exc:
            logger.warning(f"Skipping unreadable PDF page: {exc}")
            continue
        if not text.strip():
            continue
        yield number, text[:settings.MAX_DOCUMENT_CHARS - total]
        total += len(text)
        if total >= settings.MAX_DOCUMENT_CHARS:
            break


def chunk_text(text: str) -> List[str]:
    """Fixed-size character chunking with overlap (simple, deterministic —
    no sentence/paragraph-boundary detection needed for v1; overlap covers
    the case where a fact straddles a chunk boundary)."""
    settings = get_settings()
    size = settings.DOCUMENT_CHUNK_CHARS
    overlap = settings.DOCUMENT_CHUNK_OVERLAP_CHARS
    text = (text or "").strip()
    if not text:
        return []
    chunks: List[str] = []
    start = 0
    while start < len(text) and len(chunks) < settings.MAX_CHUNKS_PER_FILE:
        end = start + size
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return chunks
