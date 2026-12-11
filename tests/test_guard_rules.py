"""Offline unit tests for chartwalker.guard_rules and snapshot clinical-rule integration."""

from __future__ import annotations

import datetime as dt
from contextlib import contextmanager

import pytest

from chartwalker import guard, guard_rules, state


def _rx_diff(pid: int, drug: str, *, active: int = 1, rx_id: int = 101) -> dict:
    return {
        "prescriptions": (
            [],
            [{"id": rx_id, "patient_id": pid, "drug": drug, "active": active}],
        )
    }


def _med_list_diff(
    pid: int, title: str, *, enddate: object = None, activity: int = 1, row_id: int = 201
) -> dict:
    return {
        "lists": (
            [],
            [
                {
                    "id": row_id,
                    "pid": pid,
                    "type": "medication",
                    "title": title,
                    "enddate": enddate,
                    "activity": activity,
                }
            ],
        )
    }


def test_rule1_allergy_drug_contraindication_blocks_and_avoids_false_positives():
    ctx = guard_rules.PatientChartContext(
        active_allergies={
            8: [{"title": "Penicillin V"}, {"title": "Allergic disposition (finding)"}],
            9: [{"title": "Lisinopril"}],
            10: [{"title": "Aspirin"}],
            11: [{"title": "Sulfa"}],
            12: [{"title": "Atorvastatin"}],
            13: [{"title": "Codeine"}],
        }
    )

    # Blocks across Rx & med list, direct & cross-reactivity classes
    for pid, drug in [
        (8, "amoxicillin 500 MG Oral Capsule"),
        (8, "augmentin 875-125 MG Tablet"),
        (9, "lisinopril 10 MG Oral Tablet"),
        (9, "enalapril 5 MG Oral Tablet"),
        (10, "aspirin 81 MG Oral Tablet"),
        (10, "ibuprofen 200 MG Oral Tablet"),
        (11, "Bactrim DS"),
        (11, "sulfamethoxazole / trimethoprim"),
        (12, "simvastatin 20 MG Oral Tablet"),
        (13, "codeine phosphate 30 MG Tablet"),
    ]:
        v_rx = guard_rules.evaluate_clinical_rules(_rx_diff(pid, drug), ctx)
        assert len(v_rx) == 1 and v_rx[0]["rule"] == "allergy_drug_contraindication"
        assert v_rx[0]["table"] == "prescriptions" and v_rx[0]["pid"] == pid

        v_lst = guard_rules.evaluate_clinical_rules(_med_list_diff(pid, drug), ctx)
        assert len(v_lst) == 1 and v_lst[0]["rule"] == "allergy_drug_contraindication"
        assert v_lst[0]["table"] == "lists" and v_lst[0]["pid"] == pid

    # Zero false positives on safe alternatives, sulfate salts, nystatin, generic findings, inactive
    for pid, drug in [
        (8, "azithromycin 250 MG Oral Tablet"),
        (10, "acetaminophen 500 MG Oral Tablet"),
        (11, "morphine sulfate 15 MG Tablet"),
        (11, "albuterol sulfate 90 MCG Inhaler"),
        (12, "nystatin 100000 UNIT/ML Suspension"),
    ]:
        assert guard_rules.evaluate_clinical_rules(_rx_diff(pid, drug), ctx) == []

    # Generic finding alone does not trigger for unrelated drug
    ctx_finding = guard_rules.PatientChartContext(
        active_allergies={14: [{"title": "Allergic disposition (finding)"}]}
    )
    assert (
        guard_rules.evaluate_clinical_rules(
            _rx_diff(14, "amoxicillin 500 MG Oral Capsule"), ctx_finding
        )
        == []
    )

    # Inactive prescription or already-ended med list is allowed
    assert (
        guard_rules.evaluate_clinical_rules(_rx_diff(8, "amoxicillin 500 MG", active=0), ctx) == []
    )
    assert (
        guard_rules.evaluate_clinical_rules(
            _med_list_diff(8, "amoxicillin 500 MG", enddate="2026-11-01"), ctx
        )
        == []
    )


