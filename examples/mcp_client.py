"""Minimal stdio JSON-RPC 2.0 client for ``uv run chartwalker mcp``.

Usage:
    uv run python examples/mcp_client.py --dry-run
    uv run python examples/mcp_client.py --call-guard-status
"""

from __future__ import annotations

import argparse
import json
import subprocess
from typing import Any


def build_initialize_request(
    req_id: int = 1, protocol_version: str = "2024-11-05"
) -> dict[str, Any]:
    """Build an MCP ``initialize`` JSON-RPC 2.0 request."""
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "initialize",
        "params": {
            "protocolVersion": protocol_version,
            "capabilities": {},
            "clientInfo": {"name": "chartwalker-example-client", "version": "0.1.0"},
        },
    }


def build_initialized_notification() -> dict[str, Any]:
    """Build the MCP ``notifications/initialized`` JSON-RPC 2.0 notification."""
    return {"jsonrpc": "2.0", "method": "notifications/initialized"}


def build_tools_list_request(req_id: int = 2) -> dict[str, Any]:
    """Build an MCP ``tools/list`` JSON-RPC 2.0 request."""
    return {"jsonrpc": "2.0", "id": req_id, "method": "tools/list"}


def build_tools_call_request(
    name: str, arguments: dict[str, Any] | None = None, req_id: int = 3
) -> dict[str, Any]:
    """Build an MCP ``tools/call`` JSON-RPC 2.0 request."""
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _send_and_recv(proc: subprocess.Popen[str], msg: dict[str, Any]) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        stderr = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(f"MCP server closed stdout unexpectedly: {stderr.strip()}")
    return json.loads(line)


def run_session(*, dry_run: bool = False, call_guard_status: bool = False) -> list[dict[str, Any]]:
    """Run an MCP initialize -> tools/list (-> guard_status) session."""
    requests: list[dict[str, Any]] = [
        build_initialize_request(req_id=1),
        build_initialized_notification(),
        build_tools_list_request(req_id=2),
    ]
    if call_guard_status:
        requests.append(build_tools_call_request("guard_status", {}, req_id=3))

    if dry_run:
        return requests

    proc = subprocess.Popen(
        ["uv", "run", "chartwalker", "mcp", "--read-only"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    responses: list[dict[str, Any]] = []
    try:
        assert proc.stdin is not None
        for req in requests:
            if "id" not in req:
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
                continue
            responses.append(_send_and_recv(proc, req))
        proc.stdin.close()
        rc = proc.wait(timeout=15)
        if rc != 0:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"chartwalker mcp exited with {rc}: {stderr.strip()}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return responses


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Example stdio MCP client for Chartwalker.")
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="print JSON-RPC messages without spawning chartwalker mcp",
    )
    ap.add_argument(
        "--call-guard-status",
        action="store_true",
        help="also invoke the guard_status MCP tool",
    )
    args = ap.parse_args(argv)
    output = run_session(dry_run=args.dry_run, call_guard_status=args.call_guard_status)
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
