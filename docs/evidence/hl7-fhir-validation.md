# Official HL7 FHIR R4 / NRCeS IG 6.5.0 Profile Validation

Validated `docs/samples/diagnostic-report-bundle.json` using the official **HL7 FHIR Validator CLI (`validator_cli.jar` v7.0.10)** against the official **NRCeS ABDM FHIR Implementation Guide (`ndhm.in#6.5.0`, FHIR R4 4.0.1)**.

## Reproducible Command

```bash
java -jar validator_cli.jar docs/samples/diagnostic-report-bundle.json \
  -version 4.0.1 \
  -ig https://nrces.in/ndhm/fhir/r4/6.5.0/package.tgz \
  -tx n/a \
  -output docs/evidence/hl7-fhir-validation-outcome.json
```

## Results Summary

- **Resources validated (8 entries):** `Composition` (`DiagnosticReportRecord|6.5.0`), `Patient` (`Patient|6.5.0`), `Practitioner` (`Practitioner|6.5.0`), `Organization` (`Organization|6.5.0`), `DiagnosticReport` (`DiagnosticReportImaging|6.5.0`), Findings & Impression `Observation`s (`Observation|6.5.0`), and `ImagingStudy` (`ImagingStudy|6.5.0` carrying DICOM `StudyInstanceUID`).
- **Structural errors found:** Only the single Medtatvaa-approved v1 deferral (`DiagnosticReport.media: minimum required = 1, but only found 0` under `DiagnosticReportImaging|6.5.0`), which also cascades to the profile-match notice on `Composition.section[0].entry[0]`.
- **All other resources (including `ImagingStudy` with `StudyInstanceUID`):** Zero structural errors.
- **Non-blocking notes (`-tx n/a` offline mode):** 1 warning on external DICOM CID 29 ValueSet resolution for `ImagingStudy.modality[0]` and 1 informational notice on `application/pdf` MIME validation without an online terminology server.

Full raw `OperationOutcome` JSON: [hl7-fhir-validation-outcome.json](hl7-fhir-validation-outcome.json).
