# app/schemas/abdm/hip_linking.py
import re
from datetime import datetime, timezone
from typing import List, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, field_validator

_ABHA_NUMBER_PATTERN = re.compile(r"^\d{14}$")


# --- Outbound v3 Requests to ABDM ---

class GenerateTokenRequest(BaseModel):
    abhaNumber: Optional[str] = Field(default=None, description="14-digit ABHA number")
    abhaAddress: str = Field(..., description="Patient ABHA address, e.g. user@sbx")
    name: str = Field(..., min_length=1, description="Patient full name")
    gender: str = Field(..., pattern="^[MFODTU]$", description="M, F, O, D, T, or U")
    yearOfBirth: int = Field(..., ge=1900, le=2200, description="4-digit year of birth")


class LinkCareContextItem(BaseModel):
    referenceNumber: str = Field(..., min_length=1)
    display: str = Field(..., min_length=1)


class LinkCareContextPatient(BaseModel):
    referenceNumber: str = Field(..., min_length=1)
    display: str = Field(..., min_length=1)
    careContexts: List[LinkCareContextItem] = Field(..., min_length=1)
    hiType: str = Field(default="DiagnosticReport")
    count: int = Field(..., ge=1)


class LinkCareContextRequest(BaseModel):
    abhaNumber: Optional[str] = Field(default=None)
    abhaAddress: str = Field(..., min_length=1)
    patient: List[LinkCareContextPatient]


# --- Inbound v3 Callbacks from ABDM ---

class CallbackErrorDetail(BaseModel):
    model_config = ConfigDict(extra="ignore")

    code: Optional[Union[str, int]] = None
    message: Optional[str] = None


class CallbackResponseRef(BaseModel):
    model_config = ConfigDict(extra="ignore")

    requestId: Optional[str] = None


class OnGenerateTokenCallback(BaseModel):
    model_config = ConfigDict(extra="ignore")

    abhaAddress: Optional[str] = None
    linkToken: Optional[str] = None
    requestId: Optional[str] = None
    response: Optional[CallbackResponseRef] = None
    resp: Optional[CallbackResponseRef] = None
    error: Optional[CallbackErrorDetail] = None

    def correlation_request_id(self) -> Optional[str]:
        if self.response and self.response.requestId:
            return str(self.response.requestId)
        if self.resp and self.resp.requestId:
            return str(self.resp.requestId)
        if self.requestId:
            return str(self.requestId)
        return None


class OnCareContextCallback(BaseModel):
    model_config = ConfigDict(extra="ignore")

    abhaAddress: Optional[str] = None
    status: Optional[str] = None
    requestId: Optional[str] = None
    response: Optional[CallbackResponseRef] = None
    resp: Optional[CallbackResponseRef] = None
    error: Optional[CallbackErrorDetail] = None

    def correlation_request_id(self) -> Optional[str]:
        if self.response and self.response.requestId:
            return str(self.response.requestId)
        if self.resp and self.resp.requestId:
            return str(self.resp.requestId)
        if self.requestId:
            return str(self.requestId)
        return None


# --- Internal Product API Schema ---

class HipLinkTriggerRequest(BaseModel):
    abha_address: str = Field(..., min_length=1, description="Verified patient ABHA address")
    abha_number: Optional[str] = Field(default=None, description="Optional 14-digit ABHA number")
    local_patient_id: str = Field(..., min_length=1, description="Local patient ID in HIP")
    patient_name: str = Field(default="Medtatvaa Patient", min_length=1)
    gender: str = Field(..., pattern="^[MFODTU]$", description="Gender code: M, F, O, D, T, or U")
    year_of_birth: int = Field(..., ge=1900, description="4-digit birth year from 1900 to current year")
    care_context_references: List[str] = Field(..., min_length=1, description="Care context references to link")

    @field_validator("abha_number", mode="before")
    @classmethod
    def normalize_and_validate_abha_number(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(value).replace("-", "").strip()
        if not cleaned:
            return None
        if not _ABHA_NUMBER_PATTERN.match(cleaned):
            raise ValueError("abha_number must be a 14-digit number (dashes allowed)")
        return cleaned

    @field_validator("year_of_birth")
    @classmethod
    def validate_year_of_birth(cls, value: int) -> int:
        current_year = datetime.now(timezone.utc).year
        if value < 1900 or value > current_year:
            raise ValueError(f"year_of_birth must be between 1900 and {current_year}")
        return value
