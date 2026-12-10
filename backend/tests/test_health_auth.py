import uuid

import httpx
import jwt

from app.core.config import get_settings
from tests.conftest import RegisterFn


async def test_health(client: httpx.AsyncClient) -> None:
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "connected"}


async def test_register_login_me_roundtrip(client: httpx.AsyncClient) -> None:
    email = f"alice-{uuid.uuid4().hex[:8]}@example.com"
    reg = await client.post(
        "/api/auth/register",
        json={"email": email, "password": "correct-horse", "organization": "Acme"},
    )
    assert reg.status_code == 201
    assert reg.json()["token_type"] == "bearer"

    login = await client.post(
        "/api/auth/login", json={"email": email.upper(), "password": "correct-horse"}
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    body = me.json()
    assert body["user"]["email"] == email
    assert body["tenant"]["name"] == "Acme"
    assert "password_hash" not in body["user"]


async def test_duplicate_registration_conflicts(client: httpx.AsyncClient) -> None:
    email = f"dup-{uuid.uuid4().hex[:8]}@example.com"
    payload = {"email": email, "password": "password123", "organization": "Dup"}
    assert (await client.post("/api/auth/register", json=payload)).status_code == 201
    assert (await client.post("/api/auth/register", json=payload)).status_code == 409


async def test_login_wrong_password(client: httpx.AsyncClient) -> None:
    email = f"bob-{uuid.uuid4().hex[:8]}@example.com"
    await client.post(
        "/api/auth/register",
        json={"email": email, "password": "password123", "organization": "Bob Co"},
    )
    resp = await client.post("/api/auth/login", json={"email": email, "password": "nope-nope"})
    assert resp.status_code == 401
    unknown = await client.post(
        "/api/auth/login", json={"email": "ghost@example.com", "password": "whatever1"}
    )
    assert unknown.status_code == 401


async def test_me_requires_valid_token(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/auth/me")).status_code == 401
    bad = await client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert bad.status_code == 401


async def test_forged_and_expired_tokens_rejected(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    token = headers["Authorization"].split()[1]
    claims = jwt.decode(token, options={"verify_signature": False})

    forged = jwt.encode(claims, "x" * 40, algorithm="HS256")
    resp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert resp.status_code == 401

    settings = get_settings()
    expired = jwt.encode({**claims, "exp": 1}, settings.jwt_secret, algorithm="HS256")
    resp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401

    none_alg = jwt.encode(claims, key="", algorithm="none")
    resp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {none_alg}"})
    assert resp.status_code == 401


async def test_register_validation(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/auth/register",
        json={"email": "not-an-email", "password": "short", "organization": "X"},
    )
    assert resp.status_code == 422


async def test_oauth_exchange_disabled_without_secret(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/auth/oauth/exchange",
        json={"email": "oauth@example.com"},
        headers={"X-Exchange-Secret": "anything"},
    )
    assert resp.status_code == 404
