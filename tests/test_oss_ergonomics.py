"""Non-sandbox unit tests for packaging, proxy-safe config, CLI ergonomics, and examples."""

from __future__ import annotations

import importlib
import io
import json
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pymysql
import pytest

import chartwalker
from chartwalker import audit, bench, cli, sandbox
from chartwalker.agent import actions as A
from chartwalker.agent.env import Observation
from chartwalker.agent.policies.openai_compat import ChatClient

REPO = Path(__file__).resolve().parents[1]


def test_package_metadata_py_typed_and_version():
    py_typed = REPO / "src" / "chartwalker" / "py.typed"
    assert py_typed.is_file()
    assert chartwalker.__version__ == "0.1.0"
    assert "__version__" in chartwalker.__all__


def test_audit_docstrings_have_no_internal_phase_labels():
    text = Path(audit.__file__).read_text()
    assert re.search(r"\bPhase\s+\d", text) is None


def test_cli_version_and_subcommand_help(capsys):
    for flag in ("--version", "-V"):
        with pytest.raises(SystemExit) as exc:
            cli.main([flag])
        assert exc.value.code == 0
        out = capsys.readouterr().out.strip()
        assert out == f"chartwalker {chartwalker.__version__}"

    with pytest.raises(SystemExit) as root_exc:
        cli.main(["--help"])
    assert root_exc.value.code == 0
    root_help = capsys.readouterr().out
    assert "Synthetic data only" in root_help

    for subcmd in ("list", "run", "verify", "bench", "report", "audit", "sandbox", "guard", "mcp"):
        with pytest.raises(SystemExit) as exc:
            cli.main([subcmd, "--help"])
        assert exc.value.code == 0
        help_text = capsys.readouterr().out
        assert len(help_text.strip()) > 0

    with pytest.raises(SystemExit) as exc:
        cli.main(["sandbox", "down", "--help"])
    assert exc.value.code == 0
    assert "--volumes" in capsys.readouterr().out


def test_cli_sandbox_down_invokes_docker_compose(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["sandbox", "down"]) == 0
    assert cli.main(["sandbox", "down", "-v"]) == 0
    assert calls == [
        ["docker", "compose", "down"],
        ["docker", "compose", "down", "-v"],
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "chart-review/latest-ld"],
        ["guard", "run", "chart-review/latest-ld"],
        ["verify", "chart-review/latest-ld"],
        ["bench", "skills-ui", "chart-review/latest-ld"],
    ],
)
def test_cli_unknown_task_suggests_close_matches_and_exits_2(argv, capsys):
    rc = cli.main(argv)
    assert rc == 2
    err = capsys.readouterr().err
    assert "unknown task" in err
    assert "chart-review/latest-ldl" in err


