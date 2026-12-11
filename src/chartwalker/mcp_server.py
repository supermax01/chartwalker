"""Guarded stdio JSON-RPC 2.0 MCP server exposing Chartwalker's pure-UI OpenEMR tools.

Designed for staging / shadow-EHR verification and self-hosted OpenEMR runtime
deployments: every UI tool invocation executes inside ``ChartwalkerGuard``,
producing a machine-readable ``CommitReceipt`` and optional per-table rollback
before returning the MCP tool result.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import sys
from collections.abc import Callable
from typing import Any, Self, TextIO

from playwright.sync_api import sync_playwright

from chartwalker import episode, guard, sandbox
from chartwalker.agent.skills_agent import tool_schema
from chartwalker.skills import pure_ui
from chartwalker.skills.errors import SkillError
from chartwalker.ui import OpenEMR

SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
MCP_PROTOCOL_VERSION = "2025-03-26"

_GUARD_TOOLS: list[dict[str, Any]] = [
    {
        "name": "guard_status",
        "description": (
            "Inspect uncommitted OpenEMR database changes relative to the active "
            "checkpoint (or golden schema) under the active GuardPolicy."
        ),
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "guard_checkpoint",
        "description": (
            "Snapshot the current OpenEMR database incrementally into openemr_ckpt "
            "via CHECKSUM TABLE diffs."
        ),
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
]


def mcp_tool_definitions(*, include_checkpoint: bool = False) -> list[dict[str, Any]]:
    """Convert pure-UI skills plus Guard helpers into MCP tool definitions."""
    defs: list[dict[str, Any]] = []
    for fn in pure_ui.PURE_UI_SKILLS:
        fn_def = tool_schema(fn)["function"]
        defs.append(
            {
                "name": fn_def["name"],
                "description": fn_def["description"],
                "inputSchema": fn_def["parameters"],
            }
        )
    defs.extend(_GUARD_TOOLS if include_checkpoint else _GUARD_TOOLS[:1])
    return defs


def _server_version() -> str:
    try:
        return importlib.metadata.version("chartwalker")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _inspect_status(policy: guard.GuardPolicy) -> guard.CommitReceipt:
    with sandbox.db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "select schema_name from information_schema.schemata where schema_name = %s",
            (guard.CHECKPOINT_SCHEMA,),
        )
        baseline = guard.CHECKPOINT_SCHEMA if cur.fetchone() else "openemr_golden"
    return guard.inspect_changes(policy, action="mcp:guard_status", baseline_schema=baseline)


class McpServer:
    """Zero-dependency newline-delimited JSON-RPC 2.0 MCP server over OpenEMR UI."""

    def __init__(
        self,
        policy: guard.GuardPolicy | None = None,
        *,
        headless: bool = True,
        allow_client_checkpoint: bool = False,
        ui_factory: Callable[[], OpenEMR] | None = None,
        guard_runner: Any | None = None,
    ):
        self.policy = policy or guard.GuardPolicy()
        self.headless = headless
        self.allow_client_checkpoint = allow_client_checkpoint
        self._ui_factory = ui_factory
        self.guard = guard_runner or guard.ChartwalkerGuard(self.policy)
        self._pw = None
        self._browser = None
        self._ui: OpenEMR | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _ensure_ui(self) -> OpenEMR:
        if self._ui is not None:
            return self._ui
        if self._ui_factory is not None:
            self._ui = self._ui_factory()
            return self._ui
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=self.headless, args=sandbox.BROWSER_ARGS)
        try:
            page = browser.new_page(viewport=episode.VIEWPORT, timezone_id="UTC")
            ui = OpenEMR(page)

            def _on_dialog(d) -> None:
                ui.dialogs.append((d.type, d.message))
                d.accept()

            page.on("dialog", _on_dialog)
            sandbox.login(page)
        except Exception:
            with contextlib.suppress(Exception):
                browser.close()
            with contextlib.suppress(Exception):
                pw.stop()
            raise
        self._pw = pw
        self._browser = browser
        self._ui = ui
        return ui

    def close(self) -> None:
        self._ui = None
        if self._browser is not None:
            with contextlib.suppress(Exception):
                self._browser.close()
            self._browser = None
        if self._pw is not None:
            with contextlib.suppress(Exception):
                self._pw.stop()
            self._pw = None

    def _handle_tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params["name"]
        args = params.get("arguments")
        if args is None:
            args = {}

        if name == "guard_checkpoint":
            if not self.allow_client_checkpoint:
                payload = {
                    "tool": name,
                    "ok": False,
                    "error": "guard_checkpoint is disabled for untrusted MCP clients",
                }
                return {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": True,
                }
            if getattr(self.guard, "_dirty_violation", False):
                payload = {
                    "tool": name,
                    "ok": False,
                    "error": "cannot checkpoint over an unresolved Guard violation",
                }
                return {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": True,
                }
            info = self.guard.ensure_checkpoint()
            return {
                "content": [{"type": "text", "text": json.dumps(info, indent=2)}],
                "isError": False,
            }

        if name == "guard_status":
            status_fn = getattr(self.guard, "status", None)
            receipt = status_fn() if callable(status_fn) else _inspect_status(self.policy)
            return {
                "content": [{"type": "text", "text": receipt.to_json()}],
                "isError": receipt.verdict in ("BLOCK", "ROLLBACK"),
            }

        fn = pure_ui.PURE_UI_BY_NAME.get(name)
        if fn is None:
            payload = {"tool": name, "ok": False, "error": f"unknown tool {name!r}"}
            return {
                "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                "isError": True,
            }

        if self.policy.read_only and name not in pure_ui.READ_ONLY_SKILLS:
            receipt = guard.CommitReceipt(
                verdict="BLOCK",
                action=f"mcp:{name}",
                changed_tables=[],
                view_writes=[],
                table_violations=[f"read-only policy blocks write tool '{name}'"],
                patient_violations=[],
                ehr_corruption_flags=[],
                rolled_back_tables=[],
                diff_summary={},
            )
            payload = {
                "tool": name,
                "ok": False,
                "error": f"read-only policy blocks write tool {name!r}",
                "commit_receipt": receipt.to_dict(),
            }
            return {
                "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                "isError": True,
            }

        ui = self._ensure_ui()

        def _invoke() -> str:
            return str(fn(ui, **args))

        try:
            res_text, receipt = self.guard.run(f"mcp:{name}", _invoke)
            outcome: dict[str, Any] = {"ok": True, "result": res_text}
        except SkillError as e:
            outcome = {"ok": False, "error": str(e)}
            receipt = getattr(e, "commit_receipt", None)
        except TypeError as e:
            outcome = {"ok": False, "error": f"invalid arguments: {e}"}
            receipt = getattr(e, "commit_receipt", None)
        except Exception as e:  # noqa: BLE001 - surface failure cleanly inside MCP error response
            outcome = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            receipt = getattr(e, "commit_receipt", None)

        payload: dict[str, Any] = {
            "tool": name,
            "ok": bool(outcome["ok"]),
            **({"result": outcome["result"]} if outcome["ok"] else {"error": outcome["error"]}),
        }
        if receipt is not None:
            payload["commit_receipt"] = receipt.to_dict()
        is_error = (not outcome["ok"]) or (
            receipt is not None and receipt.verdict in ("BLOCK", "ROLLBACK")
        )
        return {
            "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
            "isError": is_error,
        }

    def handle_request(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC message; returns ``None`` for notifications."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return _jsonrpc_error(
                msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request"
            )
        is_notification = "id" not in msg
        req_id = msg.get("id")
        method = msg["method"]
        params = msg.get("params", {})

        if is_notification:
            return None

        if method == "initialize":
            if not isinstance(params, dict):
                return _jsonrpc_error(req_id, -32602, "Invalid params")
            client_proto = params.get("protocolVersion")
            proto = (
                client_proto
                if isinstance(client_proto, str) and client_proto in SUPPORTED_PROTOCOL_VERSIONS
                else MCP_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "chartwalker-mcp", "version": _server_version()},
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(
                req_id,
                {"tools": mcp_tool_definitions(include_checkpoint=self.allow_client_checkpoint)},
            )

        if method == "tools/call":
            if (
                not isinstance(params, dict)
                or not isinstance(params.get("name"), str)
                or (
                    params.get("arguments") is not None
                    and not isinstance(params["arguments"], dict)
                )
            ):
                return _jsonrpc_error(req_id, -32602, "Invalid params")
            return _jsonrpc_result(req_id, self._handle_tools_call(params))

        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """Serve newline-delimited JSON-RPC 2.0 requests on stdin/stdout until EOF."""
        inp = stdin if stdin is not None else sys.stdin
        out = stdout if stdout is not None else sys.stdout
        try:
            for raw in inp:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as e:
                    resp: dict[str, Any] | None = _jsonrpc_error(None, -32700, f"Parse error: {e}")
                else:
                    resp = self.handle_request(msg)
                if resp is not None:
                    out.write(json.dumps(resp) + "\n")
                    out.flush()
        finally:
            self.close()
