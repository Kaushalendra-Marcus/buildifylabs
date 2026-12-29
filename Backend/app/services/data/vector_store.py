"""Document chunk storage + keyword retrieval (Part C). Postgres in
production; the retrieval query is plain SQLAlchemy so it also runs on
SQLite in tests.

PDF text lands here as plain-text chunks, retrieved by keyword overlap
scoped to user_id at query time. No embedding service is involved on any
path: upload and retrieval are fully local, so a network or vendor outage
can never fail a file or blank a document answer.
"""
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models.document_chunk import DocumentChunk

logger = logging.getLogger(__name__)

DOCUMENT_SOURCE_PROVIDER = "your_documents"  # matches the frontend literal

# Candidate cap per retrieval: bounds the read while staying far above any
# realistic per-user chunk count at current 3 MB upload limits.
MAX_CANDIDATE_CHUNKS = 500

_PAGE = re.compile(r"^\[PDF page (\d{1,6})\]\n")
_WORD_RE = re.compile(r"[a-z0-9]+")

# Summarize-style queries carry no keywords to match ("summarize my PDF",
# "what do you know about my data"): the opening chunks ARE the answer, so
# they keep the first_chunks fallback. Any other query with tokens but zero
# hits returns [] so the judge can clarify instead of answering off-topic.
_SUMMARIZE_RE = re.compile(
    r"summar(y|ies|ize|ise|izing|ising)|overview|tldr\b|"
    r"what\s+do\s+you\s+know|about\s+my\s+(data|document|file|pdf|report)|"
    r"\bdescribe\b.*(data|document|file)|"
    r"\blist\b.*(file|document)|"
    r"\bshow\b.*(file|document)",
    re.IGNORECASE,
)


_FILLER = set("""
the and for was were what who how why when which where this that these those
from with are has had can did have does about according uploaded document
documents report reports file files pdf pdfs please give tell cite each
""".split())


def _query_tokens(query_text: str) -> List[str]:
    """Preserve quarter identifiers but ignore boilerplate question words."""
    return list(dict.fromkeys(
        w for w in _WORD_RE.findall(query_text.lower())
        if (len(w) >= 3 or re.fullmatch(r"q[1-4]", w)) and w not in _FILLER
    ))


def _relevance(text: str, tokens: list[str]) -> int:
    # Reward distinct matches and adjacent phrases over repeated generic terms.
    normalized = re.sub(r"\b(first|second|third|fourth)[ -]quarter\b",
                        lambda m: "q" + str(("first", "second", "third", "fourth").index(m[1]) + 1),
                        text.lower())
    words = _WORD_RE.findall(normalized)
    unique = set(words).union(_WORD_RE.findall(text.lower()))
    pairs = set(zip(words, words[1:]))
    # Repeated quarter headings in an appendix should not outrank the
    # sentence that actually names the requested measure.
    phrases = set(zip(words, words[1:], words[2:]))
    return (sum(1 for word in tokens if word in unique)
            + 3 * sum(pair in pairs for pair in zip(tokens, tokens[1:]))
            + 5 * sum(phrase in phrases for phrase in zip(tokens, tokens[1:], tokens[2:])
                      if all(word.isalpha() for word in phrase)))


def _is_summarize_query(query_text: str) -> bool:
    """True when the query asks for an overview rather than keywords."""
    try:
        return bool(_SUMMARIZE_RE.search(str(query_text or "")))
    except Exception:
        return False


async def store_chunks(
    db: AsyncSession, user_id, file_id, file_name: str, chunks: List[str],
) -> int:
    """Persist every chunk as-is. Returns the count stored. Pure local DB
    work — nothing here can fail on network, so a stored file stays stored."""
    if not chunks:
        return 0
    for index, chunk in enumerate(chunks):
        db.add(DocumentChunk(
            id=uuid.uuid4(), user_id=user_id, file_id=file_id, file_name=file_name,
            chunk_index=index, content=chunk,
        ))
    await db.commit()
    return len(chunks)


async def delete_file_chunks(db: AsyncSession, user_id, file_id) -> None:
    await db.execute(
        delete(DocumentChunk).where(
            DocumentChunk.user_id == user_id, DocumentChunk.file_id == file_id,
        )
    )
    await db.commit()


def _scope_filter(user_id, file_ids: Optional[list] = None):
    """Tenant filter shared by every chunk read: this user's rows, and only
    the picked files when the chat document picker sent a selection."""
    filt = [DocumentChunk.user_id == user_id]
    if file_ids:
        filt.append(DocumentChunk.file_id.in_(list(file_ids)))
    return filt


