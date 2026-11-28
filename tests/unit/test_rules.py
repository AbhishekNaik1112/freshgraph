"""Unit tests for structural bundle validation rules."""

from __future__ import annotations

from pathlib import Path

from freshgraph.bundle import read_dir
from freshgraph.models import BundleEntry
from freshgraph.rules import validate_bundle

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "bundles" / "crypto_bitcoin"


def test_valid_bundle_no_issues() -> None:
    result = validate_bundle(
        [
            ("a.md", "# Doc A\nsee [b](b.md)"),
            ("b.md", "---\ntype: Doc\n---\nok"),
        ]
    )
    assert result.issues == []
    assert result.doc_count == 2


def test_missing_type_allowed_by_default_and_error_when_required() -> None:
    entries = [("plain.md", "---\ntitle: no type\n---\nx")]
    relaxed = validate_bundle(entries)
    assert relaxed.issues == []
    assert relaxed.doc_count == 1

    strict = validate_bundle(entries, require_type=True)
    assert len(strict.issues) == 1
    issue = strict.issues[0]
    assert issue.rule == "missing_type"
    assert issue.severity == "error"
    assert issue.path == "plain.md"
    assert strict.doc_count == 0


def test_dangling_link_is_warning() -> None:
    result = validate_bundle([("a.md", "# A\nsee [ghost](ghost.md)")])
    assert len(result.issues) == 1
    issue = result.issues[0]
    assert issue.rule == "dangling_link"
    assert issue.severity == "warning"
    assert issue.doc_id == "a"


def test_structural_files_skipped() -> None:
    result = validate_bundle(
        [
            ("index.md", "no frontmatter, just links to [a](a.md)"),
            ("a.md", "---\ntype: Doc\n---\nx"),
        ]
    )
    assert result.issues == []
    assert result.doc_count == 1


def test_duplicate_id_is_error() -> None:
    result = validate_bundle(
        [
            ("a.md", "# First\n"),
            ("./a.md", "# Second\n"),
        ]
    )
    assert any(i.rule == "duplicate_id" and i.severity == "error" for i in result.issues)


def test_bundle_entry_input_and_invalid_frontmatter() -> None:
    entries = [BundleEntry("broken.md", "---\ntitle: [bad\n---\nhi")]
    result = validate_bundle(entries)
    assert len(result.issues) == 1
    assert result.issues[0].rule == "invalid_frontmatter"
    assert result.issues[0].severity == "error"


def test_crypto_bitcoin_fixture_validation() -> None:
    bundle_name, entries = read_dir(FIXTURE_ROOT)
    assert bundle_name == "crypto_bitcoin"
    assert len(entries) == 6  # 3 concept docs + 3 structural index.md files

    result = validate_bundle(entries, require_type=True)
    assert result.doc_count == 3
    assert len(result.issues) == 6
    assert all(i.rule == "dangling_link" and i.severity == "warning" for i in result.issues)
    assert {i.doc_id for i in result.issues} == {"datasets/crypto_bitcoin", "tables/transactions"}
    dangling_targets = {i.message for i in result.issues}
    assert any("tables/inputs" in msg for msg in dangling_targets)
    assert any("tables/outputs" in msg for msg in dangling_targets)
