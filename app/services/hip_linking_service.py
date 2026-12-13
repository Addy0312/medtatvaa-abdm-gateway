# app/services/hip_linking_service.py
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
from uuid import uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
from app.core.exceptions import AbhaInvalidException
from app.services.transaction_service import TransactionConflictError, TransactionService
from app.models.entities import (
    CareContextRecord,
    GatewayTransaction,
    LinkSession,
    LinkToken,
    TransactionStatus,
)
from app.schemas.abdm.hip_linking import (
    GenerateTokenRequest,
    HipLinkTriggerRequest,
    LinkCareContextItem,
    LinkCareContextPatient,
    LinkCareContextRequest,
    OnCareContextCallback,
    OnGenerateTokenCallback,
)

logger = logging.getLogger(__name__)

SUCCESS_CARECONTEXT_STATUS = "Successfully Linked care context"


def _clean_error_code(raw_code: Optional[str | int]) -> Optional[str]:
    if raw_code is None:
        return None
    text = str(raw_code).strip()
    if ": " in text:
        text = text.split(": ", 1)[0].strip()
    return text or None


def _mask_abha(abha: str) -> str:
    if "@" not in abha:
        return "***"
    local, domain = abha.split("@", 1)
    prefix = local[:2] if len(local) >= 2 else "*"
    return f"{prefix}***@{domain}"


