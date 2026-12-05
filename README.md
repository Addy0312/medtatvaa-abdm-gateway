# Medtatvaa ABDM Gateway

A standalone ABDM (Ayushman Bharat Digital Mission) gateway for Medtatvaa Healthkare Pvt. Ltd. It connects the clinic's ultrasound reporting software (MistiqRad and iMagic Neo) to ABDM as a Health Information Provider (HIP): patient discovery, care-context linking, consent handling, and encrypted FHIR R4 diagnostic report transfer.

HIP side only. M1 (ABHA verification) is a working mock for now. M3 (HIU) is out of scope.

## Status

- Days 1 to 19 of the 40-day plan are done, plus the migration of all M2 flows from ABDM v0.5 to v3: 396 tests passing.
- Not started: Days 20 to 24 (encrypted data transfer end to end), hardening (Days 25 to 32), production prep and handover (Days 33 to 40).
- Full project context, open issues and the remaining plan: [docs/HANDOVER.md](docs/HANDOVER.md).
- Working rules for AI coding agents in this repo: [AGENTS.md](AGENTS.md).

## Stack

Python 3.12 (verified on 3.10), FastAPI 0.115, Pydantic v2, async SQLAlchemy 2.0 with Alembic, SQLite for dev and Postgres (asyncpg) as the production target, httpx, cryptography, pytest with pytest-asyncio, Docker.

## Quickstart

```powershell
git clone https://github.com/Addy0312/medtatvaa-abdm-gateway.git
cd medtatvaa-abdm-gateway
python -m venv venv
.\venv\Scripts\Activate.ps1        # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env             # macOS/Linux: cp .env.example .env
python start.py                    # runs alembic upgrade head, then uvicorn on port 8000
```

API docs: http://localhost:8000/docs. Health check: `GET /api/v1/health`.

Docker: `docker compose up --build` (reads `.env`).

## Configuration

All settings come from `.env`, which is gitignored and must never be committed. See [.env.example](.env.example) for the full list with comments. The ABDM sandbox client ID and secret come from the ABDM sandbox portal and stay only in your local `.env`.

## Tests

```powershell
pytest
```

396 tests as of `master` `9737556`. Per-day verification notes live in `docs/` (`day15-repair-verification.md`, `day16-verification.md` through `day19-verification.md`, `v3-migration-verification.md`, `sandbox-session-check.md`).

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
