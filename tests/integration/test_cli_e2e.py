"""End-to-end subprocess integration tests for the FreshGraph CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path


def _run_cli(
    *args: str, env_overrides: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-m", "freshgraph.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
        check=False,
    )


def _write_kb(root: Path) -> tuple[Path, Path]:
    kb = root / "kb"
    kb.mkdir()
    (kb / "active.md").write_text(
        "---\ntitle: Active\ntimestamp: 2026-11-25T00:00:00Z\ntags: [api]\n---\n"
        "Request timeout is 30s.\n",
        encoding="utf-8",
    )
    (kb / "stale.md").write_text(
        "---\ntitle: Stale\ntimestamp: 2024-01-01T00:00:00Z\nstatus: deprecated\ntags: [api]\n---\n"
        "Request timeout is 5000ms.\n",
        encoding="utf-8",
    )
    logs = root / "logs.jsonl"
    logs.write_text(
        json.dumps({"ts": "2026-11-27T00:00:00Z", "doc_id": "stale", "rank": 1}) + "\n",
        encoding="utf-8",
    )
    return kb, logs


def test_cli_check_exit_0_and_json_output_file(tmp_path: Path) -> None:
    kb, _ = _write_kb(tmp_path)
    out_file = tmp_path / "report.json"

    res = _run_cli(
        "check",
        str(kb),
        "--format",
        "json",
        "--output",
        str(out_file),
        "--fail-on",
        "none",
    )

    assert res.returncode == 0
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["doc_count"] == 2
    assert payload["summary"]["contradictions"] == 1
    assert payload["staleness"][0]["doc_id"] == "stale"


def test_cli_check_exit_1_when_fail_on_threshold_breached(tmp_path: Path) -> None:
    kb, _ = _write_kb(tmp_path)

    res = _run_cli("check", str(kb), "--fail-on", "high", "--format", "md", "--no-git")

    assert res.returncode == 1
    assert "# FreshGraph Audit Report" in res.stdout
    assert "`stale`" in res.stdout


def test_cli_check_exit_2_on_invalid_target_or_flags(tmp_path: Path) -> None:
    kb, _ = _write_kb(tmp_path)

    missing = _run_cli("check", str(tmp_path / "does_not_exist"))
    assert missing.returncode == 2

    bad_fmt = _run_cli("check", str(kb), "--format", "xml")
    assert bad_fmt.returncode == 2

    bad_gate = _run_cli("check", str(kb), "--fail-on", "bogus")
    assert bad_gate.returncode == 2

    missing_llm_env = _run_cli(
        "check",
        str(kb),
        "--llm",
        env_overrides={"FRESHGRAPH_LLM_BASE_URL": "", "FRESHGRAPH_LLM_MODEL": ""},
    )
    assert missing_llm_env.returncode == 2


def test_cli_check_writes_valid_sarif_and_ingests_logs(tmp_path: Path) -> None:
    kb, logs = _write_kb(tmp_path)
    sarif_file = tmp_path / "freshgraph.sarif"

    res = _run_cli(
        "check",
        str(kb),
        "--logs",
        str(logs),
        "--format",
        "sarif",
        "--output",
        str(sarif_file),
        "--fail-on",
        "none",
        "--no-git",
    )

    assert res.returncode == 0
    sarif = json.loads(sarif_file.read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "FreshGraph"
    assert any(r["ruleId"] == "FG002" for r in sarif["runs"][0]["results"])


def test_cli_check_audits_zip_bundle(tmp_path: Path) -> None:
    kb, _ = _write_kb(tmp_path)
    zip_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for file_path in sorted(kb.rglob("*.md")):
            zf.write(file_path, arcname=file_path.relative_to(kb).as_posix())

    res = _run_cli("check", str(zip_path), "--format", "json", "--fail-on", "none")

    assert res.returncode == 0
    payload = json.loads(res.stdout)
    assert payload["doc_count"] == 2
    assert payload["summary"]["contradictions"] == 1
