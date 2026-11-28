"""Core domain dataclasses for FreshGraph (zero third-party runtime overhead)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True, frozen=True)
class Document:
    """Parsed Markdown or OKF document."""

    id: str
    rel_path: str
    bundle: str
    doc_type: str | None
    title: str | None
    description: str | None
    resource: str | None
    timestamp: dt.datetime | None
    tags: list[str]
    body: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class RawLink:
    """Extracted Markdown link before target resolution."""

    anchor_text: str
    href: str


@dataclass(slots=True, frozen=True)
class BundleEntry:
    """Raw Markdown file entry read from a directory or archive."""

    rel_path: str
    text: str


@dataclass(slots=True, frozen=True)
class ValidationIssue:
    """Single validation, staleness, or contradiction diagnostic."""

    path: str
    doc_id: str | None
    rule: str
    severity: str  # "error" | "warning" | "info"
    message: str


@dataclass(slots=True)
class BundleValidation:
    """Aggregated structural validation result for a bundle."""

    issues: list[ValidationIssue]
    doc_count: int


@dataclass(slots=True, frozen=True)
class GitFileStats:
    """Per-file commit or mtime history for staleness scoring."""

    rel_path: str
    last_commit_at: dt.datetime | None
    first_commit_at: dt.datetime | None
    commit_count: int
    authors: tuple[str, ...]
    source: str  # "git" | "mtime" | "none"
    is_shallow: bool = False


@dataclass(slots=True, frozen=True)
class StalenessSignal:
    """Single deterministic component explaining part of a document's staleness score."""

    # "age" | "churn_mismatch" | "deprecation_marker" | "dangling_link" | "linked_neighbor_drift"
    kind: str
    weight: float
    message: str
    evidence: str | None = None


@dataclass(slots=True, frozen=True)
class StalenessResult:
    """Aggregated staleness and usage-weighted priority score for one document."""

    doc_id: str
    rel_path: str
    title: str | None
    staleness_score: float
    usage_weight: float
    priority_score: float
    severity: str  # "critical" | "high" | "medium" | "low"
    last_updated_at: dt.datetime | None
    update_source: str  # "frontmatter" | "git" | "mtime" | "unknown"
    signals: list[StalenessSignal]
    issues: list[ValidationIssue]


@dataclass(slots=True, frozen=True)
class RetrievalEvent:
    """Normalized agent retrieval log event mapped to a parent document ID."""

    ts: dt.datetime | None
    doc_id: str
    chunk_id: str | None = None
    query: str | None = None
    rank: int = 1
    score: float | None = None


@dataclass(slots=True, frozen=True)
class DocUsageStats:
    """Aggregated retrieval frequency, rank-weighted hits, and priority multiplier."""

    doc_id: str
    hit_count: int
    weighted_hits: float
    usage_weight: float
    last_retrieved_at: dt.datetime | None
    avg_rank: float


@dataclass(slots=True)
class RetrievalLogSummary:
    """Parsed retrieval log events, per-doc usage multipliers, and validation warnings."""

    events: list[RetrievalEvent]
    stats_by_doc: dict[str, DocUsageStats]
    usage_weights: dict[str, float]
    issues: list[ValidationIssue]
    total_lines: int
    valid_events: int


@dataclass(slots=True, frozen=True)
class CandidatePair:
    """Topically related document pair queued for contradiction checking."""

    doc_a: str
    doc_b: str
    score: float
    reasons: tuple[str, ...]


@dataclass(slots=True, frozen=True)
class Claim:
    """Normalized atomic claim extracted from a document."""

    doc_id: str
    kind: str  # "quantity" | "version" | "date" | "policy"
    subject: str
    normalized_value: str
    raw_value: str
    unit_family: str | None = None
    numeric_value: float | None = None
    snippet: str = ""
    line_no: int = 1


@dataclass(slots=True, frozen=True)
class ContradictionFinding:
    """Detected contradiction between two documents with suggested winner."""

    doc_a: str
    doc_b: str
    kind: str  # "quantity" | "version" | "date" | "policy" | "llm"
    subject: str
    claim_a: str
    claim_b: str
    confidence: float
    suggested_winner: str | None
    winner_reason: str
    source: str  # "rule" | "llm"
    explanation: str


@dataclass(slots=True, frozen=True)
class AuditReport:
    """Complete FreshGraph audit output combining staleness, contradictions, and issues."""

    target: str
    bundle_name: str
    generated_at: dt.datetime
    doc_count: int
    staleness: list[StalenessResult]
    contradictions: list[ContradictionFinding]
    issues: list[ValidationIssue]
    usage_stats: dict[str, DocUsageStats]
