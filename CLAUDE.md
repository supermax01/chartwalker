# Chartwalker: instructions for agent sessions

**Before doing anything here, read `HANDOFF.md`**, `README.md`, `docs/next-steps.md`,
and `docs/grading.md`.

Standing rules from the owner:
- **Path B is the active direction** (see `docs/next-steps.md`): benchmark integrity
  hardening + Differential EHR UI Integrity Audit & FHIR R4 Write Gap + paired hard
  clinical safety/hazard workflows + `Chartwalker Guard` (staging/shadow-EHR Commit
  Receipt firewall & pure-UI MCP wrapper).
- **Python only**; no TypeScript-first components.
- The GitHub repo `supermax01/chartwalker` stays **private** until the owner decides to release.
- **Don't touch `~/Developer/clinical-frontier-portfolio`** (pushing it deploys the
  owner's website).
- No issues or PRs on other projects without the owner's approval.
- Hosted model spend is capped at $300 total (`runs/ledger.jsonl`, ~$2.92 spent);
  use the `ant` CLI for API access; never read `~/.config/anthropic/credentials`.
- Synthetic data only. Never send personal information to external services.
- Commit email `119109431+supermax01@users.noreply.github.com`.
- One sandbox user at a time: `sandbox_lock()` serializes access across tests,
  `make verify`, and benchmarks.
