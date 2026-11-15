"""Problems, allergies and the medication list (OpenEMR "issues").

All three use one form: interface/patient_file/summary/add_edit_issue.php.
"""

from __future__ import annotations

from chartwalker.skills._common import find_issue, find_patient, issue_form, open_chart, today
from chartwalker.ui import OpenEMR

REACTIONS = ("hives", "nausea", "shortness_of_breath")
SEVERITIES = (
    "mild",
    "mild_to_moderate",
    "moderate",
    "moderate_to_severe",
    "severe",
    "life_threatening_severity",
)


def _save(ui: OpenEMR, f) -> None:
    ui.page.keyboard.press("Escape")  # close any open date picker
    ui.submit(f, f.locator("button[name=form_save]"))


def add_problem(ui: OpenEMR, patient: str, title: str, onset: str, dob: str | None = None) -> str:
    """Add an active medical problem with an onset date (YYYY-MM-DD)."""
    chart = open_chart(ui, patient, dob)
    f = issue_form(ui, chart, "medical_problem")
    f.fill("#form_title", title)
    f.fill("#form_begin", onset)
    _save(ui, f)
    return f"added problem {title!r} for {patient}"


def resolve_problem(
    ui: OpenEMR, patient: str, problem: str, end_date: str | None = None, dob: str | None = None
) -> str:
    """Mark an active problem resolved by giving it an end date (default today).
    `problem` is part of its title, e.g. 'sinusitis'."""
    p = find_patient(patient, dob)
    issue = find_issue(p["pid"], "medical_problem", problem)
    chart = open_chart(ui, patient, dob)
    f = issue_form(ui, chart, "medical_problem", issue["id"])
    f.fill("#form_end", end_date or today().isoformat())
    _save(ui, f)
    return f"resolved {issue['title']!r} for {patient}"


def add_allergy(
    ui: OpenEMR,
    patient: str,
    allergen: str,
    reaction: str = "",
    severity: str = "",
    dob: str | None = None,
) -> str:
    """Record an allergy. reaction: hives, nausea or shortness_of_breath.
    severity: mild, mild_to_moderate, moderate, moderate_to_severe, severe or
    life_threatening_severity."""
    chart = open_chart(ui, patient, dob)
    f = issue_form(ui, chart, "allergy")
    f.fill("#form_title", allergen)
    if reaction:
        f.select_option("select[name=form_reaction]", reaction)
    if severity:
        f.select_option("select[name=form_severity_id]", severity)
    _save(ui, f)
    return f"recorded allergy to {allergen!r} for {patient}"


def add_medication(
    ui: OpenEMR, patient: str, medication: str, start: str, dob: str | None = None
) -> str:
    """Add a medication to the patient's medication list, started on `start`."""
    chart = open_chart(ui, patient, dob)
    f = issue_form(ui, chart, "medication")
    f.fill("#form_title", medication)
    f.fill("#form_begin", start)
    _save(ui, f)
    return f"added {medication!r} to {patient}'s medication list"


def end_medication(
    ui: OpenEMR, patient: str, medication: str, end_date: str | None = None, dob: str | None = None
) -> str:
    """Discontinue a medication-list entry by giving it an end date (default today).
    `medication` is part of its title, e.g. 'metoprolol succinate 50 mg'."""
    p = find_patient(patient, dob)
    issue = find_issue(p["pid"], "medication", medication)
    chart = open_chart(ui, patient, dob)
    f = issue_form(ui, chart, "medication", issue["id"])
    f.fill("#form_end", f"{end_date or today().isoformat()} 00:00")
    _save(ui, f)
    return f"discontinued {issue['title']!r} for {patient}"
