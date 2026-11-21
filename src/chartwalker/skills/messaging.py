"""Messages, recalls and office notes.

Patient pickers on these pages are popups that call the page's own
setpatient(pid, lname, fname, dob) callback; skills call that callback directly,
which is what choosing a patient in the popup does.
"""

from __future__ import annotations

from chartwalker import sandbox
from chartwalker.skills._common import SkillError, find_patient, open_chart
from chartwalker.ui import OpenEMR

NOTE_TYPES = (
    "Chart Note",
    "Insurance",
    "New Document",
    "Pharmacy",
    "Prior Auth",
    "Referral",
    "Lab Results",
)


def _username(person: str) -> str:
    """'Jordan Reyes', 'Reyes' or 'jreyes' -> username of an active user."""
    rows = sandbox.query(
        "select username, fname, lname from users where active = 1 and username <> ''"
    )
    want = person.lower().replace("dr.", "").strip()
    hits = [
        r["username"]
        for r in rows
        if want
        in (r["username"].lower(), (r["lname"] or "").lower(), f"{r['fname']} {r['lname']}".lower())
    ]
    if len(hits) != 1:
        raise SkillError(f"no single active user matches {person!r}")
    return hits[0]


def send_message(
    ui: OpenEMR,
    patient: str,
    to: str,
    message: str,
    note_type: str = "Chart Note",
    dob: str | None = None,
) -> str:
    """Send an internal message about a patient to a staff member (Messages > Add New).
    `to` is a user's name, e.g. 'Jordan Reyes'."""
    p = find_patient(patient, dob)
    user = _username(to)
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/main/messages/messages.php?task=addnew&form_active=1")
    f.select_option("select[name=form_note_type]", note_type)
    f.evaluate(
        "([pid, l, fn, dob]) => setpatient(pid, l, fn, dob)",
        [p["pid"], p["lname"], p["fname"], str(p["DOB"])],
    )
    f.select_option("select[name=users]", user)
    f.fill("textarea[name=note]", message)
    ui.submit(f, f.locator("#newnote"))
    return f"sent a {note_type} message about {patient} to {to}"


def create_recall(
    ui: OpenEMR,
    patient: str,
    date: str,
    reason: str,
    provider: str,
    dob: str | None = None,
) -> str:
    """Create a recall (Recalls > New Recall) for `date` (YYYY-MM-DD) with a reason."""
    p = find_patient(patient, dob)
    prov = sandbox.query(
        "select id from users where lname = %s and calendar = 1 and active = 1",
        (provider.replace("Dr.", "").strip().split()[-1],),
    )
    if len(prov) != 1:
        raise SkillError(f"no single provider named {provider!r}")
    chart = open_chart(ui, patient, dob)
    f = ui.goto(chart, "/interface/main/messages/messages.php?go=addRecall")
    f.evaluate(
        "([pid, l, fn, dob]) => setpatient(pid, l, fn, dob)",
        [p["pid"], p["lname"], p["fname"], str(p["DOB"])],
    )
    # The page also calls setpatient() on load for the open chart. Each lookup's
    # callback resets the date, reason, provider and facility: wait for both.
    f.wait_for_function(
        "pid => jQuery.active === 0 && document.querySelector('#new_pid').value === pid",
        arg=str(p["pid"]),
    )
    f.fill("#new_recall_name", f"{p['lname']}, {p['fname']}")
    f.fill("#form_recall_date", date)
    ui.page.keyboard.press("Escape")
    f.fill("#new_reason", reason)
    f.select_option("#new_provider", str(prov[0]["id"]))
    f.select_option("#new_facility", "3")  # the clinic; not always prefilled
    before = sandbox.query("select count(*) n from medex_recalls")[0]["n"]
    ui.pop_alerts()
    f.locator("#add_new").click()
    for _ in range(40):  # saved over AJAX; wait for the row
        ui.page.wait_for_timeout(250)
        if sandbox.query("select count(*) n from medex_recalls")[0]["n"] != before:
            break
    else:
        alerts = ui.pop_alerts()
        detail = f" (alert: {'; '.join(alerts)})" if alerts else ""
        raise SkillError(f"the recall was not saved{detail}")
    return f"created a recall for {patient} on {date}: {reason}"


def add_office_note(ui: OpenEMR, note: str) -> str:
    """Post an office note (Miscellaneous > Office Notes), visible to all staff."""
    ui.ensure_shell()
    tab = next(
        fr for fr in ui.page.frames if fr.url.startswith(ui.base) and fr != ui.page.main_frame
    )
    f = ui.goto(tab, "/interface/main/onotes/office_comments_full.php")
    f.fill("textarea[name=note]", note)
    ui.submit(f, f.get_by_role("button", name="Add New Note"))
    return "posted an office note"
