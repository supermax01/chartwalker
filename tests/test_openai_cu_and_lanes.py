"""Offline unit tests for ChatClient, OpenAIComputerUse, sandbox port/lock config, and lanes."""

from __future__ import annotations

import datetime as dt
import importlib
import io
import json
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from chartwalker import lanes, sandbox
from chartwalker.agent import actions as A
from chartwalker.agent.budget import Budget
from chartwalker.agent.env import Observation
from chartwalker.agent.loop import BudgetExceeded
from chartwalker.agent.policies.openai_compat import ChatClient
from chartwalker.agent.policies.openai_cu import TOOL, OpenAIComputerUse


def _png(width: int = 1280, height: int = 800) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="PNG")
    return buf.getvalue()


def _obs(step: int = 0, **kw: Any) -> Observation:
    return Observation(screenshot=_png(), step=step, **kw)


class _FakeResponse(io.BytesIO):
    def __init__(self, payload: dict[str, Any]):
        super().__init__(json.dumps(payload).encode("utf-8"))
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


# -- ChatClient remote/local/auth/routing -------------------------------------------


def test_chat_client_local_vs_remote_guards_and_trailing_slash():
    with pytest.raises(RuntimeError, match="local sandbox"):
        ChatClient(base_url="https://api.example.com/v1")

    with pytest.raises(ValueError, match="Invalid remote base_url"):
        ChatClient(base_url="ftp://api.example.com/v1", allow_remote=True)

    with pytest.raises(ValueError, match="Invalid remote base_url"):
        ChatClient(base_url="https://", allow_remote=True)

    c = ChatClient(base_url="https://api.example.com/v1/", allow_remote=True, api_key="sk-test")
    assert c.base_url == "https://api.example.com/v1"


