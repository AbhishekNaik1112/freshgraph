"""Deterministic planted-fault synthetic KB benchmark for rules-only precision/recall."""

from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import dataclass

from freshgraph.contradictions import detect_contradictions
from freshgraph.models import Document
from freshgraph.retrieval_logs import parse_retrieval_jsonl
from freshgraph.staleness import score_documents

BENCHMARK_NOW = dt.datetime(2026, 11, 28, 0, 0, tzinfo=dt.UTC)


@dataclass(slots=True, frozen=True)
class BenchmarkMetrics:
    """Offline evaluation metrics for rules-only contradiction and staleness ranking."""

    doc_count: int
    planted_contradictions: int
    predicted_contradictions: int
    tp: int
    fp: int
    fn: int
    contradiction_precision: float
    contradiction_recall: float
    contradiction_f1: float
    staleness_ndcg_at_10: float
    staleness_recall_at_10: float
    false_positive_pairs: tuple[tuple[str, str], ...]
    false_negative_pairs: tuple[tuple[str, str], ...]


def _make_doc(
    doc_id: str,
    title: str,
    body: str,
    *,
    days_ago: int = 5,
    tags: list[str] | None = None,
    extra: dict[str, object] | None = None,
) -> Document:
    return Document(
        id=doc_id,
        rel_path=f"{doc_id}.md",
        bundle="synthetic-bench",
        doc_type=None,
        title=title,
        description=None,
        resource=None,
        timestamp=BENCHMARK_NOW - dt.timedelta(days=days_ago),
        tags=list(tags or []),
        body=body,
        extra=dict(extra or {}),
    )


