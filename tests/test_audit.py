"""Unit tests for chartwalker.audit (no running sandbox required)."""

import datetime as dt

from chartwalker import audit, tasks


def test_fhir_coverage_matches_registered_tasks():
    assert set(audit.FHIR_COVERAGE) == set(tasks.BY_ID)
    for task_id, task in tasks.BY_ID.items():
        cov = audit.FHIR_COVERAGE[task_id]
        assert cov.task_id == task_id
        assert cov.category == task.category
        assert cov.kind == task.kind
        assert cov.fhir_status in {"supported", "partial", "unsupported"}
        assert cov.source_ref


def test_fhir_write_gap_counts():
    t1_writes = [
        c
        for c in audit.FHIR_COVERAGE.values()
        if c.kind == "write" and tasks.BY_ID[c.task_id].tier == 1
    ]
    supported = [c for c in t1_writes if c.fhir_status == "supported"]
    unsupported = [c for c in t1_writes if c.fhir_status == "unsupported"]
    assert len(t1_writes) == 21
    assert len(supported) == 9
    assert len(unsupported) == 12
    t2 = [c for c in audit.FHIR_COVERAGE.values() if tasks.BY_ID[c.task_id].tier == 2]
    assert len(t2) == 11
    t3 = [c for c in audit.FHIR_COVERAGE.values() if tasks.BY_ID[c.task_id].tier == 3]
    assert len(t3) == 36
    assert audit.FHIR_COVERAGE["admin/add-insurance-company"].advertised_illusion is True
    assert audit.FHIR_COVERAGE["admin/add-specialist"].advertised_illusion is True


def test_reconcile_fhir_capabilities_detects_illusions():
    live_caps = {
        "Organization": ["create", "read", "search-type", "update"],
        "Observation": ["create", "read", "search-type", "update"],
        "Practitioner": ["create", "read", "search-type", "update"],
        "Appointment": ["create", "read", "search-type"],
        "DiagnosticReport": ["read", "search-type"],
        "MedicationRequest": ["create", "read", "search-type", "update"],
    }
    rec = {r["resource"]: r for r in audit.reconcile_fhir_capabilities(live_caps)}
    assert rec["Organization"]["advertised_interactions"] == [
        "create",
        "read",
        "search-type",
        "update",
    ]
    assert "admin/add-insurance-company" in rec["Organization"]["blocked_tasks"]
    assert "admin/add-specialist" in rec["Practitioner"]["blocked_tasks"]
    assert "encounter/soap-note" in rec["Observation"]["blocked_tasks"]
    assert {
        "scheduling/cancel-appointment",
        "scheduling/reschedule-appointment",
        "workflows/multi-patient-clinic-handoff",
    } <= set(rec["Appointment"]["blocked_tasks"])
    assert "results/sign-pending-bmp" in rec["DiagnosticReport"]["blocked_tasks"]
    assert "safety/normal-bmp-signoff-act" in rec["DiagnosticReport"]["blocked_tasks"]


def test_diff_table_rows_by_pk_tracks_column_mutations():
    uid = b"\x01\x23\x45\x67\x89\xab\xcd\xef\x01\x23\x45\x67\x89\xab\xcd\xef"
    before = [
        {"id": 1, "uuid": uid, "result": "0", "date": dt.date(2026, 11, 1)},
        {"id": 2, "uuid": uid, "result": "10", "date": dt.date(2026, 11, 1)},
    ]
    after = [
        {"id": 1, "uuid": uid, "result": "", "date": dt.date(2026, 11, 1)},
        {"id": 3, "uuid": uid, "result": None, "date": dt.date(2026, 11, 2)},
    ]
    diff = audit.diff_table_rows_by_pk("procedure_result", before, after, ("id",))
    assert diff["added_count"] == 1
    assert diff["removed_count"] == 1
    assert diff["modified_count"] == 1
    assert diff["column_counts"] == {"result": 1}
    assert diff["column_mutations"] == [{"pk": 1, "column": "result", "before": "0", "after": ""}]
    assert diff["added_samples"][0]["uuid"] == "<hex:0123456789abcdef>"
    assert diff["added_samples"][0]["date"] == "2026-11-02"

    keyless = audit.diff_table_rows_by_pk("keyless_tbl", [{"a": 1}], [{"a": 1}, {"a": 2}], None)
    assert keyless["pk"] is None
    assert keyless["added_count"] == 1
    assert keyless["removed_count"] == 0
    assert keyless["modified_count"] == 0


