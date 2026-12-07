# Security Policy

## Threat Model & Isolation Boundaries

Chartwalker is a local EHR evaluation and verification harness for computer-use and tool-calling agents. Its security model relies on strict isolation and synthetic-only data:

### 1. Synthetic Data Only (No PHI / PII)

- **Never load real patient data (PHI/PII)** into Chartwalker, the Docker database, OpenEMR UI, screenshots, trajectories (`runs/`), issues, or pull requests.
- The shipped cohort (`data/cohort.tar.gz`) consists exclusively of fictional [Synthea](https://github.com/synthetichealth/synthea) records and is integrity-checked against its pinned SHA-256 hash in `config/sandbox.env`.

### 2. Local-Only Network & Sandbox Binding

- `compose.yaml` places OpenEMR (`openemr/openemr:8.5.0`) and MariaDB (`mariadb:12.3.3`) on an `internal: true` Docker network (`sandbox`) with no route to the internet or LAN.
- The two `socat` proxy containers bind strictly to loopback (`127.0.0.1:8300` for HTTP UI, `127.0.0.1:8320` for MariaDB).
- Upstream container sample credentials (`admin`/`pass` for OpenEMR, `root`/`root` and `openemr`/`openemr` for MariaDB) are acceptable **only** because services are bound to `127.0.0.1`, unreachable off-host, and hold synthetic data only.
- `chartwalker.sandbox.assert_local()` validates that `CHARTWALKER_BASE_URL`, `CHARTWALKER_DB_HOST`, and loopback HTTP requests (`local_urlopen`) resolve strictly to `127.0.0.1` or `localhost`.
- Playwright Chromium launches with `sandbox.BROWSER_ARGS` (`--proxy-server=http://127.0.0.1:9`, `--proxy-bypass-list=127.0.0.1;localhost`, `--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1`), blocking agents from reaching external websites or exfiltrating sandbox data over HTTP/DNS.

### 3. Guard & MCP Server Restrictions

- `chartwalker mcp` exposes zero-SQL UI tools (`chartwalker.skills.pure_ui`) and read-only `guard_status` over stdio JSON-RPC 2.0.
- `guard_checkpoint` is **disabled by default** for untrusted MCP clients (`allow_client_checkpoint=False`) so a connected agent cannot overwrite the `openemr_ckpt` rollback baseline to mask unauthorized edits.
- `ChartwalkerGuard` preserves OpenEMR audit log tables (`log`, `log_comment_encrypt`) across per-table schema-copy rollbacks (`openemr_ckpt` / `openemr_golden`).
- `ChartwalkerGuard` and the MCP server are designed for staging, shadow-EHR verification, and local/self-hosted OpenEMR testing — **not** as a multi-tenant production EHR firewall.

## Reporting a Vulnerability

Please report security vulnerabilities **privately** using GitHub Security Advisories:

- Open a private report at: **https://github.com/supermax01/chartwalker/security/advisories/new** (or go to the repository **Security** tab -> **Advisories** -> **Report a vulnerability**).

Please **do not** disclose security vulnerabilities in public GitHub issues or pull requests.

When reporting, include:

- A description of the vulnerability and its potential impact (for example, sandbox network escape, unintended host file access, or Guard/MCP bypass).
- Minimal reproduction steps or proof-of-concept configuration.
- Your OS, Python version, Docker version, and `uv run chartwalker sandbox doctor` output (if applicable).