def build_synthetic_corpus() -> (
    tuple[list[Document], list[str], set[tuple[str, str]], dict[str, float]]
):
    """Build a 44-doc planted-fault corpus with ground-truth stale grades and conflict pairs."""
    docs: list[Document] = []
    planted_conflicts: set[tuple[str, str]] = set()
    stale_grades: dict[str, float] = {}
    log_lines: list[str] = []

    def _pair(a: str, b: str) -> tuple[str, str]:
        return (a, b) if a < b else (b, a)

    def _add_hits(doc_id: str, count: int, rank: int = 1, days_ago: int = 1) -> None:
        ts = (BENCHMARK_NOW - dt.timedelta(days=days_ago)).isoformat()
        for i in range(count):
            event = {"ts": ts, "chunk_id": f"{doc_id}.md::chunk{i}", "rank": rank}
            log_lines.append(json.dumps(event))

    # --- 12 Planted Contradiction Pairs (24 docs) ---
    # Quantity / unit mismatches (3 pairs)
    docs.append(
        _make_doc(
            "api/gateway_timeout",
            "Gateway Timeout",
            "API gateway request timeout is 30s for all upstream routes.",
            days_ago=10,
            tags=["api-timeout"],
        )
    )
    docs.append(
        _make_doc(
            "api/gateway_legacy",
            "Legacy Gateway Config",
            "API gateway request timeout is 5000ms for upstream routes.\n"
            "See [missing](missing_gateway.md) for old schema.",
            days_ago=240,
            tags=["api-timeout"],
            extra={"status": "deprecated"},
        )
    )
    planted_conflicts.add(_pair("api/gateway_timeout", "api/gateway_legacy"))
    stale_grades["api/gateway_legacy"] = 3.0
    _add_hits("api/gateway_legacy", 8, rank=1)

    docs.append(
        _make_doc(
            "uploads/limits_v2",
            "Upload Size Limits",
            "Maximum payload size is 25 MB per multipart upload.",
            days_ago=7,
            tags=["upload-limits"],
        )
    )
    docs.append(
        _make_doc(
            "uploads/limits_v1",
            "Old Upload Limits",
            "Maximum payload size is 5000 KB per upload. This guide is superseded by limits_v2.",
            days_ago=220,
            tags=["upload-limits"],
        )
    )
    planted_conflicts.add(_pair("uploads/limits_v2", "uploads/limits_v1"))
    stale_grades["uploads/limits_v1"] = 3.0
    _add_hits("uploads/limits_v1", 7, rank=1)

    docs.append(
        _make_doc(
            "billing/sla_enterprise",
            "Enterprise SLA",
            "Monthly uptime guarantee is 99.9% with $500 credit cap.",
            days_ago=14,
            tags=["sla-policy"],
        )
    )
    docs.append(
        _make_doc(
            "billing/sla_legacy",
            "Legacy SLA",
            "Monthly uptime guarantee is 99.5% with $100 credit cap.",
            days_ago=260,
            tags=["sla-policy"],
        )
    )
    planted_conflicts.add(_pair("billing/sla_enterprise", "billing/sla_legacy"))
    stale_grades["billing/sla_legacy"] = 2.0
    _add_hits("billing/sla_legacy", 5, rank=2)

    # Semver drift (3 pairs)
    docs.append(
        _make_doc(
            "sdk/python_runtime",
            "Python SDK Runtime",
            "Production workers run FastAPI 0.115.0 on Python 3.12.",
            days_ago=3,
            tags=["py-sdk"],
        )
    )
    docs.append(
        _make_doc(
            "sdk/python_quickstart",
            "Python Quickstart",
            "Install FastAPI 0.95.0 before starting local workers. TODO: update steps.",
            days_ago=210,
            tags=["py-sdk"],
        )
    )
    planted_conflicts.add(_pair("sdk/python_runtime", "sdk/python_quickstart"))
    stale_grades["sdk/python_quickstart"] = 3.0
    _add_hits("sdk/python_quickstart", 6, rank=1)

    docs.append(
        _make_doc(
            "db/postgres_guide",
            "Postgres Setup",
            "Primary cluster runs PostgreSQL 16.4 with pgvector 0.7.4.",
            days_ago=5,
            tags=["pg-setup"],
        )
    )
    docs.append(
        _make_doc(
            "db/postgres_migration",
            "Postgres Local Notes",
            "Local dev container uses PostgreSQL 14.2 and [broken](broken_pg.md).",
            days_ago=250,
            tags=["pg-setup"],
        )
    )
    planted_conflicts.add(_pair("db/postgres_guide", "db/postgres_migration"))
    stale_grades["db/postgres_migration"] = 2.0
    _add_hits("db/postgres_migration", 4, rank=1)

    docs.append(
        _make_doc(
            "infra/node_runtime",
            "Frontend Node Version",
            "Web dashboard builds require NodeJS 22.11.0.",
            days_ago=6,
            tags=["node-ver"],
        )
    )
    docs.append(
        _make_doc(
            "infra/node_ci",
            "Legacy CI Node Setup",
            "CI runners pin NodeJS 18.19.0 for static builds.",
            days_ago=270,
            tags=["node-ver"],
            extra={"deprecated": True},
        )
    )
    planted_conflicts.add(_pair("infra/node_runtime", "infra/node_ci"))
    stale_grades["infra/node_ci"] = 3.0
    _add_hits("infra/node_ci", 5, rank=1)

    # Lifecycle dates (3 pairs)
    docs.append(
        _make_doc(
            "auth/oauth1_notice",
            "OAuth1 Deprecation Notice",
            "OAuth1 endpoints are deprecated on 2026-06-01.",
            days_ago=15,
            tags=["oauth1-eol"],
        )
    )
    docs.append(
        _make_doc(
            "auth/oauth1_faq",
            "OAuth1 Customer FAQ",
            "OAuth1 endpoints are deprecated on 2026-12-15.",
            days_ago=190,
            tags=["oauth1-eol"],
        )
    )
    planted_conflicts.add(_pair("auth/oauth1_notice", "auth/oauth1_faq"))
    stale_grades["auth/oauth1_faq"] = 2.0
    _add_hits("auth/oauth1_faq", 4, rank=2)

    docs.append(
        _make_doc(
            "api/v1_sunset",
            "API v1 Sunset Schedule",
            "REST v1 is sunset on 2026-09-30 for all tenants.",
            days_ago=12,
            tags=["v1-sunset"],
        )
    )
    docs.append(
        _make_doc(
            "api/v1_partner_memo",
            "Partner API v1 Memo",
            "REST v1 is sunset on March 2027 for enterprise partners.",
            days_ago=200,
            tags=["v1-sunset"],
        )
    )
    planted_conflicts.add(_pair("api/v1_sunset", "api/v1_partner_memo"))
    stale_grades["api/v1_partner_memo"] = 2.0
    _add_hits("api/v1_partner_memo", 3, rank=2)

    docs.append(
        _make_doc(
            "tls/cert_rotation",
            "TLS Legacy Cipher EOL",
            "TLS1.1 support is removed on 2026-04-01.",
            days_ago=20,
            tags=["tls-eol"],
        )
    )
    docs.append(
        _make_doc(
            "tls/old_runbook",
            "Old TLS Runbook",
            "TLS1.1 support is removed on 2027-01-15. FIXME: check proxy.",
            days_ago=230,
            tags=["tls-eol"],
        )
    )
    planted_conflicts.add(_pair("tls/cert_rotation", "tls/old_runbook"))
    stale_grades["tls/old_runbook"] = 2.0
    _add_hits("tls/old_runbook", 3, rank=1)

    # Policy polarity flips (3 pairs)
    docs.append(
        _make_doc(
            "sec/mfa_policy",
            "MFA Security Standard",
            "Hardware MFA authentication is required for all admin logins.",
            days_ago=4,
            tags=["mfa-policy"],
        )
    )
    docs.append(
        _make_doc(
            "sec/mfa_onboarding",
            "Outdated Onboarding Note",
            "Hardware MFA authentication is optional during sandbox setup.",
            days_ago=225,
            tags=["mfa-policy"],
        )
    )
    planted_conflicts.add(_pair("sec/mfa_policy", "sec/mfa_onboarding"))
    stale_grades["sec/mfa_onboarding"] = 2.0
    _add_hits("sec/mfa_onboarding", 4, rank=1)

    docs.append(
        _make_doc(
            "sec/basic_auth_new",
            "Basic Auth Hardening",
            "Basic password auth must not be enabled in production gateways.",
            days_ago=2,
            tags=["basic-auth"],
        )
    )
    docs.append(
        _make_doc(
            "sec/basic_auth_old",
            "Basic Auth Legacy Example",
            "Basic password auth must be enabled for internal curl healthchecks.",
            days_ago=245,
            tags=["basic-auth"],
            extra={"superseded_by": "sec/basic_auth_new"},
        )
    )
    planted_conflicts.add(_pair("sec/basic_auth_new", "sec/basic_auth_old"))
    stale_grades["sec/basic_auth_old"] = 3.0
    _add_hits("sec/basic_auth_old", 6, rank=1)

    docs.append(
        _make_doc(
            "webhooks/signing_new",
            "Webhook Signatures",
            "HMAC signature verification is mandatory for incoming events.",
            days_ago=8,
            tags=["wh-sig"],
        )
    )
    docs.append(
        _make_doc(
            "webhooks/signing_old",
            "Legacy Webhook Setup",
            "HMAC signature verification is disabled on staging listeners.",
            days_ago=215,
            tags=["wh-sig"],
        )
    )
    planted_conflicts.add(_pair("webhooks/signing_new", "webhooks/signing_old"))
    stale_grades["webhooks/signing_old"] = 2.0
    _add_hits("webhooks/signing_old", 3, rank=2)

    # --- 8 Adversarial Compatible Pairs (16 docs, zero conflicts expected) ---
    docs.extend(
        [
            # 1. Equivalent time units (30s == 30000ms)
            _make_doc(
                "compat/time_a",
                "Session Idle Limit A",
                "Session idle timeout is 30s across web nodes.",
                tags=["compat-time"],
            ),
            _make_doc(
                "compat/time_b",
                "Session Idle Limit B",
                "Session idle timeout is 30000ms across edge workers.",
                tags=["compat-time"],
            ),
            # 2. Equivalent binary units (1024 KiB == 1 MiB)
            _make_doc(
                "compat/bytes_a",
                "Header Buffer A",
                "Header buffer limit is 1024 KiB.",
                tags=["compat-bytes"],
            ),
            _make_doc(
                "compat/bytes_b",
                "Header Buffer B",
                "Header buffer limit is 1 MiB.",
                tags=["compat-bytes"],
            ),
            # 3. Migration note vs current version
            _make_doc(
                "compat/redis_now",
                "Redis Cluster Spec",
                "Cache cluster requires Redis 7.2.",
                tags=["compat-redis"],
            ),
            _make_doc(
                "compat/redis_changelog",
                "Redis Upgrade Notes",
                "Upgraded from Redis 6.2 to Redis 7.2 last quarter. Requires Redis 7.2.",
                tags=["compat-redis"],
            ),
            # 4. Month-granularity compatible lifecycle date
            _make_doc(
                "compat/saml_month",
                "SAMLv1 Roadmap",
                "SAMLv1 deprecated in August 2026.",
                tags=["compat-saml"],
            ),
            _make_doc(
                "compat/saml_day",
                "SAMLv1 Exact Date",
                "SAMLv1 deprecated on 2026-08-20.",
                tags=["compat-saml"],
            ),
            # 5. Distinct metrics (connect vs read timeout)
            _make_doc(
                "compat/conn_timeout",
                "Connect Timeout",
                "Connect timeout: 5s.",
                tags=["compat-net"],
            ),
            _make_doc(
                "compat/read_timeout",
                "Read Timeout",
                "Read timeout: 30s.",
                tags=["compat-net"],
            ),
            # 6. Fenced code block numbers ignored
            _make_doc(
                "compat/fence_a",
                "Webhook Retry Guide",
                "Webhook retry timeout is 10s.",
                tags=["compat-fence"],
            ),
            _make_doc(
                "compat/fence_b",
                "Webhook Retry Example",
                "```yaml\nWebhook retry timeout: 999s\n```\nWebhook retry timeout is 10s.",
                tags=["compat-fence"],
            ),
            # 7. Same policy polarity
            _make_doc(
                "compat/audit_a",
                "Audit Policy A",
                "Audit logging is enabled for every API call.",
                tags=["compat-audit"],
            ),
            _make_doc(
                "compat/audit_b",
                "Audit Policy B",
                "Audit logging must be enabled in production.",
                tags=["compat-audit"],
            ),
            # 8. Hot clean fresh docs (should NOT rank as stale even with heavy retrieval!)
            _make_doc(
                "fresh/hot_home",
                "Fresh Home Guide",
                "Up-to-date quickstart using OAuth2 PKCE.",
                days_ago=1,
                tags=["fresh-guide"],
            ),
            _make_doc(
                "fresh/hot_arch",
                "Fresh Architecture",
                "Clean architecture overview updated this week.",
                days_ago=2,
                tags=["fresh-guide"],
            ),
        ]
    )
    _add_hits("fresh/hot_home", 20, rank=1)
    _add_hits("fresh/hot_arch", 15, rank=1)

    # --- 4 Cold Stale Docs (no retrieval traffic -> lower priority than hot stale docs) ---
    for idx in range(1, 5):
        doc_id = f"archive/cold_doc_{idx}"
        docs.append(
            _make_doc(
                doc_id,
                f"Cold Archive {idx}",
                f"Historical note {idx} with no active traffic.",
                days_ago=220 + idx * 10,
                tags=[f"cold-{idx}"],
            )
        )
        stale_grades[doc_id] = 1.0

    return docs, log_lines, planted_conflicts, stale_grades