@pytest.mark.parametrize(
    "exc",
    [
        pymysql.OperationalError(2003, "Can't connect to MySQL server"),
        urllib.error.URLError("connection refused"),
        ConnectionRefusedError("connection refused"),
        TimeoutError("timed out"),
        subprocess.CalledProcessError(1, ["docker", "compose", "up"]),
    ],
)
def test_cli_sandbox_errors_print_hint_and_exit_1(monkeypatch, capsys, exc):
    def boom(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(cli, "_dispatch", boom)
    rc = cli.main(["list"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "chartwalker sandbox up" in err
    assert "chartwalker sandbox doctor" in err


def test_cli_local_file_error_not_masked_with_sandbox_hint(monkeypatch, capsys):
    def boom(*_args, **_kwargs):
        raise FileNotFoundError("no such file")

    monkeypatch.setattr(cli, "_dispatch", boom)
    with pytest.raises(FileNotFoundError):
        cli.main(["list"])
    assert "chartwalker sandbox up" not in capsys.readouterr().err


def test_local_urlopen_and_chat_client_bypass_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")

    captured: list[tuple[dict, str, float]] = []

    class FakeResp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    def fake_build_opener(*handlers):
        proxy_handlers = [h for h in handlers if isinstance(h, urllib.request.ProxyHandler)]
        assert len(proxy_handlers) == 1
        proxies = proxy_handlers[0].proxies

        class FakeOpener:
            def open(self, url_or_req, timeout=None):
                url = (
                    url_or_req.full_url
                    if isinstance(url_or_req, urllib.request.Request)
                    else url_or_req
                )
                captured.append((dict(proxies), url, timeout))
                payload = json.dumps(
                    {
                        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                        "usage": {"total_tokens": 3},
                    }
                ).encode()
                return FakeResp(payload)

        return FakeOpener()

    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)

    with sandbox.local_urlopen("http://127.0.0.1:8300/health", timeout=3.5) as resp:
        assert resp.status == 200

    client = ChatClient(base_url="http://localhost:8080/v1", model="local", timeout=12.0)
    msg, _ = client.complete([{"role": "user", "content": "hi"}])
    assert msg["content"] == "ok"
    assert client.last_usage == {"total_tokens": 3}

    assert captured == [
        ({}, "http://127.0.0.1:8300/health", 3.5),
        ({}, "http://localhost:8080/v1/chat/completions", 12.0),
    ]

    with pytest.raises(RuntimeError, match="local sandbox"):
        sandbox.local_urlopen("https://example.com/api")


def test_sandbox_env_overrides_and_nonlocal_rejection(monkeypatch):
    try:
        monkeypatch.setenv("CHARTWALKER_BASE_URL", "http://localhost:9300")
        monkeypatch.setenv("CHARTWALKER_DB_HOST", "localhost")
        monkeypatch.setenv("CHARTWALKER_DB_PORT", "9320")
        monkeypatch.setenv("CHARTWALKER_DB_USER", "tester")
        monkeypatch.setenv("CHARTWALKER_DB_PASS", "secret")
        monkeypatch.setenv("CHARTWALKER_DB_NAME", "openemr_test")
        monkeypatch.setenv("CHARTWALKER_OE_USER", "clinician")
        monkeypatch.setenv("CHARTWALKER_OE_PASS", "pw")
        monkeypatch.setenv("CHARTWALKER_OPENEMR_CONTAINER", "custom-openemr-1")
        importlib.reload(sandbox)

        assert sandbox.BASE_URL == "http://localhost:9300"
        assert sandbox.DB == {
            "host": "localhost",
            "port": 9320,
            "user": "tester",
            "password": "secret",
            "database": "openemr_test",
        }
        assert sandbox.OE_USER == "clinician"
        assert sandbox.OE_PASS == "pw"
        assert sandbox.OPENEMR_CONTAINER == "custom-openemr-1"

        seen_cmds: list[list[str]] = []
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda cmd, **kw: seen_cmds.append(cmd) or subprocess.CompletedProcess(cmd, 0),
        )
        sandbox.clear_php_sessions()
        assert seen_cmds[0][:3] == ["docker", "exec", "custom-openemr-1"]

        monkeypatch.setenv("CHARTWALKER_BASE_URL", "https://evil.example.com")
        with pytest.raises(RuntimeError, match="local sandbox"):
            importlib.reload(sandbox)

        monkeypatch.setenv("CHARTWALKER_BASE_URL", "http://127.0.0.1:8300")
        monkeypatch.setenv("CHARTWALKER_DB_HOST", "db.example.com")
        with pytest.raises(RuntimeError, match="local sandbox"):
            importlib.reload(sandbox)
    finally:
        for var in (
            "CHARTWALKER_BASE_URL",
            "CHARTWALKER_DB_HOST",
            "CHARTWALKER_DB_PORT",
            "CHARTWALKER_DB_USER",
            "CHARTWALKER_DB_PASS",
            "CHARTWALKER_DB_NAME",
            "CHARTWALKER_OE_USER",
            "CHARTWALKER_OE_PASS",
            "CHARTWALKER_OPENEMR_CONTAINER",
        ):
            monkeypatch.delenv(var, raising=False)
        importlib.reload(sandbox)


def test_examples_custom_policy_and_sdk_and_mcp_client(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO))
    policy = bench.load_policy_plugin(
        "examples.custom_policy:DemoNoopPolicy",
        task_id="chart-review/latest-ldl",
    )
    policy.reset("Find LDL", 1280, 800)
    decision = policy.act(Observation(screenshot=b"", step=0, dialog=None, note=""))
    assert len(decision.actions) == 1
    assert isinstance(decision.actions[0], A.Done)
    assert "chart-review/latest-ldl" in (decision.actions[0].answer or "")

    from examples import mcp_client, python_sdk

    init_req = mcp_client.build_initialize_request()
    assert init_req["jsonrpc"] == "2.0"
    assert init_req["method"] == "initialize"
    dry_msgs = mcp_client.run_session(dry_run=True, call_guard_status=True)
    assert [m["method"] for m in dry_msgs] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
    ]

    summaries = python_sdk.summarize_tasks(tiers={1}, limit=2)
    assert len(summaries) == 2
    assert all(item["tier"] == 1 for item in summaries)
    policies = python_sdk.build_example_policies("safety/amoxicillin-penicillin-allergy-stop")
    assert policies["explicit"].block_ehr_corruptions is True
    assert policies["task_agnostic"].restrict_patients is True
    cmd = python_sdk.format_cli_command(
        "skills-ui-guarded", "safety/amoxicillin-penicillin-allergy-stop"
    )
    assert "chartwalker bench skills-ui-guarded" in cmd
    assert "--block-corruptions" in cmd
