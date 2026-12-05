# app/services/consent_service.py
import json
import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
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
    ) -> ConsentHipOnNotifyPayload:
        """
        Processes an inbound ABDM v3 consent notification and builds the on-notify payload.

        Note: Cryptographic signature verification on ABDM consent notifications is not
        implemented yet.

        - GRANTED: Validates consentDetail and consentId consistency, then creates or updates
          ConsentArtefactRecord.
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

            existing = (
                await db.execute(
                    select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
                )
            ).scalar_one_or_none()

            detail = notif.consentDetail
            care_contexts_json = json.dumps([cc.model_dump() for cc in detail.careContexts])
            hi_types_json = json.dumps(detail.hiTypes)
            raw_json = detail.model_dump_json(by_alias=True)

            if existing:
                existing.status = status_val
                existing.abha_address = detail.patient.id.strip().lower()
                existing.care_contexts = care_contexts_json
                existing.hi_types = hi_types_json
                existing.date_range_from = detail.permission.dateRange.from_date
                existing.date_range_to = detail.permission.dateRange.to_date
                existing.data_erase_at = detail.permission.dataEraseAt
                existing.raw_consent_detail = raw_json
            else:
                record = ConsentArtefactRecord(
                    consent_id=consent_id,
                    status=status_val,
                    abha_address=detail.patient.id.strip().lower(),
                    care_contexts=care_contexts_json,
                    hi_types=hi_types_json,
                    date_range_from=detail.permission.dateRange.from_date,
                    date_range_to=detail.permission.dateRange.to_date,
                    data_erase_at=detail.permission.dataEraseAt,
                    raw_consent_detail=raw_json,
                    created_at=now_utc,
                )
                db.add(record)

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

            existing.status = status_val
            await db.commit()

        elif status_val == "DENIED":
            existing = (
                await db.execute(
                    select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
                )
            ).scalar_one_or_none()

            if existing:
                existing.status = "DENIED"
                await db.commit()

        # REQUESTED is acknowledged without storing a consent record.
        return ConsentHipOnNotifyPayload(
            acknowledgement=ConsentNotifyAcknowledgement(status="OK", consentId=consent_id),
            error=None,
            response=response_ref,
        )

    @staticmethod
    async def dispatch_on_notify(payload: ConsentHipOnNotifyPayload) -> None:
        """Dispatches consent acknowledgement to ABDM Gateway at POST /api/hiecm/consent/v3/request/hip/on-notify."""
        logger.info(
            "Dispatching %s for request_id=%s",
            CONSENT_ON_NOTIFY_PATH,
            payload.response.requestId,
        )
        await abdm_client.post_consent_on_notify(payload.model_dump(mode="json"))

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
