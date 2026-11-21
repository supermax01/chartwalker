"""Front office: registering patients and editing demographics."""

from __future__ import annotations

import contextlib

from playwright.sync_api import Error as PlaywrightError

from chartwalker import sandbox
from chartwalker.skills._common import SkillError, find_patient, open_chart
from chartwalker.ui import OpenEMR

SEXES = {"female": "Female", "male": "Male", "unknown": "UNK"}


def register_patient(
    ui: OpenEMR, first_name: str, last_name: str, dob: str, sex: str, phone: str = ""
) -> str:
    """Register a new patient (Patient > New/Search). dob is YYYY-MM-DD; sex is
    female, male or unknown. Returns the new patient's name and DOB."""
    if sex.lower() not in SEXES:
        raise SkillError("sex must be female, male or unknown")
    # Patient > New/Search loads new_comprehensive.php in a tab; use any tab frame.
    tab = next(f for f in ui.page.frames if f.url.startswith(ui.base) and f != ui.page.main_frame)
    f = ui.goto(tab, "/interface/new/new_comprehensive.php")
    f.fill("#form_fname", first_name)
    f.fill("#form_lname", last_name)
    f.fill("#form_DOB", dob)
    ui.page.keyboard.press("Escape")
    f.select_option("#form_sex", SEXES[sex.lower()])
    if phone:
        f.get_by_role("button", name="Contact").click()
        f.fill("#form_phone_home", phone)
    before = sandbox.query("select max(pid) m from patient_data")[0]["m"]
    ui.pop_alerts()
    f.locator("#create").click()
    # A duplicate check may open a confirmation dialog in a modal frame.
    for _ in range(40):
        ui.page.wait_for_timeout(250)
        confirm = [
            fr
            for fr in ui.page.frames
            if fr.locator(
                "button:has-text('Confirm Create New Patient'), input[value='Confirm Create New Patient']"
            ).count()
        ]
        if confirm:
            with contextlib.suppress(PlaywrightError):  # the modal closes itself on click
                confirm[0].locator(
                    "button:has-text('Confirm Create New Patient'), input[value='Confirm Create New Patient']"
                ).first.click()
        if sandbox.query("select max(pid) m from patient_data")[0]["m"] != before:
            break
    if sandbox.query("select max(pid) m from patient_data")[0]["m"] == before:
        alerts = ui.pop_alerts()
        detail = f" (alert: {'; '.join(alerts)})" if alerts else ""
        raise SkillError(f"the patient was not created{detail}")
    return f"registered {first_name} {last_name} (DOB {dob})"


def update_contact(
    ui: OpenEMR,
    patient: str,
    dob: str | None = None,
    home_phone: str | None = None,
    email: str | None = None,
) -> str:
    """Update a patient's home phone and/or email (Dashboard > Demographics > Edit)."""
    p = find_patient(patient, dob)
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/patient_file/summary/demographics_full.php")
    if not f.locator("#form_phone_home").is_visible():
        f.get_by_text("Contact", exact=True).first.click()  # expand the Contact section
    if home_phone is not None:
        f.fill("#form_phone_home", home_phone)
    if email is not None:
        f.fill("#form_email", email)
    ui.submit(f, f.locator("#submit_btn"))
    return f"updated contact details for {p['fname']} {p['lname']}"
