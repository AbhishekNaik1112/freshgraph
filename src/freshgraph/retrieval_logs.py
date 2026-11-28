"""JSONL retrieval log ingestor, chunk-to-doc normalization, and usage weighting."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from freshgraph.models import DocUsageStats, RetrievalEvent, RetrievalLogSummary, ValidationIssue
from freshgraph.parser import derive_id

_TRAILING_CHUNK_RE = re.compile(r"[:@]chunk[_-]?\d+$", re.IGNORECASE)


@dataclass(slots=True, frozen=True)
class RetrievalWeightConfig:
    """Configuration for rank decay and recency half-life weighting."""

    half_life_days: float = 30.0
    default_rank: int = 1
    max_usage_weight: float | None = None


def normalize_doc_id(raw_id: str) -> str:
    """Map a chunk ID, anchor href, or file path to a canonical document ID."""
    cleaned = raw_id.strip().replace("\\", "/")
    cleaned = cleaned.split("#", 1)[0]
    cleaned = cleaned.split("::", 1)[0]
    cleaned = _TRAILING_CHUNK_RE.sub("", cleaned)
    return derive_id(cleaned)


def _normalize_now(now: dt.datetime | None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=dt.UTC)
    return now.astimezone(dt.UTC)


def _parse_ts(raw: Any) -> dt.datetime | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("timestamp cannot be a boolean")
    if isinstance(raw, (int, float)):
        return dt.datetime.fromtimestamp(float(raw), tz=dt.UTC)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=dt.UTC)
        return parsed.astimezone(dt.UTC)
    raise ValueError(f"unsupported timestamp type: {type(raw).__name__}")


def compute_usage_stats(
    events: Sequence[RetrievalEvent],
    *,
    now: dt.datetime | None = None,
    config: RetrievalWeightConfig | None = None,
) -> dict[str, DocUsageStats]:
    """Compute rank- and recency-decayed usage multipliers per document ID."""
    cfg = config or RetrievalWeightConfig()
    now_utc = _normalize_now(now)

    hits_count: dict[str, int] = {}
    rank_sum: dict[str, int] = {}
    weighted_sum: dict[str, float] = {}
    latest_ts: dict[str, dt.datetime | None] = {}

    for ev in events:
        rank_factor = 1.0 / math.log2(ev.rank + 1)
        if ev.ts is None or cfg.half_life_days <= 0.0:
            recency_factor = 1.0
        else:
            age_days = max(0.0, (now_utc - ev.ts).total_seconds() / 86400.0)
            recency_factor = 0.5 ** (age_days / cfg.half_life_days)

        doc_id = ev.doc_id
        hits_count[doc_id] = hits_count.get(doc_id, 0) + 1
        rank_sum[doc_id] = rank_sum.get(doc_id, 0) + ev.rank
        weighted_sum[doc_id] = weighted_sum.get(doc_id, 0.0) + (rank_factor * recency_factor)

        prev_ts = latest_ts.get(doc_id)
        if ev.ts is not None and (prev_ts is None or ev.ts > prev_ts):
            latest_ts[doc_id] = ev.ts
        elif doc_id not in latest_ts:
            latest_ts[doc_id] = None

    stats: dict[str, DocUsageStats] = {}
    for doc_id, count in hits_count.items():
        w_hits = round(weighted_sum[doc_id], 4)
        multiplier = round(1.0 + math.log1p(weighted_sum[doc_id]), 4)
        if cfg.max_usage_weight is not None:
            multiplier = min(multiplier, cfg.max_usage_weight)
        stats[doc_id] = DocUsageStats(
            doc_id=doc_id,
            hit_count=count,
            weighted_hits=w_hits,
            usage_weight=multiplier,
            last_retrieved_at=latest_ts[doc_id],
            avg_rank=round(rank_sum[doc_id] / count, 4),
        )
    return stats


def parse_retrieval_jsonl(
    lines: Iterable[str],
    *,
    source_path: str = "<logs>",
    known_doc_ids: Collection[str] | None = None,
    now: dt.datetime | None = None,
    config: RetrievalWeightConfig | None = None,
) -> RetrievalLogSummary:
    """Parse retrieval log JSONL lines into usage weights, collecting malformed-line warnings."""
    cfg = config or RetrievalWeightConfig()
    events: list[RetrievalEvent] = []
    issues: list[ValidationIssue] = []
    total_lines = 0

    for lineno, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue
        total_lines += 1

        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            issues.append(
                ValidationIssue(
                    path=source_path,
                    doc_id=None,
                    rule="malformed_log_line",
                    severity="warning",
                    message=f"line {lineno}: invalid JSON ({exc.msg})",
                )
            )
            continue

        if not isinstance(payload, dict):
            issues.append(
                ValidationIssue(
                    path=source_path,
                    doc_id=None,
                    rule="malformed_log_line",
                    severity="warning",
                    message=f"line {lineno}: expected JSON object",
                )
            )
            continue

        raw_doc = payload.get("doc_id")
        raw_chunk = payload.get("chunk_id")
        raw_target = raw_doc if isinstance(raw_doc, str) and raw_doc.strip() else raw_chunk
        if not isinstance(raw_target, str) or not raw_target.strip():
            issues.append(
                ValidationIssue(
                    path=source_path,
                    doc_id=None,
                    rule="malformed_log_line",
                    severity="warning",
                    message=f"line {lineno}: missing non-empty `doc_id` or `chunk_id`",
                )
            )
            continue

        doc_id = normalize_doc_id(raw_target)
        if not doc_id:
            issues.append(
                ValidationIssue(
                    path=source_path,
                    doc_id=None,
                    rule="malformed_log_line",
                    severity="warning",
                    message=f"line {lineno}: normalized document ID is empty",
                )
            )
            continue

        try:
            ts = _parse_ts(payload.get("ts"))
        except ValueError as exc:
            issues.append(
                ValidationIssue(
                    path=source_path,
                    doc_id=doc_id,
                    rule="invalid_log_timestamp",
                    severity="warning",
                    message=f"line {lineno}: invalid timestamp ({exc})",
                )
            )
            continue

        raw_rank = payload.get("rank", cfg.default_rank)
        if raw_rank is None:
            rank = cfg.default_rank
        elif isinstance(raw_rank, bool) or not isinstance(raw_rank, int) or raw_rank < 1:
            issues.append(
                ValidationIssue(
                    path=source_path,
                    doc_id=doc_id,
                    rule="invalid_log_rank",
                    severity="warning",
                    message=f"line {lineno}: rank must be an integer >= 1 (got {raw_rank!r})",
                )
            )
            continue
        else:
            rank = raw_rank

        raw_score = payload.get("score")
        score: float | None = None
        if raw_score is not None:
            if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
                issues.append(
                    ValidationIssue(
                        path=source_path,
                        doc_id=doc_id,
                        rule="malformed_log_line",
                        severity="warning",
                        message=f"line {lineno}: score must be numeric (got {raw_score!r})",
                    )
                )
                continue
            score = float(raw_score)

        if known_doc_ids is not None and doc_id not in known_doc_ids:
            issues.append(
                ValidationIssue(
                    path=source_path,
                    doc_id=doc_id,
                    rule="unmatched_log_doc",
                    severity="warning",
                    message=f"line {lineno}: document {doc_id!r} not found in bundle",
                )
            )
            continue

        raw_query = payload.get("query")
        query = raw_query.strip() if isinstance(raw_query, str) and raw_query.strip() else None
        chunk_id = raw_chunk.strip() if isinstance(raw_chunk, str) and raw_chunk.strip() else None

        events.append(
            RetrievalEvent(
                ts=ts,
                doc_id=doc_id,
                chunk_id=chunk_id,
                query=query,
                rank=rank,
                score=score,
            )
        )

    stats_by_doc = compute_usage_stats(events, now=now, config=cfg)
    usage_weights = {doc_id: st.usage_weight for doc_id, st in stats_by_doc.items()}
    return RetrievalLogSummary(
        events=events,
        stats_by_doc=stats_by_doc,
        usage_weights=usage_weights,
        issues=issues,
        total_lines=total_lines,
        valid_events=len(events),
    )


def load_retrieval_logs(
    log_path: str | Path,
    *,
    known_doc_ids: Collection[str] | None = None,
    now: dt.datetime | None = None,
    config: RetrievalWeightConfig | None = None,
) -> RetrievalLogSummary:
    """Load and parse a UTF-8 JSONL retrieval log file."""
    path = Path(log_path)
    with path.open("r", encoding="utf-8") as handle:
        return parse_retrieval_jsonl(
            handle,
            source_path=str(path),
            known_doc_ids=known_doc_ids,
            now=now,
            config=config,
        )
