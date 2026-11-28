"""End-to-end audit orchestration and CI gate evaluation."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from pathlib import Path

from freshgraph.adapters.atlas import fetch_atlas_bundle
from freshgraph.bundle import BundleReadError, read_dir, read_zip
from freshgraph.contradictions import OpenAICompatJudge, detect_contradictions
from freshgraph.git_history import extract_git_history, extract_mtime_only
from freshgraph.models import (
    AuditReport,
    BundleEntry,
    Document,
    DocUsageStats,
    ValidationIssue,
)
from freshgraph.parser import (
    InvalidFrontmatterError,
    MissingTypeError,
    derive_id,
    is_structural_file,
    parse_document,
)
from freshgraph.retrieval_logs import load_retrieval_logs
from freshgraph.staleness import StalenessConfig, score_documents

_SEVERITY_RANKS: dict[str, int] = {
    "low": 0,
    "medium": 1,
    "high": 2,
    "critical": 3,
}


def _normalize_now(now: dt.datetime | None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=dt.UTC)
    return now.astimezone(dt.UTC)


def audit_entries(
    entries: Sequence[BundleEntry],
    *,
    target_label: str,
    bundle_name: str,
    disk_root: Path | None = None,
    logs_path: str | Path | None = None,
    stale_days: int = 180,
    use_git: bool = True,
    require_type: bool = False,
    llm_judge: OpenAICompatJudge | None = None,
    now: dt.datetime | None = None,
) -> AuditReport:
    """Run FreshGraph staleness, retrieval-log, and contradiction audit on `BundleEntry` items."""
    now_utc = _normalize_now(now)
    docs: list[Document] = []
    issues: list[ValidationIssue] = []
    id_paths: dict[str, list[str]] = {}

    for entry in entries:
        if is_structural_file(entry.rel_path):
            continue
        doc_id = derive_id(entry.rel_path)
        id_paths.setdefault(doc_id, []).append(entry.rel_path)
        try:
            doc = parse_document(
                entry.rel_path,
                entry.text,
                bundle=bundle_name,
                require_type=require_type,
            )
        except MissingTypeError as exc:
            issues.append(
                ValidationIssue(entry.rel_path, doc_id, "missing_type", "error", str(exc))
            )
            continue
        except InvalidFrontmatterError as exc:
            issues.append(
                ValidationIssue(entry.rel_path, doc_id, "invalid_frontmatter", "error", str(exc))
            )
            continue
        docs.append(doc)

    for doc_id, paths in id_paths.items():
        if len(paths) > 1:
            for dup_path in paths:
                issues.append(
                    ValidationIssue(
                        dup_path,
                        doc_id,
                        "duplicate_id",
                        "error",
                        f"document id {doc_id!r} produced by {len(paths)} files",
                    )
                )

    rel_paths = [d.rel_path for d in docs]
    if disk_root is not None:
        git_stats = extract_git_history(disk_root, rel_paths, use_git=use_git)
    else:
        git_stats = extract_mtime_only(None, rel_paths)

    usage_weights: dict[str, float] | None = None
    usage_stats: dict[str, DocUsageStats] = {}
    if logs_path is not None:
        log_summary = load_retrieval_logs(
            logs_path,
            known_doc_ids={d.id for d in docs},
            now=now_utc,
        )
        usage_weights = log_summary.usage_weights
        usage_stats = log_summary.stats_by_doc
        issues.extend(log_summary.issues)

    staleness = score_documents(
        docs,
        git_stats,
        usage_weights=usage_weights,
        now=now_utc,
        config=StalenessConfig(stale_window_days=stale_days),
    )
    for res in staleness:
        issues.extend(res.issues)

    contradictions = detect_contradictions(docs, git_stats, llm_judge=llm_judge)

    return AuditReport(
        target=target_label,
        bundle_name=bundle_name,
        generated_at=now_utc,
        doc_count=len(docs),
        staleness=staleness,
        contradictions=contradictions,
        issues=issues,
        usage_stats=usage_stats,
    )


def audit_target(
    target: str | Path,
    *,
    logs_path: str | Path | None = None,
    stale_days: int = 180,
    use_git: bool = True,
    require_type: bool = False,
    llm_judge: OpenAICompatJudge | None = None,
    now: dt.datetime | None = None,
) -> AuditReport:
    """Run full FreshGraph audit over a directory or `.zip` bundle."""
    target_path = Path(target)
    disk_root: Path | None = None

    entries: list[BundleEntry]
    if target_path.is_file() and target_path.suffix.lower() == ".zip":
        bundle_name = target_path.stem
        entries = read_zip(target_path.read_bytes())
    elif target_path.is_dir():
        disk_root = target_path
        bundle_name, entries = read_dir(target_path)
    else:
        raise BundleReadError(f"target must be an existing directory or .zip archive: {target}")

    return audit_entries(
        entries,
        target_label=str(target_path),
        bundle_name=bundle_name,
        disk_root=disk_root,
        logs_path=logs_path,
        stale_days=stale_days,
        use_git=use_git,
        require_type=require_type,
        llm_judge=llm_judge,
        now=now,
    )


def audit_atlas(
    atlas_url: str,
    *,
    bundle: str | None = None,
    token: str | None = None,
    logs_path: str | Path | None = None,
    stale_days: int = 180,
    require_type: bool = False,
    llm_judge: OpenAICompatJudge | None = None,
    now: dt.datetime | None = None,
) -> AuditReport:
    """Fetch a Knowledge Atlas `/export.zip` bundle and audit it."""
    bundle_name, entries = fetch_atlas_bundle(atlas_url, bundle=bundle, token=token)
    return audit_entries(
        entries,
        target_label=atlas_url,
        bundle_name=bundle_name,
        disk_root=None,
        logs_path=logs_path,
        stale_days=stale_days,
        use_git=False,
        require_type=require_type,
        llm_judge=llm_judge,
        now=now,
    )


def should_fail_gate(report: AuditReport, fail_on: str) -> tuple[bool, str]:
    """Evaluate `--fail-on` CI gate condition against an `AuditReport`."""
    mode = fail_on.strip().lower()
    if mode == "none":
        return False, "gate disabled (--fail-on none)"

    if mode == "contradiction":
        count = len(report.contradictions)
        return (
            count > 0,
            f"{count} contradiction(s) detected" if count > 0 else "no contradictions detected",
        )

    if mode in {"critical", "high", "medium"}:
        min_rank = _SEVERITY_RANKS[mode]
        breaches = [r for r in report.staleness if _SEVERITY_RANKS.get(r.severity, 0) >= min_rank]
        return (
            len(breaches) > 0,
            f"{len(breaches)} document(s) at severity >= {mode}"
            if breaches
            else f"no documents at severity >= {mode}",
        )

    try:
        threshold = float(mode)
    except ValueError as exc:
        raise ValueError(
            f"invalid --fail-on value {fail_on!r}; expected "
            "none|critical|high|medium|contradiction or float >= 0"
        ) from exc

    if math.isnan(threshold) or math.isinf(threshold) or threshold < 0.0 or threshold > 100.0:
        raise ValueError(f"invalid --fail-on threshold {fail_on!r}; must be in [0.0, 100.0]")

    breaches = [r for r in report.staleness if r.priority_score >= threshold]
    return (
        len(breaches) > 0,
        f"{len(breaches)} document(s) with priority_score >= {threshold}"
        if breaches
        else f"no documents with priority_score >= {threshold}",
    )
