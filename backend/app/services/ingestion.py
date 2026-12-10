"""Deterministic ingestion: SHA-256 dedup, page-aware parsing, structure-aware chunking,
batched embeddings, and pgvector + tsvector persistence.
"""

from __future__ import annotations

import hashlib
import io
import re
import uuid
from dataclasses import dataclass, field
from pathlib import PurePath

from pypdf import PdfReader
from pypdf.errors import PdfReadError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import Chunk, Document
from app.services.audit import record_audit
from app.services.llm_router import EmbeddingService, get_embedding_service
from app.services.text import split_sentences

SUPPORTED_EXTENSIONS = {
    ".pdf": "application/pdf",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
}

_NUMBERED_PAGE = re.compile(
    r"^\s*<!--\s*page\s*[:=]?\s*(\d+)\s*-->\s*$", re.IGNORECASE | re.MULTILINE
)
_PAGE_BREAK = re.compile(r"^\s*<!--\s*page-?break\s*-->\s*$|\f", re.IGNORECASE | re.MULTILINE)
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_SYNTHETIC_PAGE_CHARS = 3500


class IngestionError(ValueError):
    """Raised for unsupported, empty or corrupt uploads (mapped to HTTP 4xx)."""


@dataclass(slots=True)
class ParsedPage:
    number: int
    text: str


@dataclass(slots=True)
class ParsedDocument:
    title: str
    mime_type: str
    pages: list[ParsedPage]


