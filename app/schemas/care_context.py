from pydantic import BaseModel, Field


class CareContextCreateRequest(BaseModel):
    local_patient_id: str = Field(..., min_length=1, max_length=64, examples=["P12345"])
    abha_address: str = Field(..., min_length=1, max_length=128, examples=["patient@sbx"])
    care_context_reference: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Study ID or Accession Number",
        examples=["US-2026-0001"],
    )
    display_name: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Readable study label",
        examples=["Ultrasound Abdomen - 31 Oct 2026"],
    )


class CareContextResponse(BaseModel):
    id: str
    local_patient_id: str
    abha_address: str
    care_context_reference: str
    display_name: str
    is_linked: bool
