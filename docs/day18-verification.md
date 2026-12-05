# Day 18 Verification — Strict FHIR R4 Profile Structural Validator

## Requirements Checklist

- [x] Implemented `app/services/fhir_validator.py` using Python stdlib only (no new dependencies, no `fhir.resources`, no network).
- [x] Pure, deterministic, never mutates input, and safe against malformed/deeply nested/huge inputs.
- [x] Implemented `FhirValidationFailedException`, `ValidationIssue`, `ValidationPolicy`, `ValidationReport`, `validate_document_bundle`, and `validate_document_bundle_or_raise` with exact signatures/attributes.
- [x] Implemented `DIAGNOSTIC_REPORT_MEDIA_MISSING` deferred policy (`ValidationPolicy.deferred_codes` default `frozenset({"DIAGNOSTIC_REPORT_MEDIA_MISSING"})`) and blocking override when removed.
- [x] Enforced zero dangling `urn:uuid` references, target resource type checks, cycle-safe traversal, and reachability from `Composition` (`ORPHAN_ENTRY`).
- [x] Implemented unit test suites (`tests/unit/test_fhir_validator.py`, `tests/unit/test_fhir_validator_edges.py`), integration test (`tests/integration/test_fhir_pipeline_day18.py`), and CLI (`scripts/validate_fhir_bundle.py`).
- [ ] `pytest` execution — **not run** in this environment.
- [ ] `python scripts/validate_fhir_bundle.py` CLI runs — **not run** in this environment.

## Rule Table

| Rule Code | Source / Scope | Default Severity |
| --- | --- | --- |
| `NOT_JSON_SERIALIZABLE` | General (`allow_nan=False`) | error |
| `MAX_DEPTH_EXCEEDED` | General (depth > 64) | error |
| `STRING_TOO_LONG` | General (field / PDF base64 cap) | error |
| `BUNDLE_NOT_OBJECT` | Bundle | error |
| `BUNDLE_RESOURCE_TYPE_INVALID` | Bundle (`resourceType == "Bundle"`) | error |
| `BUNDLE_META_MISSING` | Bundle (`meta`) | error |
| `BUNDLE_META_VERSION_ID_INVALID` | Bundle (`meta.versionId`) | error |
| `BUNDLE_META_PROFILE_INVALID` | Bundle (`DocumentBundle\|6.5.0`) | error |
| `BUNDLE_IDENTIFIER_INVALID` | Bundle (`identifier.system` / `value`) | error |
| `BUNDLE_TYPE_INVALID` | Bundle (`type == "document"`) | error |
| `BUNDLE_TIMESTAMP_INVALID` | Bundle (`timestamp` instant + calendar) | error |
| `BUNDLE_ENTRY_INVALID` | Bundle (`entry` non-empty list) | error |
| `BUNDLE_FIRST_ENTRY_NOT_COMPOSITION` | Bundle (`entry[0]` is `Composition`) | error |
| `BUNDLE_COMPOSITION_COUNT_INVALID` | Bundle (exactly 1 `Composition`) | error |
| `ENTRY_NOT_OBJECT` | Entry | error |
| `ENTRY_FULL_URL_INVALID` | Entry (`fullUrl` lowercase `urn:uuid` & matches `id`) | error |
| `DUPLICATE_FULL_URL` | Entry (`fullUrl` uniqueness) | error |
| `ENTRY_RESOURCE_MISSING` | Entry (`resource` object) | error |
| `RESOURCE_TYPE_MISSING` | Resource (`resourceType`) | error |
| `RESOURCE_ID_INVALID` | Resource (`id` regex) | error |
| `DUPLICATE_RESOURCE_ID` | Resource (`id` uniqueness) | error |
| `RESOURCE_META_PROFILE_INVALID` | NRCeS 6.5.0 profile per resourceType | error |
| `UNEXPECTED_RESOURCE_TYPE` | Allowed bundle resource types | error |
| `RESOURCE_COUNT_INVALID` | Cardinality of Patient/Practitioner/Organization/DiagnosticReport/Observation | error |
| `REFERENCE_NOT_STRING` | References | error |
| `REFERENCE_EMPTY` | References | error |
| `REFERENCE_NOT_URN_UUID` | References | error |
| `DANGLING_REFERENCE` | References (zero dangling) | error |
| `REFERENCE_WRONG_TARGET_TYPE` | References & target types | error |
| `ORPHAN_ENTRY` | Reachability from `Composition` | error |
| `COMPOSITION_*` | `DiagnosticReportRecord\|6.5.0` | error |
| `DIAGNOSTIC_REPORT_*` | `DiagnosticReportImaging\|6.5.0` | error |
| `DIAGNOSTIC_REPORT_MEDIA_MISSING` | `DiagnosticReportImaging\|6.5.0` (`media 1..*`) | warning (deferred) |
| `PRESENTED_FORM_*` | `DiagnosticReport.presentedForm` PDF & base64 | error |
| `PATIENT_*` | `Patient\|6.5.0` | error |
| `ORGANIZATION_*` | `Organization\|6.5.0` | error |
| `PRACTITIONER_*` | `Practitioner\|6.5.0` | error |
| `OBSERVATION_*` | `Observation\|6.5.0` | error |
| `NARRATIVE_*` | XHTML `text.status` and `text.div` (no DOCTYPE/ENTITY) | error |

## Known Limits

- **No terminology / code-system validation:** This validator checks structural presence, URI/code system strings, and observation ordering (`18782-3` before `19005-8`), but does **not** verify against external SNOMED CT or LOINC terminology servers or concept dictionaries.
- **Not a replacement for HL7 IG tooling:** It does not execute full FHIRPath invariants or official HL7 IG package validators.
- **String & PDF base64 caps:** Non-PDF string fields are capped at `20 * 1024 * 1024` characters (`MAX_STRING_CHARS`), and PDF base64 data fields are capped at `((14 * 1024 * 1024 * 4) + 2) // 3 + 4096` characters (`MAX_PDF_BASE64_CHARS`).