def test_chat_client_auth_headers_and_routing(monkeypatch):
    local_reqs: list[tuple[urllib.request.Request, float]] = []
    remote_reqs: list[tuple[urllib.request.Request, float]] = []

    def fake_local_urlopen(req, timeout=5.0):
        local_reqs.append((req, timeout))
        return _FakeResponse(
            {
                "choices": [{"message": {"role": "assistant", "content": "local-ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            }
        )

    def fake_remote_urlopen(req, timeout=5.0):
        remote_reqs.append((req, timeout))
        return _FakeResponse(
            {
                "choices": [{"message": {"role": "assistant", "content": "remote-ok"}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3},
            }
        )

    monkeypatch.setattr(sandbox, "local_urlopen", fake_local_urlopen)
    monkeypatch.setattr(urllib.request, "urlopen", fake_remote_urlopen)

    # Local client even with allow_remote=True must route through sandbox.local_urlopen
    local_client = ChatClient(
        base_url="http://127.0.0.1:8080/v1/",
        model="local-vlm",
        timeout=30.0,
        api_key="",
        allow_remote=True,
        extra_headers={"X-Test": "1"},
    )
    msg, _ = local_client.complete([{"role": "user", "content": "hi"}])
    assert msg["content"] == "local-ok"
    assert len(local_reqs) == 1 and len(remote_reqs) == 0
    lreq, ltimeout = local_reqs[0]
    assert ltimeout == 30.0
    assert lreq.full_url == "http://127.0.0.1:8080/v1/chat/completions"
    assert lreq.get_header("Authorization") is None
    assert lreq.get_header("X-test") == "1"

    # Remote client routes through urllib.request.urlopen with Bearer auth + extra headers
    remote_client = ChatClient(
        base_url="https://openrouter.ai/api/v1/",
        model="qwen/qwen3-vl",
        timeout=45.0,
        api_key="secret-key",
        allow_remote=True,
        extra_headers={"HTTP-Referer": "https://chartwalker.local"},
    )
    rmsg, _ = remote_client.complete([{"role": "user", "content": "hi"}])
    assert rmsg["content"] == "remote-ok"
    assert len(remote_reqs) == 1
    rreq, rtimeout = remote_reqs[0]
    assert rtimeout == 45.0
    assert rreq.full_url == "https://openrouter.ai/api/v1/chat/completions"
    assert rreq.get_header("Authorization") == "Bearer secret-key"
    assert rreq.get_header("Http-referer") == "https://chartwalker.local"


# -- OpenAIComputerUse --------------------------------------------------------------


class _FakeChatClient:
    def __init__(self, responses: list[tuple[dict[str, Any], dict[str, Any] | None]]):
        self.model = "fake-vlm"
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.last_usage: dict[str, Any] = {}

    def complete(self, messages: list[dict], **params) -> tuple[dict, float]:
        self.calls.append({"messages": messages, "params": params})
        msg, usage = self._responses.pop(0)
        self.last_usage = usage or {}
        return msg, 0.05


def _tc(call_id: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "computer_use", "arguments": json.dumps(args)},
    }


def test_openai_cu_structured_tool_calls_and_norm1000_vs_pixels():
    client = _FakeChatClient(
        [
            (
                {
                    "role": "assistant",
                    "content": "Clicking search and typing",
                    "tool_calls": [
                        _tc("c1", {"action": "click", "x": 500, "y": 250}),
                        _tc("c2", {"action": "double_click", "coordinate": [250, 500]}),
                        _tc("c3", {"action": "right_click", "x": 100, "y": 100}),
                        _tc("c4", {"action": "move", "coordinate": [0, 1000]}),
                        _tc("c5", {"action": "drag", "x": 100, "y": 200, "x2": 500, "y2": 500}),
                        _tc("c6", {"action": "scroll", "x": 500, "y": 500, "dy": 240}),
                        _tc("c7", {"action": "type", "text": "Howe"}),
                        _tc("c8", {"action": "key", "key": "ctrl+a"}),
                        _tc("c9", {"action": "wait", "seconds": 1.5}),
                    ],
                },
                {"prompt_tokens": 100, "completion_tokens": 20},
            ),
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [_tc("c10", {"action": "done", "answer": "111.3 mg/dL"})],
                },
                {"prompt_tokens": 50, "completion_tokens": 10},
            ),
        ]
    )
    p = OpenAIComputerUse(client, coord_mode="norm1000", model_label="test-vlm")  # type: ignore[arg-type]
    assert p.name == "test-vlm"
    p.reset("Read LDL", 1280, 800)

    d1 = p.act(_obs(0))
    assert d1.actions == [
        A.Click(640, 200),
        A.Click(320, 400, button="left", count=2),
        A.Click(128, 80, button="right", count=1),
        A.MoveTo(0, 800),
        A.Drag(128, 160, 640, 400),
        A.Scroll(640, 400, dx=0, dy=240),
        A.Type("Howe"),
        A.Key("Control+a"),
        A.Wait(1.5),
    ]
    assert d1.usage.input_tokens == 100
    assert d1.usage.output_tokens == 20
    assert client.calls[0]["params"]["tools"] == [TOOL]
    today_utc = dt.datetime.now(dt.UTC).date().isoformat()
    assert f"Today's date (UTC) is {today_utc}." in client.calls[0]["messages"][0]["content"]

    d2 = p.act(_obs(1, executed=7, note="key failed"))
    assert d2.actions == [A.Done("111.3 mg/dL")]
    sent = client.calls[1]["messages"]
    tool_msgs = [m for m in sent if m["role"] == "tool"]
    assert len(tool_msgs) == 9
    assert tool_msgs[6]["content"] == "OK"
    assert tool_msgs[7]["content"] == "key failed"
    assert "Not executed" in tool_msgs[8]["content"]

    # Pixel mode must not scale coordinates
    px_client = _FakeChatClient(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        _tc("p1", {"action": "click", "x": 312, "y": 445}),
                        _tc("p2", {"action": "fail", "reason": "blocked"}),
                    ],
                },
                None,
            )
        ]
    )
    px_policy = OpenAIComputerUse(px_client, coord_mode="pixels")  # type: ignore[arg-type]
    px_policy.reset("Click pixel", 1280, 800)
    d_px = px_policy.act(_obs(0))
    assert d_px.actions == [A.Click(312, 445), A.Fail("blocked")]