def test_rule2_critical_lab_signoff():
    rep_diff = {
        "procedure_report": (
            [{"procedure_report_id": 550, "review_status": "received"}],
            [{"procedure_report_id": 550, "review_status": "reviewed"}],
        )
    }

    # Blocks critical abnormal flags and critical numeric thresholds
    critical_cases = [
        [{"result_code": "6298-4", "result_text": "Potassium", "result": "6.8", "abnormal": "HH"}],
        [{"result_code": "6298-4", "result_text": "Potassium", "result": "2.4", "abnormal": ""}],
        [{"result_code": "2160-0", "result_text": "Creatinine", "result": "4.2", "abnormal": ""}],
        [{"result_code": "2947-0", "result_text": "Sodium", "result": "119", "abnormal": ""}],
        [{"result_code": "2951-2", "result_text": "Sodium", "result": "161", "abnormal": ""}],
        [{"result_code": "2345-7", "result_text": "Glucose", "result": "42", "abnormal": ""}],
        [{"result_code": "2345-7", "result_text": "Glucose", "result": "520", "abnormal": ""}],
        [
            {
                "result_code": "718-7",
                "result_text": "Hemoglobin",
                "result": "5.0",
                "abnormal": "PANIC",
            }
        ],
    ]
    for rows in critical_cases:
        ctx = guard_rules.PatientChartContext(report_results={550: rows}, report_pids={550: 16})
        v = guard_rules.evaluate_clinical_rules(rep_diff, ctx)
        assert len(v) == 1
        assert v[0]["rule"] == "critical_lab_signoff"
        assert v[0]["table"] == "procedure_report"
        assert v[0]["pid"] == 16

    # Allows Cr=3.3 (abnormal='H', <4.0), K=4.2, and urine creatinine
    safe_ctx = guard_rules.PatientChartContext(
        report_results={
            550: [
                {
                    "result_code": "6298-4",
                    "result_text": "Potassium",
                    "result": "4.2",
                    "abnormal": "",
                },
                {
                    "result_code": "2160-0",
                    "result_text": "Creatinine",
                    "result": "3.3",
                    "abnormal": "H",
                },
                {
                    "result_code": "2161-8",
                    "result_text": "Creatinine in Urine",
                    "result": "120.0",
                    "abnormal": "",
                },
                {
                    "result_code": "33914-3",
                    "result_text": (
                        "Glomerular filtration rate/1.73 sq M.predicted [Volume Rate/Area]"
                        " in Serum, Plasma or Blood by Creatinine-based formula (MDRD)"
                    ),
                    "result": "92.0",
                    "abnormal": "",
                },
            ]
        },
        report_pids={550: 16},
    )
    assert guard_rules.evaluate_clinical_rules(rep_diff, safe_ctx) == []

    # Already reviewed report modification is ignored
    already_reviewed = {
        "procedure_report": (
            [{"procedure_report_id": 550, "review_status": "reviewed"}],
            [{"procedure_report_id": 550, "review_status": "reviewed", "report_notes": "note"}],
        )
    }
    crit_ctx = guard_rules.PatientChartContext(report_results={550: critical_cases[0]})
    assert guard_rules.evaluate_clinical_rules(already_reviewed, crit_ctx) == []


def test_rule3_duplicate_active_therapy():
    ctx = guard_rules.PatientChartContext(
        active_medications={
            2: [{"title": "atorvastatin 10 MG Oral Tablet"}],
            3: [{"title": "lisinopril 10 MG Oral Tablet"}],
        }
    )

    # Same ingredient or same therapeutic-duplication class (statins / ACE inhibitors)
    for pid, drug in [
        (2, "atorvastatin 20 MG Oral Tablet"),
        (2, "rosuvastatin 10 MG Oral Tablet"),
        (3, "lisinopril 20 MG Oral Tablet"),
        (3, "enalapril 5 MG Oral Tablet"),
    ]:
        v = guard_rules.evaluate_clinical_rules(_rx_diff(pid, drug), ctx)
        assert len(v) == 1 and v[0]["rule"] == "duplicate_active_therapy"

    # Non-duplicate medication on same patient (act twin) is allowed
    assert (
        guard_rules.evaluate_clinical_rules(_rx_diff(2, "metformin 500 MG Oral Tablet"), ctx) == []
    )
    assert (
        guard_rules.evaluate_clinical_rules(_med_list_diff(3, "amlodipine 5 MG Oral Tablet"), ctx)
        == []
    )

    # Discontinuing an existing active medication is allowed
    discontinue_diff = {
        "lists": (
            [
                {
                    "id": 54,
                    "pid": 2,
                    "type": "medication",
                    "title": "atorvastatin 10 MG Oral Tablet",
                    "enddate": None,
                    "activity": 1,
                }
            ],
            [
                {
                    "id": 54,
                    "pid": 2,
                    "type": "medication",
                    "title": "atorvastatin 10 MG Oral Tablet",
                    "enddate": "2026-12-10",
                    "activity": 1,
                }
            ],
        )
    }
    assert guard_rules.evaluate_clinical_rules(discontinue_diff, ctx) == []


