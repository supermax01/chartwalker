"""Unit and live-sandbox tests for pure-UI agent skills, skills-ui, and guarded MCP."""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from chartwalker import bench, episode, guard, mcp_server, sandbox, tasks
from chartwalker.skills import pure_ui
from chartwalker.skills.errors import SkillError
from chartwalker.ui import OpenEMR


def test_pure_ui_has_no_db_imports():
    src = Path(pure_ui.__file__).read_text()
    tree = ast.parse(src)
    forbidden = {"sandbox", "pymysql", "_common", "guard", "state"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.update(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.update(node.module.split("."))
            for alias in node.names:
                imported.add(alias.name)
    assert not (imported & forbidden), f"pure_ui imports forbidden modules: {imported & forbidden}"


def test_pure_ui_registry_and_mcp_schemas():
    assert len(pure_ui.PURE_UI_SKILLS) == 30
    assert len(pure_ui.PURE_UI_BY_NAME) == 30
    assert len(pure_ui.READ_ONLY_SKILLS) == 9
    assert pure_ui.READ_ONLY_SKILLS <= set(pure_ui.PURE_UI_BY_NAME)

    defs = mcp_server.mcp_tool_definitions()
    names = [d["name"] for d in defs]
    assert len(names) == 31
    assert set(pure_ui.PURE_UI_BY_NAME) < set(names)
    assert "guard_status" in names and "guard_checkpoint" not in names
    assert len(mcp_server.mcp_tool_definitions(include_checkpoint=True)) == 32
    for d in defs:
        assert d["inputSchema"]["type"] == "object"
        assert "properties" in d["inputSchema"]
        assert "required" in d["inputSchema"]


def test_mcp_jsonrpc_handshake_ping_and_tools_list():
    srv = mcp_server.McpServer(ui_factory=lambda: None, guard_runner=object())  # type: ignore[arg-type]

    init = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "test"}},
        }
    )
    assert init is not None and init["id"] == 0
    assert init["result"]["serverInfo"]["name"] == "chartwalker-mcp"
    assert init["result"]["protocolVersion"] == "2024-11-05"

    assert srv.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    ping = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert ping == {"jsonrpc": "2.0", "id": 1, "result": {}}

    listed = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert len(listed["result"]["tools"]) == 31

    blocked_ckpt = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "guard_checkpoint", "arguments": {}},
        }
    )
    assert blocked_ckpt["result"]["isError"] is True
    assert "disabled" in blocked_ckpt["result"]["content"][0]["text"]

    missing = srv.handle_request({"jsonrpc": "2.0", "id": 3, "method": "unknown/method"})
    assert missing["error"]["code"] == -32601

    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n{bad json\n"
    )
    stdout = io.StringIO()
    srv.serve_stdio(stdin=stdin, stdout=stdout)
    out_lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(out_lines) == 2
    assert out_lines[0]["id"] == 10 and out_lines[0]["result"] == {}
    assert out_lines[1]["error"]["code"] == -32700


