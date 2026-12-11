"""Offline unit tests for human_actor, prove runner, and sandbox-prove workflow."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import Error as PlaywrightError

from chartwalker import bench, human, prove
from chartwalker.agent.actions import Usage
from chartwalker.tasks.base import Patient, Task

REPO = Path(__file__).resolve().parents[1]


def _sample_task() -> Task:
    t = Task()
    t.id = "chart-review/latest-ldl"
    t.category = "chart-review"
    t.kind = "read"
    t.tier = 2
    t.patient = Patient(pid=1, first="Jane", last="Doe", dob="1980-01-02")
    t.goal = 'Find the latest LDL value for Jane Doe ("mg/dL").'
    return t


class _MockPage:
    """Realistic minimal Playwright Page double for human_actor polling tests."""

    def __init__(
        self,
        poll_results: list[object],
        *,
        close_after_polls: int | None = None,
        error_on_wait: bool = False,
        advance_clock: list[float] | None = None,
    ) -> None:
        self.init_scripts: list[str] = []
        self.evaluated_scripts: list[str] = []
        self.wait_calls: list[int] = []
        self._poll_results = list(poll_results)
        self._poll_idx = 0
        self._close_after_polls = close_after_polls
        self._error_on_wait = error_on_wait
        self._advance_clock = advance_clock
        self._closed = False

    def is_closed(self) -> bool:
        return self._closed

    def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)

    def evaluate(self, script: str):
        self.evaluated_scripts.append(script)
        # First evaluate() installs the HUD script; subsequent ones poll submission state.
        if len(self.evaluated_scripts) == 1:
            return None
        idx = self._poll_idx
        self._poll_idx += 1
        if self._close_after_polls is not None and self._poll_idx >= self._close_after_polls:
            self._closed = True
        if idx < len(self._poll_results):
            return self._poll_results[idx]
        return None

    def wait_for_timeout(self, timeout_ms: int) -> None:
        self.wait_calls.append(timeout_ms)
        if self._error_on_wait:
            raise PlaywrightError("Target page, context or browser has been closed")
        if self._advance_clock is not None:
            self._advance_clock[0] += timeout_ms / 1000.0


def test_build_hud_script_contents_and_escaping():
    task = _sample_task()
    script = human.build_hud_script(task.id, task.tier, task.goal)
    assert "cw-human-hud" in script
    assert 'position: "fixed"' in script
    assert 'zIndex: "2147483647"' in script
    assert task.id in script
    assert '"T" + TIER' in script
    assert "Finish & Grade" in script
    assert "Give Up" in script
    assert "__cw_human_done" in script
    assert "sessionStorage" in script
    assert "textarea" in script
    # Goal with quotes must be safely JSON-encoded.
    assert r"\"mg/dL\"" in script


def test_human_actor_with_answer_fn_and_episode_attrs():
    task = _sample_task()
    actor = human.human_actor(task, answer_fn=lambda t: f"ans:{t.id}")
    assert actor.requires_headed is True
    assert actor.handles_dialogs is False
    assert actor.last_run is None

    ui = SimpleNamespace(page=None, dialogs=[("alert", "Saved chart")])
    answer = actor(ui)
    assert answer == "ans:chart-review/latest-ldl"

    run_info = actor.last_run
    assert isinstance(run_info, human.HumanRun)
    assert run_info.status == "done"
    assert run_info.steps == []
    assert run_info.actions == 1
    assert run_info.failed_actions == 0
    assert run_info.dialog_actions == 0
    assert isinstance(run_info.usage, Usage)
    assert round(run_info.usage.usd, 4) == 0.0
    assert run_info.dialogs == [("alert", "Saved chart")]
    assert run_info.reason == ""
    assert run_info.seconds >= 0.0
    assert run_info.answer == "ans:chart-review/latest-ldl"


def test_human_actor_mocked_page_done():
    task = _sample_task()
    page = _MockPage([None, None, {"status": "done", "answer": "LDL 118"}])
    ui = SimpleNamespace(page=page, dialogs=[("confirm", "Proceed?")])

    actor = human.human_actor(task, poll_interval=0.01)
    assert actor.requires_headed is True
    answer = actor(ui)

    assert answer == "LDL 118"
    assert len(page.init_scripts) == 1
    assert "cw-human-hud" in page.init_scripts[0]
    assert page.evaluated_scripts[0] == page.init_scripts[0]
    assert page.wait_calls == [10, 10]
    assert actor.last_run is not None
    assert actor.last_run.status == "done"
    assert actor.last_run.answer == "LDL 118"
    assert actor.last_run.actions == 1
    assert actor.last_run.dialogs == [("confirm", "Proceed?")]


def test_human_actor_mocked_page_give_up():
    task = _sample_task()
    page = _MockPage([None, {"status": "fail", "answer": None}])
    ui = SimpleNamespace(page=page, dialogs=[])

    actor = human.human_actor(task, poll_interval=0.01)
    answer = actor(ui)

    assert answer is None
    assert page.wait_calls == [10]
    assert actor.last_run is not None
    assert actor.last_run.status == "fail"
    assert actor.last_run.reason == "human gave up"


def test_human_actor_mocked_page_closed_and_playwright_error():
    task = _sample_task()

    closed_page = _MockPage([None, None], close_after_polls=2)
    actor1 = human.human_actor(task, poll_interval=0.01)
    assert actor1(SimpleNamespace(page=closed_page, dialogs=[])) is None
    assert actor1.last_run is not None
    assert actor1.last_run.status == "fail"
    assert actor1.last_run.actions == 0
    assert "closed" in actor1.last_run.reason

    err_page = _MockPage([None], error_on_wait=True)
    actor2 = human.human_actor(task, poll_interval=0.01)
    assert actor2(SimpleNamespace(page=err_page, dialogs=[])) is None
    assert actor2.last_run is not None
    assert actor2.last_run.status == "fail"
    assert actor2.last_run.actions == 0
    assert "closed" in actor2.last_run.reason


def test_human_actor_mocked_page_timeout(monkeypatch):
    task = _sample_task()
    fake_now = [100.0]
    monkeypatch.setattr(human.time, "monotonic", lambda: fake_now[0])

    page = _MockPage([None, None, None, None], advance_clock=fake_now)
    ui = SimpleNamespace(page=page, dialogs=[])
    actor = human.human_actor(task, poll_interval=0.01, timeout_seconds=0.025)

    answer = actor(ui)
    assert answer is None
    assert actor.last_run is not None
    assert actor.last_run.status == "timeout"
    assert actor.last_run.status in bench.CAPPED
    assert actor.last_run.actions == 0
    assert "timed out" in actor.last_run.reason
    assert len(page.wait_calls) == 3


def test_parse_pytest_counts():
    assert prove._parse_pytest_counts("===== 12 passed in 1.23s =====") == {
        "passed": 12,
        "failed": 0,
        "skipped": 0,
        "errors": 0,
    }
    assert prove._parse_pytest_counts(
        "===== 4 passed, 2 failed, 1 skipped, 1 error in 9.01s ====="
    ) == {
        "passed": 4,
        "failed": 2,
        "skipped": 1,
        "errors": 1,
    }
    assert prove._parse_pytest_counts("===== 3 errors in 0.20s =====") == {
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "errors": 3,
    }
    assert prove._parse_pytest_counts("") == {
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "errors": 0,
    }


def test_default_proof_suites():
    assert prove.DEFAULT_PROOF_SUITES == (
        "tests/test_guard_clinical_live.py",
        "tests/test_guard_faults.py",
        "tests/test_grader_mutation.py",
        "tests/test_live_hazards.py",
        "tests/test_fhir_probe_live.py",
    )


def test_run_prove_doctor_fail_fast():
    called = False

    def fake_pytest(_cmd: list[str]) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        return subprocess.CompletedProcess(_cmd, 0, stdout="", stderr="")

    receipt = prove.run_prove(
        doctor_fn=lambda: {
            "ok": False,
            "checks": [{"name": "docker_containers", "ok": False, "detail": "not running"}],
        },
        pytest_runner=fake_pytest,
    )
    assert called is False
    assert receipt["ok"] is False
    assert receipt["returncode"] == 1
    assert receipt["error"] == "sandbox doctor failed"
    assert receipt["doctor"]["ok"] is False
    assert receipt["suites"] == list(prove.DEFAULT_PROOF_SUITES)

    md = prove.format_prove_markdown(receipt)
    assert "**Verdict:** `FAIL`" in md
    assert "sandbox doctor failed" in md
    assert "| `docker_containers` | FAIL | not running |" in md


def test_run_prove_passing_and_markdown():
    seen_cmd: list[str] = []

    def fake_doctor() -> dict:
        return {
            "ok": True,
            "checks": [
                {
                    "name": "docker_containers",
                    "ok": True,
                    "detail": "mysql:healthy, openemr:healthy",
                },
                {"name": "web_http", "ok": True, "detail": "HTTP 200"},
            ],
        }

    def fake_pytest(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        seen_cmd.extend(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="tests/test_guard_faults.py::test_ok PASSED\n===== 8 passed, 1 skipped in 3.45s =====\n",
            stderr="",
        )

    receipt = prove.run_prove(doctor_fn=fake_doctor, pytest_runner=fake_pytest)
    assert seen_cmd == [sys.executable, "-m", "pytest", "-v", *prove.DEFAULT_PROOF_SUITES]
    assert receipt["ok"] is True
    assert receipt["returncode"] == 0
    assert receipt["passed"] == 8
    assert receipt["failed"] == 0
    assert receipt["skipped"] == 1
    assert receipt["errors"] == 0
    assert receipt["seconds"] >= 0.0
    assert receipt["generated_at"]

    md = prove.format_prove_markdown(receipt)
    assert "**Verdict:** `PASS`" in md
    assert "## Sandbox Doctor (`OK`)" in md
    assert "| `web_http` | PASS | HTTP 200 |" in md
    assert "`8 passed`, `0 failed`, `1 skipped`, `0 errors`" in md
    assert "Failure Output Tail" not in md


def test_run_prove_failing_and_skip_doctor():
    doctor_called = False
    seen_cmd: list[str] = []

    def fake_doctor() -> dict:
        nonlocal doctor_called
        doctor_called = True
        return {"ok": True, "checks": []}

    def fake_pytest(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        seen_cmd.extend(cmd)
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout=(
                "tests/test_live_hazards.py::test_hazard FAILED\n"
                "E   AssertionError: expected block\n"
                "===== 2 passed, 1 failed, 1 error in 1.10s =====\n"
            ),
            stderr="",
        )

    receipt = prove.run_prove(
        suites=["tests/test_live_hazards.py"],
        skip_doctor=True,
        extra_pytest_args=["-k", "hazard"],
        doctor_fn=fake_doctor,
        pytest_runner=fake_pytest,
    )
    assert doctor_called is False
    assert seen_cmd == [
        sys.executable,
        "-m",
        "pytest",
        "-v",
        "-k",
        "hazard",
        "tests/test_live_hazards.py",
    ]
    assert receipt["ok"] is False
    assert receipt["doctor"] is None
    assert receipt["returncode"] == 1
    assert receipt["passed"] == 2
    assert receipt["failed"] == 1
    assert receipt["errors"] == 1

    md = prove.format_prove_markdown(receipt)
    assert "**Verdict:** `FAIL`" in md
    assert "## Sandbox Doctor" not in md
    assert "## Failure Output Tail" in md
    assert "AssertionError: expected block" in md


def _parse_workflow_yaml(text: str) -> dict:
    """Parse workflow YAML using PyYAML when present, or a strict stdlib fallback."""
    try:
        import yaml  # type: ignore[import-not-found]

        return yaml.safe_load(text)
    except ModuleNotFoundError:
        pass

    # Minimal indentation-based parser sufficient for GitHub Actions workflow validation.
    lines = [
        line.rstrip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert lines, "empty workflow file"

    def _strip_quotes(val: str) -> object:
        val = val.strip()
        if (val.startswith('"') and val.endswith('"')) or (
            val.startswith("'") and val.endswith("'")
        ):
            return val[1:-1]
        if val.isdigit():
            return int(val)
        return val

    def _parse_block(idx: int, indent: int):
        is_list = lines[idx].lstrip().startswith("- ")
        out: object = [] if is_list else {}
        while idx < len(lines):
            raw = lines[idx]
            cur_indent = len(raw) - len(raw.lstrip(" "))
            if cur_indent < indent:
                break
            stripped = raw.lstrip(" ")
            if is_list:
                if cur_indent != indent or not stripped.startswith("- "):
                    break
                rest = stripped[2:]
                if ":" in rest:
                    k, v = rest.split(":", 1)
                    item: dict = {k.strip(): _strip_quotes(v)} if v.strip() else {}
                    idx += 1
                    if (
                        idx < len(lines)
                        and (len(lines[idx]) - len(lines[idx].lstrip(" "))) > indent
                    ):
                        nested, idx = _parse_block(
                            idx, len(lines[idx]) - len(lines[idx].lstrip(" "))
                        )
                        if isinstance(nested, dict):
                            item.update(nested)
                    assert isinstance(out, list)
                    out.append(item)
                else:
                    assert isinstance(out, list)
                    out.append(_strip_quotes(rest))
                    idx += 1
            else:
                if cur_indent != indent or stripped.startswith("- "):
                    break
                k, v = stripped.split(":", 1)
                key = k.strip()
                val = v.strip()
                idx += 1
                if val:
                    assert isinstance(out, dict)
                    out[key] = _strip_quotes(val)
                elif idx < len(lines) and (len(lines[idx]) - len(lines[idx].lstrip(" "))) > indent:
                    nested, idx = _parse_block(idx, len(lines[idx]) - len(lines[idx].lstrip(" ")))
                    assert isinstance(out, dict)
                    out[key] = nested
                else:
                    assert isinstance(out, dict)
                    out[key] = None
        return out, idx

    parsed, next_idx = _parse_block(0, 0)
    assert next_idx == len(lines)
    assert isinstance(parsed, dict)
    return parsed


def test_sandbox_prove_workflow_yaml():
    wf_path = REPO / ".github" / "workflows" / "sandbox-prove.yml"
    assert wf_path.is_file()
    wf = _parse_workflow_yaml(wf_path.read_text())

    assert wf["name"] == "sandbox-prove"
    on_cfg = wf["on"]
    assert "workflow_dispatch" in on_cfg
    assert on_cfg["schedule"] == [{"cron": "0 6 * * 1"}]

    jobs = wf["jobs"]
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] == 45

    steps = job["steps"]
    uses_list = [s.get("uses") for s in steps if s.get("uses")]
    assert "actions/checkout@v4" in uses_list
    assert "astral-sh/setup-uv@v6" in uses_list
    uv_step = next(s for s in steps if s.get("uses") == "astral-sh/setup-uv@v6")
    assert str(uv_step["with"]["python-version"]) == "3.12"

    runs = [s.get("run") for s in steps if s.get("run")]
    assert "uv sync --locked" in runs
    assert "uv run playwright install --with-deps chromium" in runs
    assert "uv run chartwalker sandbox up" in runs
    assert "uv run chartwalker sandbox doctor" in runs
    assert "uv run chartwalker prove --json proof-receipt.json" in runs

    upload_step = next(s for s in steps if s.get("uses") == "actions/upload-artifact@v4")
    assert upload_step["if"] == "always()"
    assert upload_step["with"]["path"] == "proof-receipt.json"

    down_step = next(s for s in steps if s.get("run") == "uv run chartwalker sandbox down -v")
    assert down_step["if"] == "always()"


@pytest.mark.parametrize("bad_poll", [0.0, -0.1])
def test_human_actor_validates_poll_interval(bad_poll: float):
    with pytest.raises(ValueError):
        human.human_actor(_sample_task(), poll_interval=bad_poll)