def test_openai_cu_fallback_content_parsing():
    client = _FakeChatClient(
        [
            (
                {"role": "assistant", "content": '{"action": "click", "x": 500, "y": 500}'},
                None,
            ),
            (
                {
                    "role": "assistant",
                    "content": 'Thinking first.\n```json\n{"name": "computer_use", "arguments": {"action": "type", "text": "hello"}}\n```',
                },
                None,
            ),
            (
                {
                    "role": "assistant",
                    "content": 'More reasoning.\n<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "direction": "up", "amount": 2}}\n</tool_call>',
                },
                None,
            ),
            ({"role": "assistant", "content": "Unstructured text without tool"}, None),
            (
                {
                    "role": "assistant",
                    "content": '<tool_call>{"action": "done", "answer": "ok"}</tool_call>',
                },
                None,
            ),
        ]
    )
    p = OpenAIComputerUse(client)  # type: ignore[arg-type]
    p.reset("Goal", 1000, 1000)

    assert p.act(_obs(0)).actions == [A.Click(500, 500)]
    d_fence = p.act(_obs(1))
    assert d_fence.actions == [A.Type("hello")]
    assert "Thinking first." in d_fence.thought
    d_tc = p.act(_obs(2))
    assert d_tc.actions == [A.Scroll(500, 500, dx=0, dy=-200)]
    assert p.act(_obs(3)).actions == [A.Wait(0)]
    assert p.act(_obs(4)).actions == [A.Done("ok")]


def test_openai_cu_image_pruning_and_budget_enforcement(tmp_path):
    responses = [
        (
            {"role": "assistant", "content": '{"action": "wait", "seconds": 0}'},
            {"prompt_tokens": 1000, "completion_tokens": 200},
        )
        for _ in range(5)
    ]
    client = _FakeChatClient(responses)
    ledger = tmp_path / "ledger.jsonl"
    budget = Budget(ledger=ledger, cap_usd=0.01)
    p = OpenAIComputerUse(
        client,  # type: ignore[arg-type]
        max_images=2,
        price_in=2.0,
        price_out=10.0,
        budget=budget,
    )
    p.reset("Check pruning and budget", 1280, 800)

    for step in range(3):
        d = p.act(_obs(step))
        # (1000 * 2.0 + 200 * 10.0) / 1e6 = 0.004 USD per step
        assert d.usage.usd == pytest.approx(0.004)

    last_msgs = client.calls[-1]["messages"]
    user_msgs = [m for m in last_msgs if m["role"] == "user"]
    assert len(user_msgs) == 3
    img_count = sum(
        1 for m in user_msgs for part in m["content"] if part.get("type") == "image_url"
    )
    assert img_count == 2
    # Text from the first pruned turn is preserved
    assert any(
        part.get("type") == "text" and "Check pruning and budget" in part["text"]
        for part in user_msgs[0]["content"]
    )
    # 3 steps * $0.004 = $0.012 >= $0.01 cap -> 4th call must raise BudgetExceeded BEFORE calling client
    with pytest.raises(BudgetExceeded):
        p.act(_obs(3))
    assert len(client.calls) == 3


# -- Lanes and sandbox config -------------------------------------------------------


