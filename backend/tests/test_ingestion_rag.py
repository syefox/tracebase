"""Ingestion (dedup, page-aware chunking) and cited hybrid RAG (RRF, rerank, abstention)."""

import json
import uuid

import httpx
from sqlalchemy import func, select

from app.models import Chunk
from app.services.ingestion import ParsedDocument, ParsedPage, chunk_document, parse_document
from app.services.llm_router import ABSTENTION_MESSAGE, EmbeddingService
from app.services.rag import validate_citations
from app.services.retrieval import RetrievedChunk, build_tsquery, reciprocal_rank_fusion
from tests.conftest import RegisterFn
from tests.fixtures import HANDBOOK_MD, PDF_PAGES, make_pdf

MD_FILE = ("orion-handbook.md", HANDBOOK_MD.encode(), "text/markdown")


async def _upload(
    client: httpx.AsyncClient, headers: dict[str, str], name: str, data: bytes, mime: str
) -> httpx.Response:
    return await client.post(
        "/api/documents/upload", headers=headers, files={"file": (name, data, mime)}
    )


async def _chunk_count(document_id: str) -> int:
    from app.core.db import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        return int(
            await db.scalar(
                select(func.count())
                .select_from(Chunk)
                .where(Chunk.document_id == uuid.UUID(document_id))
            )
            or 0
        )


# ---------------------------------------------------------------- unit: parsing & chunking


def test_markdown_page_markers_and_title() -> None:
    parsed = parse_document("orion-handbook.md", HANDBOOK_MD.encode())
    assert parsed.title == "Orion Employee Handbook"
    assert [p.number for p in parsed.pages] == [1, 2, 3]
    assert "25 days" in parsed.pages[1].text


def test_pdf_parsing_is_page_aware() -> None:
    parsed = parse_document("msa.pdf", make_pdf(PDF_PAGES, title="Northwind MSA"))
    assert parsed.title == "Northwind MSA"
    assert len(parsed.pages) == 2
    assert "45 days" in parsed.pages[1].text
    assert "45 days" not in parsed.pages[0].text


def test_chunker_never_crosses_pages_and_tracks_sections() -> None:
    parsed = parse_document("orion-handbook.md", HANDBOOK_MD.encode())
    chunks = chunk_document(parsed, target=200, overlap=40)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    for c in chunks:
        page_text = parsed.pages[c.page - 1].text
        assert c.content.split()[0] in page_text
    leave = [c for c in chunks if "25 days" in c.content]
    assert leave and leave[0].page == 2 and leave[0].section is not None
    assert "Paid Leave" in leave[0].section


def test_long_paragraph_is_split_with_overlap() -> None:
    sentences = " ".join(f"Sentence number {i} talks about topic {i}." for i in range(80))
    parsed = ParsedDocument("T", "text/markdown", [ParsedPage(1, sentences)])
    chunks = chunk_document(parsed, target=300, overlap=80)
    assert len(chunks) > 3
    assert all(len(c.content) <= 300 * 1.6 for c in chunks)


def test_rrf_fusion_rewards_agreement() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    scores = reciprocal_rank_fusion([[a, b, c], [b, a]], k=60)
    assert scores[a] == scores[b] > scores[c]
    assert abs(scores[c] - 1 / 63) < 1e-12


def test_tsquery_is_sanitized() -> None:
    assert build_tsquery("What's the  'leave' policy; DROP TABLE users--") == (
        "s | leave | policy | drop | table | users"
    )
    assert build_tsquery("the of and") is None


def test_validate_citations_strips_fabrications() -> None:
    chunk = RetrievedChunk(uuid.uuid4(), uuid.uuid4(), "Handbook", 2, None, "text")
    cleaned, cites, invalid = validate_citations(
        "Leave is 25 days [Handbook, p. 2]. Fake claim [Wikipedia, p. 9].", [chunk]
    )
    assert "[Handbook, p. 2]" in cleaned and "Wikipedia" not in cleaned
    assert [c.page for c in cites] == [2]
    assert invalid == ["[Wikipedia, p. 9]"]


async def test_mock_embeddings_are_deterministic_and_normalized() -> None:
    svc = EmbeddingService()
    v1, v2 = await svc.embed(["paid annual leave", "paid annual leave"])
    assert v1 == v2 and len(v1) == 1536
    assert abs(sum(x * x for x in v1) - 1.0) < 1e-9


# ---------------------------------------------------------------- API: upload & dedup


