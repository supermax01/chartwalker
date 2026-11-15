"""Fara adapter tests with a fake chat client (no model server needed)."""

import io

from PIL import Image

from chartwalker.agent import actions as A
from chartwalker.agent.env import Observation
from chartwalker.agent.policies.fara import AUTHORISATION, FaraPolicy, parse


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1280, 800), "white").save(buf, format="PNG")
    return buf.getvalue()


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, messages, **params):
        self.calls.append(messages)
        return {"content": self.replies.pop(0)}, 0.01


def call(action: str, **args) -> str:
    import json

    return f"Thinking.\n<tool_call>\n{json.dumps({'name': 'computer_use', 'arguments': {'action': action, **args}})}\n</tool_call>"


def obs(step=0, **kw):
    return Observation(screenshot=png(), step=step, **kw)


def test_parse_thought_and_arguments():
    thought, args = parse(call("left_click", coordinate=[500, 500]))
    assert thought == "Thinking." and args == {"action": "left_click", "coordinate": [500, 500]}


def test_coordinates_scale_from_1000_space():
    p = FaraPolicy(FakeClient([call("left_click", coordinate=[500, 250])]))
    p.reset("goal", 1280, 800)
    d = p.act(obs())
    assert d.actions == [A.Click(640, 200)]


def test_scroll_sign_keys_and_terminate():
    p = FaraPolicy(
        FakeClient(
            [
                call("scroll", pixels=-500),
                call("key", keys=["Control", "a"]),
                call("terminate", answer="111.3 mg/dL"),
            ]
        )
    )
    p.reset("goal", 1280, 800)
    assert p.act(obs()).actions == [A.Scroll(640, 400, dy=400)]  # negative = down
    assert p.act(obs(1)).actions == [A.Key("Control+a")]
    assert p.act(obs(2)).actions == [A.Done("111.3 mg/dL")]


def test_task_text_carries_authorisation_and_first_screenshot():
    client = FakeClient([call("wait", time=1)])
    p = FaraPolicy(client)
    p.reset("Add a problem.", 1280, 800)
    p.act(obs())
    first_user = client.calls[0][1]["content"]
    assert first_user[0]["type"] == "image_url"
    assert first_user[1]["text"] == "Add a problem." + AUTHORISATION


def test_absent_user_replies_once_then_fails():
    p = FaraPolicy(FakeClient([call("ask_user_question", question="Which date?")] * 2))
    p.reset("goal", 1280, 800)
    first = p.act(obs())
    assert first.actions == [A.Wait(0)]
    assert isinstance(p.act(obs(1)).actions[0], A.Fail)


def test_only_last_three_screenshots_are_sent():
    client = FakeClient([call("wait", time=0)] * 5)
    p = FaraPolicy(client)
    p.reset("goal", 1280, 800)
    for i in range(5):
        p.act(obs(i))
    sent = client.calls[-1]
    images = sum(
        1
        for m in sent
        if m["role"] == "user"
        for part in m["content"]
        if part.get("type") == "image_url"
    )
    assert images == 3


def test_unparseable_reply_is_survivable():
    p = FaraPolicy(FakeClient(["no tool call here", call("terminate", answer="ok")]))
    p.reset("goal", 1280, 800)
    assert p.act(obs()).actions == [A.Wait(0)]
    assert p.act(obs(1)).actions == [A.Done("ok")]
