"""Optional stdio MCP server exposing FreshGraph freshness and contradiction status."""

from __future__ import annotations

import json
from typing import Any

from freshgraph.models import AuditReport, ContradictionFinding, StalenessResult
from freshgraph.retrieval_logs import normalize_doc_id


class MCPNotInstalledError(RuntimeError):
    """Raised when `freshgraph mcp` is run without the `[mcp]` extra installed."""


def _staleness_to_dict(res: StalenessResult, report: AuditReport) -> dict[str, Any]:
    usage = report.usage_stats.get(res.doc_id)
    return {
        "found": True,
        "doc_id": res.doc_id,
        "rel_path": res.rel_path,
        "title": res.title,
        "staleness_score": res.staleness_score,
        "usage_weight": res.usage_weight,
        "priority_score": res.priority_score,
        "severity": res.severity,
        "last_updated_at": res.last_updated_at.isoformat() if res.last_updated_at else None,
        "update_source": res.update_source,
        "signals": [
            {
                "kind": s.kind,
                "weight": s.weight,
                "message": s.message,
                "evidence": s.evidence,
            }
            for s in res.signals
        ],
        "usage": {
            "hit_count": usage.hit_count,
            "weighted_hits": usage.weighted_hits,
            "avg_rank": usage.avg_rank,
            "last_retrieved_at": (
                usage.last_retrieved_at.isoformat() if usage.last_retrieved_at else None
            ),
        }
        if usage is not None
        else None,
    }


def _contradiction_to_dict(c: ContradictionFinding) -> dict[str, Any]:
    return {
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


class FreshGraphTools:
    """Pure, testable tool handlers backed by an `AuditReport`."""

    def __init__(self, report: AuditReport) -> None:
        self.report = report
        self._by_id = {r.doc_id: r for r in report.staleness}
        self._by_path = {r.rel_path.lower(): r for r in report.staleness}

    def _resolve(self, doc: str) -> StalenessResult | None:
        key = doc.strip()
        if key in self._by_id:
            return self._by_id[key]
        norm_path = key.replace("\\", "/").lstrip("./").lower()
        if norm_path in self._by_path:
            return self._by_path[norm_path]
        norm_id = normalize_doc_id(key)
        return self._by_id.get(norm_id)

    def get_freshness(self, doc: str) -> dict[str, Any]:
        """Return staleness score, priority score, signals, and usage stats for a document."""
        res = self._resolve(doc)
        if res is None:
            return {
                "found": False,
                "query": doc,
                "error": (
                    f"Document {doc!r} not found in audited bundle "
                    f"({self.report.doc_count} docs)."
                ),
            }
        return _staleness_to_dict(res, self.report)

    def list_stale(self, limit: int = 10, min_score: float = 0.0) -> list[dict[str, Any]]:
        """Return top usage-weighted stale documents ordered by priority score."""
        clamped_limit = max(1, min(limit, 100))
        filtered = [r for r in self.report.staleness if r.staleness_score >= min_score]
        return [_staleness_to_dict(r, self.report) for r in filtered[:clamped_limit]]

    def contradictions(self, doc: str | None = None) -> list[dict[str, Any]]:
        """Return detected contradiction pairs, optionally filtered to one document ID/path."""
        if doc is None or not doc.strip():
            return [_contradiction_to_dict(c) for c in self.report.contradictions]

        resolved = self._resolve(doc)
        target_id = resolved.doc_id if resolved is not None else normalize_doc_id(doc)
        matches = [
            c
            for c in self.report.contradictions
            if c.doc_a == target_id or c.doc_b == target_id
        ]
        return [_contradiction_to_dict(c) for c in matches]


def create_mcp_server(report: AuditReport) -> Any:
    """Create a FastMCP stdio server instance exposing FreshGraph tools."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise MCPNotInstalledError(
            'Optional dependency `mcp` is not installed. Run: pip install "freshgraph[mcp]"'
        ) from exc

    tools = FreshGraphTools(report)
    mcp = FastMCP("freshgraph")

    @mcp.tool()
    def get_freshness(doc: str) -> str:
        """Get freshness score, priority score, staleness signals, and retrieval stats for a doc."""
        return json.dumps(tools.get_freshness(doc))

    @mcp.tool()
    def list_stale(limit: int = 10, min_score: float = 0.0) -> str:
        """List top usage-weighted stale documents ordered by priority score."""
        return json.dumps(tools.list_stale(limit=limit, min_score=min_score))

    @mcp.tool()
    def contradictions(doc: str | None = None) -> str:
        """List detected cross-document contradictions, optionally filtered by document ID/path."""
        return json.dumps(tools.contradictions(doc=doc))

    return mcp


def run_stdio_server(report: AuditReport) -> None:
    """Start the blocking FastMCP stdio server."""
    server = create_mcp_server(report)
    server.run(transport="stdio")
