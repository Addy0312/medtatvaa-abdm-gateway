import asyncio
import os
import sys
from unittest.mock import patch

# Ensure repository root is importable when run from anywhere
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.abdm.session import AbdmSessionManager, _build_session_url
from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException, AbdmUnavailableException


_PLACEHOLDER_IDS = {"", "mock_client_id", "changeme", "your_client_id", "replace_me"}
_PLACEHOLDER_SECRETS = {"", "mock_client_secret", "changeme", "your_client_secret", "replace_me"}


def _mask_client_id(client_id: str | None) -> str:
    if not client_id:
        return "len=0, prefix=none"
    prefix = client_id[:4]
    return f"len={len(client_id)}, prefix={prefix}"


def _classify_auth_failure(message: str) -> tuple[str, str, str]:
    lower = message.lower()
    if "abdm-1015" in lower or "granttype" in lower:
        return (
            "BODY_REFUSED",
            "ABDM rejected the session request body (ABDM-1015).",
            "Verify grantType is client_credentials and ABDM_SESSION_PATH is /api/hiecm/gateway/v3/sessions.",
        )
    return (
        "WRONG_CREDENTIALS",
        "ABDM rejected the client credentials for this environment.",
        "Check ABDM_CLIENT_ID and ABDM_CLIENT_SECRET in .env against your ABDM sandbox portal.",
    )


def _classify_unavailable_failure(message: str) -> tuple[str, str, str]:
    lower = message.lower()
    if "abdm-1027" in lower:
        return (
            "RATE_LIMITED",
            "ABDM enforced a 24-hour rate block (ABDM-1027); do not retry.",
            "Wait for the 24-hour block window to expire before running checks again.",
        )
    if "abdm-1022" in lower or "429" in lower or "rate limit" in lower:
        return (
            "RATE_LIMITED",
            "ABDM session endpoint rate limit was reached.",
            "Wait a few minutes before running this script again; avoid repeated calls.",
        )
    if "request blocked" in lower or "403" in lower or "edge/waf" in lower:
        return (
            "EDGE_BLOCKED",
            "Edge/WAF blocked the request; this is not a credentials verdict.",
            "Check network/IP access, VPN/proxy settings, or ABDM sandbox IP allowlisting.",
        )
    if "network error" in lower:
        return (
            "NETWORK_ERROR",
            "Could not reach the ABDM gateway over the network.",
            "Check DNS, outbound HTTPS access to the ABDM host, and firewall/proxy settings.",
        )
    return (
        "SERVICE_ERROR",
        "ABDM gateway returned a server or service error.",
        "Retry later and check ABDM sandbox service status.",
    )


async def run_check() -> int:
    base_url = _build_session_url(settings.ABDM_BASE_URL, settings.ABDM_SESSION_PATH)
    cm_id = settings.ABDM_CM_ID
    client_id = settings.ABDM_CLIENT_ID
    client_secret = settings.ABDM_CLIENT_SECRET

    print("ABDM v3 Sandbox Credentials Check")
    print(f"Base URL: {base_url}")
    print(f"X-CM-ID: {cm_id}")
    print(f"Client ID: {_mask_client_id(client_id)}")

    cid_clean = (client_id or "").strip()
    csec_clean = (client_secret or "").strip()
    if cid_clean.lower() in _PLACEHOLDER_IDS or csec_clean.lower() in _PLACEHOLDER_SECRETS:
        print("Outcome: BAD_CONFIG")
        print("Detail: ABDM_CLIENT_ID or ABDM_CLIENT_SECRET is missing or still set to a placeholder.")
        print("Next step: Set real sandbox credentials in .env and re-run this script.")
        return 2

    mgr = AbdmSessionManager()
    call_count = 0

    # Enforce at most one HTTP call per check run
    import httpx

    original_post = httpx.AsyncClient.post

    async def single_shot_post(self, *args, **kwargs):
        nonlocal call_count
        if call_count >= 1:
            raise RuntimeError("More than one HTTP session call attempted.")
        call_count += 1
        return await original_post(self, *args, **kwargs)

    try:
        with patch.object(httpx.AsyncClient, "post", new=single_shot_post):
            await mgr.get_valid_token()
        print("Outcome: OK")
        print(f"ExpiresIn: {mgr._last_expires_in}")
        print("Detail: Session token exchange succeeded.")
        print("Next step: Credentials are valid for sandbox v3 session calls.")
        return 0
    except AbdmAuthFailedException as exc:
        category, detail, next_step = _classify_auth_failure(exc.message)
        print(f"Outcome: {category}")
        print(f"Detail: {detail}")
        print(f"Next step: {next_step}")
        return 1
    except AbdmUnavailableException as exc:
        category, detail, next_step = _classify_unavailable_failure(exc.message)
        print(f"Outcome: {category}")
        print(f"Detail: {detail}")
        print(f"Next step: {next_step}")
        return 1
    except Exception as exc:
        print("Outcome: UNEXPECTED_ERROR")
        print(f"Detail: {type(exc).__name__}: {str(exc)[:200]}")
        print("Next step: Check local configuration and network stack.")
        return 1


def main() -> int:
    return asyncio.run(run_check())


if __name__ == "__main__":
    sys.exit(main())
