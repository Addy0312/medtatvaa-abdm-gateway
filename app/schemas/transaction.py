from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field
from app.models.entities import TransactionStatus


class TransactionResponse(BaseModel):
    transaction_id: str = Field(..., description="Medtatvaa unique tracking UUID", examples=["gw_01J8K9..."])
    status: TransactionStatus = Field(default=TransactionStatus.PENDING, examples=[TransactionStatus.PENDING])
    abdm_request_id: Optional[str] = Field(None, description="Correlated ABDM Request ID", examples=["c1a2b3..."])
    message: Optional[str] = Field(None, examples=["Request accepted for processing"])


class TransactionStatusResponse(BaseModel):
    transaction_id: str = Field(..., examples=["gw_01J8K9..."])
    operation_type: str = Field(..., examples=["REPORT_SHARE"])
    status: TransactionStatus = Field(..., examples=[TransactionStatus.COMPLETED])
    abdm_request_id: Optional[str] = None
    abdm_transaction_id: Optional[str] = None
    retry_count: int = 0
    last_error_code: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None


class ErrorResponse(BaseModel):
    transaction_id: Optional[str] = None
    status: str = "FAILED_FINAL"
    error_code: str = Field(..., examples=["ABHA_INVALID"])
    message: str = Field(..., examples=["The provided ABHA address does not exist."])
    details: Optional[Any] = None
