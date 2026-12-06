from datetime import datetime, timezone
from typing import Optional
from pydantic import BaseModel, Field, field_validator


class PatientCreateRequest(BaseModel):
    local_patient_id: str = Field(..., min_length=1, max_length=64, description="Local RIS/PACS Patient ID", examples=["P12345"])
    abha_address: str = Field(..., min_length=1, max_length=128, description="Patient ABHA Address", examples=["patient@sbx"])
    name: str = Field(..., min_length=1, max_length=255, description="Patient Full Name", examples=["Test Patient"])
    gender: str = Field(..., pattern="^(M|F|O)$", description="M, F, or O", examples=["F"])
    year_of_birth: int = Field(..., ge=1900, examples=[1980])
    mobile: Optional[str] = Field(default=None, max_length=32, description="Optional patient mobile number", examples=["+91-9876543210"])

    @field_validator("year_of_birth")
    @classmethod
    def _validate_yob(cls, value: int) -> int:
        current_year = datetime.now(timezone.utc).year
        if value > current_year:
            raise ValueError(f"year_of_birth cannot be in the future (>{current_year})")
        return value


class PatientResponse(BaseModel):
    local_patient_id: str
    abha_address: str
    name: str
    gender: str
    year_of_birth: int
    is_registered: bool = True