class HipLinkingService:
    @staticmethod
    async def _fetch_unlinked_contexts(
        db: AsyncSession,
        normalized_abha: str,
        care_context_refs: List[str],
        local_patient_id: Optional[str] = None,
    ) -> List[CareContextRecord]:
        stmt = select(CareContextRecord).where(
            CareContextRecord.abha_address == normalized_abha,
            CareContextRecord.care_context_reference.in_(care_context_refs),
        )
        records = list((await db.execute(stmt)).scalars().all())
        found_refs = {r.care_context_reference for r in records}
        missing_refs = [ref for ref in care_context_refs if ref not in found_refs]
        if not records or missing_refs:
            raise AbhaInvalidException(
                f"Care contexts not found for ABHA '{_mask_abha(normalized_abha)}': {missing_refs or care_context_refs}"
            )
        if local_patient_id is not None:
            mismatched = [r for r in records if r.local_patient_id != local_patient_id]
            if mismatched:
                raise AbhaInvalidException(
                    f"Care context local_patient_id does not match '{local_patient_id}'"
                )
        unlinked = [r for r in records if not r.is_linked]
        if not unlinked:
            raise AbhaInvalidException(
                f"All requested care contexts for ABHA '{_mask_abha(normalized_abha)}' are already linked"
            )
        return unlinked

    @staticmethod
    async def _get_valid_link_token(
        db: AsyncSession,
        normalized_abha: str,
        now_utc: datetime,
    ) -> Optional[LinkToken]:
        token_row = (
            await db.execute(
                select(LinkToken).where(LinkToken.abha_address == normalized_abha)
            )
        ).scalar_one_or_none()
        if token_row is None:
            return None
        expires_at = token_row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now_utc:
            return None
        return token_row

    @staticmethod
    async def _dispatch_carecontext_link(
        db: AsyncSession,
        now_utc: datetime,
        normalized_abha: str,
        abha_number: Optional[str],
        local_patient_id: str,
        patient_display: str,
        care_contexts: List[Tuple[str, str]],
        link_token_value: str,
        idempotency_key: Optional[str] = None,
    ) -> str:
        req_id_str = str(uuid4())
        tx = GatewayTransaction(
            idempotency_key=idempotency_key or f"hip-link-cc-{req_id_str}",
            abdm_request_id=req_id_str,
            operation_type="HIP_LINK_CARECONTEXT",
            status=TransactionStatus.PENDING,
        )
        db.add(tx)

        session = LinkSession(
            link_ref_number=req_id_str,
            transaction_id=req_id_str,
            abha_address=normalized_abha,
            patient_reference=local_patient_id,
            care_contexts=json.dumps(
                {
                    "refs": [ref for ref, _ in care_contexts],
                    "items": [{"referenceNumber": ref, "display": disp} for ref, disp in care_contexts],
                    "patient_display": patient_display,
                    "abha_number": abha_number,
                }
            ),
            otp="NA",
            is_confirmed=0,
            expires_at=now_utc + timedelta(hours=24),
            created_at=now_utc,
        )
        db.add(session)
        try:
            await db.commit()
            await db.refresh(tx)
        except IntegrityError as exc:
            await db.rollback()
            if idempotency_key:
                existing_tx = await TransactionService.get_by_idempotency_key(db=db, idempotency_key=idempotency_key)
                if existing_tx is not None:
                    if existing_tx.operation_type in {"HIP_TOKEN_GENERATE", "HIP_LINK_CARECONTEXT"}:
                        return existing_tx.gateway_transaction_id
                    raise TransactionConflictError(
                        message="Idempotency key already exists for a different operation type.",
                        code="IDEMPOTENCY_OPERATION_CONFLICT",
                        details={"idempotency_key": idempotency_key},
                        transaction_id=existing_tx.gateway_transaction_id,
                    ) from exc
            raise TransactionConflictError(
                message="Concurrent conflict initiating HIP care-context link.",
                code="IDEMPOTENCY_CONFLICT",
            ) from exc

        digits_abha_num = "".join(ch for ch in (abha_number or "") if ch.isdigit()) or None
        outbound_payload = LinkCareContextRequest(
            abhaNumber=digits_abha_num,
            abhaAddress=normalized_abha,
            patient=[
                LinkCareContextPatient(
                    referenceNumber=local_patient_id,
                    display=patient_display,
                    careContexts=[
                        LinkCareContextItem(referenceNumber=ref, display=disp)
                        for ref, disp in care_contexts
                    ],
                    hiType="DiagnosticReport",
                    count=len(care_contexts),
                )
            ],
        )
        result = await abdm_client.link_care_contexts(
            payload=outbound_payload.model_dump(mode="json", exclude_none=True),
            link_token=link_token_value,
            request_id=req_id_str,
        )
        status_code = int(result.get("status_code", 503))
        if status_code == 401 and result.get("error_code") == "ABDM_AUTH_FAILED":
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = "ABDM_AUTH_FAILED"
            tx.last_provider_error = str(result.get("error", "ABDM authentication failed"))[:500]
            await db.commit()
        elif status_code == 503 or "error" in result:
            tx.status = TransactionStatus.FAILED_RETRYABLE
            tx.last_error_code = "ABDM_503"
            tx.last_provider_error = str(result.get("error", "HTTP 503"))[:500]
            await db.commit()
        elif not (200 <= status_code < 300):
            raw_body = result.get("body")
            body = raw_body if isinstance(raw_body, dict) else {}
            raw_err = body.get("error")
            err_obj = raw_err if isinstance(raw_err, dict) else {}
            err_code = _clean_error_code(err_obj.get("code")) or f"HTTP_{status_code}"
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = err_code
            tx.last_provider_error = str(err_obj.get("message") or body or status_code)[:500]
            if err_code == "ABDM-1038":
                await db.execute(delete(LinkToken).where(LinkToken.abha_address == normalized_abha))
            await db.commit()

        return tx.gateway_transaction_id

    @staticmethod
    async def initiate_hip_link(
        db: AsyncSession,
        request: HipLinkTriggerRequest,
        idempotency_key: Optional[str] = None,
    ) -> str:
        """
        Initiates ABDM v3 HIP-initiated linking:
        1) Verifies unlinked care contexts exist for the ABHA address.
        2) Reuses non-expired LinkToken if present and dispatches carecontext link directly;
           otherwise pre-stores LinkSession + GatewayTransaction(HIP_TOKEN_GENERATE) and calls generate_link_token.
        """
        if idempotency_key:
            existing_tx = await TransactionService.get_by_idempotency_key(db=db, idempotency_key=idempotency_key)
            if existing_tx is not None:
                if existing_tx.operation_type not in {"HIP_TOKEN_GENERATE", "HIP_LINK_CARECONTEXT"}:
                    raise TransactionConflictError(
                        message="Idempotency key already exists for a different operation type.",
                        code="IDEMPOTENCY_OPERATION_CONFLICT",
                        details={
                            "idempotency_key": idempotency_key,
                            "actual_operation_type": existing_tx.operation_type,
                        },
                        transaction_id=existing_tx.gateway_transaction_id,
                    )
                return existing_tx.gateway_transaction_id

        normalized_abha = request.abha_address.strip().lower()
        unlinked_records = await HipLinkingService._fetch_unlinked_contexts(
            db=db,
            normalized_abha=normalized_abha,
            care_context_refs=request.care_context_references,
            local_patient_id=request.local_patient_id,
        )
        now_utc = datetime.now(timezone.utc)
        context_pairs: List[Tuple[str, str]] = [
            (r.care_context_reference, r.display_name) for r in unlinked_records
        ]

        existing_token = await HipLinkingService._get_valid_link_token(
            db=db,
            normalized_abha=normalized_abha,
            now_utc=now_utc,
        )
        if existing_token is not None:
            return await HipLinkingService._dispatch_carecontext_link(
                db=db,
                now_utc=now_utc,
                normalized_abha=normalized_abha,
                abha_number=request.abha_number,
                local_patient_id=request.local_patient_id,
                patient_display=request.patient_name,
                care_contexts=context_pairs,
                link_token_value=existing_token.link_token,
                idempotency_key=idempotency_key,
            )

        req_id_str = str(uuid4())
        tx = GatewayTransaction(
            idempotency_key=idempotency_key or f"hip-token-gen-{req_id_str}",
            abdm_request_id=req_id_str,
            operation_type="HIP_TOKEN_GENERATE",
            status=TransactionStatus.PENDING,
        )
        db.add(tx)

        session = LinkSession(
            link_ref_number=req_id_str,
            transaction_id=req_id_str,
            abha_address=normalized_abha,
            patient_reference=request.local_patient_id,
            care_contexts=json.dumps(
                {
                    "refs": [ref for ref, _ in context_pairs],
                    "items": [{"referenceNumber": ref, "display": disp} for ref, disp in context_pairs],
                    "patient_display": request.patient_name,
                    "abha_number": request.abha_number,
                }
            ),
            otp="NA",
            is_confirmed=0,
            expires_at=now_utc + timedelta(hours=24),
            created_at=now_utc,
        )
        db.add(session)
        try:
            await db.commit()
            await db.refresh(tx)
        except IntegrityError as exc:
            await db.rollback()
            if idempotency_key:
                existing_tx = await TransactionService.get_by_idempotency_key(db=db, idempotency_key=idempotency_key)
                if existing_tx is not None:
                    if existing_tx.operation_type in {"HIP_TOKEN_GENERATE", "HIP_LINK_CARECONTEXT"}:
                        return existing_tx.gateway_transaction_id
                    raise TransactionConflictError(
                        message="Idempotency key already exists for a different operation type.",
                        code="IDEMPOTENCY_OPERATION_CONFLICT",
                        details={"idempotency_key": idempotency_key},
                        transaction_id=existing_tx.gateway_transaction_id,
                    ) from exc
            raise TransactionConflictError(
                message="Concurrent conflict initiating HIP care-context link.",
                code="IDEMPOTENCY_CONFLICT",
            ) from exc

        outbound_payload = GenerateTokenRequest(
            abhaNumber=request.abha_number,
            abhaAddress=normalized_abha,
            name=request.patient_name,
            gender=request.gender,
            yearOfBirth=request.year_of_birth,
        )
        result = await abdm_client.generate_link_token(
            payload=outbound_payload.model_dump(mode="json", exclude_none=True),
            request_id=req_id_str,
        )
        status_code = int(result.get("status_code", 503))
        if status_code == 401 and result.get("error_code") == "ABDM_AUTH_FAILED":
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = "ABDM_AUTH_FAILED"
            tx.last_provider_error = str(result.get("error", "ABDM authentication failed"))[:500]
            await db.commit()
        elif status_code == 503 or "error" in result:
            tx.status = TransactionStatus.FAILED_RETRYABLE
            tx.last_error_code = "ABDM_503"
            tx.last_provider_error = str(result.get("error", "HTTP 503"))[:500]
            await db.commit()
        elif not (200 <= status_code < 300):
            raw_body = result.get("body")
            body = raw_body if isinstance(raw_body, dict) else {}
            raw_err = body.get("error")
            err_obj = raw_err if isinstance(raw_err, dict) else {}
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = _clean_error_code(err_obj.get("code")) or f"HTTP_{status_code}"
            tx.last_provider_error = str(err_obj.get("message") or body or status_code)[:500]
            await db.commit()

        return tx.gateway_transaction_id

    @staticmethod
    async def handle_on_generate_token(db: AsyncSession, callback: OnGenerateTokenCallback) -> None:
        """
        Handles ABDM callback POST /api/v3/hip/token/on-generate-token.
        Stores linkToken (180 days) and dispatches link_care_contexts for pending session.
        Never logs the token value.
        """
        corr_req_id = callback.correlation_request_id()
        if not corr_req_id:
            logger.warning("on-generate-token callback missing correlation requestId")
            return

        tx = (
            await db.execute(
                select(GatewayTransaction).where(GatewayTransaction.abdm_request_id == corr_req_id)
            )
        ).scalar_one_or_none()
        if tx is None or tx.operation_type != "HIP_TOKEN_GENERATE":
            logger.warning("on-generate-token callback for unknown or mismatched requestId=%s", corr_req_id)
            return

        if tx.status in (TransactionStatus.COMPLETED, TransactionStatus.FAILED_FINAL):
            return

        if callback.error:
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = _clean_error_code(callback.error.code)
            tx.last_provider_error = callback.error.message
            await db.commit()
            return

        if not callback.linkToken:
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = "MISSING_LINK_TOKEN"
            tx.last_provider_error = "Callback contained neither error nor linkToken"
            await db.commit()
            return

        session = (
            await db.execute(
                select(LinkSession).where(LinkSession.link_ref_number == corr_req_id)
            )
        ).scalar_one_or_none()

        target_abha = (callback.abhaAddress or (session.abha_address if session else "")).strip().lower()
        if not target_abha:
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = "MISSING_ABHA_ADDRESS"
            tx.last_provider_error = "Callback contained no abhaAddress and no linked session"
            await db.commit()
            logger.warning("on-generate-token callback missing abhaAddress for requestId=%s", corr_req_id)
            return

        now_utc = datetime.now(timezone.utc)
        expires_at = now_utc + timedelta(days=180)

        existing_token = (
            await db.execute(
                select(LinkToken).where(LinkToken.abha_address == target_abha)
            )
        ).scalar_one_or_none()
        if existing_token is not None:
            existing_token.link_token = callback.linkToken
            existing_token.expires_at = expires_at
        else:
            try:
                async with db.begin_nested():
                    db.add(
                        LinkToken(
                            abha_address=target_abha,
                            link_token=callback.linkToken,
                            expires_at=expires_at,
                            created_at=now_utc,
                        )
                    )
                    await db.flush()
            except IntegrityError:
                existing_after = (
                    await db.execute(
                        select(LinkToken).where(LinkToken.abha_address == target_abha)
                    )
                ).scalar_one_or_none()
                if existing_after is not None:
                    existing_after.link_token = callback.linkToken
                    existing_after.expires_at = expires_at

        await db.commit()
        logger.info("Stored linkToken for abha_address=%s (requestId=%s)", _mask_abha(target_abha), corr_req_id)

        if session is not None:
            raw_ctx = json.loads(session.care_contexts)
            if isinstance(raw_ctx, dict):
                items_raw = raw_ctx.get("items") or []
                context_pairs = [
                    (item["referenceNumber"], item["display"])
                    for item in items_raw
                    if "referenceNumber" in item and "display" in item
                ]
                patient_display = raw_ctx.get("patient_display") or session.patient_reference
                abha_number = raw_ctx.get("abha_number")
            else:
                refs = list(raw_ctx)
                rows = list(
                    (
                        await db.execute(
                            select(CareContextRecord).where(
                                CareContextRecord.abha_address == target_abha,
                                CareContextRecord.care_context_reference.in_(refs),
                            )
                        )
                    ).scalars().all()
                )
                context_pairs = [(r.care_context_reference, r.display_name) for r in rows]
                patient_display = session.patient_reference
                abha_number = None

            if context_pairs:
                await HipLinkingService._dispatch_carecontext_link(
                    db=db,
                    now_utc=now_utc,
                    normalized_abha=target_abha,
                    abha_number=abha_number,
                    local_patient_id=session.patient_reference,
                    patient_display=patient_display,
                    care_contexts=context_pairs,
                    link_token_value=callback.linkToken,
                )

        tx.status = TransactionStatus.COMPLETED
        await db.commit()

    @staticmethod
    async def handle_on_carecontext(db: AsyncSession, callback: OnCareContextCallback) -> None:
        """
        Handles ABDM callback POST /api/v3/link/on_carecontext.
        Idempotent on LINKED transaction. Marks care contexts is_linked=1 only on exact success status without error.
        Deletes stored LinkToken on ABDM-1038.
        """
        corr_req_id = callback.correlation_request_id()
        if not corr_req_id:
            logger.warning("on_carecontext callback missing correlation requestId")
            return

        tx = (
            await db.execute(
                select(GatewayTransaction).where(GatewayTransaction.abdm_request_id == corr_req_id)
            )
        ).scalar_one_or_none()
        if tx is None or tx.operation_type != "HIP_LINK_CARECONTEXT":
            logger.warning("on_carecontext callback for unknown or mismatched requestId=%s", corr_req_id)
            return

        if tx.status in (TransactionStatus.LINKED, TransactionStatus.FAILED_FINAL):
            return

        session = (
            await db.execute(
                select(LinkSession).where(LinkSession.link_ref_number == corr_req_id)
            )
        ).scalar_one_or_none()

        is_success = callback.status == SUCCESS_CARECONTEXT_STATUS and callback.error is None
        if not is_success:
            err_code = _clean_error_code(callback.error.code if callback.error else None) or "LINK_FAILED"
            tx.status = TransactionStatus.FAILED_FINAL
            tx.last_error_code = err_code
            tx.last_provider_error = (
                callback.error.message if callback.error and callback.error.message else (callback.status or "Failed to link care context")
            )
            if err_code == "ABDM-1038":
                target_abha = (
                    (callback.abhaAddress or (session.abha_address if session else "")).strip().lower()
                )
                if target_abha:
                    await db.execute(delete(LinkToken).where(LinkToken.abha_address == target_abha))
            await db.commit()
            return

        if session is not None:
            session.is_confirmed = 1
            raw_ctx = json.loads(session.care_contexts)
            refs = raw_ctx["refs"] if isinstance(raw_ctx, dict) else list(raw_ctx)
            if refs:
                await db.execute(
                    update(CareContextRecord)
                    .where(
                        CareContextRecord.abha_address == session.abha_address,
                        CareContextRecord.care_context_reference.in_(refs),
                    )
                    .values(is_linked=1)
                )

        tx.status = TransactionStatus.LINKED
        await db.commit()
