# app/services/transaction_service.py
import uuid
from typing import Optional
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.exceptions import MedtatvaaBaseException
from app.models.entities import GatewayTransaction, TransactionStatus


class TransactionConflictError(MedtatvaaBaseException):
    """Raised when transaction creation or idempotency lookup encounters a conflict."""

    def __init__(
        self,
        message: str,
        code: str = "TRANSACTION_CONFLICT",
        details: Optional[object] = None,
        transaction_id: Optional[str] = None,
    ):
        super().__init__(
            error_code=code,
            message=message,
            status_code=409,
            details=details,
            transaction_id=transaction_id,
        )
        self.code = code


class TransactionService:
    @staticmethod
    def _validate_existing_tx(
        existing_tx: GatewayTransaction,
        idempotency_key: str,
        operation_type: str,
        request_hash: Optional[str],
    ) -> None:
        if existing_tx.operation_type != operation_type:
            raise TransactionConflictError(
                message="Idempotency key already exists for a different operation type.",
                code="IDEMPOTENCY_OPERATION_CONFLICT",
                details={
                    "idempotency_key": idempotency_key,
                    "expected_operation_type": operation_type,
                    "actual_operation_type": existing_tx.operation_type,
                },
                transaction_id=existing_tx.gateway_transaction_id,
            )
        if request_hash and existing_tx.request_hash and existing_tx.request_hash != request_hash:
            raise TransactionConflictError(
                message="Idempotency key already exists with a different request payload.",
                code="IDEMPOTENCY_PAYLOAD_CONFLICT",
                details={"idempotency_key": idempotency_key},
                transaction_id=existing_tx.gateway_transaction_id,
            )

    @staticmethod
    async def get_or_create_transaction(
        db: AsyncSession,
        idempotency_key: str,
        operation_type: str,
        abdm_request_id: Optional[str] = None,
        request_hash: Optional[str] = None,
        commit: bool = True,
    ) -> tuple[GatewayTransaction, bool]:
        """
        Retrieves existing transaction by idempotency_key or creates a new one.
        Validates operation_type and request_hash match when an existing transaction is returned.
        Handles concurrent identical inserts gracefully by re-selecting on IntegrityError.
        Returns: (transaction_instance, is_created_bool)
        """
        query = select(GatewayTransaction).where(GatewayTransaction.idempotency_key == idempotency_key)
        result = await db.execute(query)
        existing_tx = result.scalar_one_or_none()

        if existing_tx:
            TransactionService._validate_existing_tx(existing_tx, idempotency_key, operation_type, request_hash)
            return existing_tx, False

        new_tx = GatewayTransaction(
            gateway_transaction_id=f"gw_{uuid.uuid4().hex[:16]}",
            idempotency_key=idempotency_key,
            abdm_request_id=abdm_request_id or str(uuid.uuid4()),
            operation_type=operation_type,
            request_hash=request_hash,
            status=TransactionStatus.PENDING,
            retry_count=0,
        )
        db.add(new_tx)
        try:
            await db.flush()
            if commit:
                await db.commit()
                await db.refresh(new_tx)
        except IntegrityError as exc:
            if commit:
                await db.rollback()
                concurrent_tx = (
                    await db.execute(
                        select(GatewayTransaction).where(GatewayTransaction.idempotency_key == idempotency_key)
                    )
                ).scalar_one_or_none()
                if concurrent_tx is not None:
                    TransactionService._validate_existing_tx(concurrent_tx, idempotency_key, operation_type, request_hash)
                    return concurrent_tx, False
            raise TransactionConflictError(
                message="Idempotency key already exists concurrently.",
                code="IDEMPOTENCY_CONFLICT",
                details={"idempotency_key": idempotency_key},
            ) from exc
        return new_tx, True

    @staticmethod
    async def get_by_id(db: AsyncSession, transaction_id: str) -> Optional[GatewayTransaction]:
        query = select(GatewayTransaction).where(GatewayTransaction.gateway_transaction_id == transaction_id)
        result = await db.execute(query)
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_idempotency_key(db: AsyncSession, idempotency_key: str) -> Optional[GatewayTransaction]:
        query = select(GatewayTransaction).where(GatewayTransaction.idempotency_key == idempotency_key)
        result = await db.execute(query)
        return result.scalar_one_or_none()
