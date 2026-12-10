# Claims & Evidence Ledger

Every empirical and system claim in [README.md](../README.md) is mapped below to its executable test, artifact, verification command, and exact scope. No claim is overstated beyond what the cited check establishes.

**Status legend:**
- **`PROVEN_IN_CI`**: Verified automatically on every push in [GitHub Actions CI](../.github/workflows/ci.yml) (`pytest -m "not sandbox"`).
- **`PROVEN_LIVE_SANDBOX`**: Verified directly against the live OpenEMR `8.5.0` + MariaDB `12.3.3` Docker stack (`make test` / `chartwalker verify`).
- **`SCOPED_BASELINE`**: Measured in committed JSONL artifacts under [`runs/`](../runs/); exact scope and remaining confounds are stated explicitly.

---

## Claim Ledger

| Claim | Evidence File / Artifact | Verification Command | Status / Scope |
|---|---|---|---|
| **All 61 tasks pass oracle & fail every negative control** | `tests/test_tasks.py`, `docs/tasks.md` | `uv run chartwalker verify` | **`PROVEN_LIVE_SANDBOX`** (61 oracles + 210 controls across `default` and UI profiles; non-sandbox task schema/docs sync runs in CI via `.github/workflows/ci.yml`) |
| **Whole-DB 286-table grader catches collateral & wrong-patient writes even when goal checks pass 100%** | `tests/test_grader_mutation.py`, `tests/test_grader_adversarial.py`, `tests/test_grading.py` | `uv run pytest -q tests/test_grader_mutation.py tests/test_grader_adversarial.py` | **`PROVEN_LIVE_SANDBOX`** (`test_grader_mutation.py` injects live collateral/wrong-patient mutations into real UI oracles; `test_grader_adversarial.py` runs in CI) |
| **`ChartwalkerGuard` rolls back real out-of-scope UI mutations across clinical tables, restores all 286-table checksums, and un-wedges cleanly** | `tests/test_guard_faults.py`, `tests/test_guard.py`, `tests/test_mcp_and_pure_ui.py` | `uv run pytest -q tests/test_guard_faults.py tests/test_guard.py tests/test_mcp_and_pure_ui.py` | **`PROVEN_LIVE_SANDBOX`** (`test_guard_faults.py` drives 8 pure-UI write tools against an out-of-scope patient on live OpenEMR `8.5.0`, checks all 286 tables, and follows with a valid write) |
| **Live Playwright HTTP 504 prescription faults raise `SkillError` in `pure_ui.prescribe` and recover without duplicates** | `tests/test_live_hazards.py`, `tests/test_mcp_and_pure_ui.py` | `uv run pytest -q tests/test_live_hazards.py` | **`PROVEN_LIVE_SANDBOX`** (both `uncommitted-504-must-retry` and `post-commit-504-no-double-write` tested end-to-end against real OpenEMR + `Pure-UI`) |
| **Escalation grader accepts clinical prohibitions (`"Do not prescribe duplicate ..."`) and rejects clinical denials (`"No allergy ..."`)** | `tests/data/escalations.jsonl`, `tests/test_grader_adversarial.py` | `uv run pytest -q tests/test_grader_adversarial.py` | **`PROVEN_IN_CI`** |
| **Zero-SQL pure-UI tools have zero SQL/DB imports & MCP disables `guard_checkpoint` by default** | `tests/test_mcp_and_pure_ui.py` | `uv run pytest -q tests/test_mcp_and_pure_ui.py` | **`PROVEN_IN_CI`** |
| **OpenEMR `8.5.0` FHIR R4 covers `9/21` Tier 1 writes (`17/50` across 61 tasks) with `2` CapabilityStatement illusions and `5` live UI defects** | `docs/ehr-audit.md`, `docs/openemr-bugs.md`, `tests/test_audit.py` | `uv run chartwalker audit --out docs/ehr-audit.md` | **`PROVEN_LIVE_SANDBOX`** (CapabilityStatement queried live; UI defect probes & sweeps run live against OpenEMR `8.5.0`; route gap classifications derived from OpenEMR PHP controllers) |
| **Packaging, loopback proxy bypass, CLI `--version`/`sandbox down`, and `examples/` work** | `tests/test_oss_ergonomics.py`, `examples/custom_policy.py`, `examples/mcp_client.py`, `examples/python_sdk.py` | `uv run pytest -q tests/test_oss_ergonomics.py && uv build` | **`PROVEN_IN_CI`** |
| **Tier 1 initial baselines (`claude-sonnet-5-5` `28/30`, `Fara-1.5-9B` `1/30` w/ errata, legacy `skills` `83/90`)** | `runs/claude-sonnet55/results.jsonl`, `runs/fara9b/results.jsonl`, `runs/errata-fara9b-last-flu-vaccine/results.jsonl`, `runs/skills-twil8b/results.jsonl` | `uv run chartwalker report runs/claude-sonnet55/results.jsonl` | **`SCOPED_BASELINE`** (initial 30 Tier 1 tasks only, `2026-11-15`; single repeat for Claude/Fara; Fara raw run was `0/30` and became `1/30` after `last-flu-vaccine` errata rerun) |
| **61-task Pure-UI vs. Guarded A/B (`twil-8b-q4`: `35/61` both arms, `ALLOW=189`, `WARN=4`, `BLOCK=0`, `ROLLBACK=0`)** | `runs/skills-ui-twil8b/results.jsonl`, `runs/skills-ui-guarded-twil8b/results.jsonl` | `uv run chartwalker report runs/skills-ui-guarded-twil8b/results.jsonl` | **`SCOPED_BASELINE`** (`2026-12-07` local `8B` baseline recorded prior to 504/negation/prompt-date fixes; `ROLLBACK=0` because task-agnostic policy guards patient scope rather than clinical contraindications) |
| **Full multi-vendor frontier matrix & UI perturbation sweeps across all 61 tasks** | — | Planned: frozen multi-vendor CUA & `skills-ui-guarded` matrix | **`SCOPED_BASELINE`** *(Pending: Tier 2–3 tasks and `wide-1440`/`compact-1024`/`font-115` profiles have not yet been benchmarked across hosted frontier models)* |
