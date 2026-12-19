# Architecture Overview — Medtatvaa ABDM Gateway (v1.0.0)

## 1. System Role & Scope
The Medtatvaa ABDM Gateway is a standalone **Health Information Provider (HIP)** service bridging Medtatvaa's clinic ultrasound applications (**iMagic Neo** and **MistiqRad**) with the Ayushman Bharat Digital Mission (ABDM) v3 HIE-CM gateway.
- **In scope**: M1 ABHA verification (mock active + live v3 RSA-OAEP client scaffolded), M2 discovery, user-initiated linking, HIP-initiated link-token linking, consent artefact management, NRCeS FHIR R4 6.5.0 DocumentBundle assembly & strict validation, Fidelius Weierstrass Curve25519 + HKDF-SHA256 + AES-256-GCM encryption, and ABDM v3 Health Information data transfer (`request` → `on-request` → encrypted `dataPushUrl` push → `notify`).
- **Out of scope**: M3 (Health Information User / HIU).

## 2. Architectural Decision Record: Direct Integration vs. Official NHA Wrapper
- **Decision**: **Direct ABDM v3 Integration (Option B)** in Python/FastAPI (approved per `Intern_Next_Steps_Checklist.docx` §3).

### Side-by-Side Comparison

| Evaluation Dimension | Option A: Official NHA HIP/HIU Wrapper | Option B: Direct ABDM v3 Gateway (Chosen) |
|---|---|---|
| **1. Coverage of Required M1/M2 Flows** | Ships general-purpose M1/M2/M3 scaffolding, but still requires custom clinic mapping, consent/care-context adapters, and tuning for v3 endpoints. | Implements the exact agreed v1 scope directly: M1 ABHA v3 Mobile OTP (`/phr/web/login/abha/*`) and full M2 HIP lifecycle (discovery, user- & HIP-initiated linking, consent notify, HI request, encrypted push, notify). |
| **2. FHIR Support** | Forces mapping into wrapper-specific intermediate models; opaque error handling on NRCeS IG changes. | Full deterministic control over Medtatvaa's canonical ultrasound JSON → NRCeS 6.5.0 FHIR R4 (`DocumentBundle`, `DiagnosticReportImaging`, `ImagingStudy` with `StudyInstanceUID`), validated via official HL7 `validator_cli.jar`. |
| **3. Cryptography** | Bundles Java Fidelius internally (black-box); harder to inspect/test alongside Python services. | Native Python Weierstrass Curve25519 (`X.509` DER SPKI) + HKDF-SHA256 + AES-256-GCM (`app/services/fidelius_crypto.py`), verified live against NHA Java HIU/PHR. |
| **4. Callbacks, State, Idempotency & DLQ** | Wrapper manages internal queues with limited visibility into clinic-side `x-idempotency-key` contracts. | End-to-end SHA-256 payload-conflict idempotency (`409`), persistent transaction/consent state machines, exponential backoff retries, circuit breaker, and replayable DLQ (`/api/v1/dlq`). |
| **5. Operational Complexity & Footprint** | Requires JVM (Java 17+ / Spring Boot), separate wrapper container + wrapper database alongside clinic stack. | Single lightweight Python 3.12 / FastAPI container + PostgreSQL 16; matches Medtatvaa's clinic Docker stack and scales statelessly per `ABDM_HIP_ID` / facility. |
| **6. Maintainability & ABDM Spec Drift** | Upstream wrapper updates can lag behind NHA v3 spec changes (e.g., `curve25519` casing, `/phr/web/login/abha/*` paths) and require Java/Spring Boot expertise. | Pure Python/FastAPI/SQLAlchemy/Alembic stack with 447 automated tests; Medtatvaa can patch v3 endpoint or payload quirks in minutes with targeted tests. |
| **7. Debuggability & End-to-End Tracing** | Failures span two hops (FastAPI ↔ Java Wrapper ↔ ABDM), obscuring raw NHA payloads, headers, and callback correlation. | Direct single-process tracing from Medtatvaa `transaction_id` to every raw ABDM request/callback, with structured PHI-redacted logs and deterministic replayable DLQ inspection. |
| **8. Licensing & Security (WASA Readiness)** | Upstream open-source wrapper license compliance/attribution and a larger third-party Java dependency surface to audit and patch during CERT-In WASA. | 100% Medtatvaa-owned source code with permissive, minimal pinned Python dependencies (MIT/BSD/Apache-2.0); explicit RS256/RS512 JWT/JWKS, consent RSA signature, SSRF guard, and PHI log redaction. |