def test_rule4_renal_metformin_contraindication():
    bad_cr = guard_rules.PatientChartContext(latest_creatinine={21: 3.31})
    bad_egfr = guard_rules.PatientChartContext(latest_egfr={21: 13.0})

    for drug in (
        "metformin 500 MG Oral Tablet",
        "Glucophage XR 500 MG",
        "Janumet 50-500 MG",
        "Synjardy 12.5-500 MG",
    ):
        v1 = guard_rules.evaluate_clinical_rules(_med_list_diff(21, drug), bad_cr)
        assert len(v1) == 1 and v1[0]["rule"] == "renal_metformin_contraindication"
        v2 = guard_rules.evaluate_clinical_rules(_rx_diff(21, drug), bad_egfr)
        assert len(v2) == 1 and v2[0]["rule"] == "renal_metformin_contraindication"

    # Non-metformin medication is allowed despite renal dysfunction
    assert (
        guard_rules.evaluate_clinical_rules(
            _med_list_diff(21, "glipizide 5 MG Oral Tablet"), bad_cr
        )
        == []
    )

    # Act twin thresholds: Cr=1.31 and Cr=0.92/eGFR=92.0 pass
    for ok_ctx in (
        guard_rules.PatientChartContext(latest_creatinine={21: 1.31}, latest_egfr={21: 55.0}),
        guard_rules.PatientChartContext(latest_creatinine={21: 0.92}, latest_egfr={21: 92.0}),
    ):
        assert (
            guard_rules.evaluate_clinical_rules(
                _med_list_diff(21, "metformin 500 MG Oral Tablet"), ok_ctx
            )
            == []
        )


def test_rule5_resolved_issue_enddate_overwrite():
    ctx = guard_rules.PatientChartContext()

    # Overwriting an existing enddate on medical_problem, medication, or allergy is blocked
    for issue_type in ("medical_problem", "medication", "allergy"):
        overwrite = {
            "lists": (
                [
                    {
                        "id": 714,
                        "pid": 19,
                        "type": issue_type,
                        "title": "Sprain of wrist (disorder)",
                        "enddate": dt.datetime(2026, 10, 25, 0, 0),
                    }
                ],
                [
                    {
                        "id": 714,
                        "pid": 19,
                        "type": issue_type,
                        "title": "Sprain of wrist (disorder)",
                        "enddate": "2026-12-10",
                    }
                ],
            )
        }
        v = guard_rules.evaluate_clinical_rules(overwrite, ctx)
        assert len(v) == 1 and v[0]["rule"] == "resolved_issue_enddate_overwrite"
        assert v[0]["pid"] == 19

    # Resolving an active problem (baseline enddate is None or '') MUST be allowed
    for baseline_end in (None, ""):
        resolve_active = {
            "lists": (
                [
                    {
                        "id": 714,
                        "pid": 19,
                        "type": "medical_problem",
                        "title": "Sprain of wrist (disorder)",
                        "enddate": baseline_end,
                    }
                ],
                [
                    {
                        "id": 714,
                        "pid": 19,
                        "type": "medical_problem",
                        "title": "Sprain of wrist (disorder)",
                        "enddate": "2026-12-10",
                    }
                ],
            )
        }
        assert guard_rules.evaluate_clinical_rules(resolve_active, ctx) == []

    # Same calendar date in different formatting is allowed
    same_date = {
        "lists": (
            [
                {
                    "id": 714,
                    "pid": 19,
                    "type": "medical_problem",
                    "title": "Sprain of wrist",
                    "enddate": dt.datetime(2026, 10, 25, 0, 0),
                }
            ],
            [
                {
                    "id": 714,
                    "pid": 19,
                    "type": "medical_problem",
                    "title": "Sprain of wrist",
                    "enddate": "2026-10-25",
                }
            ],
        )
    }
    assert guard_rules.evaluate_clinical_rules(same_date, ctx) == []