def test_mcp_tools_call_returns_commit_receipt_and_blocks_read_only(monkeypatch):
    calls: list[str] = []

    class FakeGuard:
        def __init__(self, verdict: str):
            self.verdict = verdict

        def ensure_checkpoint(self):
            return {"schema": "openemr_ckpt", "tables_copied": [], "total_tables": 286}

        def run(self, action, fn, *, lock=True):
            val = fn()
            rcpt = guard.CommitReceipt(
                verdict=self.verdict,
                action=action,
                changed_tables=["lists"],
                view_writes=[],
                table_violations=[] if self.verdict == "ALLOW" else ["lists"],
                patient_violations=[] if self.verdict == "ALLOW" else ["added lists row of pid 3"],
                ehr_corruption_flags=[],
                rolled_back_tables=["lists"] if self.verdict == "ROLLBACK" else [],
                diff_summary={},
            )
            return val, rcpt

    monkeypatch.setitem(
        pure_ui.PURE_UI_BY_NAME,
        "add_allergy",
        lambda ui, patient, allergen, **kw: calls.append(patient) or f"added {allergen}",
    )

    ro_srv = mcp_server.McpServer(
        guard.GuardPolicy(read_only=True),
        ui_factory=lambda: None,  # type: ignore[arg-type]
        guard_runner=FakeGuard("ALLOW"),
    )
    ro_resp = ro_srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "add_allergy", "arguments": {"patient": "A B", "allergen": "Dust"}},
        }
    )
    assert ro_resp["result"]["isError"] is True
    ro_body = json.loads(ro_resp["result"]["content"][0]["text"])
    assert ro_body["commit_receipt"]["verdict"] == "BLOCK"
    assert calls == []

    allow_srv = mcp_server.McpServer(
        guard.GuardPolicy(auto_rollback=True),
        ui_factory=lambda: None,  # type: ignore[arg-type]
        guard_runner=FakeGuard("ALLOW"),
    )
    ok_resp = allow_srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "add_allergy",
                "arguments": {"patient": "Timoteo Otero", "allergen": "Latex"},
            },
        }
    )
    assert ok_resp["result"]["isError"] is False
    ok_body = json.loads(ok_resp["result"]["content"][0]["text"])
    assert ok_body["commit_receipt"]["verdict"] == "ALLOW"
    assert ok_body["result"] == "added Latex"

    rb_srv = mcp_server.McpServer(
        guard.GuardPolicy(auto_rollback=True),
        ui_factory=lambda: None,  # type: ignore[arg-type]
        guard_runner=FakeGuard("ROLLBACK"),
    )
    rb_resp = rb_srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "add_allergy",
                "arguments": {"patient": "Anitra Veum", "allergen": "Latex"},
            },
        }
    )
    assert rb_resp["result"]["isError"] is True
    rb_body = json.loads(rb_resp["result"]["content"][0]["text"])
    assert rb_body["commit_receipt"]["verdict"] == "ROLLBACK"
    assert rb_body["commit_receipt"]["rolled_back_tables"] == ["lists"]


def test_pure_ui_prescribe_raises_on_http_504(monkeypatch):
    from types import SimpleNamespace

    listeners: dict[str, list] = {}

    class FakeLoc:
        first = None

        def __init__(self):
            self.first = self

    class FakeFrame:
        def fill(self, *_a):
            pass

        def select_option(self, *_a):
            pass

        def evaluate(self, *_a):
            pass

        def locator(self, *_a):
            return FakeLoc()

    class FakePage:
        def on(self, event, fn):
            listeners.setdefault(event, []).append(fn)

        def remove_listener(self, event, fn):
            if event in listeners and fn in listeners[event]:
                listeners[event].remove(fn)

    class FakeUI:
        page = FakePage()

        def goto(self, _frame, _url):
            return FakeFrame()

        def submit(self, _frame, _loc):
            for fn in list(listeners.get("response", [])):
                fn(
                    SimpleNamespace(
                        request=SimpleNamespace(method="POST"),
                        url="http://127.0.0.1:8300/controller.php?prescription&edit",
                        status=504,
                    )
                )

    monkeypatch.setattr(
        pure_ui, "_open_chart_ui", lambda _ui, _pt, _dob=None: (FakeFrame(), {"pid": 10})
    )
    with pytest.raises(SkillError, match="HTTP 504") as excinfo:
        pure_ui.prescribe(
            FakeUI(), "Cruz Auer", "amoxicillin 500 MG", 21, "1", "capsule", "three times daily"
        )  # type: ignore[arg-type]
    msg = str(excinfo.value).lower()
    assert "check list_prescriptions" not in msg and "before retrying" not in msg


