from datetime import datetime, timezone
from pydantic import BaseModel, Field, field_validator


class FacilityInfo(BaseModel):
    facility_id: str = Field(..., min_length=1, max_length=64, description="ABDM HFR Facility ID", examples=["SBX-FACILITY-ID"])
    name: str = Field(..., min_length=1, max_length=255, description="Name of Clinic/Imaging Centre", examples=["Demo Imaging Centre"])


class PatientDemographics(BaseModel):
    local_patient_id: str = Field(..., min_length=1, max_length=64, examples=["P12345"])
    abha_address: str = Field(..., min_length=1, max_length=128, examples=["sandbox-user@sbx"])
    name: str = Field(..., min_length=1, max_length=255, examples=["Test Patient"])
    gender: str = Field(..., pattern="^(M|F|O)$", examples=["F"])
    year_of_birth: int = Field(..., ge=1900, examples=[1980])

    @field_validator("year_of_birth")
    @classmethod
    def _validate_yob(cls, value: int) -> int:
        current_year = datetime.now(timezone.utc).year
        if value > current_year:
            raise ValueError(f"year_of_birth cannot be in the future (>{current_year})")
        return value


class StudyInfo(BaseModel):
    local_study_id: str = Field(..., min_length=1, max_length=128, examples=["US-2026-0001"])
    study_instance_uid: str = Field(..., min_length=1, max_length=128, examples=["1.2.840.113619.2.55.3.12345"])
    modality: str = Field(default="US", min_length=1, max_length=32, examples=["US"])
    study_date_time: datetime = Field(..., examples=["2026-10-31T10:00:00+05:30"])
    description: str = Field(..., min_length=1, max_length=255, examples=["Ultrasound Abdomen"])


class ReportInfo(BaseModel):
    local_report_id: str = Field(..., min_length=1, max_length=64, examples=["RPT-0001"])
    status: str = Field(default="FINAL", min_length=1, max_length=32, examples=["FINAL"])
    title: str = Field(..., min_length=1, max_length=255, examples=["US Abdomen"])
    findings: str = Field(..., min_length=1, examples=["Synthetic test findings only. Liver and kidneys appear normal."])
    impression: str = Field(..., min_length=1, examples=["Synthetic test impression only. No focal abnormalities."])
    finalized_at: datetime = Field(..., examples=["2026-10-31T10:20:00+05:30"])


class ReportingPractitioner(BaseModel):
    name: str = Field(..., min_length=1, max_length=255, examples=["Dr Test"])
    registration_number: str = Field(..., min_length=1, max_length=64, examples=["TEST-REG-1234"])


class CanonicalDiagnosticReportPayload(BaseModel):
    schema_version: str = Field(default="1.0", min_length=1, max_length=16, examples=["1.0"])
    facility: FacilityInfo
    patient: PatientDemographics
    study: StudyInfo
    report: ReportInfo
    reporting_practitioner: ReportingPractitioner
