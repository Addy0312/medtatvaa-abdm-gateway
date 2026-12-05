# app/services/discovery_service.py
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
from app.models.entities import CareContextRecord
from app.schemas.abdm.discovery import (
    CareContextDiscoverRequest,
    CareContextOnDiscoverPayload,
    CareContextRepresentation,
    ErrorRepresentation,
    GatewayResponseReference,
    PatientDiscoveryRepresentation,
)

logger = logging.getLogger(__name__)


class DiscoveryService:
    @staticmethod
    async def process_discovery(
        db: AsyncSession,
        request_id: UUID,
        request: CareContextDiscoverRequest,
    ) -> CareContextOnDiscoverPayload:
        candidate_addresses: list[str] = []
        primary_abha = request.patient.id.strip().lower()
        if primary_abha:
            candidate_addresses.append(primary_abha)

        for ident in request.patient.verifiedIdentifiers:
            if ident.type.strip().upper() == "ABHA_ADDRESS":
                addr = ident.value.strip().lower()
                if addr and addr not in candidate_addresses:
                    candidate_addresses.append(addr)

        if not candidate_addresses:
            return CareContextOnDiscoverPayload(
                transactionId=request.transactionId,
                patient=None,
                error=ErrorRepresentation(
                    code="ABDM-1001",
                    message="No data found",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        stmt = (
            select(CareContextRecord)
            .where(
                CareContextRecord.abha_address.in_(candidate_addresses),
                CareContextRecord.is_linked == 0,
            )
            .order_by(CareContextRecord.created_at.asc(), CareContextRecord.id.asc())
        )
        result = await db.execute(stmt)
        all_matched = list(result.scalars().all())

        if not all_matched:
            return CareContextOnDiscoverPayload(
                transactionId=request.transactionId,
                patient=None,
                error=ErrorRepresentation(
                    code="ABDM-1001",
                    message="No data found",
                ),
                response=GatewayResponseReference(requestId=request_id),
            )

        # Prefer records matching primary_abha first, then the first candidate address with matches,
        # and scope strictly to a single local_patient_id to avoid mixing patients.
        preferred_records = [r for r in all_matched if r.abha_address == primary_abha]
        if not preferred_records:
            for addr in candidate_addresses:
                preferred_records = [r for r in all_matched if r.abha_address == addr]
                if preferred_records:
                    break
        first_record = preferred_records[0]
        local_patient_id = first_record.local_patient_id
        matched_records = [r for r in preferred_records if r.local_patient_id == local_patient_id]
        patient_name = (request.patient.name or "").strip() or "Medtatvaa Patient"

        care_contexts = [
            CareContextRepresentation(
                referenceNumber=rec.care_context_reference,
                display=rec.display_name,
            )
            for rec in matched_records
        ]

        patient_repr = PatientDiscoveryRepresentation(
            referenceNumber=local_patient_id,
            display=patient_name,
            careContexts=care_contexts,
            hiType="DiagnosticReport",
            count=len(care_contexts),
            matchedBy=["ABHA_ADDRESS"],
        )

        return CareContextOnDiscoverPayload(
            transactionId=request.transactionId,
            patient=patient_repr,
            error=None,
            response=GatewayResponseReference(requestId=request_id),
        )

    @staticmethod
    async def dispatch_on_discover(payload: CareContextOnDiscoverPayload) -> dict:
        logger.info("Dispatching v3 on-discover for transactionId=%s", payload.transactionId)
        return await abdm_client.post_on_discover(payload.model_dump(mode="json"))
