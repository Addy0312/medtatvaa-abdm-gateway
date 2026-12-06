"""CLI validator for FHIR R4 DocumentBundle JSON files."""

from __future__ import annotations

import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.services.fhir_validator import ValidationPolicy, validate_document_bundle


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    strict = False
    if "--strict" in args:
        strict = True
        args.remove("--strict")
    if len(args) != 1:
        print("Usage: python scripts/validate_fhir_bundle.py [--strict] path/to/bundle.json", file=sys.stderr)
        return 2

    bundle_path = Path(args[0])
    try:
        raw_content = bundle_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"ERROR FILE_UNREADABLE {bundle_path}: {exc}", file=sys.stderr)
        return 2

    try:
        bundle_data = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        print(f"ERROR INVALID_JSON {bundle_path}: {exc}", file=sys.stderr)
        return 2

    policy = ValidationPolicy(deferred_codes=frozenset()) if strict else None
    report = validate_document_bundle(bundle_data, policy=policy)
    for issue in report.issues:
        sev = issue.severity.upper()
        print(f"{sev} {issue.code} {issue.path}: {issue.message}")

    blocking_count = len(report.blocking_issues)
    warning_count = len(report.warnings)
    print(
        f"Summary: valid={report.is_valid} blocking_errors={blocking_count} warnings={warning_count}"
    )
    return 0 if report.is_valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
