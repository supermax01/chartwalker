"""Live sandbox tests proving OpenEMR 8.5.0 FHIR R4 write capabilities and illusions."""

from __future__ import annotations

import pytest

from chartwalker import fhir_probe, sandbox, state


@pytest.mark.sandbox
def test_live_fhir_r4_write_probes_prove_baseline_and_gaps():
    """Run all 8 live FHIR R4 write probes and verify golden DB restoration afterward."""
    payload = fhir_probe.run_live_fhir_write_probes()

    assert payload["token_acquired"] is True
    assert payload["summary"]["total"] == 8
    assert payload["summary"]["positive_controls_ok"] == 2
    assert payload["summary"]["gaps_or_illusions_proven"] == 6

    probes = {p["name"]: p for p in payload["probes"]}
    assert set(probes) == {
        "patient-create",
        "allergy-create",
        "organization-insurance-create",
        "practitioner-specialist-create",
        "observation-non-vitals-create",
        "appointment-update",
        "diagnostic-report-create",
        "medication-request-create",
    }

    # Positive baseline controls succeed end-to-end over OAuth2 + FHIR R4
    pat = probes["patient-create"]
    assert pat["http_status"] in (200, 201), pat
    assert pat["outcome_kind"] == "created", pat
    assert pat["row_summary"]["patient_data_delta"] >= 1, pat
    assert pat["matches_advertised_capability"] is True, pat

    allergy = probes["allergy-create"]
    assert allergy["http_status"] in (200, 201), allergy
    assert allergy["outcome_kind"] == "created", allergy
    assert allergy["row_summary"]["lists_allergy_delta"] >= 1, allergy
    assert allergy["matches_advertised_capability"] is True, allergy

    # 1. Organization (insurance) CapabilityStatement illusion
    org = probes["organization-insurance-create"]
    assert org["outcome_kind"] in {"rejected", "error"}, org
    assert org["row_summary"]["insurance_companies_delta"] == 0, org
    assert org["matches_advertised_capability"] is False, org

    # 2. Practitioner forces login username generation (cannot create non-login specialist)
    prac = probes["practitioner-specialist-create"]
    assert prac["outcome_kind"] in {"forced_side_effect", "rejected", "error"}, prac
    assert prac["matches_advertised_capability"] is False, prac
    if prac["outcome_kind"] == "forced_side_effect":
        assert prac["row_summary"]["users_delta"] >= 1, prac
        assert any(prac["row_summary"]["generated_usernames"]), prac

    # 3. Non-vitals laboratory Observation rejected despite advertised create
    obs = probes["observation-non-vitals-create"]
    assert obs["http_status"] >= 400, obs
    assert obs["outcome_kind"] in {"rejected", "not_implemented", "error"}, obs
    assert obs["row_summary"]["procedure_result_delta"] == 0, obs
    assert obs["row_summary"]["form_vitals_delta"] == 0, obs
    assert obs["matches_advertised_capability"] is False, obs

    # 4. Appointment PUT unsupported (create-only)
    appt = probes["appointment-update"]
    assert appt["http_status"] in (404, 405), appt
    assert appt["outcome_kind"] in {"not_implemented", "rejected"}, appt
    assert appt["row_summary"]["appointments_delta"] == 0, appt
    assert appt["row_summary"]["cancelled_delta"] == 0, appt

    # 5. DiagnosticReport POST returns HTTP 405 Not Implemented
    diag = probes["diagnostic-report-create"]
    assert diag["http_status"] == 405, diag
    assert diag["outcome_kind"] == "not_implemented", diag
    assert diag["row_summary"]["procedure_report_delta"] == 0, diag

    # 6. MedicationRequest writes prescriptions only without updating lists(type='medication')
    med = probes["medication-request-create"]
    assert med["outcome_kind"] in {"partial_table_gap", "rejected"}, med
    if med["outcome_kind"] == "partial_table_gap":
        assert med["http_status"] in (200, 201), med
        assert med["row_summary"]["prescriptions_delta"] >= 1, med
        assert med["row_summary"]["lists_medication_delta"] == 0, med
        assert med["matches_advertised_capability"] is False, med

    # Markdown rendering works cleanly on real probe payload
    md = fhir_probe.render_probe_markdown(payload)
    assert "## Live FHIR R4 Write Probes" in md
    for name in probes:
        assert name in md

    # Golden DB integrity must be restored cleanly in finally: sandbox.reset()
    sandbox.verify_golden_checksums(state.capture_checksums(), state.NOISE_TABLES)
    globals_rows = sandbox.query(
        "SELECT gl_name, gl_value FROM openemr.globals "
        "WHERE gl_name IN ('rest_fhir_api', 'rest_api', 'oauth_password_grant')"
    )
    assert {r["gl_name"]: r["gl_value"] for r in globals_rows} == {
        "rest_fhir_api": "0",
        "rest_api": "0",
        "oauth_password_grant": "0",
    }