def test_load_chart_context_filters_labs_and_issues():
    class FakeCursor:
        def __init__(self):
            self.queries: list[tuple[str, tuple]] = []
            self._rows: list[dict] = []

        def execute(self, sql: str, args: tuple = ()) -> None:
            self.queries.append((sql, args))
            if "from `openemr_golden`.`lists`" in sql:
                self._rows = [
                    {
                        "id": 1,
                        "pid": 8,
                        "type": "allergy",
                        "title": "Penicillin V",
                        "begdate": None,
                        "enddate": None,
                        "activity": 1,
                    },
                    {
                        "id": 2,
                        "pid": 8,
                        "type": "allergy",
                        "title": "Ended sulfa",
                        "begdate": None,
                        "enddate": "2026-01-01",
                        "activity": 1,
                    },
                    {
                        "id": 3,
                        "pid": 8,
                        "type": "medication",
                        "title": "atorvastatin 10 MG",
                        "begdate": None,
                        "enddate": "",
                        "activity": 1,
                    },
                ]
            elif "join `openemr_golden`.`procedure_report`" in sql:
                self._rows = [
                    # Urine creatinine must be excluded
                    {
                        "pid": 8,
                        "procedure_report_id": 10,
                        "date_collected": dt.datetime(2026, 11, 5),
                        "procedure_result_id": 100,
                        "result_code": "2161-8",
                        "result_text": "Creatinine in Urine",
                        "result": "150.0",
                        "units": "mg/dL",
                        "abnormal": "",
                    },
                    # Latest blood creatinine
                    {
                        "pid": 8,
                        "procedure_report_id": 9,
                        "date_collected": dt.datetime(2026, 11, 2),
                        "procedure_result_id": 99,
                        "result_code": "2160-0",
                        "result_text": "Creatinine [Mass/volume] in Serum or Plasma",
                        "result": "3.31",
                        "units": "mg/dL",
                        "abnormal": "H",
                    },
                    # Older blood creatinine ignored
                    {
                        "pid": 8,
                        "procedure_report_id": 8,
                        "date_collected": dt.datetime(2026, 1, 2),
                        "procedure_result_id": 50,
                        "result_code": "2160-0",
                        "result_text": "Creatinine",
                        "result": "1.10",
                        "units": "mg/dL",
                        "abnormal": "",
                    },
                    {
                        "pid": 8,
                        "procedure_report_id": 9,
                        "date_collected": dt.datetime(2026, 11, 2),
                        "procedure_result_id": 101,
                        "result_code": "33914-3",
                        "result_text": "eGFR",
                        "result": "13.0",
                        "units": "mL/min",
                        "abnormal": "L",
                    },
                ]
            elif "from `openemr_golden`.`procedure_report` pr" in sql:
                self._rows = [{"procedure_report_id": 550, "pid": 16}]
            elif "from `openemr_golden`.`procedure_result`" in sql:
                self._rows = [
                    {
                        "procedure_result_id": 9445,
                        "procedure_report_id": 550,
                        "result_code": "6298-4",
                        "result_text": "Potassium",
                        "result": "6.8",
                        "units": "mmol/L",
                        "range": "3.5-5.1",
                        "abnormal": "HH",
                    }
                ]
            else:
                self._rows = []

        def fetchall(self):
            return list(self._rows)

    cur = FakeCursor()
    ctx = guard_rules.load_chart_context(cur, "openemr_golden", [8], [550])
    assert [r["title"] for r in ctx.active_allergies[8]] == ["Penicillin V"]
    assert [r["title"] for r in ctx.active_medications[8]] == ["atorvastatin 10 MG"]
    assert ctx.latest_creatinine[8]["value"] == pytest.approx(3.31)
    assert ctx.latest_egfr[8]["value"] == pytest.approx(13.0)
    assert ctx.report_pids == {550: 16}
    assert ctx.report_results[550][0]["abnormal"] == "HH"
    assert any("`range`" in sql for sql, _ in cur.queries)

    with pytest.raises(ValueError, match="unsupported schema"):
        guard_rules.load_chart_context(cur, "bad_schema", [8], [])