async def search_chunks(
    db: AsyncSession, user_id, query_text: str, top_k: int,
    file_ids: Optional[list] = None,
) -> List[dict]:
    """Keyword-overlap top-K, scoped to user_id at the SQL level (never
    filtered after the fact — same tenant-isolation discipline as
    executor.py::assert_user_scoped). When file_ids is given, only the
    picked uploads are searched. Ranked by term and phrase coverage,
    ties broken by chunk order so results are deterministic."""
    tokens = _query_tokens(query_text)
    if not tokens:
        return []
    result = await db.execute(
        select(
            DocumentChunk.file_id,
            DocumentChunk.content,
            DocumentChunk.file_name,
            DocumentChunk.chunk_index,
            DocumentChunk.created_at,
        )
        .where(*_scope_filter(user_id, file_ids))
        .order_by(DocumentChunk.chunk_index)
        .limit(MAX_CANDIDATE_CHUNKS)
    )
    scored = []
    for row in result.mappings():
        score = _relevance(_PAGE.sub("", row["content"] or ""), tokens)
        if score > 0:
            scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1]["chunk_index"]))
    # One or two scattered keywords in a detailed request are weak evidence.
    if len(tokens) >= 5 and scored and scored[0][0] < 3 and not _is_summarize_query(query_text):
        return []
    if file_ids and len(file_ids) > 1:
        # Reserve a place for the best matching excerpt from each picked file.
        best = {}
        for item in scored:
            best.setdefault(item[1]["file_id"], item)
        scored = list(best.values()) + [item for item in scored if item is not best[item[1]["file_id"]]]
    return [
        {
            "content": row["content"],
            "file_name": row["file_name"],
            "chunk_index": row["chunk_index"],
            "created_at": row["created_at"],
            "score": score,
        }
        for score, row in scored[:top_k]
    ]


async def user_has_document_chunks(
    db: AsyncSession, user_id, file_ids: Optional[list] = None
) -> bool:
    result = await db.execute(
        select(DocumentChunk.id)
        .where(*_scope_filter(user_id, file_ids))
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


async def first_chunks(
    db: AsyncSession, user_id, top_k: int, file_ids: Optional[list] = None
) -> List[dict]:
    """First top_k chunks in document order, tenant-scoped (and picker-
    scoped when file_ids is given). The fallback for queries that share no
    keywords with the text (e.g. "summarize my PDF", "what do you know
    about my data"): vector search used to always return nearest chunks
    even at low similarity, so returning the opening chunks keeps that
    contract — the judge still decides relevance."""
    result = await db.execute(
        select(
            DocumentChunk.file_id,
            DocumentChunk.content,
            DocumentChunk.file_name,
            DocumentChunk.chunk_index,
            DocumentChunk.created_at,
        )
        .where(*_scope_filter(user_id, file_ids))
        .order_by(DocumentChunk.chunk_index)
        .limit(top_k)
    )
    return [
        {
            "content": row["content"],
            "file_name": row["file_name"],
            "chunk_index": row["chunk_index"],
            "created_at": row["created_at"],
            "score": None,
        }
        for row in result.mappings()
    ]


async def retrieve_document_evidence(
    db: AsyncSession, user_id, query_text: str,
    file_ids: Optional[list] = None,
) -> Tuple[List[str], List[dict]]:
    """Orchestration entry point chat.py calls. Fails soft end to end: any
    DB failure returns ([], []) and is logged, never raised — document
    evidence is a bonus channel, not a required one. Returns (texts,
    source_dicts) in the exact `news_context`/`web_sources` shape so chat.py
    can merge them with zero new PipelineOutput fields. When file_ids is
    given, scoping is strict: only the picked uploads contribute, and an
    empty pick match returns empty (never silently answers from unselected
    files)."""
    settings = get_settings()
    if not settings.ENABLE_DOCUMENT_QA:
        return [], []
    try:
        if not await user_has_document_chunks(db, user_id, file_ids):
            return [], []
        rows = await search_chunks(
            db, user_id, query_text, settings.MAX_DOCUMENT_CHUNKS_PER_QUERY,
            file_ids,
        )
        if not rows:
            # Zero hits with real query tokens -> [] so the judge can
            # clarify (never answer off-topic from unrelated opening
            # chunks). Only summarize-style queries keep the opening-chunks
            # fallback: they share no keywords by construction.
            if _is_summarize_query(query_text):
                rows = await first_chunks(
                    db, user_id, settings.MAX_DOCUMENT_CHUNKS_PER_QUERY,
                    file_ids,
                )
            else:
                return [], []
    except Exception as exc:
        logger.warning(f"Document retrieval skipped (fail-soft): {exc}")
        return [], []
    texts = [_PAGE.sub("", row["content"]) for row in rows]
    sources = [
        {
            "title": row["file_name"],
            "url": "",
            "provider": DOCUMENT_SOURCE_PROVIDER,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "page_number": int(match[1]) if (match := _PAGE.match(row["content"])) else None,
            "published_date": None,  # Upload time is not the publication date.
            "score": row.get("score"),
        }
        for row in rows
    ]
    return texts, sources
