# Verification Report — Medtatvaa ABDM Gateway (v1.0.0)

Feature-oriented verification summary covering static analysis, automated tests, cryptography, FHIR R4 conformance, PostgreSQL 16 + Docker runtime, and live ABDM Sandbox execution.

## 1. Static Analysis & Automated Test Suite
- **Linter (`ruff check .`):** 0 errors.
- **Type Checking (`mypy app`):** 0 errors across all 53 source modules (SQLAlchemy 2.0 `Mapped` models).
- **Test Suite (`pytest -q`):** **447 passed, 1 skipped** (optional `abdm_ecdh` third-party interop test).

## 2. Persistence, Idempotency & Migrations
- **PostgreSQL 16 & SQLite:** All 9 Alembic migrations (`f5d1f786413e` → `20261206_0024`) verified via `alembic upgrade head`, downgrade/upgrade roundtrip, offline SQL compilation (`--sql` for both SQLite and PostgreSQL), and live PostgreSQL 16 inside Docker (`medtatvaa_abdm_postgres`).
- **Idempotency Contract:** Enforced via `x-idempotency-key` on `/api/v1/*` and `REQUEST-ID` on `/api/v3/*` with SHA-256 `request_hash` validation (identical replays return the existing outcome; mutated payloads under the same key return `409 Conflict`).

## 3. NRCeS FHIR R4 6.5.0 Mapping & Validation
- **Builders & Assembler:** Generates deterministic `DocumentBundle` containing `Composition`, `Patient`, `Organization`, `Practitioner`, `DiagnosticReportImaging`, Findings & Impression `Observation`s, `ImagingStudy` (`StudyInstanceUID`), and PDF attachment across DICOM modalities (`US`, `CT`, `MR`, `CR`, `DX`, `XA`, `NM`, `PT`, `MG`, `OT`).
- **Validator (`scripts/validate_fhir_bundle.py docs/samples/diagnostic-report-bundle.json`):**
  - Result: `valid=True, blocking_errors=0, warnings=1` (`DIAGNOSTIC_REPORT_MEDIA_MISSING` — deferred by approved v1 policy; `--strict` flag available for certification checks).
  - XHTML narrative XSS protection blocks `<script>`, `on*` handlers, and active URI schemes.
- **Official HL7 FHIR Validator (`validator_cli.jar` v7.0.10 + NRCeS `ndhm.in#6.5.0`):** Committed in [evidence/hl7-fhir-validation.md](evidence/hl7-fhir-validation.md) and [evidence/hl7-fhir-validation-outcome.json](evidence/hl7-fhir-validation-outcome.json) (0 unexpected structural errors; only the approved `DiagnosticReport.media` 1..* deferral).

## 4. Fidelius Cryptography (Weierstrass Curve25519 + HKDF-SHA256 + AES-256-GCM)
- **Self-Check (`scripts/fidelius_selfcheck.py`):** `PASS (keygen=OK, handshake=OK, oracle_checks=25/25, aes_gcm=OK)`.
- **Java Fidelius Interoperability:** Verified **live** against NHA's official ABDM Sandbox HIU/PHR server (`X.509` ASN.1 DER `SubjectPublicKeyInfo` public key encoding + HKDF-SHA256 + AES-256-GCM decrypted and rendered natively on `phrsbx.abdm.gov.in`).

## 5. Security & Resilience Controls
- **Authentication & Authorization:** Fail-closed production startup guard (`ENV not in {"local", "test"}`), constant-time `X-API-Key` on `/api/v1/*`, RS256/RS512/HS256 Bearer JWT with finite `exp` + algorithm-confusion protection + TTL-cached JWKS/`kid` on `/api/v3/*`, raw-JSON RSA-SHA256 consent signature verification, and SSRF protection on `dataPushUrl`.
- **Reliability & Privacy:** Single-probe `HALF_OPEN` `CircuitBreaker` isolated from third-party HIU pushes, capped jittered exponential backoff retries wired into outbound v3 dispatches, persistent DLQ (`/api/v1/dlq`) with atomic `PENDING_RETRY → REPLAYING` locks, pure-ASGI streaming 15 MiB body limit, and `RedactingFormatter` PHI/secret log redaction (including tracebacks).

## 6. Clean-Machine Docker & Live ABDM Sandbox Proof
- **Clean-Machine Check:** Fresh `git clone` → `cp .env.example .env` → `docker compose up -d --build` → `/api/v1/health` (`database: connected`) and `/api/v1/health/ready` (`CLOSED`) verified.
- **Live ABDM Sandbox (M1 + M2):** Full redacted logs and live ABHA PHR rendered report screenshot are archived in [sandbox-evidence.md](sandbox-evidence.md).
