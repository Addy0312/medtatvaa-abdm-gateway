"""ABDM v3 Health Information Request, FHIR Assembly, Fidelius Encryption, Data Push & Notify (Days 21-23)."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
from app.core.config import settings
from app.models.entities import (
    ConsentArtefactRecord,
    DiagnosticReportStore,
    HealthInformationRequestRecord,
)
from app.schemas.abdm.data_flow import (
    DHPublicKey,
    DataPushEntry,
    DataPushPayload,
    HINotificationBody,
    HINotifier,
    HIOnRequestAck,
    HIStatusNotification,
    HIStatusResponseItem,
    HealthInformationNotifyPayload,
    HealthInformationOnRequestPayload,
    HealthInformationRequest,
    KeyMaterial,
)
from app.schemas.abdm.discovery import ErrorRepresentation, GatewayResponseReference
from app.schemas.canonical_report import CanonicalDiagnosticReportPayload
from app.services.consent_service import ConsentService
from app.services.fhir_builders import FhirBuilderConfig
from app.services.fhir_bundle_assembler import FhirBundleConfig, build_diagnostic_report_bundle
from app.services.fhir_validator import validate_document_bundle
from app.services.fidelius_crypto import (
    CRYPTO_ALG_ECDH,
    CURVE_CURVE25519,
    encrypt_data,
)
from app.services.fidelius_curve import (
    FideliusCryptoError,
    encode_public_key_x509,
    generate_key_material,
    parse_nonce,
    parse_public_key,
)

logger = logging.getLogger(__name__)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _default_builder_config() -> FhirBuilderConfig:
    return FhirBuilderConfig(
        facility_identifier_system=settings.FHIR_FACILITY_ID_SYSTEM,
        patient_identifier_system=settings.FHIR_PATIENT_ID_SYSTEM,
        practitioner_identifier_system=settings.FHIR_PRACTITIONER_ID_SYSTEM,
        abha_identifier_system="https://abha.abdm.gov.in/address",
        practitioner_identifier_type="PRN",
    )


def _default_bundle_config() -> FhirBundleConfig:
    return FhirBundleConfig(
        bundle_identifier_system=settings.FHIR_REPORT_ID_SYSTEM,
        report_identifier_system=settings.FHIR_REPORT_ID_SYSTEM,
    )


def _escape_pdf_text(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .encode("ascii", errors="replace")
        .decode("ascii")
    )


def _synthesize_report_pdf_bytes(payload: CanonicalDiagnosticReportPayload) -> bytes:
    """Build a valid PDF-1.4 document with proper xref offsets embedding report metadata, findings, and impression."""
    lines = [
        f"Report: {payload.report.title} ({payload.report.local_report_id})",
        f"Patient: {payload.patient.name} ({payload.patient.local_patient_id})",
        f"Modality: {payload.study.modality} | Status: {payload.report.status}",
        f"Findings: {payload.report.findings[:180]}",
        f"Impression: {payload.report.impression[:180]}",
    ]
    ops = ["BT", "/F1 10 Tf", "40 760 Td", "14 TL"]
    for idx, line in enumerate(lines):
        escaped = _escape_pdf_text(line)
        ops.append(f"({escaped}) Tj" if idx == 0 else f"T* ({escaped}) Tj")
    ops.append("ET")
    stream_bytes = "\n".join(ops).encode("ascii")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]

    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(buf)


def _consent_allows_diagnostic_report(consent: ConsentArtefactRecord) -> bool:
    """Returns True if consent.hi_types explicitly authorizes DiagnosticReport."""
    try:
        hi_types = json.loads(consent.hi_types or "[]")
    except Exception:
        return False
    if not isinstance(hi_types, list):
        return False
    return "DiagnosticReport" in {str(t).strip() for t in hi_types if t}


class DataTransferService:
    """Orchestrates ABDM v3 Health Information Request -> on-request -> encrypted push -> notify."""

    @staticmethod
    async def validate_and_ack_request(
        db: AsyncSession,
        request_id: UUID,
        request: HealthInformationRequest,
    ) -> tuple[HealthInformationOnRequestPayload, Optional[ConsentArtefactRecord], Optional[HealthInformationRequestRecord]]:
        """
        Day 21: Validates consent, dateRange, and HIU keyMaterial, persists HealthInformationRequestRecord,
        and builds the outbound HealthInformationOnRequestPayload.
        """
        now_utc = datetime.now(timezone.utc)
        response_ref = GatewayResponseReference(requestId=request_id)
        hi_req = request.hiRequest
        consent_id = hi_req.consent.id
        req_id_str = str(request_id)

        # Upsert/persist HI request tracking row
        hi_record = (
            await db.execute(
                select(HealthInformationRequestRecord).where(
                    HealthInformationRequestRecord.abdm_request_id == req_id_str
                )
            )
        ).scalar_one_or_none()
        if hi_record is None:
            hi_record = HealthInformationRequestRecord(
                abdm_request_id=req_id_str,
                abdm_transaction_id=str(request.transactionId),
                consent_id=consent_id,
                data_push_url=hi_req.dataPushUrl,
                status="RECEIVED",
                entries_pushed=0,
                created_at=now_utc,
            )
            try:
                async with db.begin_nested():
                    db.add(hi_record)
                    await db.flush()
            except IntegrityError:
                hi_record = (
                    await db.execute(
                        select(HealthInformationRequestRecord).where(
                            HealthInformationRequestRecord.abdm_request_id == req_id_str
                        )
                    )
                ).scalar_one_or_none()

        def _reject(code: str, message: str) -> tuple[HealthInformationOnRequestPayload, None, Optional[HealthInformationRequestRecord]]:
            if hi_record is not None:
                hi_record.status = "FAILED"
                hi_record.error_code = code
                hi_record.error_message = message
            return (
                HealthInformationOnRequestPayload(
                    hiRequest=None,
                    error=ErrorRepresentation(code=code, message=message),
                    response=response_ref,
                ),
                None,
                hi_record,
            )

        # 1. Validate active, unexpired GRANTED consent
        consent = await ConsentService.get_valid_consent(db, consent_id)
        if consent is None:
            payload, _, rec = _reject("ABDM-1001", f"Consent '{consent_id}' is missing, revoked, expired, or not granted")
            await db.commit()
            return payload, None, rec

        # 1b. Enforce consented hiTypes include DiagnosticReport
        if not _consent_allows_diagnostic_report(consent):
            payload, _, rec = _reject("ABDM-1001", f"Consent '{consent_id}' does not authorize DiagnosticReport hiType")
            await db.commit()
            return payload, None, rec

        # 2. Validate requested dateRange overlaps consent permission dateRange
        if consent.date_range_from and consent.date_range_to:
            c_from = _to_utc(consent.date_range_from)
            c_to = _to_utc(consent.date_range_to)
            r_from = _to_utc(hi_req.dateRange.from_date)
            r_to = _to_utc(hi_req.dateRange.to_date)
            if r_to < c_from or r_from > c_to:
                payload, _, rec = _reject("ABDM-1001", "Requested dateRange does not overlap consent permission dateRange")
                await db.commit()
                return payload, None, rec

        # 3. Validate HIU KeyMaterial (ECDH / Curve25519 / non-expired / valid public point & nonce)
        km = hi_req.keyMaterial
        if km.cryptoAlg.strip().upper() != CRYPTO_ALG_ECDH.upper() or km.curve.strip().lower() != CURVE_CURVE25519.lower():
            payload, _, rec = _reject("ABDM-1102", f"Unsupported keyMaterial algorithm/curve: {km.cryptoAlg}/{km.curve}")
            await db.commit()
            return payload, None, rec

        if _to_utc(km.dhPublicKey.expiry) <= now_utc:
            payload, _, rec = _reject("ABDM-1102", "HIU dhPublicKey has expired")
            await db.commit()
            return payload, None, rec

        try:
            parse_public_key(km.dhPublicKey.keyValue)
            parse_nonce(km.nonce)
        except FideliusCryptoError as exc:
            payload, _, rec = _reject("ABDM-1102", f"Invalid HIU keyMaterial: {exc}")
            await db.commit()
            return payload, None, rec

        if hi_record is not None:
            hi_record.status = "ACKNOWLEDGED"
        await db.commit()

        ack_payload = HealthInformationOnRequestPayload(
            hiRequest=HIOnRequestAck(
                transactionId=request.transactionId,
                sessionStatus="ACKNOWLEDGED",
            ),
            error=None,
            response=response_ref,
        )
        return ack_payload, consent, hi_record

    @staticmethod
    async def assemble_and_encrypt_entries(
        db: AsyncSession,
        request: HealthInformationRequest,
        consent: ConsentArtefactRecord,
        pdf_bytes_override: Optional[bytes] = None,
    ) -> tuple[DataPushPayload, list[HIStatusResponseItem]]:
        """
        Day 22: Fetches canonical reports matching consented care contexts & date range,
        assembles & strictly validates NRCeS FHIR R4 DocumentBundles, encrypts each entry
        with Fidelius HKDF-SHA256 + AES-256-GCM, and builds DataPushPayload.
        """
        now_utc = datetime.now(timezone.utc)
        hip_keys = generate_key_material()
        hip_x, hip_y = parse_public_key(hip_keys.public_key_b64)
        hip_pub_x509_b64 = encode_public_key_x509(hip_x, hip_y)
        hiu_km = request.hiRequest.keyMaterial

        def _empty_push_payload() -> DataPushPayload:
            return DataPushPayload(
                pageNumber=0,
                pageCount=1,
                transactionId=request.transactionId,
                entries=[],
                keyMaterial=KeyMaterial(
                    cryptoAlg=CRYPTO_ALG_ECDH,
                    curve=CURVE_CURVE25519,
                    dhPublicKey=DHPublicKey(
                        expiry=now_utc + timedelta(hours=1),
                        parameters="Curve25519/32byte random key",
                        keyValue=hip_pub_x509_b64,
                    ),
                    nonce=hip_keys.nonce_b64,
                ),
            )

        if not _consent_allows_diagnostic_report(consent):
            return _empty_push_payload(), []

        care_contexts_raw = json.loads(consent.care_contexts or "[]")
        consented_pairs: set[tuple[Optional[str], str]] = set()
        consented_refs: list[str] = []
        for item in care_contexts_raw:
            if isinstance(item, dict) and item.get("careContextReference"):
                cc_ref = str(item["careContextReference"]).strip()
                pat_ref_raw = item.get("patientReference")
                pat_ref = str(pat_ref_raw).strip() if pat_ref_raw else None
                if cc_ref:
                    consented_refs.append(cc_ref)
                    consented_pairs.add((pat_ref, cc_ref))

        if not consented_refs:
            return _empty_push_payload(), []

        stmt = select(DiagnosticReportStore).where(
            DiagnosticReportStore.abha_address == (consent.abha_address or "").strip().lower(),
            DiagnosticReportStore.care_context_reference.in_(consented_refs),
        )
        all_reports = list((await db.execute(stmt)).scalars().all())
        reports = [
            rec
            for rec in all_reports
            if (rec.local_patient_id, rec.care_context_reference) in consented_pairs
            or (None, rec.care_context_reference) in consented_pairs
        ]

        req_from = _to_utc(request.hiRequest.dateRange.from_date)
        req_to = _to_utc(request.hiRequest.dateRange.to_date)
        if consent.date_range_from:
            req_from = max(req_from, _to_utc(consent.date_range_from))
        if consent.date_range_to:
            req_to = min(req_to, _to_utc(consent.date_range_to))

        builder_cfg = _default_builder_config()
        bundle_cfg = _default_bundle_config()

        entries: list[DataPushEntry] = []
        status_items: list[HIStatusResponseItem] = []

        for rec in reports:
            try:
                canonical_dict = json.loads(rec.payload_json)
                canonical_payload = CanonicalDiagnosticReportPayload.model_validate(canonical_dict)

                # Normalize naive datetimes to UTC for FHIR R4 compatibility
                study_dt = _to_utc(canonical_payload.study.study_date_time)
                final_dt = _to_utc(canonical_payload.report.finalized_at)
                if final_dt < req_from or study_dt > req_to:
                    continue

                if canonical_payload.study.study_date_time.tzinfo is None or canonical_payload.report.finalized_at.tzinfo is None:
                    canonical_payload = canonical_payload.model_copy(
                        update={
                            "study": canonical_payload.study.model_copy(update={"study_date_time": study_dt}),
                            "report": canonical_payload.report.model_copy(update={"finalized_at": final_dt}),
                        }
                    )

                pdf_bytes = pdf_bytes_override or _synthesize_report_pdf_bytes(canonical_payload)
                bundle = build_diagnostic_report_bundle(
                    payload=canonical_payload,
                    builder_config=builder_cfg,
                    bundle_config=bundle_cfg,
                    pdf_bytes=pdf_bytes,
                    bundle_timestamp=now_utc,
                )
                validation = validate_document_bundle(bundle)
                if not validation.is_valid:
                    status_items.append(
                        HIStatusResponseItem(
                            careContextReference=rec.care_context_reference,
                            hiStatus="ERRORED",
                            description=f"FHIR validation failed: {validation.blocking_issues[0].code}",
                        )
                    )
                    continue

                bundle_json = json.dumps(bundle, separators=(",", ":"), ensure_ascii=False)
                encrypted_b64 = encrypt_data(
                    plaintext=bundle_json,
                    sender_private_key_b64=hip_keys.private_key_b64,
                    sender_nonce_b64=hip_keys.nonce_b64,
                    receiver_public_key_b64=hiu_km.dhPublicKey.keyValue,
                    receiver_nonce_b64=hiu_km.nonce,
                )
                checksum = hashlib.sha256(encrypted_b64.encode("ascii")).hexdigest()
                entries.append(
                    DataPushEntry(
                        content=encrypted_b64,
                        media="application/fhir+json",
                        checksum=checksum,
                        careContextReference=rec.care_context_reference,
                    )
                )
                status_items.append(
                    HIStatusResponseItem(
                        careContextReference=rec.care_context_reference,
                        hiStatus="OK",
                        description="Delivered",
                    )
                )
            except Exception as exc:
                logger.exception("Failed assembling/encrypting report id=%s", rec.id)
                status_items.append(
                    HIStatusResponseItem(
                        careContextReference=rec.care_context_reference,
                        hiStatus="ERRORED",
                        description=f"Processing error: {type(exc).__name__}",
                    )
                )

        push_payload = DataPushPayload(
            pageNumber=0,
            pageCount=1,
            transactionId=request.transactionId,
            entries=entries,
            keyMaterial=KeyMaterial(
                cryptoAlg=CRYPTO_ALG_ECDH,
                curve=CURVE_CURVE25519,
                dhPublicKey=DHPublicKey(
                    expiry=now_utc + timedelta(hours=1),
                    parameters="Curve25519/32byte random key",
                    keyValue=hip_pub_x509_b64,
                ),
                nonce=hip_keys.nonce_b64,
            ),
        )
        return push_payload, status_items

    @staticmethod
    def build_notify_payload(
        request: HealthInformationRequest,
        status_items: list[HIStatusResponseItem],
        session_status: str,
    ) -> HealthInformationNotifyPayload:
        """Day 23: Builds outbound ABDM v3 Health Information transfer notification."""
        return HealthInformationNotifyPayload(
            notification=HINotificationBody(
                consentId=request.hiRequest.consent.id,
                transactionId=request.transactionId,
                doneAt=datetime.now(timezone.utc),
                notifier=HINotifier(type="HIP", id=settings.ABDM_HIP_ID),
                statusNotification=HIStatusNotification(
                    sessionStatus=session_status,
                    hipId=settings.ABDM_HIP_ID,
                    statusResponses=status_items,
                ),
            )
        )

    @classmethod
    async def process_full_hi_request(
        cls,
        db: AsyncSession,
        request_id: UUID,
        request: HealthInformationRequest,
    ) -> dict[str, Any]:
        """Executes the full Day 21 -> 22 -> 23 HIP data transfer pipeline."""
        ack_payload, consent, hi_record = await cls.validate_and_ack_request(db, request_id, request)
        ack_res = await abdm_client.post_hi_on_request(ack_payload.model_dump(mode="json", exclude_none=True))

        if consent is None or ack_payload.error is not None:
            return {
                "stage": "on_request_rejected",
                "ack_res": ack_res,
                "error_code": ack_payload.error.code if ack_payload.error else "ON_REQUEST_REJECTED",
                "error_message": ack_payload.error.message if ack_payload.error else "HI request rejected",
            }

        ack_sc = int(ack_res.get("status_code", 503)) if isinstance(ack_res, dict) else 503
        ack_ok = (200 <= ack_sc < 300) and (not isinstance(ack_res, dict) or "error" not in ack_res)
        if not ack_ok:
            err_msg = str(ack_res.get("error") or ack_res.get("body") or f"HTTP {ack_sc}")[:500] if isinstance(ack_res, dict) else "on-request failed"
            if hi_record is not None:
                hi_record.status = "FAILED"
                hi_record.error_code = f"ON_REQUEST_HTTP_{ack_sc}"
                hi_record.error_message = err_msg
                await db.commit()
            return {
                "stage": "on_request_dispatch_failed",
                "session_status": "FAILED",
                "ack_res": ack_res,
                "error_code": f"ON_REQUEST_HTTP_{ack_sc}",
                "error_message": err_msg,
            }

        push_payload, status_items = await cls.assemble_and_encrypt_entries(db, request, consent)

        # Re-verify consent is still active/unexpired right before pushing PHI
        active_consent = await ConsentService.get_valid_consent(db, request.hiRequest.consent.id)
        if active_consent is None:
            for item in status_items:
                if item.hiStatus == "OK":
                    item.hiStatus = "ERRORED"
                    item.description = "Consent revoked or expired before data push"
            push_ok = False
            push_res: dict[str, Any] = {"status_code": 403, "error": "Consent revoked or expired before data push"}
        else:
            push_ok = True
            push_res = {"status_code": 200}
            if push_payload.entries:
                page_size = max(1, settings.HI_PUSH_PAGE_SIZE)
                chunks = [
                    push_payload.entries[i : i + page_size]
                    for i in range(0, len(push_payload.entries), page_size)
                ]
                for page_number, chunk in enumerate(chunks):
                    page_payload = push_payload.model_copy(
                        update={"entries": chunk, "pageNumber": page_number, "pageCount": len(chunks)}
                    )
                    push_res = await abdm_client.push_encrypted_health_info(
                        data_push_url=request.hiRequest.dataPushUrl,
                        payload=page_payload.model_dump(mode="json"),
                    )
                    sc = int(push_res.get("status_code", 503))
                    push_ok = (200 <= sc < 300) and ("error" not in push_res)
                    if not push_ok:
                        break

        if not push_ok:
            for item in status_items:
                if item.hiStatus == "OK":
                    item.hiStatus = "ERRORED"
                    item.description = f"HIU data push failed HTTP {push_res.get('status_code', 503)}"

        session_status = "TRANSFERRED" if (push_ok and any(i.hiStatus == "OK" for i in status_items)) else "FAILED"
        if push_ok and not status_items:
            # Valid consent with zero matching records in dateRange -> TRANSFERRED with empty statusResponses
            session_status = "TRANSFERRED"

        notify_payload = cls.build_notify_payload(
            request=request,
            status_items=status_items,
            session_status=session_status,
        )
        notify_body = notify_payload.model_dump(mode="json", exclude_none=True)
        done_at_utc = datetime.now(timezone.utc) - timedelta(seconds=1)
        notify_body["notification"]["doneAt"] = (
            done_at_utc.strftime("%Y-%m-%dT%H:%M:%S") + f".{done_at_utc.microsecond // 1000:03d}Z"
        )
        notify_res = await abdm_client.post_hi_notify(notify_body)
        notify_sc = int(notify_res.get("status_code", 503)) if isinstance(notify_res, dict) else 503
        notify_ok = (200 <= notify_sc < 300) and (not isinstance(notify_res, dict) or "error" not in notify_res)

        err_code: Optional[str] = None
        err_message: Optional[str] = None
        if not push_ok:
            err_code = f"PUSH_HTTP_{push_res.get('status_code', 503)}"
            err_message = str(push_res.get("error") or push_res.get("body") or "Push failed")[:500]
        elif not notify_ok:
            err_code = f"NOTIFY_HTTP_{notify_sc}"
            err_message = str(notify_res.get("error") or notify_res.get("body") or "Notify failed")[:500] if isinstance(notify_res, dict) else "Notify failed"
        elif session_status == "FAILED":
            err_code = "HI_ASSEMBLY_OR_ENCRYPTION_FAILED"
            err_message = status_items[0].description if status_items else "All entries failed processing"

        if hi_record is not None:
            hi_record.entries_pushed = len(push_payload.entries) if push_ok else 0
            hi_record.status = session_status if notify_ok else "FAILED"
            if err_code:
                hi_record.error_code = err_code
                hi_record.error_message = err_message
            await db.commit()

        return {
            "stage": "completed" if notify_ok else "notify_dispatch_failed",
            "session_status": session_status if notify_ok else "FAILED",
            "entries_pushed": len(push_payload.entries) if push_ok else 0,
            "ack_res": ack_res,
            "push_res": push_res,
            "notify_res": notify_res,
            "error_code": err_code,
            "error_message": err_message,
        }