def _ndcg_at_k(ranked_ids: list[str], grades: dict[str, float], k: int = 10) -> float:
    def _dcg(ids: list[str]) -> float:
        total = 0.0
        for idx, doc_id in enumerate(ids[:k], start=1):
            rel = grades.get(doc_id, 0.0)
            total += (2.0**rel - 1.0) / math.log2(idx + 1)
        return total

    ideal_ids = sorted(grades, key=lambda d: (-grades[d], d))
    ideal_dcg = _dcg(ideal_ids)
    if ideal_dcg <= 0.0:
        return 1.0
    return round(_dcg(ranked_ids) / ideal_dcg, 4)


def run_benchmark() -> BenchmarkMetrics:
    """Execute rules-only contradiction + staleness ranking over the synthetic corpus."""
    docs, log_lines, planted_conflicts, stale_grades = build_synthetic_corpus()
    known_ids = {d.id for d in docs}
    log_summary = parse_retrieval_jsonl(log_lines, known_doc_ids=known_ids, now=BENCHMARK_NOW)

    staleness_results = score_documents(
        docs,
        now=BENCHMARK_NOW,
        usage_weights=log_summary.usage_weights,
    )
    ranked_ids = [r.doc_id for r in staleness_results]

    findings = detect_contradictions(docs, llm_judge=None)
    predicted_pairs = {(f.doc_a, f.doc_b) for f in findings}

    tp_set = predicted_pairs & planted_conflicts
    fp_set = predicted_pairs - planted_conflicts
    fn_set = planted_conflicts - predicted_pairs

    tp = len(tp_set)
    fp = len(fp_set)
    fn = len(fn_set)
    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 0.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 0.0
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if (precision + recall) > 0
        else 0.0
    )

    ndcg_10 = _ndcg_at_k(ranked_ids, stale_grades, k=10)
    top_10_gt = set(sorted(stale_grades, key=lambda d: (-stale_grades[d], d))[:10])
    recall_10 = round(len(set(ranked_ids[:10]) & top_10_gt) / len(top_10_gt), 4)

    return BenchmarkMetrics(
        doc_count=len(docs),
        planted_contradictions=len(planted_conflicts),
        predicted_contradictions=len(predicted_pairs),
        tp=tp,
        fp=fp,
        fn=fn,
        contradiction_precision=precision,
        contradiction_recall=recall,
        contradiction_f1=f1,
        staleness_ndcg_at_10=ndcg_10,
        staleness_recall_at_10=recall_10,
        false_positive_pairs=tuple(sorted(fp_set)),
        false_negative_pairs=tuple(sorted(fn_set)),
    )
