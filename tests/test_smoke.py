"""Smoke tests for the OpenEMR sandbox. Needs `docker compose up -d` and a reset."""

import pytest
from playwright.sync_api import sync_playwright

from chartwalker import sandbox

pytestmark = pytest.mark.sandbox


def test_db_has_cohort():
    rows = sandbox.query("select count(*) n from patient_data")
    assert rows[0]["n"] == 50


def test_login_and_open_chart():
    pt = sandbox.query("select pid, fname, lname from patient_data where pid = 1")[0]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        sandbox.login(page)
        page.goto(
            f"{sandbox.BASE_URL}/interface/patient_file/summary/demographics.php?set_pid={pt['pid']}"
        )
        body = page.locator("body")
        body.wait_for()
        text = body.inner_text()
        browser.close()
    assert pt["lname"] in text, "patient chart did not show the patient's name"


def test_refuses_non_local_url():
    with pytest.raises(RuntimeError):
        sandbox.assert_local("https://demo.openemr.io")


def test_browser_cannot_reach_the_internet():
    with sync_playwright() as p:
        browser = p.chromium.launch(args=sandbox.BROWSER_ARGS)
        page = browser.new_page()
        with pytest.raises(Exception):  # noqa: B017 - any network error is the point
            page.goto("https://example.com", timeout=10_000)
        local = browser.new_page()  # the failed page is busy showing Chrome's error page
        local.goto(sandbox.BASE_URL + "/interface/login/login.php?site=default")
        assert local.locator("#authUser").count() == 1
        browser.close()
