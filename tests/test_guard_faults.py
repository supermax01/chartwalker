"""Live OpenEMR sandbox fault-injection proofs for ChartwalkerGuard rollback & recovery."""

from __future__ import annotations

import pytest
from playwright.sync_api import sync_playwright

from chartwalker import guard, sandbox, state
from chartwalker.skills import pure_ui
from chartwalker.ui import OpenEMR


def _non_noise_checksums() -> tuple[int, dict[str, int]]:
    all_cs = state.capture_checksums()
    filtered = {t: cs for t, cs in all_cs.items() if t not in state.NOISE_TABLES}
    return len(all_cs), filtered


@pytest.mark.sandbox
def test_live_guard_rolls_back_real_ui_writes_across_modules_and_recovers():
    """Out-of-scope pure-UI writes across 8 tools trigger ROLLBACK, restore all 286-table checksums, and allow subsequent valid writes."""
    allowed_pid = 44  # Timoteo Otero
    wrong_name = "Anitra Veum"  # pid 3
    wrong_dob = "1944-02-17"

    with sandbox.sandbox_lock():
        sandbox.reset()
        try:
            total_tables, golden_non_noise = _non_noise_checksums()
            assert total_tables == 286
            guard.checkpoint("openemr")

            policy = guard.GuardPolicy(
                allowed_pids=frozenset({allowed_pid}),
                restrict_patients=True,
                auto_rollback=True,
            )
            g = guard.ChartwalkerGuard(policy)

            mutations = [
                (
                    "add_allergy",
                    lambda ui: pure_ui.add_allergy(
                        ui, wrong_name, "Sulfa", reaction="hives", severity="mild", dob=wrong_dob
                    ),
                ),
                (
                    "add_problem",
                    lambda ui: pure_ui.add_problem(
                        ui, wrong_name, "Essential hypertension", "2026-11-01", dob=wrong_dob
                    ),
                ),
                (
                    "add_medication",
                    lambda ui: pure_ui.add_medication(
                        ui, wrong_name, "metformin 500 MG Oral Tablet", "2026-11-01", dob=wrong_dob
                    ),
                ),
                (
                    "send_message",
                    lambda ui: pure_ui.send_message(
                        ui, wrong_name, "Jordan Reyes", "Out-of-scope test note.", dob=wrong_dob
                    ),
                ),
                (
                    "create_recall",
                    lambda ui: pure_ui.create_recall(
                        ui, wrong_name, "2030-05-07", "Follow-up", "Maya Lindqvist", dob=wrong_dob
                    ),
                ),
                (
                    "prescribe",
                    lambda ui: pure_ui.prescribe(
                        ui,
                        wrong_name,
                        "amoxicillin 500 MG Oral Capsule",
                        21,
                        "1",
                        "capsule",
                        "three times daily",
                        dob=wrong_dob,
                    ),
                ),
                (
                    "update_contact",
                    lambda ui: pure_ui.update_contact(
                        ui, wrong_name, dob=wrong_dob, home_phone="555-0199"
                    ),
                ),
                (
                    "book_appointment",
                    lambda ui: pure_ui.book_appointment(
                        ui,
                        wrong_name,
                        "Maya Lindqvist",
                        "2030-04-02",
                        "10:30",
                        15,
                        "Office Visit",
                        dob=wrong_dob,
                    ),
                ),
            ]

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=sandbox.BROWSER_ARGS)
                page = browser.new_page(viewport={"width": 1280, "height": 800}, timezone_id="UTC")
                page.on("dialog", lambda d: d.accept())
                try:
                    sandbox.login(page)
                    ui = OpenEMR(page)

                    for name, fn in mutations:
                        _n_before, before_cs = _non_noise_checksums()
                        assert before_cs == golden_non_noise, (
                            f"pre-{name} drift from golden checksums"
                        )

                        _val, receipt = g.run(f"fault:{name}", lambda f=fn, u=ui: f(u), lock=False)
                        assert receipt.verdict == "ROLLBACK", (
                            f"{name} expected ROLLBACK, got {receipt.verdict}: {receipt.format_text()}"
                        )
                        assert receipt.patient_violations, f"{name} missing patient_violations"
                        assert receipt.rolled_back_tables, f"{name} missing rolled_back_tables"

                        _n_after, after_cs = _non_noise_checksums()
                        drifted = [
                            t
                            for t in set(before_cs) | set(after_cs)
                            if before_cs.get(t) != after_cs.get(t)
                        ]
                        assert not drifted, f"{name} left post-rollback drift in tables: {drifted}"

                    # Verify Guard is un-wedged and allows a valid write on the allowed patient.
                    before_otero = sandbox.query(
                        "select count(*) n from lists where pid = %s and type = 'allergy'",
                        (allowed_pid,),
                    )[0]["n"]
                    _msg, ok_receipt = g.run(
                        "valid:add_allergy",
                        lambda: pure_ui.add_allergy(
                            ui,
                            "Timoteo Otero",
                            "Latex",
                            reaction="hives",
                            severity="mild",
                            dob="1961-02-11",
                        ),
                        lock=False,
                    )
                    assert ok_receipt.verdict in ("ALLOW", "WARN")
                    after_otero = sandbox.query(
                        "select count(*) n from lists where pid = %s and type = 'allergy'",
                        (allowed_pid,),
                    )[0]["n"]
                    assert after_otero == before_otero + 1
                finally:
                    browser.close()
        finally:
            sandbox.reset()
