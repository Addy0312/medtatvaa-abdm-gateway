# app/schemas/abdm/data_flow.py
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.abdm.discovery import ErrorRepresentation, GatewayResponseReference


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class HIConsentReference(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)

    @field_validator("id")
    @classmethod
    def _clean_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("consent.id must not be blank")
        return cleaned


class HIDateRange(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    from_date: datetime = Field(..., alias="from")
    to_date: datetime = Field(..., alias="to")

    @field_validator("from_date", "to_date")
    @classmethod
    def _norm_dt(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _check_order(self) -> "HIDateRange":
        if self.from_date > self.to_date:
            raise ValueError("dateRange.from must not be after dateRange.to")
        return self


class DHPublicKey(BaseModel):
    model_config = ConfigDict(extra="ignore")

    expiry: datetime
    parameters: str = Field(default="Curve25519/32byte random key")
    keyValue: str = Field(..., min_length=1)

    @field_validator("expiry")
    @classmethod
    def _norm_expiry(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class KeyMaterial(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cryptoAlg: str = Field(default="ECDH")
    curve: str = Field(default="Curve25519")
    dhPublicKey: DHPublicKey
    nonce: str = Field(..., min_length=1)


class HIRequestBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    consent: HIConsentReference
    dateRange: HIDateRange
    dataPushUrl: str = Field(..., min_length=1)
    keyMaterial: KeyMaterial

    @field_validator("dataPushUrl")
    @classmethod
    def _validate_push_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("dataPushUrl must be a valid http(s) URL")
        return cleaned


class HealthInformationRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    transactionId: UUID
    hiRequest: HIRequestBody


# --- Outbound v3: HIP on-request ---

class HIOnRequestAck(BaseModel):
    transactionId: UUID
    sessionStatus: str = Field(default="ACKNOWLEDGED")


class HealthInformationOnRequestPayload(BaseModel):
    hiRequest: Optional[HIOnRequestAck] = None
    error: Optional[ErrorRepresentation] = None
    response: GatewayResponseReference


# --- Outbound: Encrypted Data Push to HIU dataPushUrl ---

class DataPushEntry(BaseModel):
    content: str = Field(..., min_length=1)
    media: str = Field(default="application/fhir+json")
    checksum: str = Field(..., min_length=1)
    careContextReference: str = Field(..., min_length=1)


class DataPushPayload(BaseModel):
    pageNumber: int = Field(default=0, ge=0)
    pageCount: int = Field(default=1, ge=1)
    transactionId: UUID
    entries: List[DataPushEntry] = Field(default_factory=list)
    keyMaterial: KeyMaterial


# --- Outbound v3: Health Information Transfer Notify ---

class HINotifier(BaseModel):
    type: str = Field(default="HIP")
    id: str = Field(..., min_length=1)


class HIStatusResponseItem(BaseModel):
    careContextReference: str = Field(..., min_length=1)
    hiStatus: str = Field(..., description="OK, DELIVERED, or ERRORED")
    description: str = Field(default="Transferred")


class HIStatusNotification(BaseModel):
    sessionStatus: str = Field(..., description="TRANSFERRED or FAILED")
    hipId: str = Field(..., min_length=1)
    statusResponses: List[HIStatusResponseItem] = Field(default_factory=list)


class HINotificationBody(BaseModel):
    consentId: str = Field(..., min_length=1)
    transactionId: UUID
    doneAt: datetime
    notifier: HINotifier
    statusNotification: HIStatusNotification


class HealthInformationNotifyPayload(BaseModel):
    notification: HINotificationBody
