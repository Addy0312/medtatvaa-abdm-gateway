"""Structured logging configuration with automatic PHI and secret redaction (Day 28)."""

from __future__ import annotations

import logging
import re

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_SBX_CRED_RE = re.compile(r"\bSBX_[A-Za-z0-9_\-]{4,}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)(\b(?:x[-_]api[-_]key|x[-_]link[-_]token|client[-_]?secret|access[-_]?token|link[-_]?token|private[-_]?key|api[-_]?key|password|otp)\b\s*[:=]\s*['\"]?)([^\s'\",;}{]+)"
)
_ABHA_ADDR_RE = re.compile(r"\b([A-Za-z0-9._-]{1,64})@(sbx|abdm)\b", re.IGNORECASE)
_ABHA_NUM_RE = re.compile(r"\b\d{2}-\d{4}-\d{4}-\d{4}\b")
_AADHAAR_RE = re.compile(r"\b[2-9]\d{3}[-\s]?\d{4}[-\s]?\d{4}\b")
_MOBILE_INTL_RE = re.compile(r"(\+91[-\s]?)\d{6}(\d{4})\b")
_MOBILE_PLAIN_RE = re.compile(r"(?<!\d)([6-9]\d)\d{4}(\d{4})(?!\d)")


def redact_phi_and_secrets(text: str) -> str:
    """Mask PHI (ABHA addresses/numbers, Aadhaar, Indian mobiles, OTPs) and secrets (tokens, credentials)."""
    if not isinstance(text, str) or not text:
        return text
    masked = _BEARER_RE.sub(r"\1[REDACTED]", text)
    masked = _JWT_RE.sub("[REDACTED_JWT]", masked)
    masked = _SBX_CRED_RE.sub("SBX_[REDACTED]", masked)
    masked = _SECRET_KV_RE.sub(r"\1[REDACTED]", masked)
    masked = _ABHA_NUM_RE.sub("[REDACTED_ABHA_NUMBER]", masked)
    masked = _AADHAAR_RE.sub("[REDACTED_AADHAAR]", masked)
    masked = _MOBILE_INTL_RE.sub(r"\1******\2", masked)
    masked = _MOBILE_PLAIN_RE.sub(r"\1****\2", masked)
    masked = _ABHA_ADDR_RE.sub(
        lambda m: f"{m.group(1)[:2] if len(m.group(1)) >= 2 else '*'}***@{m.group(2)}",
        masked,
    )
    return masked


class RedactingFormatter(logging.Formatter):
    """Formatter wrapper that delegates to any inner formatter and redacts PHI/secrets including tracebacks."""

    def __init__(self, fmt: str | None = None, inner: logging.Formatter | None = None) -> None:
        super().__init__(fmt)
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        rendered = self._inner.format(record) if self._inner is not None else super().format(record)
        return redact_phi_and_secrets(rendered)


class PhiSecretRedactionFilter(logging.Filter):
    """Logging filter that redacts PHI and secrets from message and formatted exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn.access AccessFormatter unpacks record.args as a 5-tuple; RedactingFormatter redacts its output.
        if record.name == "uvicorn.access":
            return True
        try:
            rendered = record.getMessage()
            record.msg = redact_phi_and_secrets(rendered)
            record.args = ()
        except Exception:
            if isinstance(record.msg, str):
                record.msg = redact_phi_and_secrets(record.msg)
        if record.exc_text:
            record.exc_text = redact_phi_and_secrets(record.exc_text)
        return True


def _attach_redaction_to_logger(target_logger: logging.Logger) -> None:
    if not any(isinstance(f, PhiSecretRedactionFilter) for f in target_logger.filters):
        target_logger.addFilter(PhiSecretRedactionFilter())
    for handler in target_logger.handlers:
        if not any(isinstance(f, PhiSecretRedactionFilter) for f in handler.filters):
            handler.addFilter(PhiSecretRedactionFilter())
        if not isinstance(handler.formatter, RedactingFormatter):
            handler.setFormatter(RedactingFormatter(inner=handler.formatter))


def configure_logging(level_name: str = "INFO") -> None:
    """Attach PHI/secret redaction to root and Uvicorn loggers and configure log level."""
    level = getattr(logging, (level_name or "INFO").strip().upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    _attach_redaction_to_logger(root)
    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "sqlalchemy.engine"):
        _attach_redaction_to_logger(logging.getLogger(logger_name))
