"""Results, encounters, notes, immunizations, and read-only chart lookups."""

from __future__ import annotations

from chartwalker.skills._common import (
    SkillError,
    find_patient,
    latest_encounter,
    open_chart,
    open_encounter,
    today,
)
from chartwalker.ui import OpenEMR

OFFICE_VISIT = "5"  # openemr_postcalendar_categories.pc_catid

# -- results --------------------------------------------------------------------------


def read_lab_results(ui: OpenEMR, patient: str, test: str, dob: str | None = None) -> str:
    """Lab results whose name contains `test` (e.g. 'LDL', 'Hemoglobin'), newest
    first, from Lab Overview: one 'YYYY-MM-DD value units' line each."""
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/patient_file/summary/labdata.php")
    f.locator("input[onclick^=checkAll]").check()
    f.locator("input[name=mode][value=list]").check()
    ui.submit(f, f.locator("button[name=submit]"))
    rows = []
    for row in f.locator("tr").filter(has_text=test).all():
        cells = [c.strip() for c in row.locator("td").all_inner_texts()]
        if len(cells) >= 5 and cells[1]:
            # columns: Name | Result | Range | Units | Date | Review | Enc
            rows.append((cells[4][:10], cells[1], cells[3], cells[0]))
    if not rows:
        return f"no results matching {test!r}"
    rows.sort(reverse=True)
    return "\n".join(f"{d} {v} {u} ({name})" for d, v, u, name in rows[:10])


def sign_pending_results(ui: OpenEMR, patient: str, dob: str | None = None) -> str:
    """Review and sign all of the patient's results that are pending review."""
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/orders/orders_results.php?review=1")
    button = f.locator("button[name=form_submit]")
    if not button.count():
        raise SkillError(f"{patient} has no results pending review")
    ui.submit(f, button.first)
    return f"signed pending results for {patient}"


# -- encounters ---------------------------------------------------------------------


def create_encounter(ui: OpenEMR, patient: str, reason: str, dob: str | None = None) -> str:
    """Create an Office Visit encounter dated now; it becomes the open encounter."""
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/forms/newpatient/new.php")
    f.select_option("select[name=pc_catid]", OFFICE_VISIT)
    f.fill("textarea[name=reason]", reason)
    ui.submit(f, f.locator("#saveEncounter"))
    enc = latest_encounter(find_patient(patient, dob)["pid"])
    return f"created encounter {enc} for {patient}"


def _todays_encounter(ui: OpenEMR, patient: str, dob: str | None):
    p = find_patient(patient, dob)
    enc = latest_encounter(p["pid"])
    rows = []
    if enc:
        from chartwalker import sandbox

        rows = sandbox.query("select date(date) d from form_encounter where encounter = %s", (enc,))
    if not rows or rows[0]["d"] != today():
        raise SkillError(f"{patient} has no encounter today; create one first")
    chart = open_chart(ui, patient, dob)
    return open_encounter(ui, chart, enc)


def record_vitals(
    ui: OpenEMR,
    patient: str,
    bp_systolic: int,
    bp_diastolic: int,
    pulse: int,
    dob: str | None = None,
) -> str:
    """Record blood pressure and pulse in today's encounter (create one first)."""
    f = _todays_encounter(ui, patient, dob)
    f = ui.goto(f, "/interface/patient_file/encounter/load_form.php?formname=vitals")
    f.fill("input[name=bps]", str(bp_systolic))
    f.fill("input[name=bpd]", str(bp_diastolic))
    f.fill("input[name=pulse]", str(pulse))
    ui.submit(f, f.get_by_role("button", name="Save").first)
    return f"recorded BP {bp_systolic}/{bp_diastolic}, pulse {pulse} for {patient}"


def add_soap_note(
    ui: OpenEMR,
    patient: str,
    subjective: str,
    objective: str,
    assessment: str,
    plan: str,
    dob: str | None = None,
) -> str:
    """Write a SOAP note in today's encounter (create one first)."""
    f = _todays_encounter(ui, patient, dob)
    f = ui.goto(f, "/interface/patient_file/encounter/load_form.php?formname=soap")
    f.fill("textarea[name=subjective]", subjective)
    f.fill("textarea[name=objective]", objective)
    f.fill("textarea[name=assessment]", assessment)
    f.fill("textarea[name=plan]", plan)
    ui.submit(
        f, f.locator("button[type=submit], input[type=submit], button:has-text('Save')").first
    )
    return f"saved SOAP note for {patient}"


# -- read-only lookups --------------------------------------------------------------


def _card_text(ui: OpenEMR, patient: str, dob: str | None, title: str) -> str:
    chart = open_chart(ui, patient, dob)
    card = chart.locator(".card").filter(has_text=title).first
    text = card.inner_text().strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[1:]) if len(lines) > 1 else "Nothing Recorded"


def list_allergies(ui: OpenEMR, patient: str, dob: str | None = None) -> str:
    """The patient's allergies as shown on the dashboard."""
    return _card_text(ui, patient, dob, "Allergies")


def list_medications(ui: OpenEMR, patient: str, dob: str | None = None) -> str:
    """The patient's active medication list as shown on the dashboard."""
    return _card_text(ui, patient, dob, "Medications")


def list_problems(ui: OpenEMR, patient: str, dob: str | None = None) -> str:
    """The patient's medical problems as shown on the dashboard."""
    return _card_text(ui, patient, dob, "Medical Problems")


def list_immunizations(ui: OpenEMR, patient: str, dob: str | None = None) -> str:
    """The patient's immunization history (newest first), from Dashboard > Immunizations:
    one 'YYYY-MM-DD vaccine' line per dose."""
    import re

    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/patient_file/summary/immunizations.php")
    rows = []
    for row in f.locator("table tr").all():
        text = " ".join(c.strip() for c in row.locator("td").all_inner_texts() if c.strip())
        m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
        vaccine = text[: m.start()].strip() if m else ""
        if m and vaccine:  # detail rows start with the date; vaccine rows with its name
            rows.append((m.group(1), vaccine[:80]))
    rows = sorted(set(rows), reverse=True)
    return "\n".join(f"{d} {v}" for d, v in rows) if rows else "no immunizations"


def list_visits(ui: OpenEMR, patient: str, dob: str | None = None) -> str:
    """The patient's visit history (most recent first), from Visit History."""
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/patient_file/history/encounters.php")
    rows = []
    for row in f.locator("table tr").all()[1:16]:
        cells = [c.strip() for c in row.locator("td").all_inner_texts()]
        if cells and cells[0][:4].isdigit():
            rows.append(" | ".join(c for c in cells[:3] if c))
    return "\n".join(rows) if rows else "no visits"
