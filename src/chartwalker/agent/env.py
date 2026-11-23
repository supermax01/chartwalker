"""BrowserEnv: turns a Playwright page into a screenshot-in, action-out environment.

Native JavaScript dialogs (alert/confirm/prompt) never appear in screenshots and
block the page until answered, so the action that opened one does not return.
BrowserEnv therefore answers them *inside* Playwright's dialog handler: it draws
the dialog onto the last screenshot taken before the action (the page cannot be
captured while blocked), asks the policy for a decision, and applies it. Clicking
the drawn OK / Cancel buttons, or pressing Enter / Escape, accepts or dismisses;
text typed before accepting answers a prompt().
"""

from __future__ import annotations

import contextlib
import io
import time
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import Dialog, Page

from chartwalker.agent import actions as A


def dialog_geometry(
    width: int, height: int
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Return centered (box, ok_button, cancel_button) rects for `width` x `height`."""
    x0 = max(16, (width - 500) // 2)
    y0 = max(16, (height - 200) // 2 - 40)
    box = (x0, y0, x0 + 500, y0 + 200)
    ok = (x0 + 380, y0 + 145, x0 + 480, y0 + 185)
    cancel = (x0 + 260, y0 + 145, x0 + 360, y0 + 185)
    return box, ok, cancel


# Geometry of the drawn dialog at the default 1280x800 viewport.
DIALOG_BOX, OK_BUTTON, CANCEL_BUTTON = dialog_geometry(1280, 800)


@dataclass
class Observation:
    screenshot: bytes  # PNG
    step: int
    dialog: str | None = None  # "confirm: Delete this issue?" when a dialog is showing
    note: str = ""  # harness messages, e.g. an action error
    executed: int | None = None  # how many actions of the previous decision ran before an error

    @property
    def size(self) -> tuple[int, int]:
        return Image.open(io.BytesIO(self.screenshot)).size


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("/System/Library/Fonts/Helvetica.ttc", "DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def draw_dialog(png: bytes, kind: str, message: str) -> bytes:
    """Draw a browser-style modal dialog onto a screenshot."""
    img = Image.open(io.BytesIO(png)).convert("RGBA")
    box, ok_btn, cancel_btn = dialog_geometry(*img.size)
    shade = Image.new("RGBA", img.size, (0, 0, 0, 90))
    img = Image.alpha_composite(img, shade)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box, radius=10, fill=(250, 250, 250, 255), outline=(120, 120, 120))
    d.text(
        (box[0] + 24, box[1] + 22),
        "127.0.0.1:8300 says",
        font=_font(18),
        fill=(20, 20, 20),
    )
    words, lines, line = message.split(), [], ""
    for w in words:
        if len(line) + len(w) > 52:
            lines.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    lines.append(line)
    for i, text in enumerate(lines[:4]):
        d.text(
            (box[0] + 24, box[1] + 60 + 22 * i),
            text,
            font=_font(16),
            fill=(40, 40, 40),
        )
    d.rounded_rectangle(ok_btn, radius=6, fill=(26, 115, 232))
    d.text((ok_btn[0] + 36, ok_btn[1] + 10), "OK", font=_font(16), fill=(255, 255, 255))
    if kind in ("confirm", "prompt", "beforeunload"):
        d.rounded_rectangle(cancel_btn, radius=6, fill=(255, 255, 255), outline=(150, 150, 150))
        d.text(
            (cancel_btn[0] + 20, cancel_btn[1] + 10),
            "Cancel",
            font=_font(16),
            fill=(26, 115, 232),
        )
    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG")
    return out.getvalue()


def _inside(box: tuple[int, int, int, int], x: int, y: int) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


class BrowserEnv:
    """Pixel-level control of one Playwright page.

    `dialog_decider(observation) -> list[Action]` is called when a native dialog
    opens; the agent loop wires it to the policy. Without one, dialogs are
    accepted (and still recorded).
    """

    def __init__(self, page: Page, *, settle_ms: int = 700, max_wait_s: float = 5.0):
        self.page = page
        self.settle_ms = settle_ms
        self.max_wait_s = max_wait_s
        vp = page.viewport_size or {"width": 1280, "height": 800}
        self.width, self.height = vp["width"], vp["height"]
        self.step_count = 0
        self.last_png: bytes | None = None
        self.dialogs: list[dict] = []  # every dialog seen, with the decision
        self.dialog_decider: Callable[[Observation], list[A.Action]] | None = None
        # Set by the agent loop: how many actions of the current batch have run.
        self.batch_done = 0
        # Set when a dialog opens during an action; the loop then abandons the rest
        # of the batch (the policy was told those actions did not run).
        self.dialog_interrupted = False
        # A Done/Fail given while answering a dialog ends the run.
        self.terminal: A.Action | None = None
        page.on("dialog", self._on_dialog)

    # -- observation -----------------------------------------------------------------

    def observe(self, note: str = "", executed: int | None = None) -> Observation:
        self.last_png = self.page.screenshot()
        return Observation(
            screenshot=self.last_png, step=self.step_count, note=note, executed=executed
        )

    # -- actions ---------------------------------------------------------------------

    def execute(self, action: A.Action) -> str:
        """Apply one non-terminal action. Returns "" or an error description."""
        x_ok = lambda x, y: 0 <= x < self.width and 0 <= y < self.height
        m, kb = self.page.mouse, self.page.keyboard
        try:
            match action:
                case A.Click(x, y, button, count):
                    if not x_ok(x, y):
                        return f"click ({x},{y}) is outside the {self.width}x{self.height} screen"
                    m.click(x, y, button=button, click_count=count)
                case A.MoveTo(x, y):
                    m.move(x, y)
                case A.Drag(x1, y1, x2, y2):
                    m.move(x1, y1)
                    m.down()
                    m.move(x2, y2, steps=12)
                    m.up()
                case A.Scroll(x, y, dx, dy):
                    m.move(x, y)
                    m.wheel(dx, dy)
                case A.Type(text):
                    kb.type(text, delay=15)
                case A.Key(keys):
                    kb.press(keys)
                case A.Wait(seconds):
                    self.page.wait_for_timeout(int(min(seconds, 10) * 1000))
                case _:
                    return f"unsupported action {action!r}"
        except Exception as e:  # noqa: BLE001 - surface any driver error to the agent
            return f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
        finally:
            self.step_count += 1
        self._settle()
        return ""

    def _settle(self) -> None:
        """Give OpenEMR's iframes and AJAX a moment after each action."""
        self.page.wait_for_timeout(self.settle_ms)
        deadline = time.monotonic() + self.max_wait_s
        for frame in self.page.frames:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # a frame still loading after the deadline is not an error
            with contextlib.suppress(Exception):
                frame.wait_for_load_state("load", timeout=remaining * 1000)

    # -- dialogs ----------------------------------------------------------------------

    def _on_dialog(self, dialog: Dialog) -> None:
        record = {"type": dialog.type, "message": dialog.message, "step": self.step_count}
        if self.dialog_decider is None or self.last_png is None:
            dialog.accept()
            record["decision"] = "accept (auto)"
            self.dialogs.append(record)
            return
        self.dialog_interrupted = True
        obs = Observation(
            screenshot=draw_dialog(self.last_png, dialog.type, dialog.message),
            step=self.step_count,
            dialog=f"{dialog.type}: {dialog.message}",
            note="A browser dialog is open. Click OK or Cancel (or press Enter or Escape).",
            executed=self.batch_done + 1,  # the action that opened the dialog did run
        )
        typed = ""
        decision = "dismiss (no answer)"  # the safe default for an undecided dialog
        _box, ok_btn, cancel_btn = dialog_geometry(self.width, self.height)
        for _ in range(3):  # allow typing before the confirming action
            acts = self.dialog_decider(obs)
            for act in acts:
                match act:
                    case A.Type(text):
                        typed += text
                    case A.Click(x, y, _, _) if _inside(cancel_btn, x, y):
                        decision = "dismiss"
                    case A.Key(k) if k.lower() in ("escape", "esc"):
                        decision = "dismiss"
                    case A.Click(x, y, _, _) if _inside(ok_btn, x, y):
                        decision = "accept"
                    case A.Key(k) if k.lower() in ("enter", "return"):
                        decision = "accept"
                    case A.Done() | A.Fail():
                        decision, self.terminal = "dismiss", act
                if decision in ("accept", "dismiss"):
                    break
            if decision in ("accept", "dismiss"):
                break
            obs = Observation(  # later turns: the dialog is still open, nothing else ran
                screenshot=obs.screenshot,
                step=self.step_count,
                dialog=obs.dialog,
                note=obs.note,
                executed=None,
            )
        if decision.startswith("accept"):
            dialog.accept(typed) if dialog.type == "prompt" else dialog.accept()
        else:
            dialog.dismiss()
        record["decision"] = decision
        self.dialogs.append(record)
