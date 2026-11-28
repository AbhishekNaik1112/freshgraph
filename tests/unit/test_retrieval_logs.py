"""Unit tests for JSONL retrieval log parsing, chunk normalization, and usage weighting."""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

from freshgraph.models import Document
from freshgraph.retrieval_logs import (
    RetrievalWeightConfig,
    load_retrieval_logs,
    normalize_doc_id,
    parse_retrieval_jsonl,
)
from freshgraph.staleness import score_documents

NOW = dt.datetime(2026, 11, 28, 0, 0, tzinfo=dt.UTC)


def test_normalize_doc_id_strips_fragments_chunk_suffixes_and_md_extension() -> None:
    assert normalize_doc_id("tables/users.md") == "tables/users"
    assert normalize_doc_id("tables/users.md#schema") == "tables/users"
    assert normalize_doc_id("tables/users.md::chunk_0") == "tables/users"
    assert normalize_doc_id("./tables\\users.md::chunk12#top") == "tables/users"
    assert normalize_doc_id("tables/users:chunk-4") == "tables/users"
    assert normalize_doc_id("tables/users@chunk2") == "tables/users"


def test_rank_one_recent_hit_outranks_rank_ten_and_old_hits() -> None:
    lines = [
        json.dumps({"ts": NOW.isoformat(), "doc_id": "doc_a", "rank": 1}),
        json.dumps({"ts": NOW.isoformat(), "doc_id": "doc_b", "rank": 10}),
        json.dumps(
            {
                "ts": (NOW - dt.timedelta(days=60)).isoformat(),
                "doc_id": "doc_c",
                "rank": 1,
            }
        ),
    ]

    summary = parse_retrieval_jsonl(lines, now=NOW)

    stats = summary.stats_by_doc
    assert abs(stats["doc_a"].weighted_hits - 1.0) < 1e-4
    assert abs(stats["doc_a"].usage_weight - round(1.0 + math.log1p(1.0), 4)) < 1e-4
    assert abs(stats["doc_b"].weighted_hits - (1.0 / math.log2(11))) < 1e-4
    assert abs(stats["doc_c"].weighted_hits - 0.25) < 1e-4
    assert summary.usage_weights["doc_a"] > summary.usage_weights["doc_b"]
    assert summary.usage_weights["doc_a"] > summary.usage_weights["doc_c"]


def test_recency_half_life_decays_older_events_exponentially() -> None:
    lines = [
        json.dumps({"ts": (NOW - dt.timedelta(days=30)).isoformat(), "doc_id": "d30", "rank": 1}),
        json.dumps({"ts": (NOW - dt.timedelta(days=60)).isoformat(), "doc_id": "d60", "rank": 1}),
    ]

    summary = parse_retrieval_jsonl(
        lines,
        now=NOW,
        config=RetrievalWeightConfig(half_life_days=30.0),
    )

    assert abs(summary.stats_by_doc["d30"].weighted_hits - 0.5) < 1e-4
    assert abs(summary.stats_by_doc["d60"].weighted_hits - 0.25) < 1e-4


def test_multiple_chunks_aggregate_to_parent_doc_with_avg_rank_and_last_retrieved() -> None:
    older = NOW - dt.timedelta(days=5)
    newer = NOW - dt.timedelta(hours=2)
    lines = [
        json.dumps({"ts": older.isoformat(), "chunk_id": "guides/auth.md::chunk0", "rank": 1}),
        json.dumps({"ts": newer.isoformat(), "chunk_id": "guides/auth.md#oauth", "rank": 3}),
    ]

    summary = parse_retrieval_jsonl(lines, now=NOW)

    assert list(summary.stats_by_doc) == ["guides/auth"]
    auth = summary.stats_by_doc["guides/auth"]
    assert auth.hit_count == 2
    assert abs(auth.avg_rank - 2.0) < 1e-4
    assert auth.last_retrieved_at == newer


