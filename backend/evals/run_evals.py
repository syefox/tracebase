"""Golden-set RAG evaluation gate (RAGAS/DeepEval-style metrics, fully offline in mock mode).

Usage (from backend/):  python evals/run_evals.py [--min-citation 0.9] [--min-abstention 0.9]

Metrics
-------
* retrieval_recall@5   answerable cases whose expected (document, page) is in the top-5 chunks
* answer_correctness   answerable, not abstained, and every expected phrase is in the answer
* citation_accuracy    answer_correctness AND the expected [Title, p. X] is cited AND no
                       fabricated citation was produced
* citation_faithfulness  share of cited answer sentences whose content terms are >= 80%
                       present in the text of the page they cite
* abstention_accuracy  share of all cases where abstained == (not answerable)
* hallucination_rate   unanswerable cases that were answered anyway

The run creates an isolated, throw-away tenant, ingests ``evals/corpus``, evaluates every case
through the production retrieval + generation path, and deletes the tenant afterwards.
Exit code 1 if the citation or abstention gate fails.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.db import AsyncSessionLocal, engine
from app.models import Chunk, Tenant
from app.services.ingestion import ingest_document
from app.services.rag import CITATION_RE, answer_question
from app.services.text import content_terms, split_sentences


@dataclass
class CaseResult:
    id: str
    question: str
    answerable: bool
    abstained: bool
    answer: str
    top_score: float
    retrieved: list[str]
    cited: list[str]
    recall_hit: bool | None = None
    correct: bool | None = None
    citation_ok: bool | None = None
    faithful_sentences: int = 0
    cited_sentences: int = 0
    latency_ms: int = 0
    notes: list[str] = field(default_factory=list)


def _faithfulness(answer: str, page_text: dict[tuple[str, int], str]) -> tuple[int, int]:
    supported = total = 0
    for sentence in split_sentences(answer):
        cites = CITATION_RE.findall(sentence)
        if not cites:
            continue
        claim = CITATION_RE.sub("", sentence)
        terms = set(content_terms(claim))
        if not terms:
            continue
        total += 1
        source = " ".join(page_text.get((t.strip().lower(), int(p)), "") for t, p in cites)
        source_terms = set(content_terms(source))
        if len(terms & source_terms) / len(terms) >= 0.8:
            supported += 1
    return supported, total


async def run(dataset_path: Path, keep: bool) -> dict[str, object]:
    settings = get_settings()
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    corpus_dir = dataset_path.parent / dataset.get("corpus_dir", "corpus")

    async with AsyncSessionLocal() as db:
        tenant = Tenant(name=f"eval-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.commit()
        tenant_id = tenant.id

    try:
        async with AsyncSessionLocal() as db:
            for path in sorted(corpus_dir.glob("*.md")):
                await ingest_document(
                    db,
                    tenant_id=tenant_id,
                    user_id=None,
                    filename=path.name,
                    data=path.read_bytes(),
                )
            rows = await db.execute(
                select(Chunk.page, Chunk.content, Chunk.document_id).where(
                    Chunk.tenant_id == tenant_id
                )
            )
            from app.models import Document

            titles = {
                d.id: d.title
                for d in await db.scalars(select(Document).where(Document.tenant_id == tenant_id))
            }
            page_text: dict[tuple[str, int], str] = {}
            for page, content, doc_id in rows.all():
                key = (titles[doc_id].lower(), page)
                page_text[key] = page_text.get(key, "") + " " + content

        results: list[CaseResult] = []
        for case in dataset["cases"]:
            started = time.perf_counter()
            async with AsyncSessionLocal() as db:
                res = await answer_question(db, tenant_id=tenant_id, question=case["question"])
            r = CaseResult(
                id=case["id"],
                question=case["question"],
                answerable=case["answerable"],
                abstained=res.abstained,
                answer=res.answer,
                top_score=res.top_score,
                retrieved=[c.label for c in res.retrieval.chunks],
                cited=[c.ref for c in res.citations],
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            if case["answerable"]:
                expected = f"[{case['expected_document']}, p. {case['expected_page']}]"
                r.recall_hit = expected in r.retrieved
                r.correct = (not res.abstained) and all(
                    s.lower() in res.answer.lower() for s in case["expected_answer_contains"]
                )
                r.citation_ok = (
                    bool(r.correct) and expected in r.cited and not res.invalid_citations
                )
                if not r.citation_ok:
                    r.notes.append(f"expected {expected}")
            if not res.abstained:
                r.faithful_sentences, r.cited_sentences = _faithfulness(res.answer, page_text)
            results.append(r)
    finally:
        if not keep:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(Tenant).where(Tenant.id == tenant_id))
                await db.commit()
        await engine.dispose()

    answerable = [r for r in results if r.answerable]
    unanswerable = [r for r in results if not r.answerable]
    cited_total = sum(r.cited_sentences for r in results)
    latencies = [r.latency_ms for r in results]

    def ratio(n: int, d: int) -> float:
        return round(n / d, 4) if d else 0.0

    metrics = {
        "cases": len(results),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "retrieval_recall_at_5": ratio(
            sum(bool(r.recall_hit) for r in answerable), len(answerable)
        ),
        "answer_correctness": ratio(sum(bool(r.correct) for r in answerable), len(answerable)),
        "citation_accuracy": ratio(sum(bool(r.citation_ok) for r in answerable), len(answerable)),
        "citation_faithfulness": ratio(sum(r.faithful_sentences for r in results), cited_total),
        "abstention_accuracy": ratio(
            sum(r.abstained == (not r.answerable) for r in results), len(results)
        ),
        "hallucination_rate": ratio(sum(not r.abstained for r in unanswerable), len(unanswerable)),
        "false_abstention_rate": ratio(sum(r.abstained for r in answerable), len(answerable)),
        "latency_ms_p50": int(statistics.median(latencies)) if latencies else 0,
        "latency_ms_p95": int(sorted(latencies)[int(0.95 * (len(latencies) - 1))])
        if latencies
        else 0,
    }
    return {
        "config": {
            "llm_provider": settings.llm_provider,
            "embedding_provider": settings.embedding_provider,
            "reranker": settings.reranker,
            "abstention_threshold": settings.abstention_threshold,
            "rrf_k": settings.rrf_k,
            "candidates": settings.retrieval_candidates,
            "top_k": settings.rerank_top_k,
        },
        "metrics": metrics,
        "failures": [
            asdict(r)
            for r in results
            if r.citation_ok is False or (not r.answerable and not r.abstained)
        ],
        "results": [asdict(r) for r in results],
    }


def _markdown(report: dict[str, object], passed: bool) -> str:
    m = report["metrics"]
    assert isinstance(m, dict)
    cfg = report["config"]
    assert isinstance(cfg, dict)
    lines = [
        "# Tracebase golden evaluation",
        "",
        f"Mode: `LLM_PROVIDER={cfg['llm_provider']}`, "
        f"`EMBEDDING_PROVIDER={cfg['embedding_provider']}`, "
        f"reranker `{cfg['reranker']}`, abstention threshold {cfg['abstention_threshold']}.",
        "",
        "| Metric | Value |",
        "|---|---|",
    ]
    for key in (
        "cases",
        "retrieval_recall_at_5",
        "answer_correctness",
        "citation_accuracy",
        "citation_faithfulness",
        "abstention_accuracy",
        "hallucination_rate",
        "false_abstention_rate",
        "latency_ms_p50",
        "latency_ms_p95",
    ):
        lines.append(f"| {key} | {m[key]} |")
    lines += ["", f"**Gate: {'PASSED' if passed else 'FAILED'}**", ""]
    failures = report["failures"]
    assert isinstance(failures, list)
    if failures:
        lines += ["## Failures", ""]
        for f in failures:
            lines.append(f"- `{f['id']}` {f['question']} -> {f['answer'][:160]!r} {f['notes']}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--dataset", type=Path, default=ROOT / "golden_dataset.json")
    parser.add_argument("--min-citation", type=float, default=0.9)
    parser.add_argument("--min-abstention", type=float, default=0.9)
    parser.add_argument("--output", type=Path, default=ROOT / "results")
    parser.add_argument("--keep", action="store_true", help="keep the eval tenant for inspection")
    args = parser.parse_args()

    report = asyncio.run(run(args.dataset, args.keep))
    m = report["metrics"]
    assert isinstance(m, dict)
    passed = (
        m["citation_accuracy"] >= args.min_citation
        and m["abstention_accuracy"] >= args.min_abstention
    )
    report["gate"] = {
        "min_citation_accuracy": args.min_citation,
        "min_abstention_accuracy": args.min_abstention,
        "passed": passed,
    }
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "latest.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    md = _markdown(report, passed)
    (args.output / "latest.md").write_text(md, encoding="utf-8")
    print(md)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
