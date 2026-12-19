# Field-by-Field Canonical Ultrasound → NRCeS FHIR R4 (v6.5.0) Mapping

Reference implementation: [app/services/fhir_builders.py](../app/services/fhir_builders.py), [app/services/fhir_bundle_assembler.py](../app/services/fhir_bundle_assembler.py), [app/services/fhir_validator.py](../app/services/fhir_validator.py).

## Bundle Envelope (`DocumentBundle|6.5.0`)
| Canonical Source | FHIR Path | Notes |
|---|---|---|
| Deterministic UUIDv5 | `Bundle.id` | Derived from namespace + `(facility_id, local_patient_id, local_study_id, local_report_id)` |
| Constant | `Bundle.type` | `"document"` |
| Assembly timestamp | `Bundle.timestamp` | Timezone-aware ISO-8601 instant |
| `report.local_report_id` | `Bundle.identifier.value` | System from `bundle_config.bundle_identifier_system` |

## Entry 0 — Composition (`DiagnosticReportRecord|6.5.0`)
| Canonical Source | FHIR Path | Notes |
|---|---|---|
| `report.status` (`FINAL`) | `Composition.status` | `"final"` |
| Constant SNOMED `721981007` | `Composition.type` | Diagnostic studies report |
| `report.finalized_at` | `Composition.date` | Timezone-aware ISO-8601 |
| `report.title` | `Composition.title` | Non-empty string |
| Patient entry | `Composition.subject.reference` | `urn:uuid:<patient_id>` |
| Practitioner entry | `Composition.author[0].reference` | `urn:uuid:<practitioner_id>` |
| Organization entry | `Composition.custodian.reference` | `urn:uuid:<organization_id>` |
| DiagnosticReport entry | `Composition.section[0].entry[0].reference` | `urn:uuid:<diagnostic_report_id>` |

## Entry 1 — Patient (`Patient|6.5.0`)
| Canonical Source | FHIR Path | Notes |
|---|---|---|
| `patient.local_patient_id` | `Patient.identifier[0].value` | Type `MR` |
| `patient.abha_address` | `Patient.identifier[1].value` | Type `ABHA` (system `https://abha.abdm.gov.in/address`) |
| `patient.name` | `Patient.name[0].text` | Required `HumanName` |
| `patient.gender` (`M`/`F`/`O`) | `Patient.gender` | Mapped to `male`/`female`/`other` |
| `patient.year_of_birth` | `Patient.birthDate` | 4-digit year string `YYYY` |

## Entry 2 — Practitioner (`Practitioner|6.5.0`)
| Canonical Source | FHIR Path | Notes |
|---|---|---|
| `reporting_practitioner.registration_number` | `Practitioner.identifier[0].value` | Configurable type (`PRN` / `MD`) |
| `reporting_practitioner.name` | `Practitioner.name[0].text` | Required `HumanName` |

## Entry 3 — Organization (`Organization|6.5.0`)
| Canonical Source | FHIR Path | Notes |
|---|---|---|
| `facility.facility_id` | `Organization.identifier[0].value` | HFR Facility ID |
| `facility.name` | `Organization.name` | Clinic / Imaging Centre name |

## Entry 4 — DiagnosticReport (`DiagnosticReportImaging|6.5.0`)
| Canonical Source | FHIR Path | Notes |
|---|---|---|
| `report.local_report_id` | `DiagnosticReport.identifier[0].value` | System from `bundle_config.report_identifier_system` |
| `report.status` | `DiagnosticReport.status` | `"final"` |
| Constant SNOMED `4201000179104` / LOINC `18748-4` | `DiagnosticReport.category` / `.code` | Imaging report / Diagnostic imaging study |
| `study.study_date_time` | `DiagnosticReport.effectiveDateTime` | Timezone-aware ISO-8601 |
| `report.finalized_at` | `DiagnosticReport.issued` | Timezone-aware ISO-8601 |
| Findings + Impression Observations | `DiagnosticReport.result[0..1]` | Ordered `[LOINC 59776-5, LOINC 19005-8]` |
| `report.impression` | `DiagnosticReport.conclusion` | Clinical impression summary |
| Attached/synthesized PDF | `DiagnosticReport.presentedForm[0]` | `contentType: application/pdf`, base64 `%PDF-`, byte `size` |
| ImagingStudy entry | `DiagnosticReport.imagingStudy[0].reference` | `urn:uuid:<imaging_study_id>` |
| *(Deferred)* | `DiagnosticReport.media` | Validator emits non-blocking warning until clinic confirms image attachments |

## Entries 5 & 6 — Observations (`Observation|6.5.0`)
- **Findings (`LOINC 59776-5`)**: `valueString = report.findings`, `effectiveDateTime = study.study_date_time`.
- **Impression (`LOINC 19005-8`)**: `valueString = report.impression`, `effectiveDateTime = report.finalized_at`.

## Entry 7 — ImagingStudy (`ImagingStudy|6.5.0`)
| Canonical Source | FHIR Path | Notes |
|---|---|---|
| `study.study_instance_uid` | `ImagingStudy.identifier[0]` | `system: "urn:dicom:uid"`, `value: "urn:oid:<StudyInstanceUID>"` |
| Constant `"available"` | `ImagingStudy.status` | Required NRCeS/FHIR R4 status |
| `study.modality` | `ImagingStudy.modality[0]` | `system: "http://dicom.nema.org/resources/ontology/DCM"`, DICOM modality code |
| Patient entry | `ImagingStudy.subject.reference` | `urn:uuid:<patient_id>` |
| `study.study_date_time` | `ImagingStudy.started` | Timezone-aware ISO-8601 |
| Practitioner entry | `ImagingStudy.interpreter[0].reference` | `urn:uuid:<practitioner_id>` |
| `study.description` | `ImagingStudy.description` | Study description text |
