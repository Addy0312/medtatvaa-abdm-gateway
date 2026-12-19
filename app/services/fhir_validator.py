"""Strict structural and NRCeS ABDM FHIR R4 (IG 6.5.0) validator for DocumentBundles.

Scope and limits:
- Structural and profile validator written for the Medtatvaa ABDM gateway.
- NOT a replacement for the official HL7 FHIR validator and does NOT perform
  terminology server lookups or verify that SNOMED CT / LOINC codes exist in
  external code systems.
- Pure, deterministic, stdlib-only, and never mutates its input.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from datetime import date, datetime
import json
import re
from typing import Any
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

DOCUMENT_BUNDLE_PROFILE = (
    "https://nrces.in/ndhm/fhir/r4/StructureDefinition/DocumentBundle|6.5.0"
)
DIAGNOSTIC_REPORT_RECORD_PROFILE = (
    "https://nrces.in/ndhm/fhir/r4/StructureDefinition/DiagnosticReportRecord|6.5.0"
)
DIAGNOSTIC_REPORT_IMAGING_PROFILE = (
    "https://nrces.in/ndhm/fhir/r4/StructureDefinition/DiagnosticReportImaging|6.5.0"
)
PATIENT_PROFILE = "https://nrces.in/ndhm/fhir/r4/StructureDefinition/Patient|6.5.0"
ORGANIZATION_PROFILE = (
    "https://nrces.in/ndhm/fhir/r4/StructureDefinition/Organization|6.5.0"
)
PRACTITIONER_PROFILE = (
    "https://nrces.in/ndhm/fhir/r4/StructureDefinition/Practitioner|6.5.0"
)
OBSERVATION_PROFILE = (
    "https://nrces.in/ndhm/fhir/r4/StructureDefinition/Observation|6.5.0"
)
IMAGING_STUDY_PROFILE = (
    "https://nrces.in/ndhm/fhir/r4/StructureDefinition/ImagingStudy|6.5.0"
)

EXPECTED_PROFILES: dict[str, str] = {
    "Composition": DIAGNOSTIC_REPORT_RECORD_PROFILE,
    "DiagnosticReport": DIAGNOSTIC_REPORT_IMAGING_PROFILE,
    "Patient": PATIENT_PROFILE,
    "Organization": ORGANIZATION_PROFILE,
    "Practitioner": PRACTITIONER_PROFILE,
    "Observation": OBSERVATION_PROFILE,
    "ImagingStudy": IMAGING_STUDY_PROFILE,
}

_IMAGING_STUDY_STATUSES = frozenset(
    {"registered", "available", "cancelled", "entered-in-error", "unknown"}
)

ALLOWED_RESOURCE_TYPES: frozenset[str] = frozenset(EXPECTED_PROFILES.keys())

SNOMED_SYSTEM = "http://snomed.info/sct"
LOINC_SYSTEM = "http://loinc.org"
FINDINGS_LOINC_CODE = "18782-3"
IMPRESSION_LOINC_CODE = "19005-8"

MAX_DEPTH = 64
MAX_STRING_CHARS = 20 * 1024 * 1024  # 20 MiB per-field string cap
# 14 MiB decoded PDF * 4/3 base64 expansion + 4096 bytes slack for line/padding margin
MAX_PDF_BASE64_CHARS = ((14 * 1024 * 1024 * 4) + 2) // 3 + 4096
PDF_MAGIC_PREFIX = b"%PDF-"

_FHIR_ID_RE = re.compile(r"^[A-Za-z0-9\-\.]{1,64}$")
_URN_UUID_RE = re.compile(
    r"^urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_FHIR_INSTANT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$"
)
_FHIR_DATETIME_WITH_TIME_TZ_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$"
)
_BIRTHDATE_RE = re.compile(r"^\d{4}(?:-\d{2}(?:-\d{2})?)?$")

_COMPOSITION_STATUSES = frozenset({"preliminary", "final", "amended", "entered-in-error"})
_DIAGNOSTIC_REPORT_STATUSES = frozenset(
    {
        "registered",
        "partial",
        "preliminary",
        "final",
        "amended",
        "corrected",
        "appended",
        "cancelled",
        "entered-in-error",
        "unknown",
    }
)
_OBSERVATION_STATUSES = frozenset(
    {
        "registered",
        "preliminary",
        "final",
        "amended",
        "corrected",
        "cancelled",
        "entered-in-error",
        "unknown",
    }
)
_PATIENT_GENDERS = frozenset({"male", "female", "other", "unknown"})
_NARRATIVE_STATUSES = frozenset({"generated", "extensions", "additional", "empty"})


@dataclass(frozen=True)
class ValidationIssue:
    """Single structural or profile validation finding."""

    severity: str
    code: str
    path: str
    message: str
    deferred: bool = False


@dataclass(frozen=True)
class ValidationPolicy:
    """Policy governing deferred codes and validation behavior.

    Default `deferred_codes` contains `DIAGNOSTIC_REPORT_MEDIA_MISSING` because
    the clinic's canonical report has no images yet; NRCeS DiagnosticReportImaging
    requires media 1..*; the user chose to defer adding image input. Everything else
    is blocking.
    """

    deferred_codes: frozenset[str] = field(
        default_factory=lambda: frozenset({"DIAGNOSTIC_REPORT_MEDIA_MISSING"})
    )


@dataclass(frozen=True)
class ValidationReport:
    """Deterministic result of validating a FHIR R4 DocumentBundle."""

    issues: tuple[ValidationIssue, ...]

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(item for item in self.issues if item.severity == "error")

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        return tuple(item for item in self.issues if item.severity == "warning")

    @property
    def deferred_issues(self) -> tuple[ValidationIssue, ...]:
        return tuple(item for item in self.issues if item.deferred)

    @property
    def blocking_issues(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            item
            for item in self.issues
            if item.severity == "error" and not item.deferred
        )

    @property
    def is_valid(self) -> bool:
        return len(self.blocking_issues) == 0


class FhirValidationFailedException(ValueError):
    """Raised when a FHIR R4 DocumentBundle fails structural/profile validation."""

    def __init__(
        self,
        issues: tuple[ValidationIssue, ...] | list[ValidationIssue],
        report: ValidationReport,
    ) -> None:
        self.issues: tuple[ValidationIssue, ...] = tuple(issues)
        self.report: ValidationReport = report
        blocking = self.report.blocking_issues
        if blocking:
            lines = [
                f"{issue.code} at {issue.path}: {issue.message}" for issue in blocking
            ]
            summary = "; ".join(lines)
        else:
            summary = "FHIR DocumentBundle validation failed."
        super().__init__(summary)

    def __reduce__(self) -> tuple[Any, ...]:
        return (FhirValidationFailedException, (self.issues, self.report))


class _ValidatorEngine:
    def __init__(self, policy: ValidationPolicy) -> None:
        self.policy = policy
        self._raw_issues: list[ValidationIssue] = []

    def add(
        self,
        code: str,
        path: str,
        message: str,
        *,
        force_error: bool = False,
    ) -> None:
        is_deferred = (code in self.policy.deferred_codes) and not force_error
        severity = "warning" if is_deferred else "error"
        self._raw_issues.append(
            ValidationIssue(
                severity=severity,
                code=code,
                path=path,
                message=message,
                deferred=is_deferred,
            )
        )

    def finalize(self) -> ValidationReport:
        ordered = tuple(
            sorted(
                self._raw_issues,
                key=lambda item: (
                    item.path,
                    item.code,
                    0 if item.severity == "error" else 1,
                    item.message,
                ),
            )
        )
        return ValidationReport(issues=ordered)

    def check_json_serializable(self, obj: Any) -> None:
        try:
            json.dumps(obj, allow_nan=False)
        except (TypeError, ValueError, OverflowError) as exc:
            self.add(
                "NOT_JSON_SERIALIZABLE",
                "Bundle",
                f"Bundle is not strictly JSON serializable: {exc}",
                force_error=True,
            )

    def scan_depth_and_strings(
        self, node: Any, path: str, depth: int, seen_ids: set[int]
    ) -> None:
        if depth > MAX_DEPTH:
            self.add(
                "MAX_DEPTH_EXCEEDED",
                path,
                f"Nesting depth exceeds maximum of {MAX_DEPTH}.",
                force_error=True,
            )
            return

        if isinstance(node, str):
            limit = (
                MAX_PDF_BASE64_CHARS
                if path.endswith(".data") and "presentedForm" in path
                else MAX_STRING_CHARS
            )
            if len(node) > limit:
                self.add(
                    "STRING_TOO_LONG",
                    path,
                    f"String length ({len(node)}) exceeds limit ({limit}).",
                    force_error=True,
                )
            return

        if isinstance(node, dict):
            obj_id = id(node)
            if obj_id in seen_ids:
                return
            seen_ids.add(obj_id)
            try:
                for key, value in node.items():
                    key_str = str(key)
                    self.scan_depth_and_strings(
                        value, f"{path}.{key_str}", depth + 1, seen_ids
                    )
            finally:
                seen_ids.discard(obj_id)
        elif isinstance(node, list):
            obj_id = id(node)
            if obj_id in seen_ids:
                return
            seen_ids.add(obj_id)
            try:
                for idx, item in enumerate(node):
                    self.scan_depth_and_strings(
                        item, f"{path}[{idx}]", depth + 1, seen_ids
                    )
            finally:
                seen_ids.discard(obj_id)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and len(value.strip()) > 0


def _is_valid_uri(value: Any) -> bool:
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        return False
    parsed = urlparse(value)
    if not parsed.scheme:
        return False
    if parsed.scheme in {"http", "https"}:
        return bool(parsed.netloc)
    return bool(parsed.netloc or parsed.path)


def _truncate_fractional_seconds(value: str) -> str:
    return re.sub(r"(\.\d{6})\d+", r"\1", value)


def _is_valid_instant(value: Any) -> bool:
    if not isinstance(value, str) or not _FHIR_INSTANT_RE.match(value):
        return False
    try:
        datetime.fromisoformat(_truncate_fractional_seconds(value))
        return True
    except ValueError:
        return False


def _is_valid_datetime_with_tz(value: Any) -> bool:
    if not isinstance(value, str) or not _FHIR_DATETIME_WITH_TIME_TZ_RE.match(value):
        return False
    try:
        dt = datetime.fromisoformat(value)
        return dt.tzinfo is not None
    except ValueError:
        return False


def _is_valid_birthdate(value: Any) -> bool:
    if not isinstance(value, str) or not _BIRTHDATE_RE.match(value):
        return False
    parts = value.split("-")
    try:
        year = int(parts[0])
        if year < 1 or year > 9999:
            return False
        if len(parts) == 1:
            return True
        month = int(parts[1])
        if len(parts) == 2:
            date(year, month, 1)
            return True
        day = int(parts[2])
        date(year, month, day)
        return True
    except ValueError:
        return False


def _validate_coding_single(
    coding: Any,
    expected_system: str,
    path: str,
    code_name: str,
    engine: _ValidatorEngine,
    *,
    require_display: bool = True,
) -> None:
    if not isinstance(coding, list) or len(coding) != 1:
        engine.add(
            code_name,
            path,
            f"Expected coding list with exactly 1 item at {path}.",
        )
        return
    item = coding[0]
    if not isinstance(item, dict):
        engine.add(code_name, f"{path}[0]", "Coding item must be an object.")
        return
    if item.get("system") != expected_system:
        engine.add(
            code_name,
            f"{path}[0].system",
            f"Expected system {expected_system!r}, got {item.get('system')!r}.",
        )
    if not _is_non_empty_str(item.get("code")):
        engine.add(
            code_name,
            f"{path}[0].code",
            "Coding code must be a non-empty string.",
        )
    if require_display and not _is_non_empty_str(item.get("display")):
        engine.add(
            code_name,
            f"{path}[0].display",
            "Coding display must be a non-empty string.",
        )


def _validate_identifiers(
    identifiers: Any,
    path: str,
    code_name: str,
    engine: _ValidatorEngine,
) -> None:
    if not isinstance(identifiers, list) or len(identifiers) == 0:
        engine.add(
            code_name,
            path,
            "Identifier must be a non-empty list.",
        )
        return
    for idx, ident in enumerate(identifiers):
        ip = f"{path}[{idx}]"
        if not isinstance(ident, dict):
            engine.add(code_name, ip, "Identifier entry must be an object.")
            continue
        if not _is_valid_uri(ident.get("system")):
            engine.add(
                code_name,
                f"{ip}.system",
                "Identifier system must be a valid non-empty URI without whitespace.",
            )
        if not _is_non_empty_str(ident.get("value")):
            engine.add(
                code_name,
                f"{ip}.value",
                "Identifier value must be a non-empty string.",
            )


def _validate_narrative(
    resource: dict[str, Any],
    res_path: str,
    engine: _ValidatorEngine,
) -> None:
    if "text" not in resource or resource["text"] is None:
        return
    text_obj = resource["text"]
    t_path = f"{res_path}.text"
    if not isinstance(text_obj, dict):
        engine.add("NARRATIVE_STATUS_INVALID", t_path, "text must be an object.")
        return

    status = text_obj.get("status")
    if not isinstance(status, str) or status not in _NARRATIVE_STATUSES:
        engine.add(
            "NARRATIVE_STATUS_INVALID",
            f"{t_path}.status",
            f"Invalid narrative status {status!r}.",
        )

    div = text_obj.get("div")
    d_path = f"{t_path}.div"
    if not isinstance(div, str) or not div.strip():
        engine.add(
            "NARRATIVE_DIV_INVALID",
            d_path,
            "Narrative div must be a non-empty XHTML string.",
        )
        return

    upper_div = div.upper()
    if "<!DOCTYPE" in upper_div or "<!ENTITY" in upper_div:
        engine.add(
            "NARRATIVE_FORBIDDEN_DOCTYPE",
            d_path,
            "Narrative div must not contain DOCTYPE or ENTITY declarations.",
            force_error=True,
        )
        return

    try:
        root = ET.fromstring(div)
    except ET.ParseError as exc:
        engine.add(
            "NARRATIVE_DIV_INVALID",
            d_path,
            f"Narrative div is not well-formed XML: {exc}",
        )
        return

    if root.tag != "{http://www.w3.org/1999/xhtml}div":
        engine.add(
            "NARRATIVE_DIV_INVALID",
            d_path,
            f"Narrative root element must be <div xmlns=\"http://www.w3.org/1999/xhtml\">, got {root.tag!r}.",
        )
        return

    forbidden_tags = {"script", "iframe", "object", "embed", "style", "form", "input", "button", "link", "meta"}
    for elem in root.iter():
        local_tag = elem.tag.split("}", 1)[-1].lower() if isinstance(elem.tag, str) else ""
        if local_tag in forbidden_tags:
            engine.add(
                "NARRATIVE_FORBIDDEN_TAG",
                d_path,
                f"Narrative XHTML must not contain <{local_tag}> elements.",
                force_error=True,
            )
        for attr_name, attr_val in elem.attrib.items():
            attr_lower = attr_name.split("}", 1)[-1].lower()
            val_lower = (attr_val or "").strip().lower()
            if attr_lower.startswith("on"):
                engine.add(
                    "NARRATIVE_FORBIDDEN_ATTR",
                    d_path,
                    f"Narrative XHTML must not contain event handler attribute '{attr_lower}'.",
                    force_error=True,
                )
            elif attr_lower in {"href", "src", "xlink:href"} and (
                val_lower.startswith("javascript:")
                or val_lower.startswith("vbscript:")
                or val_lower.startswith("data:")
            ):
                engine.add(
                    "NARRATIVE_FORBIDDEN_URI",
                    d_path,
                    f"Narrative XHTML attribute '{attr_lower}' must not use active URI schemes.",
                    force_error=True,
                )


def _collect_all_references(
    node: Any,
    path: str,
    full_url_set: set[str],
    engine: _ValidatorEngine,
    depth: int = 0,
    seen_ids: set[int] | None = None,
) -> list[tuple[str, str]]:
    """Walk every dict/list and validate all 'reference' keys. Returns (path, ref_str) pairs."""
    if seen_ids is None:
        seen_ids = set()
    if depth > MAX_DEPTH:
        return []

    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        obj_id = id(node)
        if obj_id in seen_ids:
            return []
        seen_ids.add(obj_id)
        try:
            for key, value in node.items():
                child_path = f"{path}.{key}"
                if key == "reference":
                    if not isinstance(value, str):
                        engine.add(
                            "REFERENCE_NOT_STRING",
                            child_path,
                            f"Reference must be a string, got {type(value).__name__}.",
                        )
                    elif not value.strip():
                        engine.add(
                            "REFERENCE_EMPTY",
                            child_path,
                            "Reference string must not be empty.",
                        )
                    elif not value.startswith("urn:uuid:"):
                        engine.add(
                            "REFERENCE_NOT_URN_UUID",
                            child_path,
                            f"Reference {value!r} must use urn:uuid: format.",
                        )
                    elif not _URN_UUID_RE.match(value):
                        engine.add(
                            "REFERENCE_NOT_URN_UUID",
                            child_path,
                            f"Reference {value!r} is not a valid lowercase urn:uuid.",
                        )
                    elif value not in full_url_set:
                        engine.add(
                            "DANGLING_REFERENCE",
                            child_path,
                            f"Reference {value!r} does not match any entry fullUrl in bundle.",
                        )
                    else:
                        found.append((child_path, value))
                else:
                    found.extend(
                        _collect_all_references(
                            value, child_path, full_url_set, engine, depth + 1, seen_ids
                        )
                    )
        finally:
            seen_ids.discard(obj_id)
    elif isinstance(node, list):
        obj_id = id(node)
        if obj_id in seen_ids:
            return []
        seen_ids.add(obj_id)
        try:
            for idx, item in enumerate(node):
                found.extend(
                    _collect_all_references(
                        item, f"{path}[{idx}]", full_url_set, engine, depth + 1, seen_ids
                    )
                )
        finally:
            seen_ids.discard(obj_id)
    return found


def _get_ref_target_type(
    ref_obj: Any,
    ref_path: str,
    full_url_to_resource: dict[str, dict[str, Any]],
    allowed_types: set[str],
    engine: _ValidatorEngine,
    *,
    required: bool = True,
) -> str | None:
    if not isinstance(ref_obj, dict):
        if required:
            engine.add(
                "REFERENCE_CONTAINER_INVALID",
                ref_path,
                "Reference element must be an object.",
            )
        return None
    target_ref = ref_obj.get("reference")
    if not isinstance(target_ref, str) or not target_ref:
        if required:
            engine.add(
                "REFERENCE_MISSING",
                f"{ref_path}.reference",
                "Missing reference string.",
            )
        return None
    target_res = full_url_to_resource.get(target_ref)
    if target_res is None:
        return None
    rtype = target_res.get("resourceType")
    if not isinstance(rtype, str) or rtype not in allowed_types:
        engine.add(
            "REFERENCE_WRONG_TARGET_TYPE",
            f"{ref_path}.reference",
            f"Reference {target_ref!r} points to {rtype!r}, expected one of {sorted(allowed_types)}.",
        )
        return rtype if isinstance(rtype, str) else None
    return rtype


def _validate_composition(
    comp: dict[str, Any],
    res_path: str,
    full_url_to_resource: dict[str, dict[str, Any]],
    dr_full_urls: set[str],
    engine: _ValidatorEngine,
) -> None:
    status = comp.get("status")
    if not isinstance(status, str) or status not in _COMPOSITION_STATUSES:
        engine.add(
            "COMPOSITION_STATUS_INVALID",
            f"{res_path}.status",
            f"Invalid Composition status {status!r}.",
        )

    comp_type = comp.get("type")
    if not isinstance(comp_type, dict):
        engine.add(
            "COMPOSITION_TYPE_CODING_INVALID",
            f"{res_path}.type",
            "Composition.type must be an object.",
        )
    else:
        _validate_coding_single(
            comp_type.get("coding"),
            SNOMED_SYSTEM,
            f"{res_path}.type.coding",
            "COMPOSITION_TYPE_CODING_INVALID",
            engine,
        )

    if "subject" not in comp or comp["subject"] is None:
        engine.add(
            "COMPOSITION_SUBJECT_MISSING",
            f"{res_path}.subject",
            "Composition.subject is required.",
        )
    else:
        _get_ref_target_type(
            comp["subject"],
            f"{res_path}.subject",
            full_url_to_resource,
            {"Patient"},
            engine,
        )

    authors = comp.get("author")
    if not isinstance(authors, list) or len(authors) == 0:
        engine.add(
            "COMPOSITION_AUTHOR_INVALID",
            f"{res_path}.author",
            "Composition.author must be a non-empty list.",
        )
    else:
        for idx, author_ref in enumerate(authors):
            _get_ref_target_type(
                author_ref,
                f"{res_path}.author[{idx}]",
                full_url_to_resource,
                {"Practitioner"},
                engine,
            )

    if not _is_non_empty_str(comp.get("title")):
        engine.add(
            "COMPOSITION_TITLE_INVALID",
            f"{res_path}.title",
            "Composition.title must be a non-empty string.",
        )

    if not _is_valid_datetime_with_tz(comp.get("date")):
        engine.add(
            "COMPOSITION_DATE_INVALID",
            f"{res_path}.date",
            "Composition.date must be a valid FHIR dateTime with timezone.",
        )

    if "custodian" not in comp or comp["custodian"] is None:
        engine.add(
            "COMPOSITION_CUSTODIAN_MISSING",
            f"{res_path}.custodian",
            "Composition.custodian is required.",
        )
    else:
        _get_ref_target_type(
            comp["custodian"],
            f"{res_path}.custodian",
            full_url_to_resource,
            {"Organization"},
            engine,
        )

    sections = comp.get("section")
    if not isinstance(sections, list) or len(sections) != 1:
        engine.add(
            "COMPOSITION_SECTION_COUNT_INVALID",
            f"{res_path}.section",
            "Composition.section must contain exactly one section.",
        )
        return

    sec0 = sections[0]
    sec0_path = f"{res_path}.section[0]"
    if not isinstance(sec0, dict):
        engine.add(
            "COMPOSITION_SECTION_CODE_INVALID",
            sec0_path,
            "Composition.section[0] must be an object.",
        )
        return

    sec_code = sec0.get("code")
    if not isinstance(sec_code, dict):
        engine.add(
            "COMPOSITION_SECTION_CODE_INVALID",
            f"{sec0_path}.code",
            "Composition.section[0].code must be an object.",
        )
    else:
        _validate_coding_single(
            sec_code.get("coding"),
            SNOMED_SYSTEM,
            f"{sec0_path}.code.coding",
            "COMPOSITION_SECTION_CODE_INVALID",
            engine,
        )

    sec_entries = sec0.get("entry")
    if not isinstance(sec_entries, list) or len(sec_entries) != 1:
        engine.add(
            "COMPOSITION_SECTION_ENTRY_COUNT_INVALID",
            f"{sec0_path}.entry",
            "Composition.section[0].entry must contain exactly one entry.",
        )
        return

    entry0 = sec_entries[0]
    e0_path = f"{sec0_path}.entry[0]"
    if not isinstance(entry0, dict):
        engine.add(
            "COMPOSITION_SECTION_ENTRY_TYPE_INVALID",
            e0_path,
            "Section entry must be an object.",
        )
        return

    if entry0.get("type") != "DiagnosticReport":
        engine.add(
            "COMPOSITION_SECTION_ENTRY_TYPE_INVALID",
            f"{e0_path}.type",
            f"Expected section entry type 'DiagnosticReport', got {entry0.get('type')!r}.",
        )

    ref_str = entry0.get("reference")
    if not isinstance(ref_str, str) or not ref_str.strip():
        engine.add(
            "REFERENCE_MISSING",
            f"{e0_path}.reference",
            "Section entry must contain a non-empty 'reference' pointing to a DiagnosticReport.",
        )
    elif ref_str in full_url_to_resource:
        target = full_url_to_resource[ref_str]
        if target.get("resourceType") != "DiagnosticReport" or ref_str not in dr_full_urls:
            engine.add(
                "REFERENCE_WRONG_TARGET_TYPE",
                f"{e0_path}.reference",
                f"Section entry reference {ref_str!r} must point to a DiagnosticReport entry.",
            )


def _validate_diagnostic_report(
    dr: dict[str, Any],
    res_path: str,
    full_url_to_resource: dict[str, dict[str, Any]],
    engine: _ValidatorEngine,
) -> None:
    status = dr.get("status")
    if not isinstance(status, str) or status not in _DIAGNOSTIC_REPORT_STATUSES:
        engine.add(
            "DIAGNOSTIC_REPORT_STATUS_INVALID",
            f"{res_path}.status",
            f"Invalid DiagnosticReport status {status!r}.",
        )

    code_obj = dr.get("code")
    if not isinstance(code_obj, dict):
        engine.add(
            "DIAGNOSTIC_REPORT_CODE_CODING_INVALID",
            f"{res_path}.code",
            "DiagnosticReport.code must be an object.",
        )
    else:
        _validate_coding_single(
            code_obj.get("coding"),
            LOINC_SYSTEM,
            f"{res_path}.code.coding",
            "DIAGNOSTIC_REPORT_CODE_CODING_INVALID",
            engine,
        )

    categories = dr.get("category")
    if not isinstance(categories, list) or len(categories) == 0:
        engine.add(
            "DIAGNOSTIC_REPORT_CATEGORY_INVALID",
            f"{res_path}.category",
            "DiagnosticReport.category must be a non-empty list.",
        )
    else:
        for idx, cat in enumerate(categories):
            cpath = f"{res_path}.category[{idx}]"
            if not isinstance(cat, dict):
                engine.add(
                    "DIAGNOSTIC_REPORT_CATEGORY_INVALID",
                    cpath,
                    "Category item must be an object.",
                )
                continue
            _validate_coding_single(
                cat.get("coding"),
                SNOMED_SYSTEM,
                f"{cpath}.coding",
                "DIAGNOSTIC_REPORT_CATEGORY_INVALID",
                engine,
            )

    if not _is_non_empty_str(dr.get("conclusion")):
        engine.add(
            "DIAGNOSTIC_REPORT_CONCLUSION_INVALID",
            f"{res_path}.conclusion",
            "DiagnosticReport.conclusion must be a non-empty string.",
        )

    if not _is_valid_datetime_with_tz(dr.get("effectiveDateTime")):
        engine.add(
            "DIAGNOSTIC_REPORT_EFFECTIVE_INVALID",
            f"{res_path}.effectiveDateTime",
            "DiagnosticReport.effectiveDateTime must be a valid dateTime with timezone.",
        )

    if not _is_valid_instant(dr.get("issued")):
        engine.add(
            "DIAGNOSTIC_REPORT_ISSUED_INVALID",
            f"{res_path}.issued",
            "DiagnosticReport.issued must be a valid instant with timezone.",
        )

    _get_ref_target_type(
        dr.get("subject"),
        f"{res_path}.subject",
        full_url_to_resource,
        {"Patient"},
        engine,
    )

    performers = dr.get("performer")
    if performers is not None:
        if not isinstance(performers, list):
            engine.add(
                "DIAGNOSTIC_REPORT_PERFORMER_INVALID",
                f"{res_path}.performer",
                "DiagnosticReport.performer must be a list when provided.",
            )
        else:
            for idx, perf in enumerate(performers):
                _get_ref_target_type(
                    perf,
                    f"{res_path}.performer[{idx}]",
                    full_url_to_resource,
                    {"Organization", "Practitioner"},
                    engine,
                )

    interpreters = dr.get("resultsInterpreter")
    if not isinstance(interpreters, list) or len(interpreters) == 0:
        engine.add(
            "DIAGNOSTIC_REPORT_INTERPRETER_INVALID",
            f"{res_path}.resultsInterpreter",
            "DiagnosticReport.resultsInterpreter must be a non-empty list.",
        )
    else:
        for idx, interp in enumerate(interpreters):
            _get_ref_target_type(
                interp,
                f"{res_path}.resultsInterpreter[{idx}]",
                full_url_to_resource,
                {"Practitioner"},
                engine,
            )

    results = dr.get("result")
    if not isinstance(results, list) or len(results) != 2:
        engine.add(
            "DIAGNOSTIC_REPORT_RESULT_COUNT_INVALID",
            f"{res_path}.result",
            "DiagnosticReport.result must contain exactly two Observation references.",
        )
    else:
        obs_codes: list[str | None] = []
        for idx, res_ref in enumerate(results):
            _get_ref_target_type(
                res_ref,
                f"{res_path}.result[{idx}]",
                full_url_to_resource,
                {"Observation"},
                engine,
            )
            ref_str = res_ref.get("reference") if isinstance(res_ref, dict) else None
            obs_res = (
                full_url_to_resource.get(ref_str) if isinstance(ref_str, str) else None
            )
            extracted_code: str | None = None
            if isinstance(obs_res, dict):
                code_block = obs_res.get("code")
                if isinstance(code_block, dict) and isinstance(
                    code_block.get("coding"), list
                ):
                    for citem in code_block["coding"]:
                        if (
                            isinstance(citem, dict)
                            and citem.get("system") == LOINC_SYSTEM
                            and isinstance(citem.get("code"), str)
                        ):
                            extracted_code = citem["code"]
                            break
            obs_codes.append(extracted_code)

        if obs_codes != [FINDINGS_LOINC_CODE, IMPRESSION_LOINC_CODE]:
            engine.add(
                "DIAGNOSTIC_REPORT_RESULT_ORDER_INVALID",
                f"{res_path}.result",
                f"Expected result observations ordered [{FINDINGS_LOINC_CODE}, {IMPRESSION_LOINC_CODE}], got {obs_codes!r}.",
            )

    presented_forms = dr.get("presentedForm")
    if not isinstance(presented_forms, list) or len(presented_forms) == 0:
        engine.add(
            "DIAGNOSTIC_REPORT_PRESENTED_FORM_INVALID",
            f"{res_path}.presentedForm",
            "DiagnosticReport.presentedForm must be a non-empty list.",
        )
    else:
        for idx, pf in enumerate(presented_forms):
            pf_path = f"{res_path}.presentedForm[{idx}]"
            if not isinstance(pf, dict):
                engine.add(
                    "DIAGNOSTIC_REPORT_PRESENTED_FORM_INVALID",
                    pf_path,
                    "presentedForm item must be an object.",
                )
                continue
            if pf.get("contentType") != "application/pdf":
                engine.add(
                    "PRESENTED_FORM_CONTENT_TYPE_INVALID",
                    f"{pf_path}.contentType",
                    f"Expected contentType 'application/pdf', got {pf.get('contentType')!r}.",
                )
            b64_data = pf.get("data")
            decoded_bytes: bytes | None = None
            if (
                not isinstance(b64_data, str)
                or len(b64_data) == 0
                or any(ch.isspace() for ch in b64_data)
                or (len(b64_data) % 4 != 0)
            ):
                engine.add(
                    "PRESENTED_FORM_DATA_INVALID",
                    f"{pf_path}.data",
                    "presentedForm.data must be non-empty strict base64 without whitespace or bad padding.",
                )
            elif len(b64_data) > MAX_PDF_BASE64_CHARS:
                engine.add(
                    "PRESENTED_FORM_DATA_INVALID",
                    f"{pf_path}.data",
                    f"presentedForm.data exceeds max allowed base64 length ({MAX_PDF_BASE64_CHARS}).",
                )
            else:
                try:
                    decoded_bytes = base64.b64decode(b64_data, validate=True)
                except (binascii.Error, ValueError):
                    engine.add(
                        "PRESENTED_FORM_DATA_INVALID",
                        f"{pf_path}.data",
                        "presentedForm.data failed strict RFC 4648 base64 decoding.",
                    )
                    decoded_bytes = None
                else:
                    if not decoded_bytes.startswith(PDF_MAGIC_PREFIX):
                        engine.add(
                            "PRESENTED_FORM_DATA_INVALID",
                            f"{pf_path}.data",
                            "Decoded presentedForm.data must start with %PDF-.",
                        )

            if "size" in pf and pf["size"] is not None:
                size_val = pf["size"]
                if isinstance(size_val, bool) or not isinstance(size_val, int):
                    engine.add(
                        "PRESENTED_FORM_SIZE_MISMATCH",
                        f"{pf_path}.size",
                        "presentedForm.size must be an integer.",
                    )
                elif decoded_bytes is not None and size_val != len(decoded_bytes):
                    engine.add(
                        "PRESENTED_FORM_SIZE_MISMATCH",
                        f"{pf_path}.size",
                        f"presentedForm.size ({size_val}) != decoded byte length ({len(decoded_bytes)}).",
                    )

    media = dr.get("media")
    if not isinstance(media, list) or len(media) == 0:
        engine.add(
            "DIAGNOSTIC_REPORT_MEDIA_MISSING",
            f"{res_path}.media",
            "DiagnosticReportImaging requires media (1..*) under NRCeS profile.",
        )


def _validate_patient(
    pat: dict[str, Any], res_path: str, engine: _ValidatorEngine
) -> None:
    _validate_identifiers(
        pat.get("identifier"), f"{res_path}.identifier", "PATIENT_IDENTIFIER_INVALID", engine
    )
    names = pat.get("name")
    if not isinstance(names, list) or len(names) == 0:
        engine.add(
            "PATIENT_NAME_INVALID",
            f"{res_path}.name",
            "Patient.name must be a non-empty list.",
        )
    else:
        for idx, nitem in enumerate(names):
            if not isinstance(nitem, dict) or not (
                _is_non_empty_str(nitem.get("text"))
                or _is_non_empty_str(nitem.get("family"))
                or (isinstance(nitem.get("given"), list) and any(_is_non_empty_str(g) for g in nitem["given"]))
            ):
                engine.add(
                    "PATIENT_NAME_INVALID",
                    f"{res_path}.name[{idx}]",
                    "Patient.name item must be a valid HumanName object with text, family, or given.",
                )
    gender = pat.get("gender")
    if not isinstance(gender, str) or gender not in _PATIENT_GENDERS:
        engine.add(
            "PATIENT_GENDER_INVALID",
            f"{res_path}.gender",
            f"Invalid Patient.gender {gender!r}.",
        )
    if not _is_valid_birthdate(pat.get("birthDate")):
        engine.add(
            "PATIENT_BIRTH_DATE_INVALID",
            f"{res_path}.birthDate",
            f"Invalid Patient.birthDate {pat.get('birthDate')!r}.",
        )


def _validate_organization(
    org: dict[str, Any], res_path: str, engine: _ValidatorEngine
) -> None:
    _validate_identifiers(
        org.get("identifier"),
        f"{res_path}.identifier",
        "ORGANIZATION_IDENTIFIER_INVALID",
        engine,
    )
    if not _is_non_empty_str(org.get("name")):
        engine.add(
            "ORGANIZATION_NAME_INVALID",
            f"{res_path}.name",
            "Organization.name must be a non-empty string.",
        )


def _validate_practitioner(
    prac: dict[str, Any], res_path: str, engine: _ValidatorEngine
) -> None:
    _validate_identifiers(
        prac.get("identifier"),
        f"{res_path}.identifier",
        "PRACTITIONER_IDENTIFIER_INVALID",
        engine,
    )
    names = prac.get("name")
    if not isinstance(names, list) or len(names) == 0:
        engine.add(
            "PRACTITIONER_NAME_INVALID",
            f"{res_path}.name",
            "Practitioner.name must be a non-empty list.",
        )
    else:
        for idx, nitem in enumerate(names):
            if not isinstance(nitem, dict) or not (
                _is_non_empty_str(nitem.get("text"))
                or _is_non_empty_str(nitem.get("family"))
                or (isinstance(nitem.get("given"), list) and any(_is_non_empty_str(g) for g in nitem["given"]))
            ):
                engine.add(
                    "PRACTITIONER_NAME_INVALID",
                    f"{res_path}.name[{idx}]",
                    "Practitioner.name item must be a valid HumanName object with text, family, or given.",
                )


def _validate_observation(
    obs: dict[str, Any],
    res_path: str,
    full_url_to_resource: dict[str, dict[str, Any]],
    engine: _ValidatorEngine,
) -> None:
    status = obs.get("status")
    if not isinstance(status, str) or status not in _OBSERVATION_STATUSES:
        engine.add(
            "OBSERVATION_STATUS_INVALID",
            f"{res_path}.status",
            f"Invalid Observation.status {status!r}.",
        )

    code_obj = obs.get("code")
    if not isinstance(code_obj, dict):
        engine.add(
            "OBSERVATION_CODE_CODING_INVALID",
            f"{res_path}.code",
            "Observation.code must be an object.",
        )
    else:
        _validate_coding_single(
            code_obj.get("coding"),
            LOINC_SYSTEM,
            f"{res_path}.code.coding",
            "OBSERVATION_CODE_CODING_INVALID",
            engine,
            require_display=False,
        )

    if not _is_non_empty_str(obs.get("valueString")):
        engine.add(
            "OBSERVATION_VALUE_STRING_INVALID",
            f"{res_path}.valueString",
            "Observation.valueString must be a non-empty string.",
        )

    if "subject" not in obs or obs["subject"] is None:
        engine.add(
            "OBSERVATION_SUBJECT_MISSING",
            f"{res_path}.subject",
            "Observation.subject is required.",
        )
    else:
        _get_ref_target_type(
            obs["subject"],
            f"{res_path}.subject",
            full_url_to_resource,
            {"Patient"},
            engine,
        )

    if not _is_valid_datetime_with_tz(obs.get("effectiveDateTime")):
        engine.add(
            "OBSERVATION_EFFECTIVE_INVALID",
            f"{res_path}.effectiveDateTime",
            "Observation.effectiveDateTime must be a valid dateTime with timezone.",
        )

    if not _is_valid_instant(obs.get("issued")):
        engine.add(
            "OBSERVATION_ISSUED_INVALID",
            f"{res_path}.issued",
            "Observation.issued must be a valid instant with timezone.",
        )


def _extract_outgoing_refs(node: Any, depth: int = 0, seen_ids: set[int] | None = None) -> set[str]:
    if seen_ids is None:
        seen_ids = set()
    if depth > MAX_DEPTH:
        return set()
    refs: set[str] = set()
    if isinstance(node, dict):
        obj_id = id(node)
        if obj_id in seen_ids:
            return set()
        seen_ids.add(obj_id)
        try:
            for key, val in node.items():
                if key == "reference" and isinstance(val, str):
                    refs.add(val)
                else:
                    refs.update(_extract_outgoing_refs(val, depth + 1, seen_ids))
        finally:
            seen_ids.discard(obj_id)
    elif isinstance(node, list):
        obj_id = id(node)
        if obj_id in seen_ids:
            return set()
        seen_ids.add(obj_id)
        try:
            for item in node:
                refs.update(_extract_outgoing_refs(item, depth + 1, seen_ids))
        finally:
            seen_ids.discard(obj_id)
    return refs


def _validate_imaging_study(
    resource: dict[str, Any],
    path: str,
    full_url_to_resource: dict[str, dict[str, Any]],
    engine: _ValidatorEngine,
) -> None:
    status = resource.get("status")
    if not isinstance(status, str) or status not in _IMAGING_STUDY_STATUSES:
        engine.add(
            "IMAGING_STUDY_STATUS_INVALID",
            f"{path}.status",
            f"ImagingStudy.status must be one of {sorted(_IMAGING_STUDY_STATUSES)}, got {status!r}.",
        )
    subject = resource.get("subject")
    subject_ref = subject.get("reference") if isinstance(subject, dict) else None
    if not isinstance(subject_ref, str) or subject_ref not in full_url_to_resource:
        engine.add(
            "IMAGING_STUDY_SUBJECT_INVALID",
            f"{path}.subject",
            "ImagingStudy.subject must reference a Patient in the bundle.",
        )
    elif full_url_to_resource[subject_ref].get("resourceType") != "Patient":
        engine.add(
            "IMAGING_STUDY_SUBJECT_INVALID",
            f"{path}.subject",
            "ImagingStudy.subject must resolve to a Patient resource.",
        )
    identifiers = resource.get("identifier")
    if not isinstance(identifiers, list) or len(identifiers) == 0:
        engine.add(
            "IMAGING_STUDY_IDENTIFIER_MISSING",
            f"{path}.identifier",
            "ImagingStudy.identifier must include the DICOM StudyInstanceUID.",
        )
    else:
        has_uid = any(
            isinstance(ident, dict)
            and ident.get("system") == "urn:dicom:uid"
            and isinstance(ident.get("value"), str)
            and ident["value"].startswith("urn:oid:")
            and len(ident["value"]) > len("urn:oid:")
            for ident in identifiers
        )
        if not has_uid:
            engine.add(
                "IMAGING_STUDY_UID_INVALID",
                f"{path}.identifier",
                "ImagingStudy.identifier must contain a DICOM UID entry (system='urn:dicom:uid', value='urn:oid:...').",
            )


def validate_document_bundle(
    bundle: object, policy: ValidationPolicy | None = None
) -> ValidationReport:
    """Validate a FHIR R4 DocumentBundle dict against NRCeS ABDM IG 6.5.0 structural rules.

    Never raises for malformed inputs and never mutates `bundle`.
    """
    active_policy = policy if policy is not None else ValidationPolicy()
    engine = _ValidatorEngine(active_policy)

    engine.check_json_serializable(bundle)
    engine.scan_depth_and_strings(bundle, "Bundle", 0, set())

    if not isinstance(bundle, dict):
        engine.add(
            "BUNDLE_NOT_OBJECT",
            "Bundle",
            f"Bundle must be a JSON object, got {type(bundle).__name__}.",
        )
        return engine.finalize()

    if bundle.get("resourceType") != "Bundle":
        engine.add(
            "BUNDLE_RESOURCE_TYPE_INVALID",
            "Bundle.resourceType",
            f"Expected resourceType 'Bundle', got {bundle.get('resourceType')!r}.",
        )

    bundle_id = bundle.get("id")
    if bundle_id is not None and (not isinstance(bundle_id, str) or not _FHIR_ID_RE.match(bundle_id)):
        engine.add(
            "BUNDLE_ID_INVALID",
            "Bundle.id",
            f"Invalid FHIR Bundle.id {bundle_id!r}.",
        )

    meta = bundle.get("meta")
    if not isinstance(meta, dict):
        engine.add("BUNDLE_META_MISSING", "Bundle.meta", "Bundle.meta must be an object.")
    else:
        if not _is_non_empty_str(meta.get("versionId")):
            engine.add(
                "BUNDLE_META_VERSION_ID_INVALID",
                "Bundle.meta.versionId",
                "Bundle.meta.versionId must be a non-empty string.",
            )
        if not _is_valid_instant(meta.get("lastUpdated")):
            engine.add(
                "BUNDLE_META_LAST_UPDATED_INVALID",
                "Bundle.meta.lastUpdated",
                f"Bundle.meta.lastUpdated must be a valid FHIR instant, got {meta.get('lastUpdated')!r}.",
            )
        profiles = meta.get("profile")
        if profiles != [DOCUMENT_BUNDLE_PROFILE]:
            engine.add(
                "BUNDLE_META_PROFILE_INVALID",
                "Bundle.meta.profile",
                f"Bundle.meta.profile must be [{DOCUMENT_BUNDLE_PROFILE!r}], got {profiles!r}.",
            )

    ident = bundle.get("identifier")
    if not isinstance(ident, dict):
        engine.add(
            "BUNDLE_IDENTIFIER_INVALID",
            "Bundle.identifier",
            "Bundle.identifier must be an object.",
        )
    else:
        if not _is_valid_uri(ident.get("system")):
            engine.add(
                "BUNDLE_IDENTIFIER_INVALID",
                "Bundle.identifier.system",
                "Bundle.identifier.system must be a valid URI.",
            )
        if not _is_non_empty_str(ident.get("value")):
            engine.add(
                "BUNDLE_IDENTIFIER_INVALID",
                "Bundle.identifier.value",
                "Bundle.identifier.value must be a non-empty string.",
            )

    if bundle.get("type") != "document":
        engine.add(
            "BUNDLE_TYPE_INVALID",
            "Bundle.type",
            f"Expected Bundle.type == 'document', got {bundle.get('type')!r}.",
        )

    if not _is_valid_instant(bundle.get("timestamp")):
        engine.add(
            "BUNDLE_TIMESTAMP_INVALID",
            "Bundle.timestamp",
            f"Invalid Bundle.timestamp {bundle.get('timestamp')!r}.",
        )

    entries = bundle.get("entry")
    if not isinstance(entries, list) or len(entries) == 0:
        engine.add(
            "BUNDLE_ENTRY_INVALID",
            "Bundle.entry",
            "Bundle.entry must be a non-empty list.",
        )
        return engine.finalize()

    full_url_to_resource: dict[str, dict[str, Any]] = {}
    full_url_to_entry_path: dict[str, str] = {}
    seen_full_urls: set[str] = set()
    seen_ids_overall: set[str] = set()
    seen_ids_by_type: dict[tuple[str, str], str] = {}
    type_counts: dict[str, int] = {}
    composition_full_urls: list[str] = []
    dr_full_urls: set[str] = set()
    parsed_entries: list[tuple[int, str, dict[str, Any]]] = []

    for idx, entry in enumerate(entries):
        epath = f"Bundle.entry[{idx}]"
        if not isinstance(entry, dict):
            engine.add("ENTRY_NOT_OBJECT", epath, "Bundle entry must be an object.")
            continue

        resource = entry.get("resource")
        if not isinstance(resource, dict):
            engine.add(
                "ENTRY_RESOURCE_MISSING",
                f"{epath}.resource",
                "Entry resource must be an object.",
            )
            continue

        rpath = f"{epath}.resource"
        _validate_narrative(resource, rpath, engine)

        rtype = resource.get("resourceType")
        if not isinstance(rtype, str) or not rtype:
            engine.add(
                "RESOURCE_TYPE_MISSING",
                f"{rpath}.resourceType",
                "Resource must have a non-empty resourceType string.",
            )
            continue

        type_counts[rtype] = type_counts.get(rtype, 0) + 1
        if rtype not in ALLOWED_RESOURCE_TYPES:
            engine.add(
                "UNEXPECTED_RESOURCE_TYPE",
                f"{rpath}.resourceType",
                f"Unexpected resourceType {rtype!r} in DocumentBundle.",
            )
        else:
            rmeta = resource.get("meta")
            rprofiles = rmeta.get("profile") if isinstance(rmeta, dict) else None
            expected_prof = EXPECTED_PROFILES[rtype]
            if rprofiles != [expected_prof]:
                engine.add(
                    "RESOURCE_META_PROFILE_INVALID",
                    f"{rpath}.meta.profile",
                    f"Expected profile [{expected_prof!r}] for {rtype}, got {rprofiles!r}.",
                )

        rid = resource.get("id")
        if not isinstance(rid, str) or not _FHIR_ID_RE.match(rid):
            has_valid_id = False
            engine.add(
                "RESOURCE_ID_INVALID",
                f"{rpath}.id",
                f"Invalid FHIR resource id {rid!r}.",
            )
        else:
            has_valid_id = True
            type_id_key = (rtype, rid)
            if type_id_key in seen_ids_by_type:
                engine.add(
                    "DUPLICATE_RESOURCE_ID",
                    f"{rpath}.id",
                    f"Duplicate resource id {rid!r} for resourceType {rtype}.",
                )
            elif rid in seen_ids_overall:
                engine.add(
                    "DUPLICATE_RESOURCE_ID",
                    f"{rpath}.id",
                    f"Duplicate resource id {rid!r} across bundle.",
                )
            seen_ids_overall.add(rid)
            seen_ids_by_type[type_id_key] = rpath

        full_url = entry.get("fullUrl")
        if not isinstance(full_url, str) or not _URN_UUID_RE.match(full_url):
            engine.add(
                "ENTRY_FULL_URL_INVALID",
                f"{epath}.fullUrl",
                f"Entry fullUrl {full_url!r} must match urn:uuid:<lowercase-uuid>.",
            )
            # Still include in parsed_entries so per-resource profile validators run even when fullUrl is invalid.
            parsed_entries.append((idx, full_url if isinstance(full_url, str) else "", resource))
        else:
            if has_valid_id and full_url != f"urn:uuid:{rid}":
                engine.add(
                    "ENTRY_FULL_URL_INVALID",
                    f"{epath}.fullUrl",
                    f"Entry fullUrl {full_url!r} does not match 'urn:uuid:{rid}'.",
                )
            if full_url in seen_full_urls:
                engine.add(
                    "DUPLICATE_FULL_URL",
                    f"{epath}.fullUrl",
                    f"Duplicate entry fullUrl {full_url!r}.",
                )
            else:
                seen_full_urls.add(full_url)
                full_url_to_resource[full_url] = resource
                full_url_to_entry_path[full_url] = epath
            parsed_entries.append((idx, full_url, resource))
            if rtype == "Composition":
                composition_full_urls.append(full_url)
            elif rtype == "DiagnosticReport":
                dr_full_urls.add(full_url)

    first_entry = entries[0]
    first_res = first_entry.get("resource") if isinstance(first_entry, dict) else None
    if not isinstance(first_res, dict) or first_res.get("resourceType") != "Composition":
        engine.add(
            "BUNDLE_FIRST_ENTRY_NOT_COMPOSITION",
            "Bundle.entry[0].resource.resourceType",
            "First entry in a DocumentBundle must be a Composition.",
        )

    comp_count = type_counts.get("Composition", 0)
    if comp_count != 1:
        engine.add(
            "BUNDLE_COMPOSITION_COUNT_INVALID",
            "Bundle.entry",
            f"Bundle must contain exactly one Composition, found {comp_count}.",
        )

    for singleton_type in ("Patient", "Practitioner", "Organization", "DiagnosticReport"):
        cnt = type_counts.get(singleton_type, 0)
        if cnt != 1:
            engine.add(
                "RESOURCE_COUNT_INVALID",
                "Bundle.entry",
                f"Bundle must contain exactly one {singleton_type}, found {cnt}.",
            )

    obs_count = type_counts.get("Observation", 0)
    if obs_count != 2:
        engine.add(
            "RESOURCE_COUNT_INVALID",
            "Bundle.entry",
            f"Bundle must contain exactly two Observations, found {obs_count}.",
        )

    _collect_all_references(bundle, "Bundle", seen_full_urls, engine)

    for idx, full_url, resource in parsed_entries:
        rpath = f"Bundle.entry[{idx}].resource"
        rtype = resource.get("resourceType")
        if rtype == "Composition":
            _validate_composition(
                resource, rpath, full_url_to_resource, dr_full_urls, engine
            )
        elif rtype == "DiagnosticReport":
            _validate_diagnostic_report(resource, rpath, full_url_to_resource, engine)
        elif rtype == "Patient":
            _validate_patient(resource, rpath, engine)
        elif rtype == "Organization":
            _validate_organization(resource, rpath, engine)
        elif rtype == "Practitioner":
            _validate_practitioner(resource, rpath, engine)
        elif rtype == "Observation":
            _validate_observation(resource, rpath, full_url_to_resource, engine)
        elif rtype == "ImagingStudy":
            _validate_imaging_study(resource, rpath, full_url_to_resource, engine)

    if len(composition_full_urls) == 1:
        root_comp = composition_full_urls[0]
        visited: set[str] = set()
        stack: list[str] = [root_comp]
        while stack:
            curr = stack.pop()
            if curr in visited:
                continue
            visited.add(curr)
            curr_res = full_url_to_resource.get(curr)
            if isinstance(curr_res, dict):
                for target_ref in _extract_outgoing_refs(curr_res):
                    if target_ref in full_url_to_resource and target_ref not in visited:
                        stack.append(target_ref)

        for e_full_url, e_path in full_url_to_entry_path.items():
            if e_full_url not in visited:
                engine.add(
                    "ORPHAN_ENTRY",
                    e_path,
                    f"Entry {e_full_url!r} is not reachable from Composition.",
                )

    return engine.finalize()


def validate_document_bundle_or_raise(
    bundle: object, policy: ValidationPolicy | None = None
) -> ValidationReport:
    """Validate `bundle` and raise `FhirValidationFailedException` if blocking issues exist."""
    report = validate_document_bundle(bundle, policy=policy)
    if not report.is_valid:
        raise FhirValidationFailedException(report.blocking_issues, report)
    return report
