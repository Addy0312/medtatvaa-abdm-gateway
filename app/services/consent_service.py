# app/services/consent_service.py
import json
import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
from app.core.config import settings
from app.core.exceptions import CallbackValidationFailedException
from app.core.security import verify_consent_artefact_signature
from app.models.entities import ConsentArtefactRecord
from app.schemas.abdm.consent import (
    ConsentHipNotifyRequest,
    ConsentHipOnNotifyPayload,
    ConsentNotifyAcknowledgement,
)
from app.schemas.abdm.discovery import ErrorRepresentation, GatewayResponseReference

logger = logging.getLogger(__name__)

CONSENT_ON_NOTIFY_PATH = "/api/hiecm/consent/v3/request/hip/on-notify"


class ConsentService:
    @staticmethod
    async def process_consent_notify(
        db: AsyncSession,
        request_id: UUID,
        request: ConsentHipNotifyRequest,
        raw_consent_detail_json: Optional[str] = None,
    ) -> ConsentHipOnNotifyPayload:
        """
        Processes an inbound ABDM v3 consent notification and builds the on-notify payload.

        - GRANTED: Validates consentDetail, HIP ID, optional RSA signature, and consentId consistency,
          then creates or atomically updates ConsentArtefactRecord (never overwriting terminal states).
        - REVOKED / EXPIRED: Updates an existing record; returns ABDM-1001 if unknown.
        - DENIED: Updates an existing record to DENIED if present, otherwise acknowledges without
          creating a record.
        - REQUESTED: Acknowledges without storing any consent artefact record.
        """
        now_utc = datetime.now(timezone.utc)
        response_ref = GatewayResponseReference(requestId=request_id)
        notif = request.notification
        consent_id = notif.consentId.strip()
        status_val = notif.status.strip().upper()

        if status_val not in {"GRANTED", "EXPIRED", "DENIED", "REQUESTED", "REVOKED"}:
            return ConsentHipOnNotifyPayload(
                acknowledgement=None,
                error=ErrorRepresentation(code="ABDM-9999", message="Unsupported consent status"),
                response=response_ref,
            )

        if notif.consentDetail is not None:
            detail_consent_id = notif.consentDetail.consentId.strip()
            if consent_id != detail_consent_id:
                return ConsentHipOnNotifyPayload(
                    acknowledgement=None,
                    error=ErrorRepresentation(
                        code="ABDM-1001",
                        message="Consent ID mismatch between notification and consentDetail",
                    ),
                    response=response_ref,
                )

        if status_val == "GRANTED":
            if not notif.consentDetail:
                return ConsentHipOnNotifyPayload(
                    acknowledgement=None,
                    error=ErrorRepresentation(
                        code="ABDM-1001",
                        message="consentDetail is required when status is GRANTED",
                    ),
                    response=response_ref,
                )

            if notif.consentDetail.hip and notif.consentDetail.hip.id:
                hip_id = notif.consentDetail.hip.id.strip()
                if hip_id and hip_id != settings.ABDM_HIP_ID and not settings.is_local_or_test():
                    return ConsentHipOnNotifyPayload(
                        acknowledgement=None,
                        error=ErrorRepresentation(
                            code="ABDM-1001",
                            message=f"Consent HIP ID '{hip_id}' does not match this HIP.",
                        ),
                        response=response_ref,
                    )

            if settings.ABDM_VERIFY_CONSENT_SIGNATURE:
                signed_payload = raw_consent_detail_json or json.dumps(
                    notif.consentDetail.model_dump(mode="json", by_alias=True),
                    sort_keys=True,
                    separators=(",", ":"),
                )
                try:
                    verify_consent_artefact_signature(
                        signed_payload,
                        notif.signature,
                        public_key_pem=settings.ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM,
                    )
                except CallbackValidationFailedException as exc:
                    return ConsentHipOnNotifyPayload(
                        acknowledgement=None,
                        error=ErrorRepresentation(code="ABDM-1001", message=exc.message),
                        response=response_ref,
                    )

            existing = (
                await db.execute(
                    select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
                )
            ).scalar_one_or_none()

            detail = notif.consentDetail
            care_contexts_json = json.dumps([cc.model_dump() for cc in detail.careContexts])
            hi_types_json = json.dumps(detail.hiTypes)
            raw_json = detail.model_dump_json(by_alias=True)
            from_dt = (
                detail.permission.dateRange.from_date.replace(tzinfo=timezone.utc)
                if detail.permission.dateRange.from_date.tzinfo is None
                else detail.permission.dateRange.from_date.astimezone(timezone.utc)
            )
            to_dt = (
                detail.permission.dateRange.to_date.replace(tzinfo=timezone.utc)
                if detail.permission.dateRange.to_date.tzinfo is None
                else detail.permission.dateRange.to_date.astimezone(timezone.utc)
            )
            erase_dt = (
                detail.permission.dataEraseAt.replace(tzinfo=timezone.utc)
                if detail.permission.dataEraseAt.tzinfo is None
                else detail.permission.dataEraseAt.astimezone(timezone.utc)
            )

            if existing:
                if existing.status in {"REVOKED", "EXPIRED", "DENIED"}:
                    return ConsentHipOnNotifyPayload(
                        acknowledgement=None,
                        error=ErrorRepresentation(
                            code="ABDM-1001",
                            message=f"Consent '{consent_id}' is in terminal state '{existing.status}' and cannot be re-granted",
                        ),
                        response=response_ref,
                    )
                # Atomic conditional UPDATE prevents a concurrent REVOKED/EXPIRED from being overwritten by GRANTED
                upd_res = await db.execute(
                    update(ConsentArtefactRecord)
                    .where(
                        ConsentArtefactRecord.consent_id == consent_id,
                        ConsentArtefactRecord.status.notin_(["REVOKED", "EXPIRED", "DENIED"]),
                    )
                    .values(
                        status=status_val,
                        abha_address=detail.patient.id.strip().lower(),
                        care_contexts=care_contexts_json,
                        hi_types=hi_types_json,
                        date_range_from=from_dt,
                        date_range_to=to_dt,
                        data_erase_at=erase_dt,
                        raw_consent_detail=raw_json,
                    )
                )
                await db.commit()
                if (upd_res.rowcount or 0) == 0:
                    return ConsentHipOnNotifyPayload(
                        acknowledgement=None,
                        error=ErrorRepresentation(
                            code="ABDM-1001",
                            message=f"Consent '{consent_id}' transitioned to a terminal state concurrently and cannot be re-granted",
                        ),
                        response=response_ref,
                    )
            else:
                record = ConsentArtefactRecord(
                    consent_id=consent_id,
                    status=status_val,
                    abha_address=detail.patient.id.strip().lower(),
                    care_contexts=care_contexts_json,
                    hi_types=hi_types_json,
                    date_range_from=from_dt,
                    date_range_to=to_dt,
                    data_erase_at=erase_dt,
                    raw_consent_detail=raw_json,
                    created_at=now_utc,
                )
                try:
                    async with db.begin_nested():
                        db.add(record)
                        await db.flush()
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
                    existing_after = (
                        await db.execute(
                            select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
                        )
                    ).scalar_one_or_none()
                    if existing_after is not None and existing_after.status in {"REVOKED", "EXPIRED", "DENIED"}:
                        return ConsentHipOnNotifyPayload(
                            acknowledgement=None,
                            error=ErrorRepresentation(
                                code="ABDM-1001",
                                message=f"Consent '{consent_id}' is in terminal state '{existing_after.status}' and cannot be re-granted",
                            ),
                            response=response_ref,
                        )
                    if existing_after is not None:
                        existing_after.status = status_val
                        existing_after.abha_address = detail.patient.id.strip().lower()
                        existing_after.care_contexts = care_contexts_json
                        existing_after.hi_types = hi_types_json
                        existing_after.date_range_from = from_dt
                        existing_after.date_range_to = to_dt
                        existing_after.data_erase_at = erase_dt
                        existing_after.raw_consent_detail = raw_json
                        await db.commit()

        elif status_val in {"REVOKED", "EXPIRED"}:
            existing = (
                await db.execute(
                    select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
                )
            ).scalar_one_or_none()

            if not existing:
                return ConsentHipOnNotifyPayload(
                    acknowledgement=None,
                    error=ErrorRepresentation(code="ABDM-1001", message="No data found"),
                    response=response_ref,
                )

            if existing.status not in {"REVOKED", "EXPIRED", "DENIED"}:
                existing.status = status_val
                await db.commit()

        elif status_val == "DENIED":
            existing = (
                await db.execute(
                    select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
                )
            ).scalar_one_or_none()

            if existing and existing.status not in {"REVOKED", "EXPIRED", "DENIED"}:
                existing.status = "DENIED"
                await db.commit()

        # REQUESTED is acknowledged without storing a consent record.
        return ConsentHipOnNotifyPayload(
            acknowledgement=ConsentNotifyAcknowledgement(status="OK", consentId=consent_id),
            error=None,
            response=response_ref,
        )

    @staticmethod
    async def dispatch_on_notify(payload: ConsentHipOnNotifyPayload) -> dict:
        """Dispatches consent acknowledgement to ABDM Gateway at POST /api/hiecm/consent/v3/request/hip/on-notify."""
        logger.info(
            "Dispatching %s for request_id=%s",
            CONSENT_ON_NOTIFY_PATH,
            payload.response.requestId,
        )
        return await abdm_client.post_consent_on_notify(payload.model_dump(mode="json", exclude_none=True))

    @staticmethod
    async def get_valid_consent(db: AsyncSession, consent_id: str) -> Optional[ConsentArtefactRecord]:
        """
        Helper used during Health Information Request to enforce active, unexpired consent.
        """
        record = (
            await db.execute(
                select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
            )
        ).scalar_one_or_none()

        if not record or record.status != "GRANTED":
            return None

        if record.data_erase_at:
            erase_at = (
                record.data_erase_at.replace(tzinfo=timezone.utc)
                if record.data_erase_at.tzinfo is None
                else record.data_erase_at
            )
            if datetime.now(timezone.utc) > erase_at:
                return None

        return record