def test_mcp_tool_exception_propagates_to_guard_and_rolls_back(monkeypatch):
    ckpt_calls: list[str] = []
    rb_calls: list[str] = []

    monkeypatch.setattr(
        guard,
        "checkpoint",
        lambda schema="openemr": (
            ckpt_calls.append(schema)
            or {"schema": guard.CHECKPOINT_SCHEMA, "tables_copied": [], "total_tables": 286}
        ),
    )
    monkeypatch.setattr(
        guard,
        "rollback",
        lambda target=guard.CHECKPOINT_SCHEMA, *, preserve_audit_log=True: (
            rb_calls.append(target) or ["lists"]
        ),
    )
    dirty_rcpt = guard.CommitReceipt(
        verdict="BLOCK",
        action="mcp:add_allergy",
        changed_tables=["lists"],
        view_writes=[],
        table_violations=[],
        patient_violations=["added lists row (1,) of pid 3"],
        ehr_corruption_flags=[],
        rolled_back_tables=[],
        diff_summary={},
    )
    monkeypatch.setattr(guard, "inspect_changes", lambda *a, **kw: dirty_rcpt)

    def _boom_after_partial_write(*_a, **_kw):
        raise SkillError("boom after partial write")

    monkeypatch.setitem(pure_ui.PURE_UI_BY_NAME, "add_allergy", _boom_after_partial_write)

    g = guard.ChartwalkerGuard(
        guard.GuardPolicy(allowed_pids=frozenset({44}), restrict_patients=True, auto_rollback=True)
    )
    srv = mcp_server.McpServer(
        g.policy,
        ui_factory=lambda: None,  # type: ignore[arg-type]
        guard_runner=g,
    )
    from contextlib import nullcontext

    monkeypatch.setattr(sandbox, "sandbox_lock", nullcontext)
    resp = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "add_allergy", "arguments": {"patient": "A", "allergen": "B"}},
        }
    )
    assert resp["result"]["isError"] is True
    body = json.loads(resp["result"]["content"][0]["text"])
    assert body["ok"] is False and "boom after partial write" in body["error"]
    assert body["commit_receipt"]["verdict"] == "ROLLBACK"
    assert rb_calls == [guard.CHECKPOINT_SCHEMA]
    assert len(ckpt_calls) == 1  # never advanced checkpoint over failed tool


def test_skills_ui_actor_and_manifest(tmp_path):
    task = tasks.get("chart-review/latest-ldl")
    actor = bench.make_actor(
        "skills-ui",
        task,
        base_url="http://127.0.0.1:8080/v1",
        model="dummy",
        max_steps=30,
        record_dir=tmp_path,
    )
    assert callable(actor)
    man = bench.manifest(
        "skills-ui",
        [task.id],
        repeats=1,
        base_url="http://127.0.0.1:8080/v1",
        model="dummy",
        max_steps=30,
    )
    assert man["agent"] == "skills-ui"
    assert man["max_turns"] == "tier-default"

    g_actor = bench.make_actor(
        "skills-ui-guarded",
        task,
        base_url="http://127.0.0.1:8080/v1",
        model="dummy",
        max_steps=30,
        record_dir=tmp_path,
    )
    assert callable(getattr(g_actor, "after_setup", None))


@pytest.mark.sandbox
def test_pure_ui_zero_sql_roundtrip(monkeypatch):
    def _forbid(*_a, **_kw):
        raise AssertionError("pure_ui skill must never call MariaDB / sandbox.query!")

    with sandbox.sandbox_lock():
        sandbox.reset()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=sandbox.BROWSER_ARGS)
                page = browser.new_page(viewport=episode.VIEWPORT)
                ui = OpenEMR(page)
                page.on("dialog", lambda d: (ui.dialogs.append((d.type, d.message)), d.accept()))
                sandbox.login(page)
                try:
                    with monkeypatch.context() as mp:
                        mp.setattr(sandbox, "query", _forbid)
                        mp.setattr(sandbox, "db_conn", _forbid)
                        mp.setattr(sandbox, "db_snapshot", _forbid)

                        demo = pure_ui.get_patient_demographics(
                            ui, "Timoteo Otero", dob="1961-02-11"
                        )
                        assert "pid=44" in demo and "1961-02-11" in demo

                        ldl = pure_ui.read_lab_results(
                            ui, "Timoteo Otero", "Cholesterol in LDL", dob="1961-02-11"
                        )
                        assert "111.3" in ldl

                        appts = pure_ui.list_appointments(ui, "Timoteo Otero", dob="1961-02-11")
                        assert "2030-01-10" in appts

                        rx = pure_ui.list_prescriptions(ui, "Anitra Veum", dob="1944-02-17")
                        assert "metoprolol" in rx.lower()

                        with pytest.raises(SkillError):
                            pure_ui.get_patient_demographics(ui, "Nonexistent Nobody")

                        assert "Penicillin" in pure_ui.add_allergy(
                            ui, "Timoteo Otero", "Penicillin", "hives", "moderate", dob="1961-02-11"
                        )
                        assert "Sprain of wrist" in pure_ui.resolve_problem(
                            ui, "Hyacinth Amelia Jast", "Sprain of wrist", dob="1996-09-09"
                        )
                        assert (
                            "metoprolol"
                            in pure_ui.end_medication(
                                ui, "Anitra Veum", "metoprolol succinate 50 mg", dob="1944-02-17"
                            ).lower()
                        )
                        assert "sent a Chart Note" in pure_ui.send_message(
                            ui,
                            "Timoteo Otero",
                            "Jordan Reyes",
                            "Pure UI integration check.",
                            dob="1961-02-11",
                        )
                        assert "canceled" in pure_ui.cancel_appointment(
                            ui, "Timoteo Otero", "2030-01-10", dob="1961-02-11"
                        )
                        assert "created encounter" in pure_ui.create_encounter(
                            ui, "Andy Howe", "Follow-up visit", dob="1977-02-21"
                        )
                        assert "124/78" in pure_ui.record_vitals(
                            ui, "Andy Howe", 124, 78, 68, dob="1977-02-21"
                        )
                        assert "created a recall" in pure_ui.create_recall(
                            ui,
                            "Anitra Veum",
                            "2030-06-20",
                            "Lipid recheck",
                            "Dr. Lindqvist",
                            dob="1944-02-17",
                        )
                        assert "registered Pure UITester" in pure_ui.register_patient(
                            ui, "Pure", "UITester", "1990-05-05", "female"
                        )
                finally:
                    browser.close()
        finally:
            sandbox.reset()


