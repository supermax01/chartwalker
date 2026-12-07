## Summary
Describe the changes and why they are needed.

## Synthetic Data Confirmation
- [ ] This PR contains **no real patient data (PHI/PII)**, secrets, API keys, screenshots, or trajectory artifacts (`runs/*/trajectories/`).

## Verification Checklist
- [ ] `uv run ruff check src tests examples`
- [ ] `uv run ruff format --check src tests examples`
- [ ] `uv build`
- [ ] `uv run pytest -m "not sandbox"`
- [ ] If tasks were added or modified:
  - [ ] `docs/tasks.md` matches `uv run chartwalker list --markdown`
  - [ ] `uv run chartwalker verify <task-id>` passed (oracle passes, all negative controls fail)
