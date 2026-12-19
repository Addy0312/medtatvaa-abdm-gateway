from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from uuid import UUID

import pytest

from app.schemas.canonical_report import (
    CanonicalDiagnosticReportPayload,
    FacilityInfo,
    PatientDemographics,
    ReportingPractitioner,
    ReportInfo,
    StudyInfo,
)
from app.services.fhir_builders import FhirBuilderConfig
from app.services.fhir_bundle_assembler import (
    FhirBundleConfig,
    build_diagnostic_report_bundle,
)
from app.services.fhir_validator import (
    validate_document_bundle,
    validate_document_bundle_or_raise,
)

SAMPLE_PDF_BYTES = (
    b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
)


@pytest.fixture
def builder_config() -> FhirBuilderConfig:
    return FhirBuilderConfig(
        facility_identifier_system="https://facility.medtatvaa.example/id",
        patient_identifier_system="https://patient.medtatvaa.example/mrn",
        practitioner_identifier_system="https://nmc.medtatvaa.example/reg",
        abha_identifier_system="https://abha.abdm.gov.in/address",
        practitioner_identifier_type="PRN",
        id_namespace=UUID("12345678-1234-5678-1234-567812345678"),
    )


@pytest.fixture
def bundle_config() -> FhirBundleConfig:
    return FhirBundleConfig(
        bundle_identifier_system="https://bundle.medtatvaa.example/id",
        report_identifier_system="https://report.medtatvaa.example/id",
        max_pdf_bytes=1024 * 1024,
    )


@pytest.fixture
def sample_payload() -> CanonicalDiagnosticReportPayload:
    tz = timezone(timedelta(hours=5, minutes=30))
    return CanonicalDiagnosticReportPayload(
        schema_version="1.0",
        facility=FacilityInfo(
            facility_id="FAC-001",
            name="Medtatvaa Diagnostic Centre",
        ),
        patient=PatientDemographics(
            local_patient_id="PAT-001",
            abha_address="patient001@sbx",
            name="Asha Rao",
            gender="F",
            year_of_birth=1988,
        ),
        study=StudyInfo(
            local_study_id="STD-001",
            study_instance_uid="1.2.840.113619.2.55.3.999001",
            modality="US",
            study_date_time=datetime(2026, 11, 20, 9, 30, 0, tzinfo=tz),
            description="Ultrasound Pelvis",
        ),
        report=ReportInfo(
            local_report_id="RPT-001",
            status="FINAL",
            title="US Pelvis Report",
            findings="Uterus and ovaries normal in size & echotexture.",
            impression="Normal pelvic ultrasound <no mass> & 'clear' \"margins\" — 日本語.",
            finalized_at=datetime(2026, 11, 20, 10, 15, 0, tzinfo=tz),
        ),
        reporting_practitioner=ReportingPractitioner(
            name="Dr. Vikram Nair",
            registration_number="REG-778899",
        ),
    )


def test_assembled_day17_bundle_passes_validation_with_deferred_media_warning(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> None:
    ts = datetime(2026, 11, 20, 10, 20, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    bundle = build_diagnostic_report_bundle(
        payload=sample_payload,
        builder_config=builder_config,
        bundle_config=bundle_config,
        pdf_bytes=SAMPLE_PDF_BYTES,
        bundle_timestamp=ts,
    )
    report = validate_document_bundle_or_raise(bundle)
    assert report.is_valid is True
    assert len(report.blocking_issues) == 0
    assert [w.code for w in report.warnings] == ["DIAGNOSTIC_REPORT_MEDIA_MISSING"]


def test_sample_file_on_disk_validates_cleanly() -> None:
    sample_path = Path("docs/samples/day17-diagnostic-report-bundle.json")
    assert sample_path.exists(), f"Expected sample file at {sample_path}"
    raw_text = sample_path.read_text(encoding="utf-8")
    bundle = json.loads(raw_text)
    report = validate_document_bundle(bundle)
    assert report.is_valid is True
    assert len(report.blocking_issues) == 0
    assert [w.code for w in report.warnings] == ["DIAGNOSTIC_REPORT_MEDIA_MISSING"]
