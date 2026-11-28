"""Unit tests for Markdown link extraction and target resolution."""

from __future__ import annotations

from freshgraph.links import extract_links, resolve_target, resolved_links
from freshgraph.models import RawLink


def test_extract_single_link() -> None:
    links = extract_links("See [Users](tables/users.md) for detail.")
    assert links == [RawLink(anchor_text="Users", href="tables/users.md")]


def test_extract_multiple_links() -> None:
    links = extract_links("[A](a.md) and [B](b.md)")
    assert [ln.href for ln in links] == ["a.md", "b.md"]
    assert [ln.anchor_text for ln in links] == ["A", "B"]


def test_images_are_not_links() -> None:
    assert extract_links("![alt](pic.png)") == []


def test_body_without_links_returns_empty() -> None:
    assert extract_links("no links here") == []


def test_resolve_relative_against_source_dir() -> None:
    assert resolve_target("tables/users", "orders.md") == "tables/orders"
    assert resolve_target("tables/users", "../datasets/bitcoin.md") == "datasets/bitcoin"


def test_resolve_strips_md_and_fragments() -> None:
    assert resolve_target("a", "b.md") == "b"
    assert resolve_target("tables/users", "orders.md#schema") == "tables/orders"


def test_resolve_absolute_bundle_path() -> None:
    assert resolve_target("tables/users", "/datasets/x.md") == "datasets/x"


def test_ignore_external_and_anchor_links() -> None:
    assert resolve_target("a", "https://example.com/x") is None
    assert resolve_target("a", "http://example.com") is None
    assert resolve_target("a", "mailto:foo@bar.com") is None
    assert resolve_target("a", "#section") is None


def test_resolve_cross_repo_at_syntax() -> None:
    assert (
        resolve_target("frontend/app", "@backend-api/security/jwt.md#claims")
        == "backend-api/security/jwt"
    )


def test_resolved_links_end_to_end() -> None:
    body = "Check [Orders](orders.md#v2) and [Docs](https://example.com) and [Home](#top)."
    assert resolved_links("tables/users", body) == [("tables/orders", "Orders")]
