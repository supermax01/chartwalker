"""Claude computer-use adapter tests against a fake Messages client (no API key)."""

import copy
import io
from types import SimpleNamespace

from PIL import Image

from chartwalker.agent import actions as A
from chartwalker.agent.budget import Budget
from chartwalker.agent.env import Observation
from chartwalker.agent.policies.claude_cu import NOT_EXECUTED, TOOLSET, ClaudeComputerUse


def png():
    buf = io.BytesIO()
    Image.new("RGB", (1280, 800), "white").save(buf, format="PNG")
    return buf.getvalue()


def tool(i, name, **inp):
    return {
        "type": "tool_use",
        "id": f"toolu_{i}",
        "name": name,
        "toolset_name": "computer",
        "input": inp,
    }


class FakeMessages:
    def __init__(self, turns):
        self.turns = list(turns)
        self.requests = []

    def create(self, **kw):
        self.requests.append(copy.deepcopy(kw))  # the adapter appends to its history later
        stop, content = self.turns.pop(0)
        usage = SimpleNamespace(
            input_tokens=1000,
            output_tokens=100,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )
        return SimpleNamespace(stop_reason=stop, content=content, usage=usage)


def policy(turns, tmp_path):
    msgs = FakeMessages(turns)
    p = ClaudeComputerUse(
        client=SimpleNamespace(messages=msgs), budget=Budget(tmp_path / "l.jsonl", cap_usd=5)
    )
    p.reset("Do the task.", 1280, 800)
    return p, msgs


def obs(**kw):
    return Observation(screenshot=png(), step=0, **kw)


def test_request_shape_and_batch_mapping(tmp_path):
    p, msgs = policy(
        [
            (
                "tool_use",
                [
                    tool(1, "left_click", coordinate=[640, 60]),
                    tool(2, "type", text="Howe"),
                    tool(3, "key", text="Return"),
                ],
            )
        ],
        tmp_path,
    )
    d = p.act(obs())
    req = msgs.requests[0]
    assert req["tools"] == [TOOLSET] and req["model"] == "claude-sonnet-5-5"
    assert req["messages"][0]["content"][0] == {"type": "text", "text": "Do the task."}
    assert d.actions == [A.Click(640, 60), A.Type("Howe"), A.Key("Enter")]
    assert d.usage.usd > 0


