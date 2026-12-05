from __future__ import annotations

import base64
import copy
from datetime import datetime, timedelta, timezone
import pickle
from typing import Any
from uuid import UUID, uuid4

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
    FhirValidationFailedException,
    ValidationPolicy,
    ValidationReport,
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


def _build_valid_bundle(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> dict[str, Any]:
    ts = datetime(2026, 11, 20, 10, 20, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    return build_diagnostic_report_bundle(
        payload=sample_payload,
        builder_config=builder_config,
        bundle_config=bundle_config,
        pdf_bytes=SAMPLE_PDF_BYTES,
        bundle_timestamp=ts,
    )


def _set_by_path(data: Any, path: str, value: Any) -> None:
    """Mutate a nested dict/list by dot/bracket path like 'entry[0].resource.status'."""
    tokens: list[str | int] = []
    current = ""
    i = 0
    while i < len(path):
        ch = path[i]
        if ch == ".":
            if current:
                tokens.append(current)
                current = ""
        elif ch == "[":
            if current:
                tokens.append(current)
                current = ""
            end = path.index("]", i)
            tokens.append(int(path[i + 1 : end]))
            i = end
        else:
            current += ch
        i += 1
    if current:
        tokens.append(current)

    obj = data
    for tok in tokens[:-1]:
        obj = obj[tok]  # type: ignore[index]
    obj[tokens[-1]] = value  # type: ignore[index]


def test_valid_day17_bundle_default_policy_has_one_deferred_warning(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> None:
    bundle = _build_valid_bundle(sample_payload, builder_config, bundle_config)
    report = validate_document_bundle(bundle)
    assert isinstance(report, ValidationReport)
    assert report.is_valid is True
    assert len(report.blocking_issues) == 0
    assert len(report.warnings) == 1
    assert len(report.deferred_issues) == 1
    assert report.deferred_issues[0].code == "DIAGNOSTIC_REPORT_MEDIA_MISSING"
    assert report.deferred_issues[0].severity == "warning"
    assert report.deferred_issues[0].deferred is True


def test_strict_policy_without_deferred_codes_makes_media_missing_blocking(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> None:
    bundle = _build_valid_bundle(sample_payload, builder_config, bundle_config)
    strict_policy = ValidationPolicy(deferred_codes=frozenset())
    report = validate_document_bundle(bundle, policy=strict_policy)
    assert report.is_valid is False
    assert any(
        i.code == "DIAGNOSTIC_REPORT_MEDIA_MISSING"
        and i.severity == "error"
        and i.deferred is False
        for i in report.blocking_issues
    )


@pytest.mark.parametrize(
    ("mut_path", "mut_value", "expected_code"),
    [
        ("resourceType", "Observation", "BUNDLE_RESOURCE_TYPE_INVALID"),
        ("meta", "not-a-dict", "BUNDLE_META_MISSING"),
        ("meta.versionId", "", "BUNDLE_META_VERSION_ID_INVALID"),
        ("meta.profile", ["https://example.org/other"], "BUNDLE_META_PROFILE_INVALID"),
        ("identifier.system", "not a uri", "BUNDLE_IDENTIFIER_INVALID"),
        ("type", "collection", "BUNDLE_TYPE_INVALID"),
        ("timestamp", "2026-02-30T10:00:00Z", "BUNDLE_TIMESTAMP_INVALID"),
        ("entry", [], "BUNDLE_ENTRY_INVALID"),
        ("entry[0].resource.status", "invalid-status", "COMPOSITION_STATUS_INVALID"),
        ("entry[0].resource.title", "", "COMPOSITION_TITLE_INVALID"),
        ("entry[0].resource.date", "2026-12-01", "COMPOSITION_DATE_INVALID"),
        ("entry[0].resource.author", [], "COMPOSITION_AUTHOR_INVALID"),
        ("entry[0].resource.section", [], "COMPOSITION_SECTION_COUNT_INVALID"),
        ("entry[0].resource.section[0].entry", [], "COMPOSITION_SECTION_ENTRY_COUNT_INVALID"),
        (
            "entry[0].resource.section[0].entry[0].type",
            "Observation",
            "COMPOSITION_SECTION_ENTRY_TYPE_INVALID",
        ),
        ("entry[1].resource.gender", "invalid-gender", "PATIENT_GENDER_INVALID"),
        ("entry[1].resource.birthDate", "1990-02-30", "PATIENT_BIRTH_DATE_INVALID"),
        ("entry[1].resource.name", [], "PATIENT_NAME_INVALID"),
        ("entry[1].resource.identifier", [], "PATIENT_IDENTIFIER_INVALID"),
        ("entry[2].resource.name", [], "PRACTITIONER_NAME_INVALID"),
        ("entry[2].resource.identifier", [], "PRACTITIONER_IDENTIFIER_INVALID"),
        ("entry[3].resource.name", "", "ORGANIZATION_NAME_INVALID"),
        ("entry[3].resource.identifier", [], "ORGANIZATION_IDENTIFIER_INVALID"),
        ("entry[4].resource.status", "bogus", "DIAGNOSTIC_REPORT_STATUS_INVALID"),
        ("entry[4].resource.conclusion", "", "DIAGNOSTIC_REPORT_CONCLUSION_INVALID"),
        ("entry[4].resource.category", [], "DIAGNOSTIC_REPORT_CATEGORY_INVALID"),
        (
            "entry[4].resource.resultsInterpreter",
            [],
            "DIAGNOSTIC_REPORT_INTERPRETER_INVALID",
        ),
        ("entry[4].resource.result", [], "DIAGNOSTIC_REPORT_RESULT_COUNT_INVALID"),
        ("entry[4].resource.presentedForm", [], "DIAGNOSTIC_REPORT_PRESENTED_FORM_INVALID"),
        (
            "entry[4].resource.presentedForm[0].contentType",
            "text/plain",
            "PRESENTED_FORM_CONTENT_TYPE_INVALID",
        ),
        (
            "entry[4].resource.presentedForm[0].data",
            base64.b64encode(b"NOTPDF").decode("ascii"),
            "PRESENTED_FORM_DATA_INVALID",
        ),
        (
            "entry[4].resource.presentedForm[0].size",
            999999,
            "PRESENTED_FORM_SIZE_MISMATCH",
        ),
        ("entry[5].resource.status", "unknown-status", "OBSERVATION_STATUS_INVALID"),
        ("entry[5].resource.valueString", "", "OBSERVATION_VALUE_STRING_INVALID"),
        (
            "entry[5].resource.effectiveDateTime",
            "not-a-date",
            "OBSERVATION_EFFECTIVE_INVALID",
        ),
        ("entry[5].resource.issued", "not-an-instant", "OBSERVATION_ISSUED_INVALID"),
        (
            "entry[1].fullUrl",
            "urn:uuid:00000000-0000-0000-0000-000000000000",
            "ENTRY_FULL_URL_INVALID",
        ),
        ("entry[1].resource.id", "bad id with spaces!", "RESOURCE_ID_INVALID"),
        (
            "entry[1].resource.meta.profile",
            ["https://nrces.in/ndhm/fhir/r4/StructureDefinition/Organization|6.5.0"],
            "RESOURCE_META_PROFILE_INVALID",
        ),
        (
            "entry[0].resource.text.div",
            "<!DOCTYPE html><html><body>bad</body></html>",
            "NARRATIVE_FORBIDDEN_DOCTYPE",
        ),
        (
            "entry[0].resource.text.div",
            '<div xmlns="http://www.w3.org/1999/xhtml"><unclosed></div>',
            "NARRATIVE_DIV_INVALID",
        ),
        (
            "entry[0].resource.text.status",
            "not-a-status",
            "NARRATIVE_STATUS_INVALID",
        ),
    ],
)
def test_mutation_negative_cases_emit_expected_code(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
    mut_path: str,
    mut_value: Any,
    expected_code: str,
) -> None:
    bundle = copy.deepcopy(_build_valid_bundle(sample_payload, builder_config, bundle_config))
    _set_by_path(bundle, mut_path, mut_value)
    report = validate_document_bundle(bundle)
    codes = {issue.code for issue in report.blocking_issues}
    assert expected_code in codes, f"Expected {expected_code}, got {codes} for {mut_path}"


def test_dangling_reference_when_target_entry_removed(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> None:
    bundle = copy.deepcopy(_build_valid_bundle(sample_payload, builder_config, bundle_config))
    bundle["entry"].pop(2)
    report = validate_document_bundle(bundle)
    assert any(i.code == "DANGLING_REFERENCE" for i in report.blocking_issues)


def test_orphan_entry_when_unreferenced_observation_added(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> None:
    bundle = copy.deepcopy(_build_valid_bundle(sample_payload, builder_config, bundle_config))
    extra_id = str(uuid4())
    extra_obs = copy.deepcopy(bundle["entry"][5]["resource"])
    extra_obs["id"] = extra_id
    bundle["entry"].append(
        {
            "fullUrl": f"urn:uuid:{extra_id}",
            "resource": extra_obs,
        }
    )
    report = validate_document_bundle(bundle)
    assert any(i.code == "ORPHAN_ENTRY" for i in report.blocking_issues)


def test_reference_cycle_diagnostic_report_result_pointing_to_composition(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> None:
    bundle = copy.deepcopy(_build_valid_bundle(sample_payload, builder_config, bundle_config))
    comp_full_url = bundle["entry"][0]["fullUrl"]
    bundle["entry"][4]["resource"]["result"][0]["reference"] = comp_full_url
    report = validate_document_bundle(bundle)
    assert report.is_valid is False
    assert any(i.code == "REFERENCE_WRONG_TARGET_TYPE" for i in report.blocking_issues)


def test_or_raise_returns_report_for_valid_and_raises_picklable_exception_for_invalid(
    sample_payload: CanonicalDiagnosticReportPayload,
    builder_config: FhirBuilderConfig,
    bundle_config: FhirBundleConfig,
) -> None:
    valid_bundle = _build_valid_bundle(sample_payload, builder_config, bundle_config)
    report = validate_document_bundle_or_raise(valid_bundle)
    assert report.is_valid is True

    invalid_bundle = copy.deepcopy(valid_bundle)
    invalid_bundle["type"] = "searchset"

    with pytest.raises(FhirValidationFailedException) as exc_info:
        validate_document_bundle_or_raise(invalid_bundle)

    exc = exc_info.value
    assert len(exc.issues) > 0
    assert isinstance(exc.report, ValidationReport)
    assert "BUNDLE_TYPE_INVALID" in str(exc)

    unpickled = pickle.loads(pickle.dumps(exc))
    assert isinstance(unpickled, FhirValidationFailedException)
    assert unpickled.issues == exc.issues
    assert unpickled.report == exc.report
    assert str(unpickled) == str(exc)
