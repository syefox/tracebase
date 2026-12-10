"""Tenant isolation: identities and data never cross tenant boundaries."""

import uuid

import httpx
import jwt

from app.core.config import get_settings
from tests.conftest import RegisterFn


async def test_each_registration_gets_its_own_tenant(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    a = await register("Tenant A")
    b = await register("Tenant B")
    me_a = (await client.get("/api/auth/me", headers=a)).json()
    me_b = (await client.get("/api/auth/me", headers=b)).json()
    assert me_a["tenant"]["id"] != me_b["tenant"]["id"]
    assert me_a["tenant"]["name"] == "Tenant A"
    assert me_b["tenant"]["name"] == "Tenant B"


async def test_token_with_swapped_tenant_claim_is_rejected(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    """A validly signed token whose tid does not match the user's tenant is refused."""
    a = await register("Tenant A")
    b = await register("Tenant B")
    me_b = (await client.get("/api/auth/me", headers=b)).json()
    claims_a = jwt.decode(a["Authorization"].split()[1], options={"verify_signature": False})
    claims_a["tid"] = me_b["tenant"]["id"]
    settings = get_settings()
    tampered = jwt.encode(claims_a, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    resp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered}"})
    assert resp.status_code == 401


async def test_token_for_unknown_user_is_rejected(client: httpx.AsyncClient) -> None:
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "tid": str(uuid.uuid4()),
            "iss": settings.jwt_issuer,
            "exp": 4_102_444_800,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    resp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


async def test_tenant_id_in_request_body_is_rejected(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/auth/register",
        json={
            "email": f"evil-{uuid.uuid4().hex[:6]}@example.com",
            "password": "password123",
            "organization": "Evil",
            "tenant_id": str(uuid.uuid4()),
        },
    )
    assert resp.status_code == 422


async def test_domain_tables_are_tenant_scoped() -> None:
    """Schema guard: every domain table has a non-null, indexed tenant_id FK."""
    from sqlalchemy import inspect

    from app.core.db import engine

    async with engine.connect() as conn:

        def _inspect(sync_conn):  # type: ignore[no-untyped-def]
            insp = inspect(sync_conn)
            out = {}
            for table in ("users", "documents", "chunks", "extraction_runs", "audit_logs"):
                cols = {c["name"]: c for c in insp.get_columns(table)}
                fks = insp.get_foreign_keys(table)
                idx = insp.get_indexes(table)
                out[table] = (
                    cols["tenant_id"]["nullable"],
                    any(
                        fk["referred_table"] == "tenants"
                        and fk["constrained_columns"] == ["tenant_id"]
                        for fk in fks
                    ),
                    any(i["column_names"][:1] == ["tenant_id"] for i in idx),
                )
            return out

        result = await conn.run_sync(_inspect)
    for table, (nullable, has_fk, has_index) in result.items():
        assert nullable is False, table
        assert has_fk, table
        assert has_index, table


# ---------------------------------------------------------------- document & RAG isolation


async def test_documents_are_invisible_across_tenants(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    from tests.fixtures import HANDBOOK_MD

    a, b = await register("Tenant A"), await register("Tenant B")
    up = await client.post(
        "/api/documents/upload",
        headers=a,
        files={"file": ("handbook.md", HANDBOOK_MD.encode(), "text/markdown")},
    )
    doc_id = up.json()["document"]["id"]

    assert (await client.get("/api/documents", headers=b)).json() == []
    assert (await client.get(f"/api/documents/{doc_id}", headers=b)).status_code == 404
    assert (await client.get(f"/api/documents/{doc_id}/pages/1", headers=b)).status_code == 404
    assert (await client.delete(f"/api/documents/{doc_id}", headers=b)).status_code == 404

    question = {"question": "How many days of paid annual leave do employees accrue?"}
    assert (await client.post("/api/chat", headers=a, json=question)).json()["abstained"] is False
    leaked = (await client.post("/api/chat", headers=b, json=question)).json()
    assert leaked["abstained"] is True and leaked["citations"] == []

    targeted = (
        await client.post("/api/chat", headers=b, json={**question, "document_ids": [doc_id]})
    ).json()
    assert targeted["abstained"] is True

    # Still intact for the owner.
    assert (await client.get(f"/api/documents/{doc_id}", headers=a)).status_code == 200


async def test_chat_rejects_tenant_id_in_body(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    a = await register()
    resp = await client.post(
        "/api/chat", headers=a, json={"question": "hi", "tenant_id": str(uuid.uuid4())}
    )
    assert resp.status_code == 422
