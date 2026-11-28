"""Zero-dependency OASIS SARIF v2.1.0 generator for GitHub Code Scanning."""

from __future__ import annotations

import json
from typing import Any

from freshgraph import __version__
from freshgraph.models import AuditReport

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"

_RULES: list[dict[str, Any]] = [
    {
        "id": "FG001",
        "name": "StaleDocument",
        "shortDescription": {"text": "Knowledge base document is stale"},
        "defaultConfiguration": {"level": "warning"},
    },
    {
        "id": "FG002",
        "name": "DocumentContradiction",
        "shortDescription": {"text": "Conflicting claim across documents"},
        "defaultConfiguration": {"level": "warning"},
    },
    {
        "id": "FG003",
        "name": "DanglingLink",
        "shortDescription": {"text": "Broken internal Markdown link"},
        "defaultConfiguration": {"level": "warning"},
    },
    {
        "id": "FG004",
        "name": "StructuralOrLogIssue",
        "shortDescription": {"text": "Bundle structural or retrieval log issue"},
        "defaultConfiguration": {"level": "error"},
    },
]

_STALENESS_LEVELS = {
    "critical": "error",
    "high": "warning",
    "medium": "note",
}


def _posix_uri(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def build_sarif_dict(report: AuditReport) -> dict[str, Any]:
    """Build an OASIS SARIF v2.1.0 payload from an `AuditReport`."""
    path_by_doc = {r.doc_id: r.rel_path for r in report.staleness}
    results: list[dict[str, Any]] = []

    for r in report.staleness:
        level = _STALENESS_LEVELS.get(r.severity)
        if level is None:
            continue
        reasons = "; ".join(s.message for s in r.signals) or "stale document"
        results.append(
            {
                "ruleId": "FG001",
                "level": level,
                "message": {
                    "text": (
                        f"{r.doc_id} has {r.severity} staleness "
                        f"(score={r.staleness_score:.2f}, priority={r.priority_score:.2f}): "
                        f"{reasons}"
                    )
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": _posix_uri(r.rel_path)},
                            "region": {"startLine": 1},
                        }
                    }
                ],
            }
        )

    for c in report.contradictions:
        uri_a = _posix_uri(path_by_doc.get(c.doc_a, f"{c.doc_a}.md"))
        uri_b = _posix_uri(path_by_doc.get(c.doc_b, f"{c.doc_b}.md"))
        results.append(
            {
                "ruleId": "FG002",
                "level": "warning",
                "message": {
                    "text": (
                        f"Contradiction ({c.kind}) between {c.doc_a} and {c.doc_b}: "
                        f"{c.explanation}"
                    )
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri_a},
                            "region": {"startLine": 1},
                        }
                    }
                ],
                "relatedLocations": [
                    {
                        "id": 1,
                        "message": {"text": f"Conflicting document: {c.doc_b}"},
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri_b},
                            "region": {"startLine": 1},
                        },
                    }
                ],
            }
        )

    for issue in report.issues:
        if issue.rule == "deprecation_marker":
            continue  # Already represented inside FG001 staleness result.
        rule_id = "FG003" if issue.rule == "dangling_link" else "FG004"
        level = "error" if issue.severity == "error" else "warning"
        results.append(
            {
                "ruleId": rule_id,
                "level": level,
                "message": {"text": f"{issue.rule}: {issue.message}"},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": _posix_uri(issue.path)},
                            "region": {"startLine": 1},
                        }
                    }
                ],
            }
        )

    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "FreshGraph",
                        "version": __version__,
                        "informationUri": "https://github.com/AbhishekNaik1112/freshgraph",
                        "rules": _RULES,
                    }
                },
                "results": results,
            }
        ],
    }


def render_sarif(report: AuditReport) -> str:
    """Serialize an `AuditReport` as OASIS SARIF v2.1.0 JSON."""
    return json.dumps(build_sarif_dict(report), indent=2)
