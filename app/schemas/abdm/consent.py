# app/schemas/abdm/consent.py
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field

from app.schemas.abdm.discovery import ErrorRepresentation, GatewayResponseReference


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


class ConsentDetail(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Optional[str] = "v3"
    consentId: str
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


class ConsentNotificationBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(..., description="GRANTED, EXPIRED, DENIED, REQUESTED, or REVOKED")
    consentId: str
    consentDetail: Optional[ConsentDetail] = None
    signature: Optional[str] = None
    grantAcknowledgement: Optional[bool] = None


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