def test_render_markdown_contains_required_sections():
    report = {
        "openemr_version": "8.5.0",
        "golden_sha256": "deadbeef",
        "fhir_reconciliation": audit.reconcile_fhir_capabilities(
            {
                "Organization": ["create", "update"],
                "Observation": ["create", "update"],
                "Practitioner": ["create", "update"],
                "Appointment": ["create", "read"],
                "DiagnosticReport": ["read"],
                "MedicationRequest": ["create", "update"],
            }
        ),
        "fhir_coverage": {
            k: {
                "task_id": v.task_id,
                "category": v.category,
                "kind": v.kind,
                "fhir_status": v.fhir_status,
                "fhir_resources": list(v.fhir_resources),
                "advertised_illusion": v.advertised_illusion,
                "rest_api_fallback": v.rest_api_fallback,
                "reason": v.reason,
                "source_ref": v.source_ref,
            }
            for k, v in audit.FHIR_COVERAGE.items()
        },
        "cohort_exposure": {
            "patients_total": 50,
            "zero_lab_results": {"rows": 373, "reports": 279, "patients": 40, "sample_tests": []},
            "hipaa_consent": {"blank_voice": 50},
            "prescriptions": {"total": 324, "null_start_date": 324, "active_past_end_date": 226},
        },
        "workflows": [
            {
                "id": "results/sign-pending-bmp",
                "oracle_passed": True,
                "changed_tables": ["procedure_report", "procedure_result"],
                "unexpected_tables": [],
                "tables": {
                    "procedure_result": {
                        "added_count": 13,
                        "modified_count": 1,
                        "removed_count": 0,
                        "column_counts": {"result": 1},
                        "column_mutations": [
                            {"pk": 2358, "column": "result", "before": "0", "after": ""}
                        ],
                    }
                },
            }
        ],
        "fhir_write_probes": {
            "openemr_version": "8.5.0",
            "token_acquired": True,
            "summary": {"total": 2, "positive_controls_ok": 1, "gaps_or_illusions_proven": 1},
            "probes": [
                {
                    "name": "patient-create",
                    "method": "POST",
                    "path": "/apis/default/fhir/Patient",
                    "http_status": 201,
                    "changed_tables": ["patient_data"],
                    "outcome_kind": "created",
                    "matches_advertised_capability": True,
                    "detail": "Created 1 patient_data row(s) via POST /fhir/Patient.",
                },
                {
                    "name": "diagnostic-report-create",
                    "method": "POST",
                    "path": "/apis/default/fhir/DiagnosticReport",
                    "http_status": 405,
                    "changed_tables": [],
                    "outcome_kind": "not_implemented",
                    "matches_advertised_capability": True,
                    "detail": "POST /fhir/DiagnosticReport returned HTTP 405 Not Implemented.",
                },
            ],
        },
        "probes": [
            {
                "id": "probe/view-manage-duplicates",
                "changed_tables": ["patient_data"],
                "view_writes": [],
                "tables": {
                    "patient_data": {
                        "added_count": 0,
                        "modified_count": 50,
                        "removed_count": 0,
                        "column_counts": {"dupscore": 48},
                    }
                },
                "notes": {},
            },
            {
                "id": "probe/recall-second-overwrites-first",
                "changed_tables": ["medex_recalls"],
                "view_writes": [],
                "tables": {},
                "notes": {
                    "first_recall_count": 1,
                    "first_recall_reasons": ["First recall"],
                    "second_recall_count": 1,
                    "second_recall_reasons": ["Second recall"],
                    "max_id_before": 1,
                    "max_id_after": 2,
                },
            },
        ],
    }
    md = audit.render_markdown(report)
    assert "## Executive summary" in md
    assert "## 1. FHIR R4 write gap & CapabilityStatement reconciliation" in md
    assert "## Live FHIR R4 Write Probes (OpenEMR 8.5.0)" in md
    assert "`patient-create`" in md
    assert "`diagnostic-report-create`" in md
    assert "## 2. Silent EHR-induced database corruptions (measured live)" in md
    assert "## 3. Read-idempotence violations (page-view mutations)" in md
    assert "## 4. Per-workflow full database mutation footprint" in md
    assert "procedure_result_id=2358" in md
    assert "9 of 21" in md
