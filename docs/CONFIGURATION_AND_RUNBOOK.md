# Configuration, Deployment & Operations Runbook

## 1. Environment Variables
See [.env.example](../.env.example) for the full list. Key production settings:
- `ENV=production` (disables dev `Base.metadata.create_all` in lifespan; Alembic manages schema).
- `DATABASE_URL=postgresql+asyncpg://<user>:<pass>@<host>:5432/<db>`
- `ABDM_CLIENT_ID`, `ABDM_CLIENT_SECRET`, `ABDM_HIP_ID`: real NHA credentials (stored only in secret manager / local `.env`).
- `INTERNAL_API_KEY`: strong random secret required via `X-API-Key` header on `/api/v1/*`.
- `ABDM_VERIFY_WEBHOOK_JWT=true` + `ABDM_JWT_JWKS_URL=https://dev.abdm.gov.in/gateway/v0.5/certs` (or static `ABDM_JWT_PUBLIC_KEY_PEM`): verifies ABDM callback Bearer JWTs. Use the `v0.5/certs` path (the `v3` certs endpoint currently returns HTTP 401).
- `ABDM_JWT_ALLOWED_ALGORITHMS=RS256,RS512`: allowed RSA signing algorithms for ABDM callback JWTs.
- `ABDM_VERIFY_CONSENT_SIGNATURE=true` + `ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM`: verifies consent artefact signatures.

## 2. Deployment (Docker / Multi-Replica)
```bash
docker compose up --build -d
```
- Container runs as non-root `appuser` (UID 10001) using multi-stage slim Python 3.12 image.
- `start.py` runs `alembic upgrade head` (set `SKIP_MIGRATIONS=1` on worker replicas when running migrations as a dedicated init job) and `os.execvp`s `uvicorn` so `SIGTERM` triggers graceful shutdown.
- Health probes:
  - Liveness: `GET /api/v1/health/live`
  - Readiness: `GET /api/v1/health/ready` (reports DB status + ABDM circuit breaker state)

## 3. Sandbox Registration & Certification Checklist
1. Expose the gateway on a public HTTPS URL.
2. Set `ABDM_CLIENT_ID`, `ABDM_CLIENT_SECRET`, `ABDM_HIP_ID` in `.env`.
3. Verify session auth: `python scripts/check_sandbox_credentials.py`
4. Register bridge URL: `python scripts/register_bridge_url.py https://<public-host>`
5. Run local E2E verification: `python scripts/sandbox_e2e_check.py`

## 4. Troubleshooting & Operations
- **Dead-Letter Queue (`/api/v1/dlq`)**:
  - Inspect failed outbound calls: `GET /api/v1/dlq?status=PENDING_RETRY`
  - Replay an event once ABDM recovers: `POST /api/v1/dlq/{event_id}/replay`
  - Discard an unrecoverable event: `POST /api/v1/dlq/{event_id}/discard`
- **Circuit Breaker `CIRCUIT_OPEN`**:
  - Triggered after `ABDM_CIRCUIT_BREAKER_FAILURE_THRESHOLD` consecutive 5xx/network errors.
  - Automatically transitions to `HALF_OPEN` after `ABDM_CIRCUIT_BREAKER_RECOVERY_SECONDS` and closes on the next successful call.
- **ABDM HTTP 403 HTML "Request blocked"**:
  - Edge/WAF IP block from `dev.abdm.gov.in`; run from an allowed Indian IP / deployed host.
- **ABDM `ABDM-1038` (Invalid Link Token)**:
  - Gateway automatically evicts the cached `link_tokens` row; next HIP-link request generates a fresh token.
