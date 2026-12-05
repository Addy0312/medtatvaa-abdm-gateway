from __future__ import annotations

import copy
from typing import Any

import pytest

from app.services.fhir_validator import validate_document_bundle


def _deep_dict(levels: int) -> dict[str, Any]:
    root: dict[str, Any] = {"leaf": "ok"}
    curr = root
    for _ in range(levels):
        nxt: dict[str, Any] = {}
        curr["nested"] = nxt
        curr = nxt
    return root


@pytest.mark.parametrize(
    "malformed",
    [
        None,
        0,
        1,
        -1,
        True,
        False,
        "",
        "not a bundle",
        [],
        [1, 2, 3],
        {},
        {"resourceType": "Bundle"},
        {"resourceType": "Bundle", "entry": None},
        {"resourceType": "Bundle", "entry": "bad"},
        {"resourceType": "Bundle", "entry": []},
        {"resourceType": "Bundle", "entry": [None]},
        {"resourceType": "Bundle", "entry": [{}]},
        {"resourceType": "Bundle", "entry": [{"fullUrl": None, "resource": None}]},
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "fullUrl": "urn:uuid:invalid",
                    "resource": {"resourceType": "Patient"},
                }
            ],
        },
        {"resourceType": "Bundle", "timestamp": float("nan")},
        {"resourceType": "Bundle", "timestamp": float("inf")},
        {"resourceType": "Bundle", "extra": b"raw-bytes"},
        {"resourceType": "Bundle", "extra": object()},
        _deep_dict(200),
        {"resourceType": "Bundle", "entry": [{"resource": _deep_dict(120)}]},
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111111",
                    "resource": {
                        "resourceType": "Patient",
                        "id": "p1",
                        "meta": {
                            "profile": [
                                "https://nrces.in/ndhm/fhir/r4/StructureDefinition/Patient|6.5.0"
                            ]
                        },
                        "identifier": "not-a-list",
                        "name": "not-a-list",
                        "gender": 123,
                        "birthDate": 1990,
                    },
                }
            ],
        },
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "fullUrl": "urn:uuid:22222222-2222-4222-8222-222222222222",
                    "resource": {
                        "resourceType": "Observation",
                        "id": "o1",
                        "code": {"coding": "bad"},
                        "valueString": 42,
                        "effectiveDateTime": [],
                        "issued": {},
                    },
                }
            ],
        },
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "fullUrl": "urn:uuid:33333333-3333-4333-8333-333333333333",
                    "resource": {
                        "resourceType": "DiagnosticReport",
                        "id": "d1",
                        "code": None,
                        "category": None,
                        "conclusion": 123,
                        "presentedForm": None,
                    },
                }
            ],
        },
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "fullUrl": "urn:uuid:44444444-4444-4444-8444-444444444444",
                    "resource": {
                        "resourceType": "Composition",
                        "id": "c1",
                        "type": None,
                        "author": None,
                        "section": None,
                    },
                }
            ],
        },
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "fullUrl": "urn:uuid:55555555-5555-4555-8555-555555555555",
                    "resource": {
                        "resourceType": "Organization",
                        "id": "org1",
                        "identifier": None,
                        "name": None,
                    },
                }
            ],
        },
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "fullUrl": "urn:uuid:66666666-6666-4666-8666-666666666666",
                    "resource": {
                        "resourceType": "Practitioner",
                        "id": "pr1",
                        "identifier": None,
                        "name": None,
                    },
                }
            ],
        },
    ],
)
def test_never_raises_on_30_plus_malformed_inputs(malformed: Any) -> None:
    report = validate_document_bundle(malformed)
    assert report.is_valid is False
    assert len(report.blocking_issues) > 0


def test_max_depth_exceeded_emits_code_without_recursion_error() -> None:
    deep_bundle: dict[str, Any] = {"resourceType": "Bundle"}
    cursor = deep_bundle
    for i in range(80):
        nxt: dict[str, Any] = {}
        cursor[f"level_{i}"] = nxt
        cursor = nxt
    report = validate_document_bundle(deep_bundle)
    assert any(i.code == "MAX_DEPTH_EXCEEDED" for i in report.blocking_issues)


def test_string_too_long_emits_code() -> None:
    oversized = "x" * (20 * 1024 * 1024 + 10)
    bundle = {"resourceType": "Bundle", "notes": oversized}
    report = validate_document_bundle(bundle)
    assert any(i.code == "STRING_TOO_LONG" for i in report.blocking_issues)


def test_deterministic_issue_ordering_and_no_input_mutation() -> None:
    sample: dict[str, Any] = {
        "resourceType": "Bundle",
        "type": "collection",
        "timestamp": "bad-ts",
        "entry": [],
    }
    snapshot = copy.deepcopy(sample)
    r1 = validate_document_bundle(sample)
    r2 = validate_document_bundle(sample)
    assert sample == snapshot
    assert r1.issues == r2.issues
    assert list(r1.issues) == sorted(
        r1.issues,
        key=lambda item: (
            item.path,
            item.code,
            0 if item.severity == "error" else 1,
            item.message,
        ),
    )
