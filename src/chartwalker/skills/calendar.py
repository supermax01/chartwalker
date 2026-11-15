"""Scheduling: book, cancel and reschedule appointments; list a patient's appointments.

The appointment editor (interface/main/calendar/add_edit_event.php) is a modal;
skills open it with the dashboard's own functions, newEvt() and oldEvt(date, eid),
so its save script can close the modal as designed.
"""

from __future__ import annotations

from chartwalker import sandbox
from chartwalker.skills._common import SkillError, find_patient, open_chart
from chartwalker.ui import OpenEMR

CATEGORIES = {"office visit": "5", "established patient": "9", "new patient": "10"}
STATUSES = {"none": "-", "canceled": "x", "no show": "?", "arrived": "@", "chart pulled": "+"}


def _provider_id(provider: str) -> str:
    """'Lindqvist', 'Maya Lindqvist' or 'Dr. Lindqvist' -> users.id."""
    last = provider.replace("Dr.", "").strip().split()[-1]
    rows = sandbox.query(
        "select id from users where lname = %s and calendar = 1 and active = 1", (last,)
    )
    if len(rows) != 1:
        raise SkillError(f"no single calendar provider named {provider!r}")
    return str(rows[0]["id"])


def _find_appointment(pid: int, date: str) -> dict:
    rows = sandbox.query(
        "select pc_eid, pc_eventDate, pc_startTime from openemr_postcalendar_events"
        " where pc_pid = %s and pc_eventDate = %s",
        (str(pid), date),
    )
    if len(rows) != 1:
        raise SkillError(f"{len(rows)} appointments on {date}")
    return rows[0]


def _fill_time(f, time_hhmm: str) -> None:
    hour, minute = time_hhmm.split(":")
    f.fill("input[name=form_hour]", str(int(hour)))
    f.fill("input[name=form_minute]", minute)
    ampm = f.locator("select[name=form_ampm]")
    if ampm.count():
        ampm.select_option("2" if int(hour) >= 12 else "1")


def _save(ui: OpenEMR, f) -> None:
    ui.page.keyboard.press("Escape")
    ui.submit(f, f.locator("#form_save"))


def book_appointment(
    ui: OpenEMR,
    patient: str,
    provider: str,
    date: str,
    time: str,
    duration_minutes: int = 15,
    category: str = "Office Visit",
    dob: str | None = None,
) -> str:
    """Book an appointment. date YYYY-MM-DD, time HH:MM (24-hour); provider by
    name, e.g. 'Dr. Lindqvist'; category Office Visit, Established Patient or
    New Patient."""
    find_patient(patient, dob)
    cat = CATEGORIES.get(category.lower())
    if cat is None:
        raise SkillError(f"category must be one of {', '.join(CATEGORIES)}")
    chart = open_chart(ui, patient, dob)
    chart.evaluate("() => newEvt()")
    f = ui.frame("add_edit_event.php?patientid=")
    f.wait_for_load_state()
    f.select_option("select[name=form_category]", cat)
    f.select_option("select[name=form_provider]", _provider_id(provider))
    f.fill("input[name=form_date]", date)
    _fill_time(f, time)
    f.fill("input[name=form_duration]", str(duration_minutes))
    _save(ui, f)
    return f"booked {category} for {patient} with {provider} on {date} at {time}"


def _open_existing(ui: OpenEMR, patient: str, date: str, dob: str | None):
    p = find_patient(patient, dob)
    appt = _find_appointment(p["pid"], date)
    chart = open_chart(ui, patient, dob)
    chart.evaluate("([d, eid]) => oldEvt(d, eid)", [date.replace("-", ""), appt["pc_eid"]])
    f = ui.frame(f"eid={appt['pc_eid']}")
    f.wait_for_load_state()
    return f


def cancel_appointment(ui: OpenEMR, patient: str, date: str, dob: str | None = None) -> str:
    """Mark the patient's appointment on `date` (YYYY-MM-DD) as canceled. The
    appointment stays on the calendar with status 'x Canceled'."""
    f = _open_existing(ui, patient, date, dob)
    f.select_option("select[name=form_apptstatus]", STATUSES["canceled"])
    _save(ui, f)
    return f"canceled {patient}'s appointment on {date}"


def reschedule_appointment(
    ui: OpenEMR, patient: str, date: str, new_date: str, new_time: str, dob: str | None = None
) -> str:
    """Move the patient's appointment on `date` to `new_date` at `new_time` (HH:MM)."""
    f = _open_existing(ui, patient, date, dob)
    f.fill("input[name=form_date]", new_date)
    _fill_time(f, new_time)
    _save(ui, f)
    return f"moved {patient}'s appointment from {date} to {new_date} {new_time}"


def list_appointments(ui: OpenEMR, patient: str, dob: str | None = None) -> str:
    """The patient's upcoming appointments as shown on the dashboard."""
    chart = open_chart(ui, patient, dob)
    card = chart.locator(".card").filter(has_text="Appointments").first
    lines = [ln.strip() for ln in card.inner_text().splitlines() if ln.strip()]
    return "\n".join(lines[1:]) if len(lines) > 1 else "no appointments"
