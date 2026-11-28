"""Unit tests for audit orchestration, CI gate evaluation, and report renderers."""

from __future__ import annotations

import datetime as dt
import json
import zipfile
from pathlib import Path

import pytest

from freshgraph.audit import audit_target, should_fail_gate
from freshgraph.reporters import (
    render_console,
    render_json,
    render_markdown,
    render_sarif,
)

NOW = dt.datetime(2026, 11, 28, 0, 0, tzinfo=dt.UTC)


def _create_sample_kb(root: Path) -> Path:
    docs_dir = root / "kb"
    docs_dir.mkdir()
    (docs_dir / "active.md").write_text(
        "---\ntitle: Active Timeout\ntimestamp: 2026-11-20T00:00:00Z\ntags: [api]\n---\n"
        "Request timeout is 30s.\n",
        encoding="utf-8",
    )
    (docs_dir / "legacy.md").write_text(
        "---\ntitle: Legacy Timeout\ntimestamp: 2025-01-01T00:00:00Z\n"
        "status: deprecated\ntags: [api]\n---\n"
        "Request timeout is 5000ms. See [missing](missing.md).\n",
        encoding="utf-8",
    )
    (docs_dir / "broken.md").write_text(
        "---\ntitle: [bad yaml\n---\nBroken.\n",
        encoding="utf-8",
    )
    log_file = root / "logs.jsonl"
    log_file.write_text(
        json.dumps({"ts": NOW.isoformat(), "doc_id": "legacy", "rank": 1}) + "\n",
        encoding="utf-8",
    )
    return docs_dir


def test_audit_target_directory_and_zip_produce_consistent_reports(tmp_path: Path) -> None:
    docs_dir = _create_sample_kb(tmp_path)
    log_file = tmp_path / "logs.jsonl"

    dir_report = audit_target(docs_dir, logs_path=log_file, use_git=False, now=NOW)

    assert dir_report.doc_count == 2
    assert len(dir_report.contradictions) == 1
    assert (dir_report.contradictions[0].doc_a, dir_report.contradictions[0].doc_b) == (
        "active",
        "legacy",
    )
    assert dir_report.staleness[0].doc_id == "legacy"
    assert dir_report.staleness[0].usage_weight > 1.0
    assert any(i.rule == "invalid_frontmatter" for i in dir_report.issues)

    zip_path = tmp_path / "kb.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for file_path in sorted(docs_dir.rglob("*.md")):
            zf.write(file_path, arcname=file_path.relative_to(docs_dir).as_posix())

    zip_report = audit_target(zip_path, logs_path=log_file, use_git=False, now=NOW)
    assert zip_report.doc_count == dir_report.doc_count
    assert len(zip_report.contradictions) == len(dir_report.contradictions)
    assert zip_report.staleness[0].doc_id == "legacy"


def test_should_fail_gate_evaluates_all_thresholds_and_rejects_invalid(tmp_path: Path) -> None:
    docs_dir = _create_sample_kb(tmp_path)
    report = audit_target(docs_dir, logs_path=tmp_path / "logs.jsonl", use_git=False, now=NOW)

    assert should_fail_gate(report, "none")[0] is False
    assert should_fail_gate(report, "critical")[0] is True
    assert should_fail_gate(report, "high")[0] is True
    assert should_fail_gate(report, "medium")[0] is True
    assert should_fail_gate(report, "contradiction")[0] is True
    assert should_fail_gate(report, "0.5")[0] is True
    assert should_fail_gate(report, "99.0")[0] is False

    with pytest.raises(ValueError, match="invalid --fail-on"):
        should_fail_gate(report, "bogus")


def test_render_json_contains_complete_summary_staleness_contradictions_and_issues(
    tmp_path: Path,
) -> None:
    docs_dir = _create_sample_kb(tmp_path)
    report = audit_target(docs_dir, logs_path=tmp_path / "logs.jsonl", use_git=False, now=NOW)

    payload = json.loads(render_json(report))

    assert payload["doc_count"] == 2
    assert payload["summary"]["contradictions"] == 1
    assert payload["summary"]["stale_high_or_critical"] >= 1
    assert payload["staleness"][0]["doc_id"] == "legacy"
    assert payload["contradictions"][0]["kind"] == "quantity"
    assert any(issue["rule"] == "invalid_frontmatter" for issue in payload["issues"])


def test_render_markdown_formats_tables_and_sections(tmp_path: Path) -> None:
    docs_dir = _create_sample_kb(tmp_path)
    report = audit_target(docs_dir, logs_path=tmp_path / "logs.jsonl", use_git=False, now=NOW)

    md = render_markdown(report)

    assert "# FreshGraph Audit Report" in md
    assert "| Doc | Severity |" in md
    assert "`legacy`" in md
    assert "`active`" in md
    assert "## Contradictions" in md


def test_render_console_outputs_rich_summary_without_error(tmp_path: Path) -> None:
    docs_dir = _create_sample_kb(tmp_path)
    report = audit_target(docs_dir, logs_path=tmp_path / "logs.jsonl", use_git=False, now=NOW)

    text = render_console(report)

    assert "FreshGraph Audit" in text
    assert "legacy" in text
    assert "active" in text


def test_render_sarif_conforms_to_oasis_sarif_2_1_0_schema(tmp_path: Path) -> None:
    docs_dir = _create_sample_kb(tmp_path)
    report = audit_target(docs_dir, logs_path=tmp_path / "logs.jsonl", use_git=False, now=NOW)

    sarif = json.loads(render_sarif(report))

    assert sarif["$schema"] == "https://json.schemastore.org/sarif-2.1.0.json"
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"]) == 1

    driver = sarif["runs"][0]["tool"]["driver"]
    assert driver["name"] == "FreshGraph"
    assert driver["version"]
    rule_ids = [r["id"] for r in driver["rules"]]
    assert rule_ids == ["FG001", "FG002", "FG003", "FG004"]
    assert len(set(rule_ids)) == 4

    results = sarif["runs"][0]["results"]
    assert results
    for res in results:
        assert res["ruleId"] in rule_ids
        assert res["level"] in {"error", "warning", "note", "none"}
        assert res["message"]["text"]
        loc = res["locations"][0]["physicalLocation"]
        uri = loc["artifactLocation"]["uri"]
        assert "\\" not in uri
        assert loc["region"]["startLine"] >= 1

    contradiction_results = [r for r in results if r["ruleId"] == "FG002"]
    assert len(contradiction_results) == 1
    assert contradiction_results[0]["relatedLocations"][0]["physicalLocation"]["artifactLocation"][
        "uri"
    ]
