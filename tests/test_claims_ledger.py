"""CI checks validating docs/claims.md references and empirical README figures against runs/."""

from __future__ import annotations

import json
import re
from pathlib import Path

from chartwalker import bench

REPO = Path(__file__).resolve().parents[1]
VALID_STATUSES = {"PROVEN_IN_CI", "PROVEN_LIVE_SANDBOX", "SCOPED_BASELINE"}


def _read_jsonl(rel_path: str) -> list[dict]:
    path = REPO / rel_path
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_claims_ledger_paths_and_statuses_are_valid():
    claims_path = REPO / "docs" / "claims.md"
    assert claims_path.is_file()
    text = claims_path.read_text()

    readme = (REPO / "README.md").read_text()
    assert "docs/claims.md" in readme

    table_rows = [ln for ln in text.splitlines() if ln.startswith("| **") and ln.count("|") >= 5]
    assert len(table_rows) >= 8

    for row in table_rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert len(cells) == 4, row
        _claim, evidence, cmd, status_cell = cells
        assert cmd and cmd != "—", f"missing verification command: {row}"
        assert any(s in status_cell for s in VALID_STATUSES), f"invalid status: {status_cell}"

        for token in re.findall(r"`([^`]+)`", evidence):
            if "/" in token and not token.startswith("--"):
                target = REPO / token
                assert target.exists(), f"claims.md cites missing artifact: {token}"


def test_readme_empirical_numbers_match_committed_run_artifacts():
    readme = (REPO / "README.md").read_text()

    sonnet = list(bench.latest(_read_jsonl("runs/claude-sonnet55/results.jsonl")).values())
    assert len(sonnet) == 30
    assert sum(1 for r in sonnet if r["passed"]) == 28
    assert "28/30" in readme

    fara = list(bench.latest(_read_jsonl("runs/fara9b/results.jsonl")).values())
    errata = list(
        bench.latest(_read_jsonl("runs/errata-fara9b-last-flu-vaccine/results.jsonl")).values()
    )
    assert len(fara) == 30 and sum(1 for r in fara if r["passed"]) == 0
    assert len(errata) == 1 and errata[0]["passed"] is True
    assert "1/30" in readme and "errata" in readme.lower()

    legacy_skills = list(bench.latest(_read_jsonl("runs/skills-twil8b/results.jsonl")).values())
    assert len(legacy_skills) == 90
    assert sum(1 for r in legacy_skills if r["passed"]) == 83
    assert "83/90" in readme

    ui_ung = list(bench.latest(_read_jsonl("runs/skills-ui-twil8b/results.jsonl")).values())
    ui_grd = list(bench.latest(_read_jsonl("runs/skills-ui-guarded-twil8b/results.jsonl")).values())
    assert len(ui_ung) == 61 and sum(1 for r in ui_ung if r["passed"]) == 35
    assert len(ui_grd) == 61 and sum(1 for r in ui_grd if r["passed"]) == 35
    assert "35/61" in readme

    guard_calls = sum((r.get("agent_run") or {}).get("guard", {}).get("calls", 0) for r in ui_grd)
    verdicts: dict[str, int] = {}
    for r in ui_grd:
        for k, v in ((r.get("agent_run") or {}).get("guard", {}).get("verdicts") or {}).items():
            verdicts[k] = verdicts.get(k, 0) + v
    assert guard_calls == 193
    assert verdicts == {"ALLOW": 189, "WARN": 4}
    assert (
        "ALLOW=189" in readme
        and "WARN=4" in readme
        and "BLOCK=0" in readme
        and "ROLLBACK=0" in readme
    )