def test_malformed_jsonl_lines_emit_warning_issues_without_aborting() -> None:
    lines = [
        json.dumps({"ts": NOW.isoformat(), "doc_id": "good1", "rank": 1}),
        "{bad json",
        "[1, 2, 3]",
        json.dumps({"query": "no doc id"}),
        json.dumps({"doc_id": "bad_rank_zero", "rank": 0}),
        json.dumps({"doc_id": "bad_rank_bool", "rank": True}),
        json.dumps({"doc_id": "bad_ts", "ts": "not-a-date", "rank": 1}),
        json.dumps({"ts": NOW.isoformat(), "doc_id": "good2", "rank": 2}),
    ]

    summary = parse_retrieval_jsonl(lines, source_path="logs/agent.jsonl", now=NOW)

    assert summary.valid_events == 2
    assert set(summary.usage_weights) == {"good1", "good2"}
    rules = {i.rule for i in summary.issues}
    assert "malformed_log_line" in rules
    assert "invalid_log_rank" in rules
    assert "invalid_log_timestamp" in rules
    assert all(i.severity == "warning" for i in summary.issues)


def test_unmatched_doc_ids_emit_warnings_when_known_doc_ids_provided() -> None:
    lines = [
        json.dumps({"ts": NOW.isoformat(), "doc_id": "auth", "rank": 1}),
        json.dumps({"ts": NOW.isoformat(), "doc_id": "ghost", "rank": 1}),
    ]

    summary = parse_retrieval_jsonl(lines, known_doc_ids={"auth"}, now=NOW)

    assert "auth" in summary.usage_weights
    assert "ghost" not in summary.usage_weights
    unmatched = [i for i in summary.issues if i.rule == "unmatched_log_doc"]
    assert len(unmatched) == 1
    assert unmatched[0].doc_id == "ghost"
    assert unmatched[0].severity == "warning"


def test_unix_epoch_timestamps_and_missing_ts_handled_cleanly() -> None:
    epoch = NOW.timestamp()
    lines = [
        json.dumps({"ts": epoch, "doc_id": "epoch_doc", "rank": 1}),
        json.dumps({"doc_id": "no_ts_doc", "rank": 1}),
    ]

    summary = parse_retrieval_jsonl(lines, now=NOW)

    assert summary.issues == []
    assert summary.events[0].ts == NOW
    assert summary.events[1].ts is None
    assert abs(summary.stats_by_doc["no_ts_doc"].weighted_hits - 1.0) < 1e-4


def test_empty_log_produces_empty_weights_and_zero_issues() -> None:
    summary = parse_retrieval_jsonl(["", "   \n", "\t"], now=NOW)

    assert summary.valid_events == 0
    assert summary.events == []
    assert summary.usage_weights == {}
    assert summary.issues == []


def test_load_retrieval_logs_reads_file_and_integrates_with_score_documents(
    tmp_path: Path,
) -> None:
    hot_doc = Document(
        id="hot",
        rel_path="hot.md",
        bundle="b",
        doc_type=None,
        title="Hot",
        description=None,
        resource=None,
        timestamp=NOW - dt.timedelta(days=120),
        tags=[],
        body="Auth instructions.",
    )
    cold_doc = Document(
        id="cold",
        rel_path="cold.md",
        bundle="b",
        doc_type=None,
        title="Cold",
        description=None,
        resource=None,
        timestamp=NOW - dt.timedelta(days=180),
        tags=[],
        body="Archive instructions.",
    )
    log_file = tmp_path / "retrieval.jsonl"
    log_entries = [
        json.dumps({"ts": NOW.isoformat(), "chunk_id": "hot.md::chunk0", "rank": 1})
        for _ in range(5)
    ]
    log_file.write_text("\n".join(log_entries) + "\n", encoding="utf-8")

    unweighted = score_documents([hot_doc, cold_doc], now=NOW)
    assert all(r.usage_weight == 1.0 for r in unweighted)
    assert [r.doc_id for r in unweighted] == ["cold", "hot"]

    summary = load_retrieval_logs(log_file, known_doc_ids={"hot", "cold"}, now=NOW)
    weighted = score_documents(
        [hot_doc, cold_doc],
        now=NOW,
        usage_weights=summary.usage_weights,
    )
    assert [r.doc_id for r in weighted] == ["hot", "cold"]
    assert weighted[0].usage_weight > 2.0
    assert weighted[1].usage_weight == 1.0
