# Medtatvaa ABDM Gateway

A standalone ABDM (Ayushman Bharat Digital Mission) gateway for Medtatvaa Healthkare Pvt. Ltd. It connects the clinic's ultrasound reporting software (MistiqRad and iMagic Neo) to ABDM as a Health Information Provider (HIP): patient discovery, care-context linking, consent handling, and encrypted FHIR R4 diagnostic report transfer.

HIP side only. M1 (ABHA Address Mobile OTP) and M2 (HIP linking, consent, encrypted FHIR R4 transfer) are live-verified against ABDM Sandbox. M3 (HIU) is out of scope.

## Status

- **v1.0.0 complete**: Full ABDM v3 HIP lifecycle (discovery, user-initiated linking, HIP-initiated link-token linking, consent state machine, NRCeS FHIR R4 6.5.0 assembly & strict validator, Fidelius Curve25519 + HKDF-SHA256 + AES-256-GCM encryption, Health Information Request → encrypted data push → transfer notify), ABHA M1 v3 Mobile OTP, hardening (webhook JWT & consent signature auth, internal API-key auth, exponential backoff retry & DLQ, circuit breaker, health probes, PHI log masking, security headers, non-root multi-stage Docker), and handover docs.
- Documentation:
  - [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
  - [docs/INTEGRATION_GUIDE.md](docs/INTEGRATION_GUIDE.md)
  - [docs/FHIR_MAPPING.md](docs/FHIR_MAPPING.md)
  - [docs/CONFIGURATION_AND_RUNBOOK.md](docs/CONFIGURATION_AND_RUNBOOK.md)
  - [docs/HANDOVER.md](docs/HANDOVER.md) and [AGENTS.md](AGENTS.md)

## Stack

Python 3.12, FastAPI 0.115, Pydantic v2, async SQLAlchemy 2.0 with Alembic, SQLite for dev and PostgreSQL 16 (`asyncpg`, verified in Docker) as the production target, httpx, cryptography, pytest with pytest-asyncio, Docker Compose.

## Quickstart

```powershell
git clone https://github.com/Addy0312/medtatvaa-abdm-gateway.git
cd medtatvaa-abdm-gateway
python -m venv venv
.\venv\Scripts\Activate.ps1        # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt    # or requirements-dev.txt for ruff/mypy
copy .env.example .env             # macOS/Linux: cp .env.example .env
python start.py                    # runs alembic upgrade head, then uvicorn on port 8000
```

API docs: http://localhost:8000/docs. Health check: `GET /api/v1/health`.

Docker (Gateway + PostgreSQL 16): `docker compose up -d --build` (reads `.env`; Postgres exposed on `localhost:5433`, Gateway on `localhost:8000`).

## Configuration

All settings come from `.env`, which is gitignored and must never be committed. See [.env.example](.env.example) for the full list with comments. The ABDM sandbox client ID and secret come from the ABDM sandbox portal and stay only in your local `.env`.

## Tests

```powershell
pytest
```

447 passed, 1 skipped (optional `abdm_ecdh` interop), `ruff check .` clean, `mypy app` clean. Consolidated feature-by-feature verification lives in [docs/VERIFICATION.md](docs/VERIFICATION.md) and live ABDM Sandbox proof lives in [docs/sandbox-evidence.md](docs/sandbox-evidence.md).

## Project layout

```
app/
  api/v1/        internal versioned API for the clinic software
                 (patients, care contexts, records, transactions, ABHA, HIP link, health)
  api/v3/        ABDM-facing v3 callbacks (discovery, linking, HIP linking, consent)
  abdm/          ABDM gateway client and v3 session manager
  core/          config, database, exceptions
  models/        SQLAlchemy entities
  schemas/       Pydantic schemas: canonical report, FHIR and ABDM payloads
  services/      linking, consent, discovery, FHIR builders + NRCeS validator,
                 Fidelius Curve25519 crypto, OTP
migrations/      Alembic migrations
mock_client/     mock iMagic/MistiqRad client
scripts/         sandbox and docs utilities
tests/           pytest suite (unit + integration)
docs/            handover context, per-day verification, OpenAPI + Postman exports, samples
```

## Utility scripts

- `python scripts/check_sandbox_credentials.py` - check the sandbox client ID/secret against the real v3 session endpoint
- `python scripts/verify_sandbox_auth.py` - verify sandbox auth end to end
- `python scripts/register_bridge_url.py` - register this gateway's public callback URL with the sandbox
- `python scripts/validate_fhir_bundle.py` - validate a FHIR R4 DocumentBundle JSON file
- `python scripts/fidelius_selfcheck.py` - Fidelius Curve25519 keypair/ECDH self-check
- `python scripts/export_docs.py` - regenerate the OpenAPI/Postman exports in `docs/`
