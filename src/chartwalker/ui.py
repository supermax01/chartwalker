"""Helpers for driving the OpenEMR 8.5 web UI with Playwright.

Used by the scripted oracle solutions and negative controls. OpenEMR's main
screen is a tab shell (interface/main/tabs/main.php) whose tabs are iframes;
pages inside a tab call top.restoreSession(), so forms must be loaded inside a
tab frame, never as top-level pages.
"""

from __future__ import annotations

import contextlib
import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page

from chartwalker import sandbox


class OpenEMR:
    def __init__(self, page: Page, base_url: str = sandbox.BASE_URL):
        sandbox.assert_local(base_url)
        self.page = page
        self.base = base_url
        self.dialogs: list[dict] | list[tuple[str, str]] = []
        self.meta: dict = {}
        self.last_post_errors: list[tuple[int, str]] = []

    def pop_alerts(self) -> list[str]:
        """Return and clear native alert messages observed by the scripted handler."""
        alerts = [msg for kind, msg in self.dialogs if kind == "alert"]
        self.dialogs = [(kind, msg) for kind, msg in self.dialogs if kind != "alert"]
        return alerts

    # -- frames -------------------------------------------------------------------

    def frame(self, url_part: str, timeout: float = 20.0) -> Frame:
        """The first frame whose URL contains url_part, waiting until one exists."""
        deadline = time.monotonic() + timeout
        while True:
            for f in self.page.frames:
                if url_part in f.url:
                    return f
            if time.monotonic() > deadline:
                urls = [f.url for f in self.page.frames]
                raise TimeoutError(f"no frame with {url_part!r}; frames: {urls}")
            self.page.wait_for_timeout(200)

    # -- navigation -----------------------------------------------------------------

    def ensure_shell(self) -> None:
        """Make sure the tab shell is loaded; log in again if a form's script reset
        the window to the login page."""
        if "/interface/main/tabs/main.php" in self.page.url:
            return
        sandbox.login(self.page, self.base)

    def open_patient(self, last_name: str, dob: str | None = None) -> Frame:
        """Find a patient with the top search box and open their dashboard.

        Returns the dashboard frame. If dob is given, the finder row must match it.
        """
        self.page.fill("#anySearchBox", last_name)
        self.page.keyboard.press("Enter")
        finder = self.frame("dynamic_finder.php")
        # Only the result list (#pt_table): the finder page also holds a hidden table
        # of recent patients whose rows would match a bare `table tbody tr`. A result
        # row must contain the name (and DOB), so the placeholder row shown while the
        # DataTable loads never matches.
        rows = finder.locator("#pt_table tbody tr").filter(has_text=last_name)
        if dob:
            rows = rows.filter(has_text=dob)
        rows.first.wait_for(state="attached")
        # If the finder tab already existed, the search reloads it in the background:
        # bring it to the front (clicking an active tab is harmless).
        tab = self.page.get_by_text("Patient Finder", exact=True)
        if tab.count():
            tab.first.click()
        # The DataTable can redraw between resolving the row and clicking it, which
        # detaches the link; retry on a fresh row.
        for attempt in range(3):
            try:
                rows.first.wait_for(state="visible")
                rows.first.locator("a").first.click(timeout=5000)
                break
            except PlaywrightError:
                if attempt == 2:
                    raise
                self.page.wait_for_timeout(300)
        dash = self.frame("demographics.php")
        dash.wait_for_load_state()
        with contextlib.suppress(PlaywrightError):
            dash.get_by_text(last_name).first.wait_for(state="visible", timeout=5000)
        return dash

    def goto(self, frame: Frame, path: str) -> Frame:
        """Load an OpenEMR page inside an existing tab frame (keeps the tab shell)."""
        frame.goto(f"{self.base}{path}")
        frame.wait_for_load_state()
        return frame

    def submit(self, frame: Frame, control: Locator, timeout: float = 30.0) -> None:
        """Click a control that posts the frame's form; wait until the frame navigates
        or is closed. Either means the server has handled the request. (Some OpenEMR
        forms close their own tab after saving, so waiting for a navigation alone
        would fail.)"""
        before_base = frame.url.split("#", 1)[0]
        done: list[bool] = []
        saw_post: list[bool] = []
        self.last_post_errors = []

        def watch(f: Frame) -> None:
            if f != frame:
                return
            # Ignore same-document hash clicks (e.g. `<a id="save" href="#">`) before JS POSTs.
            if not saw_post and "#" in f.url and f.url.split("#", 1)[0] == before_base:
                return
            done.append(True)

        def on_req(req) -> None:
            if req.method == "POST":
                saw_post.append(True)

        def on_resp(resp) -> None:
            if resp.request.method == "POST" and resp.status >= 500:
                self.last_post_errors.append((int(resp.status), resp.url))

        self.page.on("request", on_req)
        self.page.on("framenavigated", watch)
        self.page.on("framedetached", watch)
        self.page.on("response", on_resp)
        try:
            control.click()
            deadline = time.monotonic() + timeout
            while not done:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"no response after submitting in {frame.url}")
                self.page.wait_for_timeout(100)
        finally:
            self.page.remove_listener("request", on_req)
            self.page.remove_listener("framenavigated", watch)
            self.page.remove_listener("framedetached", watch)
            self.page.remove_listener("response", on_resp)
        try:
            if not frame.is_detached():
                frame.wait_for_load_state()
        except PlaywrightError as e:  # the form closed its own tab after navigating
            if "detached" not in str(e):
                raise