@dataclass(slots=True)
class ChunkDraft:
    page: int
    section: str | None
    content: str
    chunk_index: int = 0
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class IngestResult:
    document: Document
    duplicate: bool


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_mime(filename: str, data: bytes) -> str:
    ext = PurePath(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise IngestionError("Only PDF, Markdown (.md) and plain-text files are supported")
    mime = SUPPORTED_EXTENSIONS[ext]
    if mime == "application/pdf" and not data.startswith(b"%PDF-"):
        raise IngestionError("File has a .pdf extension but is not a PDF")
    return mime


# ------------------------------------------------------------------------- parsing


def parse_pdf(data: bytes, filename: str) -> ParsedDocument:
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [
            ParsedPage(number=i, text=(page.extract_text() or "").strip())
            for i, page in enumerate(reader.pages, start=1)
        ]
        meta_title = reader.metadata.title if reader.metadata else None
    except (PdfReadError, ValueError, KeyError) as exc:
        raise IngestionError(f"Could not read PDF: {exc}") from exc
    title = (meta_title or "").strip() or _title_from_filename(filename)
    return ParsedDocument(title=title, mime_type="application/pdf", pages=pages)


def parse_markdown(data: bytes, filename: str, mime_type: str) -> ParsedDocument:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise IngestionError("Text files must be UTF-8 encoded") from exc
    text = text.replace("\r\n", "\n")
    title = _title_from_filename(filename)
    for line in text.splitlines():
        m = _MD_HEADING.match(line)
        if m and len(m.group(1)) == 1:
            title = m.group(2).strip()
            break
    return ParsedDocument(title=title, mime_type=mime_type, pages=_paginate(text))


def _paginate(text: str) -> list[ParsedPage]:
    """Pages from explicit markers.

    * ``<!-- page: N -->`` marks the *start* of page N (any preamble joins the first page).
    * ``<!-- pagebreak -->`` or a form feed marks a break between pages.
    * Without markers, text is paginated synthetically at paragraph boundaries.
    """
    numbered = list(_NUMBERED_PAGE.finditer(text))
    if numbered:
        pages: list[ParsedPage] = []
        preamble = text[: numbered[0].start()].strip()
        for i, match in enumerate(numbered):
            end = numbered[i + 1].start() if i + 1 < len(numbered) else len(text)
            body = text[match.end() : end].strip()
            if i == 0 and preamble:
                body = f"{preamble}\n\n{body}"
            pages.append(ParsedPage(number=int(match.group(1)), text=body))
        return pages
    raw_pages = _PAGE_BREAK.split(text)
    if len(raw_pages) == 1:
        raw_pages = _synthetic_pages(text)
    return [ParsedPage(number=i, text=p.strip()) for i, p in enumerate(raw_pages, start=1)]


def _synthetic_pages(text: str) -> list[str]:
    """Without explicit page markers, paginate at paragraph boundaries (~3.5k chars)."""
    pages: list[str] = []
    current = ""
    for para in re.split(r"\n\s*\n", text):
        if current and len(current) + len(para) > _SYNTHETIC_PAGE_CHARS:
            pages.append(current)
            current = ""
        current = f"{current}\n\n{para}" if current else para
    if current or not pages:
        pages.append(current)
    return pages


def _title_from_filename(filename: str) -> str:
    stem = PurePath(filename).stem
    return re.sub(r"[_\-]+", " ", stem).strip().title() or "Untitled"


def parse_document(filename: str, data: bytes) -> ParsedDocument:
    mime = detect_mime(filename, data)
    parsed = (
        parse_pdf(data, filename)
        if mime == "application/pdf"
        else parse_markdown(data, filename, mime)
    )
    if not any(p.text for p in parsed.pages):
        raise IngestionError("No extractable text found (scanned PDFs need OCR first)")
    return parsed


# ------------------------------------------------------------------------- chunking


def _looks_like_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 80 or stripped.endswith((".", ",", ";", ":")):
        return False
    words = stripped.split()
    if len(words) > 10:
        return False
    if stripped.isupper() and any(c.isalpha() for c in stripped):
        return True
    return bool(re.match(r"^(\d+(\.\d+)*\.?|[IVX]+\.)\s+[A-Z]", stripped))


def _split_long_block(block: str, target: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for sentence in split_sentences(block) or [block]:
        while len(sentence) > target * 1.5:  # pathological sentence: hard wrap
            pieces.append(sentence[:target])
            sentence = sentence[target:]
        if current and len(current) + len(sentence) + 1 > target:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


def _tail_overlap(text: str, overlap: int) -> str:
    if overlap <= 0:
        return ""
    sentences = split_sentences(text)
    tail = ""
    for sentence in reversed(sentences):
        if len(tail) + len(sentence) > overlap:
            break
        tail = f"{sentence} {tail}".strip()
    return tail


def chunk_document(
    parsed: ParsedDocument, target: int = 900, overlap: int = 150
) -> list[ChunkDraft]:
    """Split pages into chunks that respect headings/paragraphs and never cross pages."""
    drafts: list[ChunkDraft] = []
    heading_stack: list[str] = []
    for page in parsed.pages:
        blocks: list[tuple[str | None, str]] = []
        for raw_block in re.split(r"\n\s*\n", page.text):
            lines = [ln for ln in raw_block.strip().splitlines() if ln.strip()]
            body: list[str] = []
            for line in lines:
                md = _MD_HEADING.match(line)
                if md or (parsed.mime_type == "application/pdf" and _looks_like_heading(line)):
                    if body:
                        blocks.append((" > ".join(heading_stack) or None, " ".join(body)))
                        body = []
                    level = len(md.group(1)) if md else 2
                    title = (md.group(2) if md else line).strip()
                    heading_stack[:] = [*heading_stack[: level - 1], title]
                else:
                    body.append(line.strip())
            if body:
                blocks.append((" > ".join(heading_stack) or None, " ".join(body)))

        current = ""
        current_section: str | None = None
        for section, block in blocks:
            if current and (section != current_section or len(current) + len(block) + 2 > target):
                drafts.append(
                    ChunkDraft(page=page.number, section=current_section, content=current)
                )
                carry = _tail_overlap(current, overlap) if section == current_section else ""
                current = carry
            current_section = section
            if len(block) > target:
                parts = _split_long_block(block, target)
                for part in parts[:-1]:
                    candidate = f"{current}\n\n{part}".strip() if current else part
                    drafts.append(ChunkDraft(page=page.number, section=section, content=candidate))
                    current = _tail_overlap(part, overlap)
                block = parts[-1]
            current = f"{current}\n\n{block}".strip() if current else block
        if current.strip():
            drafts.append(ChunkDraft(page=page.number, section=current_section, content=current))

    for i, draft in enumerate(drafts):
        draft.chunk_index = i
    return drafts


def embedding_text(title: str, draft: ChunkDraft) -> str:
    return " \n".join(x for x in (title, draft.section or "", draft.content) if x)


# ------------------------------------------------------------------------- persistence


async def find_by_hash(db: AsyncSession, tenant_id: uuid.UUID, file_hash: str) -> Document | None:
    return await db.scalar(
        select(Document).where(Document.tenant_id == tenant_id, Document.file_hash == file_hash)
    )


async def ingest_document(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    filename: str,
    data: bytes,
    embedder: EmbeddingService | None = None,
) -> IngestResult:
    """Ingest a file for a tenant. Identical bytes return the existing document (no re-embed)."""
    settings = get_settings()
    if not data:
        raise IngestionError("Uploaded file is empty")
    if len(data) > settings.max_upload_bytes:
        raise IngestionError("File exceeds the maximum upload size")

    file_hash = sha256_hex(data)
    existing = await find_by_hash(db, tenant_id, file_hash)
    if existing is not None:
        return IngestResult(document=existing, duplicate=True)

    parsed = parse_document(filename, data)
    drafts = chunk_document(parsed, settings.chunk_target_chars, settings.chunk_overlap_chars)
    if not drafts:
        raise IngestionError("Document produced no text chunks")
    embedder = embedder or get_embedding_service()
    vectors = await embedder.embed([embedding_text(parsed.title, d) for d in drafts])

    document = Document(
        tenant_id=tenant_id,
        title=parsed.title[:300],
        filename=PurePath(filename).name[:300],
        mime_type=parsed.mime_type,
        file_hash=file_hash,
        size_bytes=len(data),
        page_count=len(parsed.pages),
        chunk_count=len(drafts),
        status="ready",
        created_by=user_id,
    )
    db.add(document)
    try:
        await db.flush()
    except IntegrityError:
        # Concurrent upload of the same bytes won the race: return that record.
        await db.rollback()
        winner = await find_by_hash(db, tenant_id, file_hash)
        if winner is None:  # pragma: no cover
            raise
        return IngestResult(document=winner, duplicate=True)

    db.add_all(
        Chunk(
            tenant_id=tenant_id,
            document_id=document.id,
            chunk_index=d.chunk_index,
            page=d.page,
            section=d.section[:500] if d.section else None,
            content=d.content,
            token_count=len(d.content.split()),
            embedding=vec,
            metadata_={"embedding_provider": embedder.provider, **d.metadata},
        )
        for d, vec in zip(drafts, vectors, strict=True)
    )
    record_audit(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="document.upload",
        resource_type="document",
        resource_id=document.id,
        details={"filename": document.filename, "sha256": file_hash, "chunks": len(drafts)},
    )
    await db.commit()
    await db.refresh(document)
    return IngestResult(document=document, duplicate=False)
