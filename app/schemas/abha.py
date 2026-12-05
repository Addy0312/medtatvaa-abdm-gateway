# app/schemas/abha.py
from typing import Literal, Optional
from pydantic import BaseModel, Field
from app.models.entities import TransactionStatus


class AbhaVerifyRequest(BaseModel):
    abha_address: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Patient ABHA Address",
        examples=["sandbox-user@sbx"],
    )
    auth_mode: Literal["MOBILE_OTP", "AADHAAR_OTP"] = Field(
        default="MOBILE_OTP",
        description="Authentication mode: MOBILE_OTP or AADHAAR_OTP",
        examples=["MOBILE_OTP"],
    )


class AbhaOtpConfirmRequest(BaseModel):
    transaction_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Transaction ID returned from verify-or-link",
        examples=["gw_01J8K9..."],
    )
    otp: str = Field(
        ...,
        min_length=6,
        max_length=6,
        pattern=r"^\d{6}$",
        description="6-digit verification OTP",
        examples=["123456"],
    )


class AbhaProfileData(BaseModel):
    abha_address: str
    abha_number: Optional[str] = None
    name: str
    gender: str
    year_of_birth: int
    mobile: Optional[str] = None


class AbhaVerificationResponse(BaseModel):
    transaction_id: str
    status: TransactionStatus
    action_required: Optional[str] = Field(
        None,
        description="Next client action, e.g. OTP_REQUIRED",
        examples=["OTP_REQUIRED"],
    )
    message: str
    profile: Optional[AbhaProfileData] = None
