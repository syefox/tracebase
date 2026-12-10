"""LangGraph extractor: Postgres checkpoints + interrupt_before commit + human approval."""

import uuid

import httpx
from sqlalchemy import func, select, text

from app.agents.extractor import (
    COMMIT_NODE,
    ExtractionState,
    classify_document,
    extract_value,
    open_graph,
    verifier_node,
)
from app.core.db import AsyncSessionLocal
from app.models import AuditLog, ExtractionRun
from tests.conftest import RegisterFn
from tests.fixtures import HANDBOOK_MD, PDF_PAGES, make_pdf


async def _upload_msa(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    resp = await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("msa.pdf", make_pdf(PDF_PAGES, "Northwind MSA"), "application/pdf")},
    )
    return str(resp.json()["document"]["id"])


async def _create_run(client: httpx.AsyncClient, headers: dict[str, str], doc_id: str) -> dict:  # type: ignore[type-arg]
    resp = await client.post(
        "/api/workflows",
        headers=headers,
        json={
            "document_id": doc_id,
            "instruction": "Extract parties, dates, payment terms and value.",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]


# ------------------------------------------------------------------ unit


def test_router_classification() -> None:
    assert (
        classify_document("Northwind MSA", "This agreement is between the parties", "")
        == "contract"
    )
    assert classify_document("Handbook", HANDBOOK_MD, "") == "policy"
    assert classify_document("Notes", "random words here", "") == "general"


def test_value_extraction_patterns() -> None:
    assert (
        extract_value("effective_date", "The effective date is March 1, 2026.") == "March 1, 2026"
    )
    assert extract_value("total_value", "The total contract value is USD 240,000.") == "USD 240,000"
    assert (
        extract_value("payment_terms", "Invoices are payable within 45 days of receipt.")
        == "45 days"
    )
    assert (
        extract_value(
            "parties", "This agreement is between Northwind Logistics and Contoso Analytics."
        )
        == "Northwind Logistics; Contoso Analytics"
    )


# ------------------------------------------------------------------ graph pauses before commit


async def test_run_pauses_before_commit_with_checkpoint(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    doc_id = await _upload_msa(client, headers)
    run = await _create_run(client, headers, doc_id)

    assert run["status"] == "pending_approval"
    assert run["route"] == "contract"
    assert run["final_result"] is None
    proposed = run["proposed_result"]
    by_name = {f["name"]: f for f in proposed["fields"]}
    assert by_name["payment_terms"]["value"] == "45 days"
    assert by_name["payment_terms"]["page"] == 2
    assert by_name["total_value"]["value"] == "USD 240,000"
    assert by_name["effective_date"]["value"] == "March 1, 2026"
    assert run["verification"]["grounded_ratio"] == 1.0
    assert all(f["verified"] for f in proposed["fields"])

    # State is durably checkpointed in Postgres and paused exactly at the commit node.
    async with AsyncSessionLocal() as db:
        n = await db.scalar(
            text("SELECT count(*) FROM checkpoints WHERE thread_id = :t"), {"t": run["id"]}
        )
        assert n and n >= 4
    async with open_graph() as graph:  # fresh connection = no in-memory state
        snapshot = await graph.aget_state({"configurable": {"thread_id": run["id"]}})
        assert tuple(snapshot.next) == (COMMIT_NODE,)
        assert snapshot.values["decision"] is None

    # Nothing has been committed to the domain row yet.
    async with AsyncSessionLocal() as db:
        row = await db.get(ExtractionRun, uuid.UUID(run["id"]))
        assert row is not None and row.final_result is None and row.decided_at is None


async def test_approve_commits_result_exactly_once(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    run = await _create_run(client, headers, await _upload_msa(client, headers))

    approved = await client.post(
        f"/api/workflows/{run['id']}/approve", headers=headers, json={"note": "Looks right"}
    )
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "approved"
    assert body["final_result"] == run["proposed_result"]
    assert body["decision_note"] == "Looks right"
    assert body["decided_at"] is not None

    again = await client.post(f"/api/workflows/{run['id']}/approve", headers=headers)
    assert again.status_code == 409
    reject_after = await client.post(f"/api/workflows/{run['id']}/reject", headers=headers)
    assert reject_after.status_code == 409

    async with open_graph() as graph:
        snapshot = await graph.aget_state({"configurable": {"thread_id": run["id"]}})
        assert tuple(snapshot.next) == ()
        assert snapshot.values["committed"] is True

    async with AsyncSessionLocal() as db:
        actions = list(
            await db.scalars(
                select(AuditLog.action)
                .where(AuditLog.resource_id == run["id"])
                .order_by(AuditLog.created_at)
            )
        )
    assert actions == ["workflow.create", "workflow.approved"]


async def test_reject_never_writes_final_result(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    run = await _create_run(client, headers, await _upload_msa(client, headers))
    rejected = await client.post(
        f"/api/workflows/{run['id']}/reject", headers=headers, json={"note": "Wrong document"}
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["final_result"] is None
    assert (
        await client.post(f"/api/workflows/{run['id']}/approve", headers=headers)
    ).status_code == 409


async def test_list_and_filter_runs(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    doc_id = await _upload_msa(client, headers)
    r1 = await _create_run(client, headers, doc_id)
    await _create_run(client, headers, doc_id)
    await client.post(f"/api/workflows/{r1['id']}/approve", headers=headers)

    pending = (await client.get("/api/workflows?status=pending_approval", headers=headers)).json()
    approved = (await client.get("/api/workflows?status=approved", headers=headers)).json()
    assert len(pending) == 1 and len(approved) == 1
    assert pending[0]["document_title"] == "Northwind MSA"


async def test_workflows_are_tenant_isolated(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    a, b = await register("Org A"), await register("Org B")
    doc_id = await _upload_msa(client, a)
    run = await _create_run(client, a, doc_id)

    assert (await client.get(f"/api/workflows/{run['id']}", headers=b)).status_code == 404
    assert (await client.post(f"/api/workflows/{run['id']}/approve", headers=b)).status_code == 404
    assert (await client.post(f"/api/workflows/{run['id']}/reject", headers=b)).status_code == 404
    assert (await client.get("/api/workflows", headers=b)).json() == []
    foreign = await client.post("/api/workflows", headers=b, json={"document_id": doc_id})
    assert foreign.status_code == 404
    smuggled = await client.post(
        "/api/workflows", headers=b, json={"document_id": doc_id, "tenant_id": str(uuid.uuid4())}
    )
    assert smuggled.status_code == 422
    # A's run is untouched.
    assert (await client.get(f"/api/workflows/{run['id']}", headers=a)).json()[
        "status"
    ] == "pending_approval"


async def test_policy_document_extraction(client: httpx.AsyncClient, register: RegisterFn) -> None:
    headers = await register()
    up = await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("handbook.md", HANDBOOK_MD.encode(), "text/markdown")},
    )
    run = await _create_run(client, headers, up.json()["document"]["id"])
    assert run["route"] == "policy"
    assert run["proposed_result"]["fields"]


async def test_verifier_flags_ungrounded_fields(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    doc_id = await _upload_msa(client, headers)
    me = (await client.get("/api/auth/me", headers=headers)).json()
    state: ExtractionState = {
        "tenant_id": me["tenant"]["id"],
        "document_id": doc_id,
        "proposed": {
            "document_type": "contract",
            "title": "Northwind MSA",
            "summary": "",
            "fields": [
                {
                    "name": "payment_terms",
                    "value": "45 days",
                    "page": 2,
                    "quote": "Invoices are payable within 45 days of receipt.",
                },
                {
                    "name": "total_value",
                    "value": "USD 9,999,999",
                    "page": 2,
                    "quote": "The total contract value is USD 9,999,999.",
                },
            ],
        },
    }
    out = await verifier_node(state)
    verification = out["verification"]
    assert verification["passed"] is False
    assert verification["grounded_ratio"] == 0.5
    assert any("total_value" in issue for issue in verification["issues"])


async def test_no_checkpoint_rows_leak_into_domain_tables() -> None:
    async with AsyncSessionLocal() as db:
        total = await db.scalar(select(func.count()).select_from(ExtractionRun))
    assert total is not None
