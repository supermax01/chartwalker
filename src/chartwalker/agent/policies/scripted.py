"""Scripted policies for testing the harness without a model."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from playwright.sync_api import Page

from chartwalker.agent import actions as A
from chartwalker.agent.env import OK_BUTTON, Observation


class ScriptedPolicy:
    """Replays a fixed list of actions, one per observation. Dialogs get OK."""

    name = "scripted"

    def __init__(self, script: Sequence[A.Action]):
        self.script = list(script)
        self.i = 0

    def reset(self, goal: str, width: int, height: int) -> None:
        self.i = 0

    def act(self, obs: Observation) -> A.Decision:
        if obs.dialog:
            return A.Decision(
                [A.Click((OK_BUTTON[0] + OK_BUTTON[2]) // 2, (OK_BUTTON[1] + OK_BUTTON[3]) // 2)]
            )
        if self.i >= len(self.script):
            return A.Decision([A.Done()])
        act = self.script[self.i]
        self.i += 1
        return A.Decision([act])


Step = Callable[[Page], A.Action]


def center(
    page: Page, frame_url_part: str | None, selector: str, timeout: float = 15.0
) -> tuple[int, int]:
    """Viewport pixel centre of a visible element, also inside iframes (Playwright's
    bounding boxes are relative to the main viewport). Waits for the frame and the
    element to appear."""
    import time

    deadline = time.monotonic() + timeout
    while True:
        frame = page.main_frame
        if frame_url_part:
            frame = next((f for f in page.frames if frame_url_part in f.url), None)
        if frame is not None:
            loc = frame.locator(selector).first
            try:
                loc.wait_for(state="visible", timeout=1000)
                box = loc.bounding_box()
                if box:
                    return int(box["x"] + box["width"] / 2), int(box["y"] + box["height"] / 2)
            except Exception:  # noqa: BLE001, S110 - not there yet; retry until the deadline
                pass
        if time.monotonic() > deadline:
            raise RuntimeError(f"{selector!r} not visible in frame {frame_url_part!r}")
        page.wait_for_timeout(250)


def click(frame_url_part: str | None, selector: str) -> Step:
    """A step that clicks the centre of an element."""
    return lambda page: A.Click(*center(page, frame_url_part, selector))


class DomScriptPolicy:
    """A 'perfect grounder' for harness tests: each step looks up a DOM element and
    emits a pixel action. If this completes a task through pixels, the pipeline
    (coordinates, iframes, typing, dialogs, settling) is sound, so a model's
    failure is the model's."""

    name = "dom-script"

    def __init__(self, page: Page, steps: Sequence[Step], answer: str | None = None):
        self.page = page
        self.steps = list(steps)
        self.answer = answer
        self.i = 0

    def reset(self, goal: str, width: int, height: int) -> None:
        self.i = 0

    def act(self, obs: Observation) -> A.Decision:
        if obs.dialog:
            return A.Decision([A.Key("Enter")])
        if self.i >= len(self.steps):
            return A.Decision([A.Done(self.answer)])
        act = self.steps[self.i](self.page)
        self.i += 1
        return A.Decision([act])