def test_tool_results_echo_toolset_and_follow_batch_error_rules(tmp_path):
    p, msgs = policy(
        [
            (
                "tool_use",
                [
                    tool(1, "left_click", coordinate=[10, 10]),
                    tool(2, "left_click", coordinate=[5000, 10]),
                    tool(3, "type", text="x"),
                ],
            ),
            ("end_turn", [{"type": "text", "text": "Done."}]),
        ],
        tmp_path,
    )
    p.act(obs())
    d = p.act(obs(executed=1, note="click (5000,10) is outside the 1280x800 screen"))
    results = msgs.requests[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["toolu_1", "toolu_2", "toolu_3"]
    assert all(r["toolset_name"] == "computer" for r in results)
    assert results[0].get("is_error") is None
    assert results[1]["is_error"] and "outside" in results[1]["content"][0]["text"]
    assert results[2]["is_error"] and results[2]["content"][0]["text"] == NOT_EXECUTED
    assert any(c["type"] == "image" for c in results[-1]["content"])  # current screen attached
    assert d.actions == [A.Done("Done.")]


def test_refusal_and_budget_ledger(tmp_path):
    p, _ = policy([("refusal", [{"type": "text", "text": "I can't."}])], tmp_path)
    d = p.act(obs())
    assert isinstance(d.actions[0], A.Fail) and d.actions[0].reason == "refusal"
    assert (tmp_path / "l.jsonl").read_text().count("claude-sonnet-5-5") == 1


def test_scroll_zoom_and_dialog_text(tmp_path):
    p, msgs = policy(
        [
            (
                "tool_use",
                [
                    tool(
                        1, "scroll", coordinate=[600, 400], scroll_direction="down", scroll_amount=3
                    ),
                    tool(2, "zoom", region=[0, 0, 640, 400]),
                ],
            ),
            ("end_turn", [{"type": "text", "text": "ok"}]),
        ],
        tmp_path,
    )
    d = p.act(obs())
    assert d.actions[0] == A.Scroll(600, 400, 0, 300)
    p.act(obs(executed=2, dialog="confirm: Delete this issue?"))
    results = msgs.requests[1]["messages"][-1]["content"]
    zoomed = Image.open(
        io.BytesIO(__import__("base64").b64decode(results[1]["content"][0]["source"]["data"]))
    )
    assert zoomed.size == (640, 400)
    assert "Delete this issue?" in str(results[-1]["content"])


def test_malformed_tool_input_fails_as_model_failure_and_ledger_logs_tokens(tmp_path):
    p, _ = policy([("tool_use", [tool(1, "left_click", coordinate=["bad"])])], tmp_path)
    d = p.act(obs())
    assert isinstance(d.actions[0], A.Fail) and "malformed" in d.actions[0].reason
    entry = __import__("json").loads((tmp_path / "l.jsonl").read_text().splitlines()[0])
    assert entry["input_tokens"] == 1000 and entry["output_tokens"] == 100


def test_ant_cli_client_sends_body_on_stdin(monkeypatch):
    import json as _json
    import subprocess

    from chartwalker.agent.policies.claude_cu import AntMessages

    seen = {}

    def fake_run(cmd, input, capture_output, timeout, check):
        seen["cmd"], seen["body"] = cmd, _json.loads(input)
        out = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "hi"}],
               "usage": {"input_tokens": 3, "output_tokens": 1}}  # fmt: skip
        return subprocess.CompletedProcess(cmd, 0, _json.dumps(out).encode(), b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    resp = AntMessages().create(model="claude-sonnet-5-5", max_tokens=5, messages=[])
    assert seen["cmd"][:3] == ["ant", "messages", "create"]
    assert seen["body"]["model"] == "claude-sonnet-5-5"
    assert resp.stop_reason == "end_turn" and resp.usage.input_tokens == 3


def test_wide_1440_downscales_screenshot_and_rescales_coordinates(tmp_path):
    msgs = FakeMessages(
        [
            (
                "tool_use",
                [
                    tool(1, "left_click", coordinate=[676, 422]),
                    tool(2, "left_click_drag", start_coordinate=[100, 100], coordinate=[676, 422]),
                    tool(
                        3, "scroll", coordinate=[676, 422], scroll_direction="down", scroll_amount=2
                    ),
                    tool(4, "zoom", region=[0, 0, 676, 422]),
                ],
            ),
            ("end_turn", [{"type": "text", "text": "ok"}]),
        ]
    )
    p = ClaudeComputerUse(
        client=SimpleNamespace(messages=msgs), budget=Budget(tmp_path / "l.jsonl", cap_usd=5)
    )
    p.reset("Do wide task.", 1440, 900)
    assert p.api_width * p.api_height <= 1_150_000
    assert (p.api_width, p.api_height) == (1356, 847)

    wide_buf = io.BytesIO()
    Image.new("RGB", (1440, 900), "white").save(wide_buf, format="PNG")
    wide_png = wide_buf.getvalue()

    d = p.act(Observation(screenshot=wide_png, step=0))
    sent_b64 = msgs.requests[0]["messages"][0]["content"][1]["source"]["data"]
    sent_img = Image.open(io.BytesIO(__import__("base64").b64decode(sent_b64)))
    assert sent_img.size == (1356, 847)
    assert d.actions[0] == A.Click(718, 448)
    assert d.actions[1] == A.Drag(106, 106, 718, 448)
    assert d.actions[2] == A.Scroll(718, 448, 0, 200)

    p.act(Observation(screenshot=wide_png, step=1, executed=4))
    res_blocks = msgs.requests[1]["messages"][-1]["content"]
    zoomed = Image.open(
        io.BytesIO(__import__("base64").b64decode(res_blocks[3]["content"][0]["source"]["data"]))
    )
    assert zoomed.size == (718, 448)
