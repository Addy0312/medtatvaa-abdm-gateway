"""Tests for Phase 6 Days 29-32: Postgres DDL compat, Circuit Breaker, Health Probes, ABHA v3, Security Middleware."""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateIndex, CreateTable

import app.models.entities  # noqa: F401
from app.abdm.abha_client import AbhaV3Client, encrypt_abha_v3_field
from app.abdm.circuit_breaker import CircuitBreaker
from app.abdm.client import AbdmClient, abdm_client
from app.abdm.session import AbdmSessionManager
from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app


@pytest_asyncio.fixture
async def client():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def _override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


def test_postgres_dialect_ddl_compilation_for_all_tables():
    """Day 29: Verify every ORM table and index compiles cleanly to PostgreSQL DDL."""
    pg_dialect = postgresql.dialect()
    table_names = set(Base.metadata.tables.keys())
    expected = {
        "gateway_transactions",
        "care_contexts",
        "link_sessions",
        "link_tokens",
        "consent_artefacts",
        "diagnostic_reports",
        "health_information_requests",
        "dead_letter_events",
    }
    assert expected.issubset(table_names)

    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=pg_dialect))
        assert f"CREATE TABLE {table.name}" in ddl
        for idx in table.indexes:
            idx_ddl = str(CreateIndex(idx).compile(dialect=pg_dialect))
            assert "CREATE" in idx_ddl


def test_circuit_breaker_state_transitions():
    cb = CircuitBreaker(failure_threshold=2, recovery_seconds=0.01)
    assert cb.state == CircuitBreaker.CLOSED
    assert cb.allow_request() is True

    cb.record_failure()
    assert cb.state == CircuitBreaker.CLOSED
    cb.record_failure()
    assert cb.state == CircuitBreaker.OPEN
    assert cb.allow_request() is False

    import time

    time.sleep(0.02)
    assert cb.state == CircuitBreaker.HALF_OPEN
    assert cb.allow_request() is True
    cb.record_success()
    assert cb.state == CircuitBreaker.CLOSED


@pytest.mark.asyncio
async def test_abdm_client_circuit_breaker_fast_fails_when_open():
    mgr = AbdmSessionManager()
    client = AbdmClient(session_mgr=mgr)
    client.circuit_breaker = CircuitBreaker(failure_threshold=1, recovery_seconds=60.0)
    client.circuit_breaker.record_failure()

    res = await client.request_json("POST", "/api/test", {})
    assert res["status_code"] == 503
    assert res["error_code"] == "CIRCUIT_OPEN"


@pytest.mark.asyncio
async def test_health_live_ready_and_security_headers(client: AsyncClient):
    abdm_client.circuit_breaker.reset()
    r_live = await client.get("/api/v1/health/live")
    assert r_live.status_code == 200
    assert r_live.json()["status"] == "alive"
    assert r_live.headers["x-content-type-options"] == "nosniff"
    assert r_live.headers["x-frame-options"] == "DENY"
    assert r_live.headers["cache-control"] == "no-store"

    r_ready = await client.get("/api/v1/health/ready")
    assert r_ready.status_code == 200
    assert r_ready.json()["status"] == "ready"
    assert r_ready.json()["abdm_circuit_breaker"]["state"] == "CLOSED"

    # Oversized Content-Length -> 413
    with patch.object(settings, "MAX_REQUEST_BODY_BYTES", 10):
        r_big = await client.post("/api/v1/patients", content=b"01234567890123456789")
    assert r_big.status_code == 413
    assert r_big.json()["error_code"] == "PAYLOAD_TOO_LARGE"


@pytest.mark.asyncio
async def test_abha_v3_client_rsa_oaep_and_otp_calls():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("utf-8")

    enc = encrypt_abha_v3_field("9876543210", pub_pem)
    dec = priv.decrypt(
        base64.b64decode(enc),
        padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA1()), algorithm=hashes.SHA1(), label=None),
    )
    assert dec.decode("utf-8") == "9876543210"

    mgr = AbdmSessionManager()
    client = AbhaV3Client(session_mgr=mgr)
    with (
        patch.object(mgr, "get_valid_token", new_callable=AsyncMock, return_value="tok-1"),
        patch.object(
            httpx.AsyncClient,
            "get",
            new_callable=AsyncMock,
            return_value=httpx.Response(200, json={"publicKey": pub_pem}),
        ),
        patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=httpx.Response(200, json={"txnId": "txn-123"}),
        ),
    ):
        res_req = await client.request_login_otp("user@sbx")
        assert res_req["status_code"] == 200
        assert res_req["body"]["txnId"] == "txn-123"
        res_ver = await client.verify_login_otp("txn-123", "123456")
        assert res_ver["status_code"] == 200