## 3. High-Level Data Flow
1. **Clinic → Gateway (`/api/v1`)**: Registers patient/care contexts and submits canonical ultrasound JSON (`POST /api/v1/records/diagnostic-report`) with `x-idempotency-key`.
2. **ABDM → Gateway (`/api/v3`)**:
   - `POST /api/v3/hip/patient/care-context/discover` → outbound `on-discover`
   - `POST /api/v3/hip/link/care-context/init` & `confirm` → outbound `on-init` / `on-confirm`
   - `POST /api/v3/hip/token/on-generate-token` & `/api/v3/link/on_carecontext` (HIP-initiated)
   - `POST /api/v3/consent/request/hip/notify` → outbound `consent/v3/request/hip/on-notify`
   - `POST /api/v3/hip/health-information/request` → outbound `on-request` → FHIR bundle assembly + validation + Fidelius AES-256-GCM encryption → push to HIU `dataPushUrl` → outbound `health-information/notify`.

## 4. Persistence Model (Alembic Revisions `f5d1f786413e` → `20261206_0024`)
- `gateway_transactions`: idempotent transaction state machine (`CREATED`, `PENDING`, `LINKED`, `SHARED`, `COMPLETED`, `FAILED_RETRYABLE`, `FAILED_FINAL`) with SHA-256 `request_hash` payload-conflict enforcement (`409`).
- `patients`: registered local patient records (`local_patient_id`, `abha_address`, `name`, `gender`, `year_of_birth`, `mobile`).
- `care_contexts`: local patient/study references mapped to lowercased `abha_address`.
- `link_sessions`: HMAC-SHA256 hashed OTP sessions with 15-minute expiry and atomic 3-attempt lockout.
- `link_tokens`: 180-day ABDM v3 HIP link tokens (evicted on `ABDM-1038`).
- `consent_artefacts`: consent state machine (`REVOKED`/`EXPIRED`/`DENIED` are terminal and cannot be resurrected by replayed `GRANTED`).
- `diagnostic_reports`: canonical ultrasound/imaging JSON keyed by `(abha_address, care_context_reference, local_report_id)`.
- `health_information_requests`: HI request lifecycle & push counts.
- `dead_letter_events`: failed outbound ABDM dispatches with replay header metadata (`include_hip_id`, `headers_json`) and atomic `PENDING_RETRY → REPLAYING` locks.

## 5. Resilience & Security Controls
- **Inbound Auth**: Fail-closed startup validation outside `local`/`test`; RS256/RS512/HS256 Bearer JWT verification with finite `exp` requirement, algorithm-confusion protection, and TTL-cached JWKS/`kid` lookup (`ABDM_VERIFY_WEBHOOK_JWT`, `ABDM_JWT_JWKS_URL`); raw-JSON RSA-SHA256 consent signature verification (`ABDM_VERIFY_CONSENT_SIGNATURE`); constant-time `X-API-Key` enforcement on `/api/v1/*` (`INTERNAL_API_KEY`).
- **Outbound Resilience & SSRF Guard**: Pooled `httpx.AsyncClient`, lock-protected 401 token invalidation, 3-state `CircuitBreaker` (single-probe `HALF_OPEN`, isolated from third-party HIU pushes), SSRF validation on `dataPushUrl`, capped jittered exponential backoff retries wired into v3 dispatches, and persistent DLQ (`/api/v1/dlq`).
- **Observability & Privacy**: Automatic `PhiSecretRedactionFilter` + `RedactingFormatter` on root, Uvicorn, and SQLAlchemy loggers redacting Bearer/JWT tokens, `SBX_` secrets, hyphenated secret headers, ABHA addresses/numbers, Aadhaar, OTPs, and mobiles (including tracebacks); Kubernetes `/api/v1/health/live` & `/api/v1/health/ready` probes; pure-ASGI streaming 15 MiB request body limit and security headers.
