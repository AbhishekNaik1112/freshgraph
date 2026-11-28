"""Unit tests for Markdown & OKF frontmatter parsing."""

from __future__ import annotations

import datetime as dt

import pytest

from freshgraph.parser import (
    InvalidFrontmatterError,
    MissingTypeError,
    derive_id,
    is_structural_file,
    parse_document,
)


def test_parse_minimal_type_only() -> None:
    text = "---\ntype: BigQuery Table\n---\nBody here."
    doc = parse_document("tables/users.md", text, bundle="crypto_bitcoin")
    assert doc.doc_type == "BigQuery Table"
    assert doc.id == "tables/users"
    assert doc.rel_path == "tables/users.md"
    assert doc.bundle == "crypto_bitcoin"
    assert doc.body.strip() == "Body here."
    assert doc.tags == []
    assert doc.title is None
    assert doc.extra == {}


def test_parse_plain_markdown_without_frontmatter_or_type() -> None:
    text = "# Auth Runbook\n\nRotate tokens every 30 days."
    doc = parse_document("runbooks/auth.md", text)
    assert doc.id == "runbooks/auth"
    assert doc.doc_type is None
    assert doc.title == "Auth Runbook"
    assert doc.tags == []
    assert doc.timestamp is None


def test_parse_frontmatter_without_type_succeeds_by_default() -> None:
    text = "---\ntitle: No Type Doc\ntags: [auth, ops]\n---\nBody."
    doc = parse_document("ops.md", text)
    assert doc.doc_type is None
    assert doc.title == "No Type Doc"
    assert doc.tags == ["auth", "ops"]


def test_parse_full_frontmatter_fields() -> None:
    text = (
        "---\n"
        "type: BigQuery Table\n"
        "title: Users\n"
        "description: The users table\n"
        "resource: https://example.com/users\n"
        "tags:\n  - Analytics\n  - Web\n"
        "timestamp: 2026-06-29T00:00:00Z\n"
        "---\n"
        "# Users\n"
    )
    doc = parse_document("users.md", text, bundle="b")
    assert doc.title == "Users"
    assert doc.description == "The users table"
    assert doc.resource == "https://example.com/users"
    assert doc.tags == ["analytics", "web"]
    assert doc.timestamp == dt.datetime(2026, 6, 29, tzinfo=dt.UTC)


def test_missing_type_raises_when_required() -> None:
    with pytest.raises(MissingTypeError):
        parse_document("x.md", "---\ntitle: No type\n---\nbody", bundle="b", require_type=True)


def test_empty_type_raises_when_required() -> None:
    with pytest.raises(MissingTypeError):
        parse_document("x.md", "---\ntype: '   '\n---\nbody", bundle="b", require_type=True)


def test_invalid_yaml_frontmatter_raises() -> None:
    with pytest.raises(InvalidFrontmatterError):
        parse_document("bad.md", "---\ntitle: [unclosed\n---\nbody")


def test_naive_timestamp_normalized_to_utc() -> None:
    text = "---\ntimestamp: 2026-05-01T12:30:00\n---\nBody."
    doc = parse_document("note.md", text)
    assert doc.timestamp == dt.datetime(2026, 5, 1, 12, 30, tzinfo=dt.UTC)
    assert doc.timestamp.tzinfo is dt.UTC


def test_h1_title_fallback_ignores_fenced_code_blocks() -> None:
    text = (
        "```bash\n"
        "# This is a shell comment, not a heading\n"
        "echo hi\n"
        "```\n"
        "~~~\n"
        "# Also fenced\n"
        "~~~\n"
        "# Real Title #\n"
    )
    doc = parse_document("guide.md", text)
    assert doc.title == "Real Title"


def test_derive_id_strips_md_and_normalizes_separators() -> None:
    assert derive_id("tables/users.md") == "tables/users"
    assert derive_id("note.md") == "note"
    assert derive_id("tables\\users.md") == "tables/users"
    assert derive_id("./a/b.md") == "a/b"
    assert derive_id("/a/b.md") == "a/b"


def test_structural_files_detected() -> None:
    assert is_structural_file("index.md")
    assert is_structural_file("datasets/index.md")
    assert is_structural_file("log.md")
    assert not is_structural_file("tables/users.md")


def test_unknown_keys_go_to_extra() -> None:
    text = "---\ntype: T\ncustom_field: 42\nowner: alice\n---\nb"
    doc = parse_document("x.md", text, bundle="b")
    assert doc.extra == {"custom_field": 42, "owner": "alice"}


def test_tags_scalar_and_csv_normalized_to_list() -> None:
    assert parse_document("a.md", "---\ntags: solo\n---\n", "b").tags == ["solo"]
    assert parse_document("b.md", "---\ntags: a, B, a\n---\n", "b").tags == ["a", "b"]
