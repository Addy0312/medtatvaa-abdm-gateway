# app/models/entities.py
import enum
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class TransactionStatus(str, enum.Enum):
    CREATED = "CREATED"
    PENDING = "PENDING"
    LINKED = "LINKED"
    SHARED = "SHARED"
    COMPLETED = "COMPLETED"
    FAILED_RETRYABLE = "FAILED_RETRYABLE"
    FAILED_FINAL = "FAILED_FINAL"


class GatewayTransaction(Base):
    __tablename__ = "gateway_transactions"

    gateway_transaction_id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    abdm_request_id: Mapped[Optional[str]] = mapped_column(String(36), unique=True, nullable=True, index=True)
    abdm_transaction_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    request_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=TransactionStatus.CREATED, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_provider_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)


class CareContextRecord(Base):
    __tablename__ = "care_contexts"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    local_patient_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    abha_address: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    care_context_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_linked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("abha_address", "care_context_reference", name="uq_patient_care_context"),
    )


class LinkSession(Base):
    __tablename__ = "link_sessions"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    link_ref_number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    transaction_id: Mapped[str] = mapped_column(String(64), nullable=False)
    abha_address: Mapped[str] = mapped_column(String(128), nullable=False)
    patient_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    patient_display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    care_contexts: Mapped[str] = mapped_column(Text, nullable=False)
    otp: Mapped[str] = mapped_column(String(64), nullable=False)
    is_confirmed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )


class ConsentArtefactRecord(Base):
    """
    Persists ABDM consent artefacts granted, revoked, or expired for Medtatvaa HIP care contexts.
    """
    __tablename__ = "consent_artefacts"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    consent_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    abha_address: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    care_contexts: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    hi_types: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    date_range_from: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    date_range_to: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    data_erase_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    raw_consent_detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)


class DiagnosticReportStore(Base):
    """
    Persists the full canonical diagnostic report JSON keyed by
    (abha_address, care_context_reference, local_report_id) and linked to
    a unique idempotency_key and non-null gateway_transaction_id.
    """
    __tablename__ = "diagnostic_reports"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    abha_address: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    local_patient_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    care_context_reference: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    local_report_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    gateway_transaction_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "gateway_transactions.gateway_transaction_id",
            name="fk_diagnostic_reports_gateway_transaction_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=True,
    )

    __table_args__ = (
        UniqueConstraint(
            "abha_address",
            "care_context_reference",
            "local_report_id",
            name="uq_diag_report_abha_care_context_report_id",
        ),
    )


class LinkToken(Base):
    __tablename__ = "link_tokens"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    abha_address: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    link_token: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )


class HealthInformationRequestRecord(Base):
    """Persists inbound ABDM v3 Health Information Requests and their transfer lifecycle."""
    __tablename__ = "health_information_requests"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    abdm_request_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    abdm_transaction_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    consent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    data_push_url: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="RECEIVED", nullable=False)
    entries_pushed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)


class DeadLetterEvent(Base):
    """Persists permanently or exhaustively failed outbound ABDM calls for inspection and manual replay."""
    __tablename__ = "dead_letter_events"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    include_hip_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    headers_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    last_status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="PENDING_RETRY", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)


class PatientRecord(Base):
    """Persists registered Medtatvaa patients for discovery, linking display names, and internal lookups."""
    __tablename__ = "patients"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    local_patient_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    abha_address: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    gender: Mapped[str] = mapped_column(String(8), nullable=False)
    year_of_birth: Mapped[int] = mapped_column(Integer, nullable=False)
    mobile: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)
