# app/services/linking_service.py
import hmac
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
from app.core.config import settings
from app.models.entities import CareContextRecord, LinkSession
from app.schemas.abdm.discovery import (
    CareContextRepresentation,
    ErrorRepresentation,
    GatewayResponseReference,
)
from app.schemas.abdm.linking import (
    LinkAuthMeta,
    LinkConfirmRequest,
    LinkInitRequest,
    LinkOnConfirmPayload,
    LinkOnInitPayload,
    LinkReferenceRepresentation,
    PatientLinkConfirmRepresentation,
)
from app.services.otp_sender import send_link_otp

# Exact LinkSession column addition needed in app/models/entities.py (and DB migration):
# attempts = Column(Integer, default=0, nullable=False)

logger = logging.getLogger(__name__)

MAX_OTP_ATTEMPTS = 3
OTP_TTL_MINUTES = 15


def _generate_six_digit_otp() -> str:
    if settings.ENV in ("local", "test") and settings.LINK_OTP_TEST_VALUE:
        return settings.LINK_OTP_TEST_VALUE.strip()
    return f"{secrets.randbelow(1_000_000):06d}"


def _masked_mobile_hint(_abha_address: str) -> str:
    return "******"


def _session_attempts(session: LinkSession) -> int:
    val = getattr(session, "attempts", 0)
    return int(val) if val is not None else 0


