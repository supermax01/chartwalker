---
name: Bug report
about: Report a bug in Chartwalker (harness, grader, Guard, MCP, CLI, or sandbox)
title: "[bug] "
labels: bug
---

## Confirmation
- [ ] I confirm this report contains **zero real patient data (PHI/PII)** and uses only synthetic data.

## Summary
A concise description of the bug and what you expected to happen.

## Environment
- OS & architecture (e.g., macOS arm64, Ubuntu 24.04 x86_64):
- Python version (`python --version`):
- Docker version (`docker --version` / `docker compose version`):
- Chartwalker version (`uv run chartwalker --version`):
- Task ID / subcommand / UI profile (if applicable):

## `sandbox doctor` Output
```sh
# Paste output of: uv run chartwalker sandbox doctor
```

## Steps to Reproduce
1. ...
2. ...
3. ...

## Actual vs. Expected Behavior
Include relevant terminal logs, tracebacks, or `CommitReceipt` / DB-diff output.
