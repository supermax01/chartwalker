"""Harness tests on a local HTML page (no sandbox needed)."""

import io

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright

from chartwalker.agent import actions as A
from chartwalker.agent.budget import Budget, cost
from chartwalker.agent.env import CANCEL_BUTTON, OK_BUTTON, BrowserEnv, draw_dialog
from chartwalker.agent.loop import BudgetExceeded, run_agent
from chartwalker.agent.policies.scripted import ScriptedPolicy

PAGE = """
<input id=name style="position:absolute;left:100px;top:100px;width:200px;height:30px">
<button id=save style="position:absolute;left:100px;top:200px;width:120px;height:40px"
  onclick="document.body.dataset.saved = document.getElementById('name').value">Save</button>
<button id=del style="position:absolute;left:300px;top:200px;width:120px;height:40px"
  onclick="document.body.dataset.deleted = confirm('Delete this issue?')">Delete</button>
<button id=ask style="position:absolute;left:500px;top:200px;width:120px;height:40px"
  onclick="document.body.dataset.reason = prompt('Reason?')">Ask</button>
"""


def mid(box):
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


@pytest.fixture
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_page(viewport={"width": 1280, "height": 800})
        pg.set_content(PAGE)
        yield pg
        browser.close()


def test_action_json_and_usage():
    assert A.to_json(A.Click(3, 4)) == {
        "type": "click",
        "x": 3,
        "y": 4,
        "button": "left",
        "count": 1,
    }
    u = A.Usage(input_tokens=10, usd=0.5)
    u += A.Usage(input_tokens=5, output_tokens=2, usd=0.25)
    assert (u.input_tokens, u.output_tokens, u.usd) == (15, 2, 0.75)


def test_draw_dialog_keeps_size():
    blank = io.BytesIO()
    Image.new("RGB", (1280, 800), "white").save(blank, format="PNG")
    out = Image.open(io.BytesIO(draw_dialog(blank.getvalue(), "confirm", "Delete this issue?")))
    assert out.size == (1280, 800)
    assert out.getpixel(mid(OK_BUTTON)) != (255, 255, 255)


def test_budget_cap(tmp_path):
    assert cost("claude-sonnet-5-5", 1_000_000, 100_000) == pytest.approx(3.0)
    b = Budget(ledger=tmp_path / "ledger.jsonl", cap_usd=1.0)
    b.check()
    b.charge("claude-sonnet-5-5", 0.6)
    b.check()
    b.charge("claude-sonnet-5-5", 0.6)
    with pytest.raises(BudgetExceeded):
        b.check()


def test_env_click_type_and_out_of_bounds(page):
    env = BrowserEnv(page, settle_ms=50)
    assert env.execute(A.Click(200, 115)) == ""
    assert env.execute(A.Type("Essential hypertension")) == ""
    assert env.execute(A.Click(160, 220)) == ""
    assert page.evaluate("document.body.dataset.saved") == "Essential hypertension"
    assert "outside" in env.execute(A.Click(5000, 10))


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ([A.Click(*mid(OK_BUTTON))], "true"),
        ([A.Click(*mid(CANCEL_BUTTON))], "false"),
        ([A.Key("Enter")], "true"),
        ([A.Key("Escape")], "false"),
    ],
)
def test_env_confirm_dialog_is_decided_by_policy(page, reply, expected):
    env = BrowserEnv(page, settle_ms=50)
    seen = []

    def decider(obs):
        seen.append(obs)
        return reply

    env.dialog_decider = decider
    env.observe()
    env.execute(A.Click(360, 220))
    assert page.evaluate("document.body.dataset.deleted") == expected
    assert seen and seen[0].dialog == "confirm: Delete this issue?"
    assert seen[0].screenshot != env.last_png  # the dialog was drawn onto the screenshot


def test_env_prompt_dialog_receives_typed_text(page):
    env = BrowserEnv(page, settle_ms=50)
    env.dialog_decider = lambda obs: [A.Type("duplicate entry"), A.Key("Enter")]
    env.observe()
    env.execute(A.Click(560, 220))
    assert page.evaluate("document.body.dataset.reason") == "duplicate entry"


def test_run_agent_scripted_with_dialog_and_trajectory(page, tmp_path):
    from chartwalker.agent.loop import Recorder

    env = BrowserEnv(page, settle_ms=50)
    script = [A.Click(200, 115), A.Type("x"), A.Click(160, 220), A.Click(360, 220)]
    run = run_agent(ScriptedPolicy(script), env, "demo", recorder=Recorder(tmp_path / "t"))
    assert run.status == "done"
    assert page.evaluate("document.body.dataset.saved") == "x"
    assert page.evaluate("document.body.dataset.deleted") == "true"  # scripted policy clicks OK
    assert len(run.dialogs) == 1 and run.dialogs[0]["decision"] == "accept"
    files = {p.name for p in (tmp_path / "t").iterdir()}
    assert {"steps.jsonl", "run.json", "step_000.png"} <= files
    assert any(n.endswith("_dialog.png") for n in files)


def test_run_agent_stops_at_step_limit(page):
    env = BrowserEnv(page, settle_ms=10)
    run = run_agent(ScriptedPolicy([A.Wait(0)] * 10), env, "spin", max_steps=3)
    assert run.status == "max_steps" and len(run.steps) == 3


class BatchThenDone:
    """Sends one batch whose first action opens a confirm dialog, answers the dialog
    with Enter, then finishes. Records the observations it saw."""

    name = "batch"

    def __init__(self):
        self.seen = []

    def reset(self, goal, width, height):
        self.turn = 0

    def act(self, obs):
        self.seen.append(obs)
        if obs.dialog:
            return A.Decision([A.Key("Enter")])
        self.turn += 1
        if self.turn == 1:  # Delete (confirm dialog), then type and save: must not run
            return A.Decision(
                [A.Click(360, 220), A.Click(200, 115), A.Type("x"), A.Click(160, 220)]
            )
        return A.Decision([A.Done()])


def test_dialog_mid_batch_abandons_the_rest_of_the_batch(page):
    env = BrowserEnv(page, settle_ms=50)
    policy = BatchThenDone()
    run = run_agent(policy, env, "demo")
    assert run.status == "done"
    assert page.evaluate("document.body.dataset.deleted") == "true"  # dialog accepted
    assert page.evaluate("document.body.dataset.saved") is None  # rest of batch skipped
    dialog_obs = next(o for o in policy.seen if o.dialog)
    assert dialog_obs.executed == 1  # the click that opened it ran; nothing after it
    assert policy.seen[-1].executed is None  # the dialog answer itself fully ran
    assert run.actions == 1
    assert run.dialog_actions == 1
    assert run.failed_actions == 0


def test_run_agent_records_failed_actions_separately(page):
    env = BrowserEnv(page, settle_ms=50)
    run = run_agent(ScriptedPolicy([A.Click(5000, 10)]), env, "oob", max_steps=2)
    assert run.actions == 0
    assert run.failed_actions >= 1


def test_done_inside_a_dialog_ends_the_run(page):
    class Quitter(BatchThenDone):
        def act(self, obs):
            if obs.dialog:
                return A.Decision([A.Done("stopping")])
            return A.Decision([A.Click(360, 220)])

    env = BrowserEnv(page, settle_ms=50)
    run = run_agent(Quitter(), env, "demo", max_steps=5)
    assert run.status == "done" and run.answer == "stopping"
    assert page.evaluate("document.body.dataset.deleted") == "false"  # dismissed
