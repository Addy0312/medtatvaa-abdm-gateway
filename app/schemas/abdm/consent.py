# app/schemas/abdm/consent.py
from datetime import datetime, timezone
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.abdm.discovery import ErrorRepresentation, GatewayResponseReference


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class ConsentPatientRef(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="Patient ABHA address")


class ConsentCareContextRef(BaseModel):
    model_config = ConfigDict(extra="ignore")

    patientReference: str
    careContextReference: str


class ConsentPurpose(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str
    code: str
    refUri: Optional[str] = None


class ConsentEntityRef(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: Optional[str] = None
    type: Optional[str] = None


class ConsentManagerRef(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str


class ConsentRequesterIdentifier(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: str
    type: str
    system: Optional[str] = None


class ConsentRequester(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    identifier: Optional[ConsentRequesterIdentifier] = None


class ConsentDateRange(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    from_date: datetime = Field(..., alias="from")
    to_date: datetime = Field(..., alias="to")

    @field_validator("from_date", "to_date")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _validate_range(self) -> "ConsentDateRange":
        if self.from_date > self.to_date:
            raise ValueError("dateRange.from must not be after dateRange.to")
        return self


class ConsentFrequency(BaseModel):
    model_config = ConfigDict(extra="ignore")

    unit: str = "HOUR"
    value: int = 1
    repeats: int = 0


class ConsentPermission(BaseModel):
    model_config = ConfigDict(extra="ignore")

    accessMode: str = Field(default="VIEW")
    dateRange: ConsentDateRange
    dataEraseAt: datetime
    frequency: Optional[ConsentFrequency] = None

    @field_validator("dataEraseAt")
    @classmethod
    def _normalize_erase_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class ConsentDetail(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Optional[str] = "v3"
    consentId: str = Field(..., min_length=1)
    createdAt: datetime
    patient: ConsentPatientRef
    careContexts: List[ConsentCareContextRef] = Field(default_factory=list)
    purpose: Optional[ConsentPurpose] = None
    hip: Optional[ConsentEntityRef] = None
    hiu: Optional[ConsentEntityRef] = None
    consentManager: Optional[ConsentManagerRef] = None
    requester: Optional[ConsentRequester] = None
    hiTypes: List[str] = Field(default_factory=list)
    permission: ConsentPermission

    @field_validator("consentId")
    @classmethod
    def _validate_consent_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("consentId must not be blank")
        return cleaned

    @field_validator("createdAt")
    @classmethod
    def _normalize_created_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class ConsentNotificationBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(..., description="GRANTED, EXPIRED, DENIED, REQUESTED, or REVOKED")
    consentId: str = Field(..., min_length=1)
    consentDetail: Optional[ConsentDetail] = None
    signature: Optional[str] = None
    grantAcknowledgement: Optional[bool] = None

    @field_validator("consentId")
    @classmethod
    def _validate_notif_consent_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("consentId must not be blank")
        return cleaned


class ConsentHipNotifyRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    notification: ConsentNotificationBody


class ConsentNotifyAcknowledgement(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="OK")
    consentId: str


class ConsentHipOnNotifyPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    acknowledgement: Optional[ConsentNotifyAcknowledgement] = None
    error: Optional[ErrorRepresentation] = None
    response: GatewayResponseReference
