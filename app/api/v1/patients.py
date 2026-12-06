import hashlib
import json
from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.database import get_db
from app.models.entities import TransactionStatus
from app.schemas.patient import PatientCreateRequest, PatientResponse
from app.services.transaction_service import TransactionConflictError, TransactionService

router = APIRouter(prefix="/patients", tags=["Patients"])


@router.post("", response_model=PatientResponse, status_code=status.HTTP_201_CREATED)
async def register_patient(
    payload: PatientCreateRequest,
    x_idempotency_key: str = Header(
        ...,
        min_length=1,
        max_length=128,
        description="Unique client request key to prevent duplicate submissions",
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    Registers a synthetic/local patient reference in the Medtatvaa Gateway.
    """
    canonical_json = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    tx, created = await TransactionService.get_or_create_transaction(
        db=db,
        idempotency_key=x_idempotency_key,
        operation_type="PATIENT_REGISTER",
        commit=False,
    )

    if not created:
        if tx.abdm_transaction_id and tx.abdm_transaction_id != payload_hash:
            raise TransactionConflictError(
                message="Idempotency key already used with a different patient payload.",
                code="IDEMPOTENCY_PAYLOAD_CONFLICT",
                details={"idempotency_key": x_idempotency_key},
                transaction_id=tx.gateway_transaction_id,
            )
    else:
        tx.abdm_transaction_id = payload_hash
        tx.status = TransactionStatus.COMPLETED
        await db.commit()

    return PatientResponse(
        local_patient_id=payload.local_patient_id,
        abha_address=payload.abha_address,
        name=payload.name,
        gender=payload.gender,
        year_of_birth=payload.year_of_birth,
        is_registered=True,
    )
