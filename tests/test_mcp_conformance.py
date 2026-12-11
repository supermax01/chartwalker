"""Subprocess stdio conformance tests for ``chartwalker mcp`` (offline)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from chartwalker import mcp_server


@contextmanager
def _spawn_mcp_stdio(*extra_args: str) -> Iterator[subprocess.Popen[str]]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "chartwalker.cli", "mcp", "--read-only", *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        yield proc
    finally:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def _send_line(proc: subprocess.Popen[str], raw_line: str) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(raw_line + "\n")
    proc.stdin.flush()
    out = proc.stdout.readline()
    assert out, f"MCP server exited prematurely: {proc.stderr.read() if proc.stderr else ''}"
    return json.loads(out)


def _rpc(proc: subprocess.Popen[str], msg: dict[str, Any]) -> dict[str, Any]:
    return _send_line(proc, json.dumps(msg))


@pytest.mark.parametrize("version", mcp_server.SUPPORTED_PROTOCOL_VERSIONS)
def test_mcp_stdio_initialize_echoes_supported_versions(version: str):
    with _spawn_mcp_stdio() as proc:
        resp = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": version, "clientInfo": {"name": "conformance"}},
            },
        )
        assert resp["id"] == 1
        assert resp["result"]["protocolVersion"] == version
        assert resp["result"]["serverInfo"]["name"] == "chartwalker-mcp"


def test_mcp_stdio_protocol_negotiation_errors_and_readonly_block():
    with _spawn_mcp_stdio() as proc:
        # Unsupported protocol version must fall back to MCP_PROTOCOL_VERSION (never echoed)
        unsupported = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01-evil"},
            },
        )
        assert unsupported["result"]["protocolVersion"] == mcp_server.MCP_PROTOCOL_VERSION

        # Invalid initialize params must return JSON-RPC -32602
        bad_init = _rpc(
            proc,
            {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": ["not-a-dict"]},
        )
        assert bad_init["error"]["code"] == -32602

        # Notification must produce zero output; the very next readline must belong to ping
        assert proc.stdin is not None
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        )
        proc.stdin.flush()
        ping = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert ping == {"jsonrpc": "2.0", "id": 3, "result": {}}

        # tools/list
        listed = _rpc(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        tools = listed["result"]["tools"]
        names = {t["name"] for t in tools}
        assert "guard_status" in names
        assert "guard_checkpoint" not in names
        assert "add_allergy" in names

        # Unknown method -> -32601
        unknown_method = _rpc(proc, {"jsonrpc": "2.0", "id": 5, "method": "prompts/list"})
        assert unknown_method["error"]["code"] == -32601

        # Malformed JSON -> -32700
        parse_err = _send_line(proc, "{not valid json")
        assert parse_err["error"]["code"] == -32700

        # Unknown tool -> isError: True
        unknown_tool = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            },
        )
        assert unknown_tool["result"]["isError"] is True
        assert "unknown tool" in unknown_tool["result"]["content"][0]["text"]

        # Read-only preflight BLOCK on write tools without touching Docker or MariaDB
        blocked = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "add_allergy",
                    "arguments": {"patient": "Timoteo Otero", "allergen": "Latex"},
                },
            },
        )
        assert blocked["result"]["isError"] is True
        body = json.loads(blocked["result"]["content"][0]["text"])
        assert body["ok"] is False
        assert body["commit_receipt"]["verdict"] == "BLOCK"
        assert any("read-only" in v for v in body["commit_receipt"]["table_violations"])

        proc.stdin.close()
        assert proc.wait(timeout=5) == 0