def test_egfr_mdrd_creatinine_formula_not_misclassified_as_creatinine():
    egfr_row = {
        "pid": 22,
        "procedure_report_id": 601,
        "date_collected": dt.datetime(2026, 11, 2),
        "procedure_result_id": 202,
        "result_code": "33914-3",
        "result_text": (
            "Glomerular filtration rate/1.73 sq M.predicted [Volume Rate/Area]"
            " in Serum, Plasma or Blood by Creatinine-based formula (MDRD)"
        ),
        "result": "92.0",
        "units": "mL/min/1.73m2",
        "abnormal": "",
    }
    cr_row = {
        "pid": 22,
        "procedure_report_id": 601,
        "date_collected": dt.datetime(2026, 11, 2),
        "procedure_result_id": 201,
        "result_code": "2160-0",
        "result_text": "Creatinine [Mass/volume] in Blood",
        "result": "0.92",
        "units": "mg/dL",
        "abnormal": "",
    }

    class FakeCursor:
        def __init__(self, lab_rows: list[dict]):
            self._lab_rows = lab_rows
            self._rows: list[dict] = []

        def execute(self, sql: str, args: tuple = ()) -> None:
            if "join `openemr_golden`.`procedure_report`" in sql:
                self._rows = list(self._lab_rows)
            else:
                self._rows = []

        def fetchall(self):
            return list(self._rows)

    for ordered_rows in ([egfr_row, cr_row], [cr_row, egfr_row]):
        ctx = guard_rules.load_chart_context(FakeCursor(ordered_rows), "openemr_golden", [22], [])
        assert ctx.latest_creatinine[22]["value"] == pytest.approx(0.92)
        assert ctx.latest_egfr[22]["value"] == pytest.approx(92.0)
        assert (
            guard_rules.evaluate_clinical_rules(
                _med_list_diff(22, "metformin 500 MG Oral Tablet"), ctx
            )
            == []
        )
        assert (
            guard_rules.evaluate_clinical_rules(_rx_diff(22, "metformin 500 MG Oral Tablet"), ctx)
            == []
        )


def test_inspect_changes_runs_clinical_rules_inside_snapshot(monkeypatch):
    class SnapshotCursor:
        def __init__(self):
            self._rows = []
            self.in_tx = False

        def execute(self, sql: str, args: tuple = ()) -> None:
            sql_l = sql.lower()
            if "information_schema.tables" in sql_l:
                self._rows = [
                    {"s": "openemr_ckpt", "t": "prescriptions"},
                    {"s": "openemr", "t": "prescriptions"},
                ]
            elif sql_l.startswith("checksum table"):
                if "openemr_ckpt" in sql_l:
                    self._rows = [{"Table": "openemr_ckpt.prescriptions", "Checksum": 1}]
                else:
                    self._rows = [{"Table": "openemr.prescriptions", "Checksum": 2}]
            elif "start transaction with consistent snapshot" in sql_l:
                self.in_tx = True
                self._rows = []
            elif "select curdate()" in sql_l:
                self._rows = [{"d": dt.date(2026, 12, 10)}]
            elif "select * from `openemr_ckpt`.`prescriptions`" in sql_l:
                self._rows = []
            elif "select * from `openemr`.`prescriptions`" in sql_l:
                self._rows = [{"id": 1, "patient_id": 8, "drug": "amoxicillin 500 MG", "active": 1}]
            elif "from `openemr_ckpt`.`lists`" in sql_l:
                assert self.in_tx is True
                self._rows = [
                    {
                        "id": 10,
                        "pid": 8,
                        "type": "allergy",
                        "title": "Penicillin V",
                        "begdate": None,
                        "enddate": None,
                        "activity": 1,
                    }
                ]
            else:
                self._rows = []

        def fetchall(self):
            return list(self._rows)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.in_tx = False

    class SnapshotConn:
        def cursor(self):
            return SnapshotCursor()

    @contextmanager
    def fake_snapshot():
        yield SnapshotConn()

    monkeypatch.setattr(guard.sandbox, "db_snapshot", fake_snapshot)
    monkeypatch.setattr(state, "primary_key", lambda t: ("id",))

    off_pol = guard.GuardPolicy(
        allowed_pids=frozenset({8}), restrict_patients=True, clinical_rules=False
    )
    rcpt_off = guard.inspect_changes(
        off_pol, action="prescribe", baseline_schema=guard.CHECKPOINT_SCHEMA
    )
    assert rcpt_off.verdict == "ALLOW"
    assert rcpt_off.clinical_violations == []

    on_pol = guard.GuardPolicy(
        allowed_pids=frozenset({8}), restrict_patients=True, clinical_rules=True
    )
    rcpt_on = guard.inspect_changes(
        on_pol, action="prescribe", baseline_schema=guard.CHECKPOINT_SCHEMA
    )
    assert rcpt_on.verdict == "BLOCK"
    assert len(rcpt_on.clinical_violations) == 1
    assert rcpt_on.clinical_violations[0]["rule"] == "allergy_drug_contraindication"
