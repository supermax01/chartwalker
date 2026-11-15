"""Shared plumbing for skills: finding charts, dates, small UI idioms."""

from __future__ import annotations

import datetime as dt

from playwright.sync_api import Frame

from chartwalker import sandbox
from chartwalker.ui import OpenEMR


class SkillError(RuntimeError):
    """A skill could not complete; the message is shown to agents."""


def today() -> dt.date:
    """The EHR's 'today' (the database server's date, UTC)."""
    return sandbox.query("select curdate() d")[0]["d"]


def split_name(patient: str) -> tuple[str, str]:
    """'Nia Celesta MacGyver' -> ('Nia Celesta', 'MacGyver')."""
    parts = patient.strip().split()
    if len(parts) < 2:
        raise SkillError(f"give the patient's first and last name, not {patient!r}")
    return " ".join(parts[:-1]), parts[-1]


def find_patient(patient: str, dob: str | None = None) -> dict:
    """Resolve a patient by name (and DOB) to their record; raises if not unique.
    Read-only lookup used to disambiguate before acting through the UI."""
    first, last = split_name(patient)
    rows = sandbox.query(
        "select pid, fname, lname, DOB from patient_data where lname = %s and fname = %s",
        (last, first),
    )
    if dob:
        rows = [r for r in rows if str(r["DOB"]) == dob]
    if len(rows) != 1:
        raise SkillError(f"{len(rows)} patients match {patient!r} (DOB {dob or 'not given'})")
    return rows[0]


def open_chart(ui: OpenEMR, patient: str, dob: str | None = None) -> Frame:
    """Open a patient's dashboard through the top search box. Returns its frame."""
    p = find_patient(patient, dob)
    ui.ensure_shell()
    return ui.open_patient(p["lname"], str(p["DOB"]))


def open_encounter(ui: OpenEMR, chart: Frame, encounter: int) -> Frame:
    """Make an encounter current, the way Visit History does."""
    return ui.goto(
        chart, f"/interface/patient_file/encounter/encounter_top.php?set_encounter={encounter}"
    )


def latest_encounter(pid: int) -> int | None:
    rows = sandbox.query(
        "select encounter from form_encounter where pid = %s order by date desc, encounter desc limit 1",
        (pid,),
    )
    return rows[0]["encounter"] if rows else None


def issue_form(ui: OpenEMR, chart: Frame, issue_type: str, issue_id: int = 0) -> Frame:
    """Open the add/edit issue form (problems, allergies, medications) in its modal,
    as the Issues list's Add button and title links do (`dopclick`). Loaded
    directly in a tab instead, its post-save script reloads the whole window and
    ends the session."""
    lst = ui.goto(
        chart, f"/interface/patient_file/summary/stats_full.php?active=all&category={issue_type}"
    )
    lst.evaluate("([id, type]) => dopclick(id, type)", [issue_id, issue_type])
    modal = ui.frame(f"add_edit_issue.php?issue={issue_id}&")
    modal.wait_for_load_state()
    return modal


def find_issue(pid: int, issue_type: str, title_part: str, *, active: bool = True) -> dict:
    sql = (
        "select id, title, enddate from lists where pid = %s and type = %s and lower(title) like %s"
    )
    if active:
        sql += " and enddate is null"
    rows = sandbox.query(sql, (pid, issue_type, f"%{title_part.lower()}%"))
    if len(rows) != 1:
        raise SkillError(
            f"{len(rows)} {'active ' if active else ''}{issue_type} entries match {title_part!r}"
        )
    return rows[0]
