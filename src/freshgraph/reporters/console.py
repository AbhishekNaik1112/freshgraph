"""Rich console table renderer for FreshGraph audits."""

from __future__ import annotations

import io

from rich.console import Console
from rich.table import Table

from freshgraph.models import AuditReport


def render_console(report: AuditReport, *, max_rows: int = 20) -> str:
    """Render a clean summary + staleness/contradiction tables using Rich."""
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=108, no_color=True)

    stale_high = sum(1 for r in report.staleness if r.severity in {"critical", "high"})
    console.print(
        f"FreshGraph Audit — {report.bundle_name} "
        f"({report.doc_count} docs | {stale_high} high/critical stale | "
        f"{len(report.contradictions)} contradictions | {len(report.issues)} issues)"
    )

    if report.staleness:
        table = Table(title="Top Stale & Priority Documents")
        table.add_column("Doc", overflow="fold")
        table.add_column("Severity")
        table.add_column("Staleness", justify="right")
        table.add_column("Usage", justify="right")
        table.add_column("Priority", justify="right")
        table.add_column("Signals", overflow="fold")
        for r in report.staleness[:max_rows]:
            table.add_row(
                r.doc_id,
                r.severity,
                f"{r.staleness_score:.2f}",
                f"{r.usage_weight:.2f}",
                f"{r.priority_score:.2f}",
                ", ".join(s.kind for s in r.signals) or "-",
            )
        console.print(table)

    if report.contradictions:
        ctable = Table(title="Detected Contradictions")
        ctable.add_column("Doc A", overflow="fold")
        ctable.add_column("Doc B", overflow="fold")
        ctable.add_column("Kind")
        ctable.add_column("Claims", overflow="fold")
        ctable.add_column("Winner")
        for c in report.contradictions[:max_rows]:
            ctable.add_row(
                c.doc_a,
                c.doc_b,
                c.kind,
                f"{c.claim_a} vs {c.claim_b}",
                c.suggested_winner or "tie",
            )
        console.print(ctable)

    return buf.getvalue()