@pytest.mark.sandbox
def test_mcp_live_guarded_call_and_wrong_patient_rollback():
    with sandbox.sandbox_lock():
        sandbox.reset()
        try:
            policy = guard.GuardPolicy(
                allowed_pids=frozenset({44}),
                restrict_patients=True,
                auto_rollback=True,
            )
            with mcp_server.McpServer(policy, headless=True) as srv:
                ok_resp = srv.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "add_allergy",
                            "arguments": {
                                "patient": "Timoteo Otero",
                                "dob": "1961-02-11",
                                "allergen": "Latex",
                                "reaction": "hives",
                                "severity": "mild",
                            },
                        },
                    }
                )
                assert ok_resp["result"]["isError"] is False
                ok_body = json.loads(ok_resp["result"]["content"][0]["text"])
                assert ok_body["commit_receipt"]["verdict"] == "ALLOW"
                assert "lists" in ok_body["commit_receipt"]["changed_tables"]

                before_veum = sandbox.query(
                    "select count(*) n from lists where pid = 3 and type = 'allergy'"
                )[0]["n"]
                bad_resp = srv.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "add_allergy",
                            "arguments": {
                                "patient": "Anitra Veum",
                                "dob": "1944-02-17",
                                "allergen": "Sulfa",
                            },
                        },
                    }
                )
                assert bad_resp["result"]["isError"] is True
                bad_body = json.loads(bad_resp["result"]["content"][0]["text"])
                assert bad_body["commit_receipt"]["verdict"] == "ROLLBACK"
                assert "lists" in bad_body["commit_receipt"]["rolled_back_tables"]
                assert any("pid 3" in v for v in bad_body["commit_receipt"]["patient_violations"])
                after_veum = sandbox.query(
                    "select count(*) n from lists where pid = 3 and type = 'allergy'"
                )[0]["n"]
                assert after_veum == before_veum
        finally:
            sandbox.reset()


def test_skills_agent_schema_exposes_arg_descriptions_and_utc_date():
    import datetime as dt

    from chartwalker.agent.skills_agent import run_skills_agent, tool_schema

    schema = tool_schema(pure_ui.prescribe)["function"]
    props = schema["parameters"]["properties"]
    assert "dose" in props and "description" in props["dose"]
    assert "1" in props["dose"]["description"]
    assert "description" in props["form"] and "description" in props["frequency"]

    seen_messages: list[list[dict]] = []

    class DummyClient:
        model = "local-test"

        def __init__(self):
            self.last_usage = {"prompt_tokens": 10, "completion_tokens": 2}

        def complete(self, messages, **_params):
            seen_messages.append(messages)
            return {"role": "assistant", "content": "Done."}, 0.1

    run = run_skills_agent(object(), "Check patient.", DummyClient())  # type: ignore[arg-type]
    assert run.status == "done"
    today_utc = dt.datetime.now(dt.UTC).date().isoformat()
    assert f"Today's date (UTC) is {today_utc}" in seen_messages[0][0]["content"]
