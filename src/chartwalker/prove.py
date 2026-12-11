"""End-to-end live sandbox verification runner and receipt formatter."""

from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from typing import Any

from chartwalker import sandbox

DEFAULT_PROOF_SUITES: tuple[str, ...] = (
    "tests/test_guard_clinical_live.py",
    "tests/test_guard_faults.py",
    "tests/test_grader_mutation.py",
    "tests/test_live_hazards.py",
    "tests/test_fhir_probe_live.py",
)

_COUNT_PATTERNS: dict[str, re.Pattern[str]] = {
    "passed": re.compile(r"\b(\d+)\s+passed\b"),
    "failed": re.compile(r"\b(\d+)\s+failed\b"),
    "skipped": re.compile(r"\b(\d+)\s+skipped\b"),
    "errors": re.compile(r"\b(\d+)\s+errors?\b"),
}

_SUMMARY_LINE_RE = re.compile(r"=+\s+.+\bin\s+[\d.]+s\b.*=+")


def _parse_pytest_counts(stdout: str) -> dict[str, int]:
    """Parse passed/failed/skipped/error counts from pytest output."""
    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    if not stdout:
        return counts

    summary_lines = [line for line in stdout.splitlines() if _SUMMARY_LINE_RE.search(line)]
    target = summary_lines[-1] if summary_lines else stdout
    for key, pattern in _COUNT_PATTERNS.items():
        matches = pattern.findall(target)
        if matches:
            counts[key] = int(matches[-1])
    return counts


def _tail_lines(text: str, max_lines: int = 40) -> str:
    stripped = text.strip()
    if not stripped:
        return ""
    lines = stripped.splitlines()
    return "\n".join(lines[-max_lines:])


def run_prove(
    *,
    suites: Sequence[str] | None = None,
    skip_doctor: bool = False,
    extra_pytest_args: Sequence[str] = (),
    doctor_fn: Callable[[], dict[str, Any]] | None = None,
    pytest_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Run sandbox doctor (unless skipped) followed by live proof pytest suites."""
    chosen_suites = list(DEFAULT_PROOF_SUITES if suites is None else suites)
    generated_at = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")

    doctor_report: dict[str, Any] | None = None
    if not skip_doctor:
        doctor_report = (doctor_fn or sandbox.doctor)()
        if not doctor_report.get("ok"):
            return {
                "ok": False,
                "generated_at": generated_at,
                "doctor": doctor_report,
                "suites": chosen_suites,
                "returncode": 1,
                "passed": 0,
                "failed": 0,
                "skipped": 0,
                "errors": 0,
                "seconds": 0.0,
                "stdout_tail": "",
                "error": "sandbox doctor failed",
            }

    cmd = [sys.executable, "-m", "pytest", "-v", *extra_pytest_args, *chosen_suites]
    t0 = time.monotonic()
    if pytest_runner is not None:
        proc = pytest_runner(cmd)
    else:
        proc = subprocess.run(cmd, check=False, cwd=sandbox.REPO, capture_output=True, text=True)
    seconds = round(time.monotonic() - t0, 3)

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    combined = f"{stdout}\n{stderr}".strip() if stderr else stdout
    counts = _parse_pytest_counts(combined)
    ok = proc.returncode == 0 and counts["failed"] == 0 and counts["errors"] == 0

    return {
        "ok": ok,
        "generated_at": generated_at,
        "doctor": doctor_report,
        "suites": chosen_suites,
        "returncode": int(proc.returncode),
        "passed": counts["passed"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "errors": counts["errors"],
        "seconds": seconds,
        "stdout_tail": _tail_lines(combined),
    }


def format_prove_markdown(receipt: dict[str, Any]) -> str:
    """Format a proof receipt dictionary as a concise Markdown report."""
    ok = bool(receipt.get("ok"))
    verdict = "PASS" if ok else "FAIL"
    lines = [
        "# Chartwalker Sandbox Proof Receipt",
        "",
        (
            f"**Verdict:** `{verdict}` | **Generated:** `{receipt.get('generated_at', '')}` | "
            f"**Exit Code:** `{receipt.get('returncode', 1)}` | **Duration:** `{receipt.get('seconds', 0.0):.2f}s`"
        ),
    ]
    if receipt.get("error"):
        lines.append(f"\n**Error:** {receipt['error']}")

    doctor = receipt.get("doctor")
    if isinstance(doctor, dict):
        doc_status = "OK" if doctor.get("ok") else "FAIL"
        lines += ["", f"## Sandbox Doctor (`{doc_status}`)"]
        checks = doctor.get("checks") or []
        if checks:
            lines += [
                "",
                "| Check | Status | Detail |",
                "|---|---|---|",
            ]
            for chk in checks:
                c_ok = "PASS" if chk.get("ok") else "FAIL"
                name = str(chk.get("name", ""))
                detail = str(chk.get("detail", "")).replace("|", "\\|")
                lines.append(f"| `{name}` | {c_ok} | {detail} |")

    suites = receipt.get("suites") or []
    suite_str = ", ".join(f"`{s}`" for s in suites) if suites else "_none_"
    lines += [
        "",
        "## Pytest Proof Suites",
        "",
        f"- Suites: {suite_str}",
        (
            f"- Counts: `{receipt.get('passed', 0)} passed`, "
            f"`{receipt.get('failed', 0)} failed`, "
            f"`{receipt.get('skipped', 0)} skipped`, "
            f"`{receipt.get('errors', 0)} errors`"
        ),
    ]

    tail = str(receipt.get("stdout_tail") or "").strip()
    if not ok and tail:
        lines += [
            "",
            "## Failure Output Tail",
            "",
            "```text",
            tail,
            "```",
        ]
    return "\n".join(lines) + "\n"
