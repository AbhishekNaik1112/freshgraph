"""Deterministic, explainable staleness scoring for Markdown/OKF documents."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from freshgraph.links import resolved_links
from freshgraph.models import (
    Document,
    GitFileStats,
    StalenessResult,
    StalenessSignal,
    ValidationIssue,
)

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_BODY_DEPRECATION_RE = re.compile(
    r"\b(deprecated|superseded\s+by|no\s+longer\s+supported|obsolete)\b",
    re.IGNORECASE,
)
_BODY_WIP_RE = re.compile(
    r"(\bTODO\b|\bFIXME\b|\bOUTDATED\b|status:\s*draft\b)",
    re.IGNORECASE,
)


@dataclass(slots=True, frozen=True)
class StalenessConfig:
    """Configurable thresholds and component weights for staleness scoring."""

    stale_window_days: int = 180
    churn_gap_days: int = 90
    neighbor_drift_days: int = 90
    age_weight: float = 0.45
    frontmatter_deprecation_weight: float = 0.60
    body_deprecation_weight: float = 0.35
    body_wip_weight: float = 0.15
    dangling_link_weight: float = 0.15
    churn_mismatch_weight: float = 0.15
    neighbor_drift_weight: float = 0.10


def _strip_fenced_code_blocks(body: str) -> str:
    """Remove triple-backtick and triple-tilde fenced blocks before marker scanning."""
    kept: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    for line in body.splitlines():
        match = _FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
                continue
            if marker[0] == fence_char and len(marker) >= fence_len:
                fence_char = None
                fence_len = 0
                continue
        if fence_char is None:
            kept.append(line)
    return "\n".join(kept)


def _resolve_last_updated(
    doc: Document,
    stats: GitFileStats | None,
) -> tuple[dt.datetime | None, str]:
    if doc.timestamp is not None:
        return doc.timestamp, "frontmatter"
    if stats is not None and stats.last_commit_at is not None:
        return stats.last_commit_at, stats.source
    return None, "unknown"


def _severity_for_score(score: float) -> str:
    if score >= 0.80:
        return "critical"
    if score >= 0.60:
        return "high"
    if score >= 0.35:
        return "medium"
    return "low"


def _detect_deprecation_marker(
    doc: Document,
    config: StalenessConfig,
) -> tuple[float, str, str] | None:
    """Return `(weight, message, evidence)` for the strongest deprecation/WIP signal."""
    best_weight = 0.0
    best_msg = ""
    best_ev = ""

    status_val = str(doc.extra.get("status", "")).strip().lower()
    superseded_raw = doc.extra.get("superseded_by")
    has_superseded = superseded_raw is not None and bool(str(superseded_raw).strip())

    if doc.extra.get("deprecated") is True:
        best_weight = config.frontmatter_deprecation_weight
        best_msg = "frontmatter marks document as deprecated=true"
        best_ev = "deprecated: true"
    elif status_val in {"deprecated", "archived", "obsolete"}:
        best_weight = config.frontmatter_deprecation_weight
        best_msg = f"frontmatter status is {status_val!r}"
        best_ev = f"status: {status_val}"
    elif has_superseded:
        best_weight = config.frontmatter_deprecation_weight
        best_msg = f"frontmatter marks document superseded_by {str(superseded_raw).strip()!r}"
        best_ev = f"superseded_by: {str(superseded_raw).strip()}"

    clean_body = _strip_fenced_code_blocks(doc.body)
    dep_match = _BODY_DEPRECATION_RE.search(clean_body)
    if dep_match and config.body_deprecation_weight > best_weight:
        best_weight = config.body_deprecation_weight
        phrase = dep_match.group(0)
        best_msg = f"body contains deprecation marker {phrase!r}"
        best_ev = phrase

    wip_match = _BODY_WIP_RE.search(clean_body)
    if wip_match and config.body_wip_weight > best_weight:
        best_weight = config.body_wip_weight
        phrase = wip_match.group(0)
        best_msg = f"body contains WIP/outdated marker {phrase!r}"
        best_ev = phrase

    if best_weight <= 0.0:
        return None
    capped = min(best_weight, config.frontmatter_deprecation_weight)
    return capped, best_msg, best_ev


def score_documents(
    docs: Sequence[Document],
    git_stats: Mapping[str, GitFileStats] | None = None,
    *,
    usage_weights: Mapping[str, float] | None = None,
    now: dt.datetime | None = None,
    config: StalenessConfig | None = None,
) -> list[StalenessResult]:
    """Compute deterministic staleness and usage-weighted priority scores for `docs`."""
    cfg = config or StalenessConfig()
    stats_map = git_stats or {}
    if now is None:
        now_utc = dt.datetime.now(dt.UTC)
    elif now.tzinfo is None:
        now_utc = now.replace(tzinfo=dt.UTC)
    else:
        now_utc = now.astimezone(dt.UTC)

    known_ids = {d.id for d in docs}
    doc_updated: dict[str, tuple[dt.datetime | None, str]] = {
        d.id: _resolve_last_updated(d, stats_map.get(d.rel_path)) for d in docs
    }

    results: list[StalenessResult] = []
    for doc in docs:
        signals: list[StalenessSignal] = []
        issues: list[ValidationIssue] = []
        stats = stats_map.get(doc.rel_path)
        last_updated_at, update_source = doc_updated[doc.id]

        # 1. Age decay
        if last_updated_at is not None and cfg.stale_window_days > 0:
            age_days = max(0.0, (now_utc - last_updated_at).total_seconds() / 86400.0)
            if age_days > 0.0:
                age_w = round(cfg.age_weight * min(1.0, age_days / cfg.stale_window_days), 4)
                if age_w > 0.0:
                    signals.append(
                        StalenessSignal(
                            kind="age",
                            weight=age_w,
                            message=f"last updated {int(age_days)}d ago ({update_source})",
                            evidence=last_updated_at.isoformat(),
                        )
                    )

        # 2. Deprecation & WIP markers
        marker = _detect_deprecation_marker(doc, cfg)
        if marker is not None:
            m_weight, m_msg, m_ev = marker
            signals.append(
                StalenessSignal(
                    kind="deprecation_marker",
                    weight=round(m_weight, 4),
                    message=m_msg,
                    evidence=m_ev,
                )
            )
            issues.append(
                ValidationIssue(
                    path=doc.rel_path,
                    doc_id=doc.id,
                    rule="deprecation_marker",
                    severity="warning",
                    message=m_msg,
                )
            )

        # 3. Dangling internal links & valid neighbor tracking
        links = resolved_links(doc.id, doc.body)
        broken_targets = [target for target, _ in links if target not in known_ids]
        for target in broken_targets:
            issues.append(
                ValidationIssue(
                    path=doc.rel_path,
                    doc_id=doc.id,
                    rule="dangling_link",
                    severity="warning",
                    message=f"link target {target!r} not found in bundle",
                )
            )
        if broken_targets:
            link_w = round(cfg.dangling_link_weight * min(1.0, len(broken_targets) / 3.0), 4)
            signals.append(
                StalenessSignal(
                    kind="dangling_link",
                    weight=link_w,
                    message=f"{len(broken_targets)} dangling internal link(s)",
                    evidence=", ".join(broken_targets[:3]),
                )
            )

        # 4. Churn mismatch (git kept changing without updating frontmatter timestamp)
        if (
            doc.timestamp is not None
            and stats is not None
            and stats.source == "git"
            and stats.commit_count >= 2
            and stats.last_commit_at is not None
        ):
            gap_days = (stats.last_commit_at - doc.timestamp).total_seconds() / 86400.0
            if gap_days >= cfg.churn_gap_days:
                signals.append(
                    StalenessSignal(
                        kind="churn_mismatch",
                        weight=round(cfg.churn_mismatch_weight, 4),
                        message=(
                            f"git modified {int(gap_days)}d after frontmatter timestamp "
                            f"({stats.commit_count} commits)"
                        ),
                        evidence=stats.last_commit_at.isoformat(),
                    )
                )

        # 5. Linked neighbor drift
        if last_updated_at is not None:
            neighbor_dates = [
                doc_updated[target][0]
                for target, _ in links
                if target in known_ids and target != doc.id and doc_updated[target][0] is not None
            ]
            newest_neighbor = max((d for d in neighbor_dates if d is not None), default=None)
            if newest_neighbor is not None:
                drift_days = (newest_neighbor - last_updated_at).total_seconds() / 86400.0
                if drift_days >= cfg.neighbor_drift_days:
                    signals.append(
                        StalenessSignal(
                            kind="linked_neighbor_drift",
                            weight=round(cfg.neighbor_drift_weight, 4),
                            message=f"linked neighbor updated {int(drift_days)}d more recently",
                            evidence=newest_neighbor.isoformat(),
                        )
                    )

        staleness_score = min(1.0, round(sum(s.weight for s in signals), 4))
        usage_w = usage_weights.get(doc.id, 1.0) if usage_weights else 1.0
        priority_score = round(staleness_score * usage_w, 4)

        results.append(
            StalenessResult(
                doc_id=doc.id,
                rel_path=doc.rel_path,
                title=doc.title,
                staleness_score=staleness_score,
                usage_weight=usage_w,
                priority_score=priority_score,
                severity=_severity_for_score(staleness_score),
                last_updated_at=last_updated_at,
                update_source=update_source,
                signals=signals,
                issues=issues,
            )
        )

    results.sort(key=lambda r: (-r.priority_score, -r.staleness_score, r.doc_id))
    return results