def test_lanes_allocation_env_sharding_lifecycle_and_merge(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        lanes.allocate_lanes(0)
    with pytest.raises(ValueError):
        lanes.shard_items(["a", "b"], 0)

    cfgs = lanes.allocate_lanes(3)
    assert [c.index for c in cfgs] == [0, 1, 2]
    assert cfgs[0].project_name == "chartwalker"
    assert (cfgs[0].web_port, cfgs[0].db_port) == (8300, 8320)
    assert cfgs[0].openemr_container == "chartwalker-openemr-1"
    assert cfgs[1].project_name == "chartwalker-lane-1"
    assert (cfgs[1].web_port, cfgs[1].db_port) == (8310, 8330)
    assert cfgs[1].openemr_container == "chartwalker-lane-1-openemr-1"
    assert cfgs[2].project_name == "chartwalker-lane-2"
    assert (cfgs[2].web_port, cfgs[2].db_port) == (8320, 8340)
    assert cfgs[2].lock_path.name == "chartwalker-sandbox-8340.lock"

    base = {"PATH": "/usr/bin"}
    env1 = lanes.lane_env(cfgs[1], base_env=base)
    assert base == {"PATH": "/usr/bin"}
    assert env1["COMPOSE_PROJECT_NAME"] == "chartwalker-lane-1"
    assert env1["CHARTWALKER_WEB_PORT"] == "8310"
    assert env1["CHARTWALKER_DB_PORT"] == "8330"
    assert env1["CHARTWALKER_BASE_URL"] == "http://127.0.0.1:8310"
    assert env1["CHARTWALKER_OPENEMR_CONTAINER"] == "chartwalker-lane-1-openemr-1"
    assert env1["CHARTWALKER_LOCK_PATH"].endswith("chartwalker-sandbox-8330.lock")

    assert lanes.compose_cmd(cfgs[1], "ps", "-q") == [
        "docker",
        "compose",
        "-p",
        "chartwalker-lane-1",
        "ps",
        "-q",
    ]
    assert lanes.shard_items(["t0", "t1", "t2", "t3", "t4"], 3) == [
        ["t0", "t3"],
        ["t1", "t4"],
        ["t2"],
    ]

    ran: list[tuple[list[str], str]] = []

    def fake_run(cmd, cwd=None, env=None, check=False):
        ran.append((cmd, env["COMPOSE_PROJECT_NAME"]))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    lanes.up_lanes(cfgs[:2])
    lanes.down_lanes(cfgs[:2], volumes=True)
    assert ran == [
        (["docker", "compose", "-p", "chartwalker", "up", "-d", "--wait"], "chartwalker"),
        (
            ["docker", "compose", "-p", "chartwalker-lane-1", "up", "-d", "--wait"],
            "chartwalker-lane-1",
        ),
        (["docker", "compose", "-p", "chartwalker", "down", "-v"], "chartwalker"),
        (["docker", "compose", "-p", "chartwalker-lane-1", "down", "-v"], "chartwalker-lane-1"),
    ]

    s1 = tmp_path / "lane0" / "results.jsonl"
    s2 = tmp_path / "lane1" / "results.jsonl"
    s3 = tmp_path / "lane2" / "missing.jsonl"
    s1.parent.mkdir(parents=True)
    s2.parent.mkdir(parents=True)
    s1.write_text('{"task": "a", "passed": true}\n\n', encoding="utf-8")
    s2.write_text(
        '{"task": "b", "passed": false}\n{"task": "c", "passed": true}\n', encoding="utf-8"
    )
    merged = tmp_path / "out" / "merged.jsonl"
    count = lanes.merge_lane_results([s1, s2, s3], merged)
    assert count == 3
    rows = [json.loads(line) for line in merged.read_text(encoding="utf-8").splitlines()]
    assert [r["task"] for r in rows] == ["a", "b", "c"]


def test_sandbox_web_port_and_lock_path_env(monkeypatch, tmp_path):
    try:
        monkeypatch.delenv("CHARTWALKER_BASE_URL", raising=False)
        monkeypatch.setenv("CHARTWALKER_WEB_PORT", "8310")
        monkeypatch.setenv("CHARTWALKER_DB_PORT", "8330")
        custom_lock = tmp_path / "custom.lock"
        monkeypatch.setenv("CHARTWALKER_LOCK_PATH", str(custom_lock))
        importlib.reload(sandbox)
        assert sandbox.BASE_URL == "http://127.0.0.1:8310"
        assert sandbox.DB["port"] == 8330
        assert sandbox.LOCK_PATH == Path(custom_lock)

        monkeypatch.delenv("CHARTWALKER_LOCK_PATH", raising=False)
        importlib.reload(sandbox)
        assert sandbox.LOCK_PATH.name == "chartwalker-sandbox-8330.lock"
    finally:
        for key in ("CHARTWALKER_WEB_PORT", "CHARTWALKER_DB_PORT", "CHARTWALKER_LOCK_PATH"):
            monkeypatch.delenv(key, raising=False)
        importlib.reload(sandbox)