async def test_upload_markdown_and_pdf(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    md = await _upload(client, headers, *MD_FILE)
    assert md.status_code == 200, md.text
    body = md.json()
    assert body["duplicate"] is False
    assert body["document"]["page_count"] == 3
    assert body["document"]["chunk_count"] >= 3

    pdf = await _upload(
        client, headers, "msa.pdf", make_pdf(PDF_PAGES, "Northwind MSA"), "application/pdf"
    )
    assert pdf.status_code == 200, pdf.text
    doc = pdf.json()["document"]
    assert doc["title"] == "Northwind MSA" and doc["page_count"] == 2

    page = await client.get(f"/api/documents/{doc['id']}/pages/2", headers=headers)
    assert page.status_code == 200
    assert any("45 days" in c["content"] for c in page.json()["chunks"])
    assert (
        await client.get(f"/api/documents/{doc['id']}/pages/9", headers=headers)
    ).status_code == 404

    listing = await client.get("/api/documents", headers=headers)
    assert {d["title"] for d in listing.json()} == {"Orion Employee Handbook", "Northwind MSA"}


async def test_duplicate_upload_returns_existing_without_new_chunks(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    first = (await _upload(client, headers, *MD_FILE)).json()
    doc_id = first["document"]["id"]
    before = await _chunk_count(doc_id)

    embed_calls = 0
    original = EmbeddingService.embed

    async def counting_embed(self: EmbeddingService, texts):  # type: ignore[no-untyped-def]
        nonlocal embed_calls
        embed_calls += 1
        return await original(self, texts)

    EmbeddingService.embed = counting_embed  # type: ignore[method-assign]
    try:
        second = await _upload(
            client, headers, "renamed-copy.md", HANDBOOK_MD.encode(), "text/markdown"
        )
    finally:
        EmbeddingService.embed = original  # type: ignore[method-assign]

    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["document"]["id"] == doc_id
    assert embed_calls == 0
    assert await _chunk_count(doc_id) == before
    listing = (await client.get("/api/documents", headers=headers)).json()
    assert len(listing) == 1


async def test_dedup_is_per_tenant(client: httpx.AsyncClient, register: RegisterFn) -> None:
    a, b = await register(), await register()
    doc_a = (await _upload(client, a, *MD_FILE)).json()
    doc_b = (await _upload(client, b, *MD_FILE)).json()
    assert doc_b["duplicate"] is False
    assert doc_a["document"]["id"] != doc_b["document"]["id"]


async def test_upload_rejects_bad_files(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    assert (
        await _upload(client, headers, "x.exe", b"MZ...", "application/octet-stream")
    ).status_code == 422
    assert (
        await _upload(client, headers, "fake.pdf", b"hello", "application/pdf")
    ).status_code == 422
    assert (await _upload(client, headers, "empty.md", b"", "text/markdown")).status_code == 422
    assert (await client.post("/api/documents/upload", files={"file": MD_FILE})).status_code == 401


async def test_delete_document(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    doc_id = (await _upload(client, headers, *MD_FILE)).json()["document"]["id"]
    assert (await client.delete(f"/api/documents/{doc_id}", headers=headers)).json() == {
        "deleted": True
    }
    assert await _chunk_count(doc_id) == 0
    assert (await client.get(f"/api/documents/{doc_id}", headers=headers)).status_code == 404


# ---------------------------------------------------------------- API: cited RAG


async def test_chat_answers_with_valid_page_citation(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    await _upload(client, headers, *MD_FILE)
    await _upload(
        client, headers, "msa.pdf", make_pdf(PDF_PAGES, "Northwind MSA"), "application/pdf"
    )

    resp = await client.post(
        "/api/chat",
        headers=headers,
        json={"question": "How many days of paid annual leave do employees accrue?"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["abstained"] is False
    assert "25 days" in body["answer"]
    assert "[Orion Employee Handbook, p. 2]" in body["answer"]
    assert body["citations"][0]["page"] == 2
    assert body["route"]["provider"] == "mock"

    pdf_q = await client.post(
        "/api/chat",
        headers=headers,
        json={"question": "Within how many days are invoices payable?"},
    )
    pdf_body = pdf_q.json()
    assert "[Northwind MSA, p. 2]" in pdf_body["answer"]


async def test_chat_abstains_without_evidence(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    await _upload(client, headers, *MD_FILE)
    resp = await client.post(
        "/api/chat",
        headers=headers,
        json={"question": "What is the boiling point of liquid nitrogen?"},
    )
    body = resp.json()
    assert body["abstained"] is True
    assert body["answer"] == ABSTENTION_MESSAGE
    assert body["citations"] == []
    assert body["top_score"] < 0.5


async def test_chat_abstains_for_empty_tenant(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    body = (
        await client.post(
            "/api/chat", headers=headers, json={"question": "What is the leave policy?"}
        )
    ).json()
    assert body["abstained"] is True and body["answer"] == ABSTENTION_MESSAGE


async def test_chat_stream_sse(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    await _upload(client, headers, *MD_FILE)
    async with client.stream(
        "POST",
        "/api/chat/stream",
        headers=headers,
        json={"question": "How many weeks of paid parental leave do primary caregivers receive?"},
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        raw = "".join([chunk async for chunk in resp.aiter_text()])

    events = []
    for block in raw.strip().split("\n\n"):
        lines = block.split("\n")
        events.append(
            (lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: ")))
        )
    names = [e[0] for e in events]
    assert names[0] == "meta" and names[1] == "citations" and names[-1] == "done"
    assert "token" in names
    done = events[-1][1]
    assert done["abstained"] is False
    assert "20 weeks" in done["answer"]
    assert "[Orion Employee Handbook, p. 2]" in done["answer"]
    streamed = "".join(e[1]["text"] for e in events if e[0] == "token")
    assert "20 weeks" in streamed


async def test_chat_stream_abstention(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    await _upload(client, headers, *MD_FILE)
    async with client.stream(
        "POST",
        "/api/chat/stream",
        headers=headers,
        json={"question": "Who won the 1998 football world cup?"},
    ) as resp:
        raw = "".join([chunk async for chunk in resp.aiter_text()])
    assert ABSTENTION_MESSAGE in raw
    assert '"abstained": true' in raw


async def test_chat_scoped_to_document_ids(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    await _upload(client, headers, *MD_FILE)
    pdf_id = (
        await _upload(
            client, headers, "msa.pdf", make_pdf(PDF_PAGES, "Northwind MSA"), "application/pdf"
        )
    ).json()["document"]["id"]
    body = (
        await client.post(
            "/api/chat",
            headers=headers,
            json={"question": "How many days of paid annual leave?", "document_ids": [pdf_id]},
        )
    ).json()
    assert body["abstained"] is True
