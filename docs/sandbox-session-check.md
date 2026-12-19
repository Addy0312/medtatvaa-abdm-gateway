# ABDM v3 Sandbox Session Check

## What Changed

- Updated default `ABDM_SESSION_PATH` in `app/core/config.py` to `/api/hiecm/gateway/v3/sessions` and normalised `ABDM_BASE_URL` so a trailing `/gateway` suffix is stripped cleanly.
- Updated `AbdmSessionManager._fetch_new_token` in `app/abdm/session.py` to send `REQUEST-ID` (fresh UUID4 per call), `TIMESTAMP` (UTC ISO 8601 with milliseconds and `Z`), `X-CM-ID`, and `Content-Type: application/json` without an `Authorization` header, and to send `grantType: "client_credentials"` in the JSON body.
- Added handling for HTTP `200` and `202` responses, dynamic `expiresIn` (defaulting to `1200` if omitted), ABDM error codes (`900901`, `ABDM-1015`, `ABDM-1022`, `ABDM-1027`, `ABDM-9999`, `ABDM-1024`, bare or with trailing `: `), and HTML `403` edge/WAF blocks (`"Request blocked"`), without ever including secrets or tokens in errors or logs.
- Added `scripts/check_sandbox_credentials.py` and updated `scripts/verify_sandbox_auth.py` to run a single non-retrying check without printing secrets or token values.

## Windows PowerShell Steps

1. Open PowerShell in the repository root and activate your virtual environment:

   ```powershell
   .venv\Scripts\Activate.ps1
