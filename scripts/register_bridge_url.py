import argparse
import asyncio
import ipaddress
import os
import sys
from typing import Optional
from urllib.parse import urlparse

# Ensure repository root is importable when run from anywhere
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.abdm.client import abdm_client
from app.core.config import settings

CALLBACK_PATHS = [
    "/api/v3/hip/patient/care-context/discover",
    "/api/v3/hip/link/care-context/init",
    "/api/v3/hip/link/care-context/confirm",
    "/api/v3/hip/token/on-generate-token",
    "/api/v3/link/on_carecontext",
    "/api/v3/consent/request/hip/notify",
    "/api/v3/hip/health-information/request",
]


def _is_disallowed_host(host: str) -> bool:
    normalized = host.strip().lower().strip("[]")
    if not normalized:
        return True
    if normalized in {"localhost", "0.0.0.0", "localhost.localdomain"} or normalized.endswith(".localhost"):
        return True
    try:
        ip_obj = ipaddress.ip_address(normalized)
        return (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )
    except ValueError:
        return False


def validate_bridge_url(url: str, allow_http: bool = False, force: bool = False) -> str:
    """
    Validate and normalize the public ABDM bridge callback URL.
    Never appends callback paths; strips a trailing slash.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Bridge URL must be a non-empty string.")

    raw = url.strip()
    if any(ch.isspace() for ch in raw):
        raise ValueError("Bridge URL must not contain whitespace.")

    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme == "https":
        pass
    elif scheme == "http":
        if not allow_http:
            raise ValueError("Bridge URL must use https (pass --allow-http for local tunnel testing).")
    else:
        raise ValueError("Bridge URL must start with https:// (or http:// with --allow-http).")

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Bridge URL must not contain embedded userinfo credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("Bridge URL must not contain query parameters or fragments.")

    host = parsed.hostname
    if not host:
        raise ValueError("Bridge URL must include a valid host.")

    if not force and _is_disallowed_host(host):
        raise ValueError(
            f"Host '{host}' is not reachable by ABDM over the public internet (pass --force to override)."
        )

    clean_path = (parsed.path or "").rstrip("/")
    netloc = parsed.netloc
    return f"{scheme}://{netloc}{clean_path}"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Register the public ABDM v3 bridge callback URL."
    )
    parser.add_argument(
        "url",
        nargs="?",
        default=None,
        help="Public callback base URL (falls back to ABDM_CALLBACK_BASE_URL if omitted).",
    )
    parser.add_argument(
        "--allow-http",
        action="store_true",
        default=False,
        help="Allow http:// URLs for local tunnel testing (prints a warning).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Allow localhost or private IP addresses.",
    )
    return parser


async def _run_registration(url: str, allow_http: bool, force: bool) -> int:
    normalized_url = validate_bridge_url(url, allow_http=allow_http, force=force)
    if normalized_url.startswith("http://"):
        print("Warning: Using http:// instead of https:// is only intended for local tunnel testing.")
    result = await abdm_client.update_bridge_url(normalized_url)
    status_code = result.get("status_code")

    if status_code == 202:
        print(f"Bridge URL registered (HTTP 202): {normalized_url}")
        print("ABDM will send callbacks to the following paths under this URL:")
        for path in CALLBACK_PATHS:
            print(f"  - {path}")
        return 0

    if status_code == 400:
        print(
            "Error (HTTP 400 / ABDM-1015): ABDM rejected the bridge URL request body. "
            "Verify the URL is valid and reachable."
        )
        return 1

    if status_code == 401:
        print(
            "Error (HTTP 401): Unauthorized. Check your ABDM session token and "
            "ABDM_CLIENT_ID / ABDM_CLIENT_SECRET configuration."
        )
        return 1

    body = result.get("body")
    if body is None:
        body = result.get("error", "")
    short_body = str(body).strip().replace("\n", " ")[:200]
    print(f"Error (HTTP {status_code}): {short_body}")
    return 1


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    candidate_url = args.url if args.url is not None else getattr(settings, "ABDM_CALLBACK_BASE_URL", None)
    if not candidate_url:
        print("Error: No bridge URL provided and ABDM_CALLBACK_BASE_URL is not configured.")
        return 1

    try:
        return asyncio.run(_run_registration(candidate_url, allow_http=args.allow_http, force=args.force))
    except ValueError as exc:
        print(f"Invalid bridge URL: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
