"""Unit tests for deterministic staleness scoring and signals."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from freshgraph.bundle import read_dir
from freshgraph.models import Document, GitFileStats
from freshgraph.parser import is_structural_file, parse_document
from freshgraph.staleness import score_documents

NOW = dt.datetime(2026, 11, 28, 0, 0, tzinfo=dt.UTC)
FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "bundles" / "crypto_bitcoin"


def _doc(
    doc_id: str,
    *,
    timestamp: dt.datetime | None = None,
    body: str = "Clean content.",
    extra: dict[str, object] | None = None,
) -> Document:
    return Document(
        id=doc_id,
        rel_path=f"{doc_id}.md",
        bundle="test",
        doc_type=None,
        title=doc_id,
        description=None,
        resource=None,
        timestamp=timestamp,
        tags=[],
        body=body,
        extra=dict(extra or {}),
    )


def test_fresh_clean_document_scores_zero_low_severity() -> None:
    doc = _doc("auth", timestamp=NOW)

    results = score_documents([doc], now=NOW)

    assert len(results) == 1
    res = results[0]
    assert res.staleness_score == 0.0
    assert res.priority_score == 0.0
    assert res.usage_weight == 1.0
    assert res.severity == "low"
    assert res.update_source == "frontmatter"
    assert res.signals == []
    assert res.issues == []


def test_age_decay_scales_linearly_and_caps_at_stale_window() -> None:
    half_old = _doc("half", timestamp=NOW - dt.timedelta(days=90))
    very_old = _doc("old", timestamp=NOW - dt.timedelta(days=360))

    by_id = {r.doc_id: r for r in score_documents([half_old, very_old], now=NOW)}

    assert abs(by_id["half"].staleness_score - 0.225) < 1e-4
    assert by_id["half"].severity == "low"
    assert abs(by_id["old"].staleness_score - 0.45) < 1e-4
    assert by_id["old"].severity == "medium"


def test_frontmatter_deprecation_marks_doc_high_even_when_fresh() -> None:
    docs = [
        _doc("a", timestamp=NOW, extra={"status": "deprecated"}),
        _doc("b", timestamp=NOW, extra={"deprecated": True}),
        _doc("c", timestamp=NOW, extra={"superseded_by": "v2.md"}),
    ]

    results = score_documents(docs, now=NOW)

    for res in results:
        assert res.staleness_score >= 0.60
        assert res.severity == "high"
        assert any(s.kind == "deprecation_marker" for s in res.signals)
        assert any(i.rule == "deprecation_marker" and i.severity == "warning" for i in res.issues)


def test_body_deprecation_and_wip_markers_detected_outside_code_fences() -> None:
    dep_doc = _doc("dep", timestamp=NOW, body="This guide is superseded by v3.")
    wip_doc = _doc("wip", timestamp=NOW, body="TODO: finish the auth section.")
    fenced_doc = _doc(
        "fenced",
        timestamp=NOW,
        body=(
            "```python\n"
            "# TODO: deprecated example inside code block\n"
            "warn('superseded by v2')\n"
            "```\n"
            "~~~\n"
            "FIXME: also fenced\n"
            "~~~\n"
            "Regular clean documentation."
        ),
    )

    by_id = {r.doc_id: r for r in score_documents([dep_doc, wip_doc, fenced_doc], now=NOW)}

    assert abs(by_id["dep"].staleness_score - 0.35) < 1e-4
    assert abs(by_id["wip"].staleness_score - 0.15) < 1e-4
    assert by_id["fenced"].staleness_score == 0.0
    assert by_id["fenced"].signals == []


def test_dangling_links_add_scaled_penalty_and_validation_issues() -> None:
    one_broken = _doc("one", timestamp=NOW, body="See [x](missing1.md).")
    many_broken = _doc(
        "many",
        timestamp=NOW,
        body="[1](m1.md) [2](m2.md) [3](m3.md) [4](m4.md)",
    )

    by_id = {r.doc_id: r for r in score_documents([one_broken, many_broken], now=NOW)}

    assert abs(by_id["one"].staleness_score - 0.05) < 1e-4
    assert len(by_id["one"].issues) == 1
    assert by_id["one"].issues[0].rule == "dangling_link"

    assert abs(by_id["many"].staleness_score - 0.15) < 1e-4
    assert len(by_id["many"].issues) == 4


def test_churn_mismatch_triggers_when_git_commits_lag_frontmatter_timestamp() -> None:
    fm_ts = NOW - dt.timedelta(days=120)
    lagging = _doc("lagging", timestamp=fm_ts)
    single_commit = _doc("single", timestamp=fm_ts)

    git_stats = {
        "lagging.md": GitFileStats(
            rel_path="lagging.md",
            last_commit_at=NOW,
            first_commit_at=fm_ts,
            commit_count=3,
            authors=("Alice",),
            source="git",
        ),
        "single.md": GitFileStats(
            rel_path="single.md",
            last_commit_at=NOW,
            first_commit_at=NOW,
            commit_count=1,
            authors=("Alice",),
            source="git",
        ),
    }

    by_id = {r.doc_id: r for r in score_documents([lagging, single_commit], git_stats, now=NOW)}

    assert any(s.kind == "churn_mismatch" for s in by_id["lagging"].signals)
    assert not any(s.kind == "churn_mismatch" for s in by_id["single"].signals)


def test_linked_neighbor_drift_triggers_when_target_is_much_newer() -> None:
    doc_a = _doc("a", timestamp=NOW - dt.timedelta(days=180), body="Depends on [B](b.md).")
    doc_b = _doc("b", timestamp=NOW - dt.timedelta(days=10), body="Updated API spec.")

    by_id = {r.doc_id: r for r in score_documents([doc_a, doc_b], now=NOW)}

    assert any(s.kind == "linked_neighbor_drift" for s in by_id["a"].signals)
    assert not any(s.kind == "linked_neighbor_drift" for s in by_id["b"].signals)


def test_usage_weights_multiply_priority_score_and_control_sort_order() -> None:
    hot_medium = _doc("hot", timestamp=NOW - dt.timedelta(days=120))  # staleness ~ 0.30
    cold_older = _doc("cold", timestamp=NOW - dt.timedelta(days=180))  # staleness = 0.45

    default_order = [r.doc_id for r in score_documents([hot_medium, cold_older], now=NOW)]
    assert default_order == ["cold", "hot"]

    weighted = score_documents(
        [hot_medium, cold_older],
        now=NOW,
        usage_weights={"hot": 3.0, "cold": 1.0},
    )
    assert [r.doc_id for r in weighted] == ["hot", "cold"]
    assert weighted[0].usage_weight == 3.0
    assert abs(weighted[0].priority_score - 0.9) < 1e-4


def test_document_with_unknown_timestamp_scores_without_error() -> None:
    doc = _doc("undated", timestamp=None)

    results = score_documents([doc], now=NOW)

    assert len(results) == 1
    assert results[0].last_updated_at is None
    assert results[0].update_source == "unknown"
    assert results[0].staleness_score == 0.0


def test_crypto_bitcoin_fixture_scores_deterministically() -> None:
    _, entries = read_dir(FIXTURE_ROOT)
    docs = [
        parse_document(e.rel_path, e.text, bundle="crypto_bitcoin", require_type=True)
        for e in entries
        if not is_structural_file(e.rel_path)
    ]

    results = score_documents(docs, now=NOW)
    by_id = {r.doc_id: r for r in results}

    assert len(results) == 3
    assert results[-1].doc_id == "tables/blocks"
    for broken_id in ("datasets/crypto_bitcoin", "tables/transactions"):
        kinds = {s.kind for s in by_id[broken_id].signals}
        assert {"age", "dangling_link"} <= kinds
