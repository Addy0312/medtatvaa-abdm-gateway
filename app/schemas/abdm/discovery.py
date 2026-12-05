# app/schemas/abdm/discovery.py
from typing import List, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class Identifier(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: str = Field(..., description="e.g. MR, MOBILE, ABHA_NUMBER, ABHA_ADDRESS, EMAIL")
    value: str = Field(..., description="Identifier value")


class PatientDiscoveryQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(..., description="Patient ABHA Address, e.g. aditya@sbx")
    verifiedIdentifiers: List[Identifier] = Field(default_factory=list)
    unverifiedIdentifiers: List[Identifier] = Field(default_factory=list)
    name: Optional[str] = None
    gender: Optional[str] = None
    yearOfBirth: Optional[int] = None


class CareContextDiscoverRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    transactionId: UUID = Field(..., description="Transaction ID across the discovery session")
    patient: PatientDiscoveryQuery


class CareContextRepresentation(BaseModel):
    referenceNumber: str = Field(..., description="Care context reference number in HIP")
    display: str = Field(..., description="Human-readable label")


class PatientDiscoveryRepresentation(BaseModel):
    referenceNumber: str = Field(..., description="Local patient ID in Medtatvaa")
    display: str = Field(..., description="Patient display name")
    careContexts: List[CareContextRepresentation] = Field(default_factory=list)
    hiType: str = Field(default="DiagnosticReport", description="Health information type")
    count: int = Field(default=0, description="Number of care contexts in payload")
    matchedBy: List[str] = Field(default_factory=list, description="e.g. ['ABHA_ADDRESS']")


class GatewayResponseReference(BaseModel):
    requestId: UUID = Field(..., description="REQUEST-ID from the incoming request header")


class ErrorRepresentation(BaseModel):
    code: str
    message: str


class CareContextOnDiscoverPayload(BaseModel):
    transactionId: UUID = Field(..., description="Same transactionId from discover request")
    patient: Optional[PatientDiscoveryRepresentation] = None
    error: Optional[ErrorRepresentation] = None
    response: GatewayResponseReference
