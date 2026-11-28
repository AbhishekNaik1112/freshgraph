"""Unit and real-subprocess stdio integration tests for the FreshGraph MCP server."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from freshgraph.audit import audit_target
from freshgraph.mcp_server import FreshGraphTools

NOW = dt.datetime(2026, 11, 28, 0, 0, tzinfo=dt.UTC)


def _create_mcp_kb(root: Path) -> Path:
    kb = root / "mcp_kb"
    kb.mkdir()
    (kb / "fresh.md").write_text(
        "---\ntitle: Fresh Auth\ntimestamp: 2026-11-26T00:00:00Z\ntags: [auth]\n---\n"
        "Session timeout is 30s.\n",
        encoding="utf-8",
    )
    (kb / "old.md").write_text(
        "---\ntitle: Legacy Auth\ntimestamp: 2025-01-01T00:00:00Z\n"
        "status: deprecated\ntags: [auth]\n---\n"
        "Session timeout is 5000ms.\n",
        encoding="utf-8",
    )
    return kb


def test_freshgraph_tools_pure_methods(tmp_path: Path) -> None:
    kb = _create_mcp_kb(tmp_path)
    report = audit_target(kb, use_git=False, now=NOW)
    tools = FreshGraphTools(report)

    fresh_res = tools.get_freshness("fresh")
    assert fresh_res["found"] is True
    assert fresh_res["doc_id"] == "fresh"

    by_path = tools.get_freshness("old.md")
    assert by_path["found"] is True
    assert by_path["doc_id"] == "old"
    assert by_path["severity"] in {"high", "critical"}

    missing = tools.get_freshness("nonexistent")
    assert missing["found"] is False

    stale_list = tools.list_stale(limit=5, min_score=0.5)
    assert [item["doc_id"] for item in stale_list] == ["old"]

    all_conflicts = tools.contradictions()
    assert len(all_conflicts) == 1
    assert tools.contradictions(doc="fresh.md") == all_conflicts
    assert tools.contradictions(doc="other") == []


def _read_json_line(proc: subprocess.Popen[str]) -> dict[str, Any]:
    assert proc.stdout is not None
    while True:
        line = proc.stdout.readline()
        if not line:
            stderr_out = proc.stderr.read() if proc.stderr else ""
            raise AssertionError(f"MCP server closed stdout unexpectedly; stderr={stderr_out!r}")
        stripped = line.strip()
        if not stripped:
            continue
        parsed: dict[str, Any] = json.loads(stripped)
        return parsed


def test_mcp_stdio_server_handles_initialize_list_and_tool_calls(tmp_path: Path) -> None:
    kb = _create_mcp_kb(tmp_path)
    proc = subprocess.Popen(
        [sys.executable, "-m", "freshgraph.cli", "mcp", str(kb), "--no-git"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdin is not None

        def _send(msg: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-client", "version": "0.1.0"},
                },
            }
        )
        init_resp = _read_json_line(proc)
        assert init_resp["id"] == 1
        assert "serverInfo" in init_resp["result"]

        _send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        _send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        list_resp = _read_json_line(proc)
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        assert {"get_freshness", "list_stale", "contradictions"} <= tool_names

        _send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_freshness", "arguments": {"doc": "old"}},
            }
        )
        call_fresh = _read_json_line(proc)
        text_payload = call_fresh["result"]["content"][0]["text"]
        fresh_data = json.loads(text_payload)
        assert fresh_data["doc_id"] == "old"
        assert fresh_data["found"] is True

        _send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "list_stale", "arguments": {"limit": 5, "min_score": 0.5}},
            }
        )
        call_stale = _read_json_line(proc)
        stale_data = json.loads(call_stale["result"]["content"][0]["text"])
        assert [d["doc_id"] for d in stale_data] == ["old"]

        _send(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "contradictions", "arguments": {"doc": "fresh"}},
            }
        )
        call_conf = _read_json_line(proc)
        conf_data = json.loads(call_conf["result"]["content"][0]["text"])
        assert len(conf_data) == 1
        assert conf_data[0]["kind"] == "quantity"
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=10)
