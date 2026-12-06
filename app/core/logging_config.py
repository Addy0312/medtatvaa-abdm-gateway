"""Structured logging configuration with automatic PHI and secret redaction (Day 28)."""

from __future__ import annotations

import logging
import re
from typing import Any

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_SBX_CRED_RE = re.compile(r"\bSBX_[A-Za-z0-9_\-]{4,}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)(\b(?:client_?secret|access_?token|link_?token|private_?key|api_?key|password|otp)\b\s*[:=]\s*['\"]?)([^\s'\",;}{]+)"
)
_ABHA_ADDR_RE = re.compile(r"\b([A-Za-z0-9._-]{1,64})@(sbx|abdm)\b", re.IGNORECASE)
_ABHA_NUM_RE = re.compile(r"\b\d{2}-\d{4}-\d{4}-\d{4}\b")
_MOBILE_RE = re.compile(r"(\+91[-\s]?)\d{6}(\d{4})\b")


def redact_phi_and_secrets(text: str) -> str:
    """Mask PHI (ABHA addresses/numbers, Indian mobiles, OTPs) and secrets (tokens, credentials)."""
    if not isinstance(text, str) or not text:
        return text
    masked = _BEARER_RE.sub(r"\1[REDACTED]", text)
    masked = _SBX_CRED_RE.sub("SBX_[REDACTED]", masked)
    masked = _SECRET_KV_RE.sub(r"\1[REDACTED]", masked)
    masked = _ABHA_NUM_RE.sub("[REDACTED_ABHA_NUMBER]", masked)
    masked = _MOBILE_RE.sub(r"\1******\2", masked)
    masked = _ABHA_ADDR_RE.sub(
        lambda m: f"{m.group(1)[:2] if len(m.group(1)) >= 2 else '*'}***@{m.group(2)}",
        masked,
    )
    return masked


class PhiSecretRedactionFilter(logging.Filter):
    """Logging filter that redacts PHI and secrets from every formatted log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            record.msg = redact_phi_and_secrets(rendered)
            record.args = ()
        except Exception:
            if isinstance(record.msg, str):
                record.msg = redact_phi_and_secrets(record.msg)
        return True


def configure_logging(level_name: str = "INFO") -> None:
    """Attach PhiSecretRedactionFilter to the root logger and configure log level."""
    level = getattr(logging, (level_name or "INFO").strip().upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not any(isinstance(f, PhiSecretRedactionFilter) for f in root.filters):
        root.addFilter(PhiSecretRedactionFilter())
    for handler in root.handlers:
        if not any(isinstance(f, PhiSecretRedactionFilter) for f in handler.filters):
            handler.addFilter(PhiSecretRedactionFilter())
