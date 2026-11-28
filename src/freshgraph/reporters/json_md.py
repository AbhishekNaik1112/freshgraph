"""JSON and Markdown report renderers for FreshGraph."""

from __future__ import annotations

import json
from typing import Any

from freshgraph.models import AuditReport


def report_to_dict(report: AuditReport) -> dict[str, Any]:
    """Convert an `AuditReport` into a JSON-serializable dictionary."""
    stale_high = sum(1 for r in report.staleness if r.severity in {"critical", "high"})
    return {
        "target": report.target,
        "bundle_name": report.bundle_name,
        "generated_at": report.generated_at.isoformat(),
        "doc_count": report.doc_count,
        "summary": {
            "stale_high_or_critical": stale_high,
            "contradictions": len(report.contradictions),
            "issues": len(report.issues),
        },
        "staleness": [
            {
                "doc_id": r.doc_id,
                "rel_path": r.rel_path,
                "title": r.title,
                "staleness_score": r.staleness_score,
                "usage_weight": r.usage_weight,
                "priority_score": r.priority_score,
                "severity": r.severity,
                "last_updated_at": r.last_updated_at.isoformat() if r.last_updated_at else None,
                "update_source": r.update_source,
                "signals": [
                    {
                        "kind": s.kind,
                        "weight": s.weight,
                        "message": s.message,
                        "evidence": s.evidence,
                    }
                    for s in r.signals
                ],
            }
            for r in report.staleness
        ],
        "contradictions": [
            {
                "doc_a": c.doc_a,
                "doc_b": c.doc_b,
                "kind": c.kind,
                "subject": c.subject,
                "claim_a": c.claim_a,
                "claim_b": c.claim_b,
                "confidence": c.confidence,
                "suggested_winner": c.suggested_winner,
                "winner_reason": c.winner_reason,
                "source": c.source,
                "explanation": c.explanation,
            }
            for c in report.contradictions
        ],
        "issues": [
            {
                "path": i.path,
                "doc_id": i.doc_id,
                "rule": i.rule,
                "severity": i.severity,
                "message": i.message,
            }
            for i in report.issues
        ],
    }


def render_json(report: AuditReport) -> str:
    """Serialize `AuditReport` as formatted JSON."""
    return json.dumps(report_to_dict(report), indent=2)


def render_markdown(report: AuditReport, *, max_rows: int = 25) -> str:
    """Render `AuditReport` as GitHub-flavored Markdown tables."""
    stale_high = sum(1 for r in report.staleness if r.severity in {"critical", "high"})
    lines = [
        f"# FreshGraph Audit Report — `{report.bundle_name}`",
        "",
        f"- **Target:** `{report.target}`",
        f"- **Documents:** {report.doc_count}",
        f"- **High/Critical Stale:** {stale_high}",
        f"- **Contradictions:** {len(report.contradictions)}",
        f"- **Structural/Log Issues:** {len(report.issues)}",
        "",
        "## Staleness & Priority",
        "",
        "| Doc | Severity | Staleness | Usage Weight | Priority | Signals |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ]
    for r in report.staleness[:max_rows]:
        sig_summary = ", ".join(s.kind for s in r.signals) or "none"
        lines.append(
            f"| `{r.doc_id}` | {r.severity} | {r.staleness_score:.2f} | "
            f"{r.usage_weight:.2f} | {r.priority_score:.2f} | {sig_summary} |"
        )

    lines.extend(["", "## Contradictions", ""])
    if report.contradictions:
        lines.extend(
            [
                "| Pair | Kind | Subject | Claims | Winner | Source |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for c in report.contradictions:
            winner = f"`{c.suggested_winner}`" if c.suggested_winner else "tie"
            lines.append(
                f"| `{c.doc_a}` vs `{c.doc_b}` | {c.kind} | `{c.subject}` | "
                f"{c.claim_a} vs {c.claim_b} | {winner} | {c.source} |"
            )
    else:
        lines.append("_No contradictions detected._")

    if report.issues:
        lines.extend(["", "## Validation & Log Issues", ""])
        for issue in report.issues[:max_rows]:
            lines.append(
                f"- **[{issue.severity}]** `{issue.rule}` in `{issue.path}`: {issue.message}"
            )

    return "\n".join(lines) + "\n"
