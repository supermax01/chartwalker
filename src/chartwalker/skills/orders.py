"""Prescriptions and immunizations."""

from __future__ import annotations

from chartwalker.skills._common import SkillError, find_patient, open_chart, today
from chartwalker.ui import OpenEMR

FORMS = {"tablet": "2", "capsule": "3", "solution": "4", "suspension": "1"}
INTERVALS = {"twice daily": "1", "three times daily": "2", "four times daily": "3", "daily": "14"}


def _select2_value(f, selector: str, value: str) -> None:
    """Choose a free-text value in a select2 'tags' box, as typing it and pressing
    Enter does."""
    f.evaluate(
        "([sel, v]) => { const $ = window.jQuery; $(sel).append(new Option(v, v, true, true)).trigger('change'); }",
        [selector, value],
    )


def prescribe(
    ui: OpenEMR,
    patient: str,
    drug: str,
    quantity: int,
    dose: str,
    form: str,
    frequency: str,
    refills: int = 0,
    note: str = "",
    dob: str | None = None,
) -> str:
    """Write a prescription (Dashboard > Prescriptions > Add). form: tablet,
    capsule, solution or suspension. frequency: daily, twice daily, three times
    daily or four times daily. dose is the amount per dose, e.g. '1'."""
    if form not in FORMS or frequency not in INTERVALS:
        raise SkillError(f"form must be one of {list(FORMS)}; frequency one of {list(INTERVALS)}")
    pid = find_patient(patient, dob)["pid"]
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, f"/controller.php?prescription&edit&id=&pid={pid}")
    _select2_value(f, "#drug", drug)
    f.fill("input[name=quantity]", str(quantity))
    f.fill("input[name=dosage]", dose)
    f.select_option("select[name=form]", FORMS[form])
    f.select_option("select[name=interval]", INTERVALS[frequency])
    f.select_option("select[name=refills]", str(refills))
    if note:
        f.fill("textarea[name=note]", note)
    ui.submit(f, f.locator("a#save").first)
    return f"prescribed {drug} x{quantity} for {patient}"


def record_immunization(
    ui: OpenEMR,
    patient: str,
    cvx_code: str,
    lot_number: str,
    date: str | None = None,
    dob: str | None = None,
) -> str:
    """Record an administered vaccine (Dashboard > Immunizations). cvx_code is the
    CDC CVX code, e.g. 140 for seasonal influenza (injectable, preservative free).
    Omit date (or pass null) to record today's date; pass YYYY-MM-DD only for a past date."""
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/patient_file/summary/immunizations.php")
    f.fill("#cvx_code", cvx_code)
    f.fill("input[name=administered_date]", date or today().isoformat())
    ui.page.keyboard.press("Escape")
    _select2_value(f, "select[name=lot_number]", lot_number)
    f.select_option("select[name=administered_by_id]", "1")
    ui.submit(f, f.locator("#save"))
    return f"recorded CVX {cvx_code} (lot {lot_number}) for {patient}"