class LinkingService:
    @staticmethod
    async def process_link_init(
        db: AsyncSession,
        request_id: UUID,
        request: LinkInitRequest,
    ) -> LinkOnInitPayload:
        abha_address = request.abhaAddress.strip().lower()
        requested_refs = [ctx.referenceNumber for ctx in request.patient.careContexts]

        stmt = select(CareContextRecord).where(
            CareContextRecord.abha_address == abha_address,
            CareContextRecord.care_context_reference.in_(requested_refs),
        )
        result = await db.execute(stmt)
        existing_records = list(result.scalars().all())

        found_by_ref = {rec.care_context_reference: rec for rec in existing_records}
        patient_ref = request.patient.referenceNumber.strip()
        missing_or_linked = [
            ref
            for ref in requested_refs
            if ref not in found_by_ref
            or found_by_ref[ref].is_linked != 0
            or found_by_ref[ref].local_patient_id != patient_ref
        ]

        if not existing_records or missing_or_linked:
            return LinkOnInitPayload(
                transactionId=request.transactionId,
                abhaAddress=abha_address,
                link=None,
                error=ErrorRepresentation(
                    code="ABDM-1001",
                    message="Requested care contexts are unavailable, mismatched, or already linked",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        now_utc = datetime.now(timezone.utc)
        link_ref_number = f"LR-{uuid4().hex[:10].upper()}"
        expiry = now_utc + timedelta(minutes=OTP_TTL_MINUTES)
        otp_code = _generate_six_digit_otp()

        mobile_hint = _masked_mobile_hint(abha_address)
        try:
            await send_link_otp(mobile_hint=mobile_hint, otp=otp_code, link_ref=link_ref_number)
        except Exception as exc:
            logger.warning(
                "OTP delivery failed for link_ref=%s (err_type=%s): %s",
                link_ref_number,
                type(exc).__name__,
                str(exc)[:200],
            )
            return LinkOnInitPayload(
                transactionId=request.transactionId,
                abhaAddress=abha_address,
                link=None,
                error=ErrorRepresentation(
                    code="ABDM-9999",
                    message="Failed to deliver OTP for linking",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        session = LinkSession(
            link_ref_number=link_ref_number,
            transaction_id=str(request.transactionId),
            abha_address=abha_address,
            patient_reference=patient_ref,
            care_contexts=json.dumps(requested_refs),
            otp=otp_code,
            is_confirmed=0,
            attempts=0,
            expires_at=expiry,
        )

        db.add(session)
        await db.commit()

        link_rep = LinkReferenceRepresentation(
            referenceNumber=link_ref_number,
            authenticationType="MEDIATED",
            meta=LinkAuthMeta(
                communicationMedium="MOBILE",
                communicationHint=mobile_hint,
                communicationExpiry=expiry,
            ),
        )

        return LinkOnInitPayload(
            transactionId=request.transactionId,
            abhaAddress=abha_address,
            link=link_rep,
            error=None,
            response=GatewayResponseReference(requestId=request_id),
        )

    @staticmethod
    async def dispatch_on_link_init(payload: LinkOnInitPayload) -> dict:
        logger.info("Dispatching v3 on-init for transactionId=%s", payload.transactionId)
        return await abdm_client.post_on_link_init(payload.model_dump(mode="json"))

    @staticmethod
    async def process_link_confirm(
        db: AsyncSession,
        request_id: UUID,
        request: LinkConfirmRequest,
    ) -> LinkOnConfirmPayload:
        now_utc = datetime.now(timezone.utc)
        link_ref = request.confirmation.linkRefNumber
        token = str(request.confirmation.token).strip()

        stmt = select(LinkSession).where(LinkSession.link_ref_number == link_ref)
        result = await db.execute(stmt)
        session: Optional[LinkSession] = result.scalar_one_or_none()

        # ABDM-1001 ("No data found") is used when no matching link session exists or it is already confirmed.
        if not session or session.is_confirmed == 1:
            return LinkOnConfirmPayload(
                patient=None,
                error=ErrorRepresentation(
                    code="ABDM-1001",
                    message="No data found or link session already confirmed",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        current_attempts = _session_attempts(session)
        if current_attempts >= MAX_OTP_ATTEMPTS:
            # ABDM-1105 is documented in v3 confirm error codes; used here for locked/exhausted confirm attempts.
            return LinkOnConfirmPayload(
                patient=None,
                error=ErrorRepresentation(
                    code="ABDM-1105",
                    message="Maximum OTP verification attempts exceeded",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        if session.expires_at.tzinfo is None:
            session_expiry = session.expires_at.replace(tzinfo=timezone.utc)
        else:
            session_expiry = session.expires_at

        is_expired = now_utc > session_expiry
        is_otp_valid = hmac.compare_digest(token.encode("utf-8"), session.otp.encode("utf-8"))

        if is_expired or not is_otp_valid:
            # Atomic SQL increment avoids lost-update races on concurrent wrong attempts
            await db.execute(
                update(LinkSession)
                .where(
                    LinkSession.link_ref_number == link_ref,
                    LinkSession.is_confirmed == 0,
                )
                .values(attempts=LinkSession.attempts + 1)
            )
            await db.commit()
            # ABDM-1105 is documented in v3 confirm error codes; used here for failed OTP/expired confirmation.
            return LinkOnConfirmPayload(
                patient=None,
                error=ErrorRepresentation(
                    code="ABDM-1105",
                    message="Invalid or expired OTP token",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        context_refs = json.loads(session.care_contexts)
        unlinked_stmt = select(CareContextRecord).where(
            CareContextRecord.abha_address == session.abha_address,
            CareContextRecord.care_context_reference.in_(context_refs),
            CareContextRecord.is_linked == 0,
        )
        unlinked_records = list((await db.execute(unlinked_stmt)).scalars().all())
        if not unlinked_records:
            return LinkOnConfirmPayload(
                patient=None,
                error=ErrorRepresentation(
                    code="ABDM-1001",
                    message="Requested care contexts are unavailable or already linked",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        # Atomic conditional confirm prevents concurrent double-confirm races
        confirm_res = await db.execute(
            update(LinkSession)
            .where(
                LinkSession.link_ref_number == link_ref,
                LinkSession.is_confirmed == 0,
                LinkSession.attempts < MAX_OTP_ATTEMPTS,
            )
            .values(is_confirmed=1)
        )
        if (confirm_res.rowcount or 0) == 0:
            await db.rollback()
            return LinkOnConfirmPayload(
                patient=None,
                error=ErrorRepresentation(
                    code="ABDM-1001",
                    message="No data found or link session already confirmed",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        update_stmt = (
            update(CareContextRecord)
            .where(
                CareContextRecord.abha_address == session.abha_address,
                CareContextRecord.care_context_reference.in_(context_refs),
                CareContextRecord.is_linked == 0,
            )
            .values(is_linked=1)
        )
        await db.execute(update_stmt)
        await db.commit()

        linked_records = unlinked_records

        care_contexts_repr = [
            CareContextRepresentation(
                referenceNumber=r.care_context_reference,
                display=r.display_name,
            )
            for r in linked_records
        ]

        patient_repr = PatientLinkConfirmRepresentation(
            referenceNumber=session.patient_reference,
            display="Medtatvaa Patient",
            careContexts=care_contexts_repr,
            hiType="DiagnosticReport",
            count=len(care_contexts_repr),
        )

        return LinkOnConfirmPayload(
            patient=patient_repr,
            error=None,
            response=GatewayResponseReference(requestId=request_id),
        )

    @staticmethod
    async def dispatch_on_link_confirm(payload: LinkOnConfirmPayload) -> dict:
        logger.info("Dispatching v3 on-confirm for requestId=%s", payload.response.requestId)
        return await abdm_client.post_on_link_confirm(payload.model_dump(mode="json"))
