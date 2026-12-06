# app/services/discovery_service.py
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
from app.models.entities import CareContextRecord, PatientRecord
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
        candidate_mr_ids: list[str] = []
        candidate_mobiles: list[str] = []

        primary_abha = request.patient.id.strip().lower()
        if primary_abha:
            candidate_addresses.append(primary_abha)

        for ident in list(request.patient.verifiedIdentifiers) + list(request.patient.unverifiedIdentifiers):
            ident_type = ident.type.strip().upper()
            ident_val = ident.value.strip()
            if not ident_val:
                continue
            if ident_type == "ABHA_ADDRESS":
                addr = ident_val.lower()
                if addr not in candidate_addresses:
                    candidate_addresses.append(addr)
            elif ident_type == "MR":
                if ident_val not in candidate_mr_ids:
                    candidate_mr_ids.append(ident_val)
            elif ident_type == "MOBILE":
                if ident_val not in candidate_mobiles:
                    candidate_mobiles.append(ident_val)

        all_matched: list[CareContextRecord] = []
        matched_by: list[str] = []

        if candidate_addresses:
            stmt = (
                select(CareContextRecord)
                .where(
                    CareContextRecord.abha_address.in_(candidate_addresses),
                    CareContextRecord.is_linked == 0,
                )
                .order_by(CareContextRecord.created_at.asc(), CareContextRecord.id.asc())
            )
            all_matched = list((await db.execute(stmt)).scalars().all())
            if all_matched:
                matched_by = ["ABHA_ADDRESS"]

        if not all_matched and candidate_mr_ids:
            stmt = (
                select(CareContextRecord)
                .where(
                    CareContextRecord.local_patient_id.in_(candidate_mr_ids),
                    CareContextRecord.is_linked == 0,
                )
                .order_by(CareContextRecord.created_at.asc(), CareContextRecord.id.asc())
            )
            all_matched = list((await db.execute(stmt)).scalars().all())
            if all_matched:
                matched_by = ["MR"]

        if not all_matched and candidate_mobiles:
            pat_stmt = select(PatientRecord.local_patient_id).where(PatientRecord.mobile.in_(candidate_mobiles))
            pat_ids = list((await db.execute(pat_stmt)).scalars().all())
            if pat_ids:
                stmt = (
                    select(CareContextRecord)
                    .where(
                        CareContextRecord.local_patient_id.in_(pat_ids),
                        CareContextRecord.is_linked == 0,
                    )
                    .order_by(CareContextRecord.created_at.asc(), CareContextRecord.id.asc())
                )
                all_matched = list((await db.execute(stmt)).scalars().all())
                if all_matched:
                    matched_by = ["MOBILE"]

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

        # Prefer records matching primary_abha first, then first candidate address, and scope to one local_patient_id.
        preferred_records = [r for r in all_matched if r.abha_address == primary_abha]
        if not preferred_records:
            for addr in candidate_addresses:
                preferred_records = [r for r in all_matched if r.abha_address == addr]
                if preferred_records:
                    break
        if not preferred_records:
            preferred_records = all_matched

        first_record = preferred_records[0]
        local_patient_id = first_record.local_patient_id
        matched_records = [r for r in preferred_records if r.local_patient_id == local_patient_id]

        patient_row = (
            await db.execute(
                select(PatientRecord).where(PatientRecord.local_patient_id == local_patient_id)
            )
        ).scalar_one_or_none()
        if patient_row and patient_row.name and patient_row.name.strip():
            patient_name = patient_row.name.strip()
        else:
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
            matchedBy=matched_by or ["ABHA_ADDRESS"],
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
        return await abdm_client.post_on_discover(payload.model_dump(mode="json", exclude_none=True))
