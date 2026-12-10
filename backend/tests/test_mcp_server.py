"""Streamable HTTP MCP server: auth, tenant-scoped resource, validated tool, timeout & step cap."""

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.core.config import get_settings
from app.mcp_server.server import build_mcp_app, create_mcp_server
from tests.conftest import RegisterFn
from tests.fixtures import PDF_PAGES, make_pdf

MCP_URL = "http://test/mcp"

McpFactory = Callable[[dict[str, str]], AbstractAsyncContextManager[Client]]


@pytest.fixture
def mcp_client() -> McpFactory:
    """Spin up a fresh MCP app in-process and connect a real Streamable HTTP client to it."""

    @asynccontextmanager
    async def _connect(headers: dict[str, str]) -> AsyncIterator[Client]:
        server = create_mcp_server()
        app = build_mcp_app(server)
        async with server.session_manager.run():
            transport = httpx2.ASGITransport(app=app)
            async with (
                httpx2.AsyncClient(
                    transport=transport, base_url="http://test", headers=headers, timeout=30
                ) as http_client,
                Client(
                    streamable_http_client(MCP_URL, http_client=http_client),
                    raise_exceptions=False,
                ) as client,
            ):
                yield client

    return _connect


async def _upload(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    resp = await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("msa.pdf", make_pdf(PDF_PAGES, "Northwind MSA"), "application/pdf")},
    )
    return str(resp.json()["document"]["id"])


async def test_mcp_requires_bearer_token() -> None:
    server = create_mcp_server()
    app = build_mcp_app(server)
    async with (
        server.session_manager.run(),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as raw,
    ):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        headers = {"Accept": "application/json, text/event-stream"}
        anon = await raw.post("/mcp", json=body, headers=headers)
        assert anon.status_code == 401
        forged = await raw.post(
            "/mcp", json=body, headers={**headers, "Authorization": "Bearer not-a-jwt"}
        )
        assert forged.status_code == 401


async def test_mcp_lists_tool_and_resource_template(
    register: RegisterFn, mcp_client: McpFactory
) -> None:
    headers = await register()
    async with mcp_client(headers) as client:
        tools = await client.list_tools()
        names = [t.name for t in tools.tools]
        assert names == ["create_extraction_task"]
        schema = tools.tools[0].input_schema
        assert set(schema["required"]) == {"document_id"}
        assert schema["properties"]["instruction"]["maxLength"] == 1000
        templates = await client.list_resource_templates()
        assert [t.uri_template for t in templates.resource_templates] == [
            "tracebase://documents/{document_id}"
        ]


async def test_mcp_resource_is_tenant_scoped(
    client: httpx.AsyncClient, register: RegisterFn, mcp_client: McpFactory
) -> None:
    a, b = await register(), await register()
    doc_id = await _upload(client, a)

    async with mcp_client(a) as mcp:
        result = await mcp.read_resource(f"tracebase://documents/{doc_id}")
        payload = json.loads(result.contents[0].text)  # type: ignore[union-attr]
        assert payload["title"] == "Northwind MSA"
        assert payload["page_count"] == 2
        assert payload["pages"][1]["citation"] == "[Northwind MSA, p. 2]"
        assert "45 days" in payload["pages"][1]["text"]

    async with mcp_client(b) as mcp:
        with pytest.raises(Exception) as excinfo:
            await mcp.read_resource(f"tracebase://documents/{doc_id}")
        assert "Northwind" not in str(excinfo.value)


async def test_mcp_tool_creates_pending_run(
    client: httpx.AsyncClient, register: RegisterFn, mcp_client: McpFactory
) -> None:
    headers = await register()
    doc_id = await _upload(client, headers)
    async with mcp_client(headers) as mcp:
        result = await mcp.call_tool(
            "create_extraction_task",
            {"document_id": doc_id, "instruction": "Extract payment terms and contract value"},
        )
    assert not result.is_error, result
    data = result.structured_content
    assert data is not None
    assert data["status"] == "pending_approval"
    assert data["fields_proposed"] >= 3

    # Visible via REST, attributed to MCP, and still waiting for a human.
    run = (await client.get(f"/api/workflows/{data['run_id']}", headers=headers)).json()
    assert run["source"] == "mcp"
    assert run["status"] == "pending_approval"
    assert run["final_result"] is None


async def test_mcp_tool_validates_input(
    client: httpx.AsyncClient, register: RegisterFn, mcp_client: McpFactory
) -> None:
    headers = await register()
    doc_id = await _upload(client, headers)
    async with mcp_client(headers) as mcp:
        short = await mcp.call_tool(
            "create_extraction_task", {"document_id": doc_id, "instruction": "x"}
        )
        assert short.is_error
        bad_uuid = await mcp.call_tool("create_extraction_task", {"document_id": "nope"})
        assert bad_uuid.is_error
        missing = await mcp.call_tool(
            "create_extraction_task", {"document_id": "00000000-0000-0000-0000-000000000000"}
        )
        assert missing.is_error


async def test_mcp_tool_cannot_touch_other_tenant(
    client: httpx.AsyncClient, register: RegisterFn, mcp_client: McpFactory
) -> None:
    a, b = await register(), await register()
    doc_id = await _upload(client, a)
    async with mcp_client(b) as mcp:
        result = await mcp.call_tool("create_extraction_task", {"document_id": doc_id})
    assert result.is_error
    assert (await client.get("/api/workflows", headers=a)).json() == []


async def test_mcp_tool_step_cap(
    client: httpx.AsyncClient,
    register: RegisterFn,
    mcp_client: McpFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await register()
    doc_id = await _upload(client, headers)
    monkeypatch.setattr(get_settings(), "mcp_max_steps", 2)
    async with mcp_client(headers) as mcp:
        result = await mcp.call_tool("create_extraction_task", {"document_id": doc_id})
    assert result.is_error
    assert "cap exceeded" in str(result.content)
    failed = (await client.get("/api/workflows?status=failed", headers=headers)).json()
    assert len(failed) == 1 and "cap exceeded" in failed[0]["error"]


async def test_mcp_tool_timeout(
    client: httpx.AsyncClient,
    register: RegisterFn,
    mcp_client: McpFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await register()
    doc_id = await _upload(client, headers)
    monkeypatch.setattr(get_settings(), "mcp_tool_timeout_seconds", 0.001)
    async with mcp_client(headers) as mcp:
        result = await mcp.call_tool("create_extraction_task", {"document_id": doc_id})
    assert result.is_error
    assert "timed out" in str(result.content)
