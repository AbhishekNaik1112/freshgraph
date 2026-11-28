"""Unit tests for candidate generation, deterministic extractors, and LLM cache/judging."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from freshgraph.contradictions import (
    LLMCache,
    OpenAICompatJudge,
    build_pair_excerpts,
    compare_doc_claims,
    detect_contradictions,
    estimate_tokens,
    extract_claims,
    format_judge_prompt,
    generate_candidates,
    suggest_winner,
)
from freshgraph.models import Document

NOW = dt.datetime(2026, 11, 28, 0, 0, tzinfo=dt.UTC)


def _doc(
    doc_id: str,
    body: str,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    timestamp: dt.datetime | None = None,
    extra: dict[str, Any] | None = None,
) -> Document:
    return Document(
        id=doc_id,
        rel_path=f"{doc_id}.md",
        bundle="test",
        doc_type=None,
        title=title or doc_id,
        description=None,
        resource=None,
        timestamp=timestamp,
        tags=list(tags or []),
        body=body,
        extra=dict(extra or {}),
    )


def test_generate_candidates_finds_bm25_tag_and_link_pairs() -> None:
    assert generate_candidates([]) == []
    assert generate_candidates([_doc("only", "")]) == []

    docs = [
        _doc(
            "auth/oauth",
            "OAuth token timeout configuration and [session](session.md) policy.",
            tags=["auth"],
        ),
        _doc(
            "auth/session",
            "Session token timeout and refresh configuration guide.",
            tags=["security"],
        ),
        _doc(
            "auth/sso",
            "Enterprise SAML login guide.",
            tags=["auth"],
        ),
        _doc(
            "billing/invoices",
            "Monthly invoice PDF export instructions.",
            tags=["billing"],
        ),
    ]

    pairs = generate_candidates(docs)
    pair_map = {(p.doc_a, p.doc_b): p for p in pairs}

    assert ("auth/oauth", "auth/session") in pair_map
    assert "link" in pair_map[("auth/oauth", "auth/session")].reasons
    assert ("auth/oauth", "auth/sso") in pair_map
    assert "tag" in pair_map[("auth/oauth", "auth/sso")].reasons
    assert ("auth/sso", "billing/invoices") not in pair_map
    assert all(p.doc_a < p.doc_b for p in pairs)


def test_quantity_extractor_flags_mismatched_units_and_ignores_equivalents() -> None:
    doc_30s = _doc("a", "Request timeout: 30s.\nMax upload size: 10 MB.")
    doc_5s = _doc("b", "Request timeout: 5000ms.\nMax upload size: 5000 KB.")
    doc_equiv = _doc("c", "Request timeout: 30000ms.")
    doc_distinct = _doc("d", "Connect timeout: 5s.\nRead timeout: 30s.")
    doc_fenced = _doc("e", "```yaml\nRequest timeout: 999s\n```\nClean prose.")

    conflicts = compare_doc_claims(extract_claims(doc_30s), extract_claims(doc_5s))
    assert len(conflicts) == 2
    assert {c[0].unit_family for c in conflicts} == {"time_s", "bytes"}

    equiv_conflicts = compare_doc_claims(extract_claims(doc_30s), extract_claims(doc_equiv))
    assert equiv_conflicts == []

    distinct_conflicts = compare_doc_claims(extract_claims(doc_distinct), extract_claims(doc_30s))
    assert distinct_conflicts == []

    fenced_conflicts = compare_doc_claims(extract_claims(doc_30s), extract_claims(doc_fenced))
    assert fenced_conflicts == []


def test_version_extractor_flags_semver_drift_and_ignores_migration_notes() -> None:
    new_doc = _doc("new", "Service runs on FastAPI 0.115.0 and requires Python 3.12.")
    old_doc = _doc("old", "Service runs on FastAPI 0.95.0.")
    migrated = _doc(
        "migrated",
        "Upgraded from Python 3.9 to Python 3.12 in Q2. Requires Python 3.12.",
    )

    drift = compare_doc_claims(extract_claims(new_doc), extract_claims(old_doc))
    assert len(drift) == 1
    assert drift[0][0].kind == "version"
    assert drift[0][0].subject == "fastapi"

    no_drift = compare_doc_claims(extract_claims(new_doc), extract_claims(migrated))
    assert no_drift == []


def test_date_extractor_flags_lifecycle_conflicts_and_respects_month_granularity() -> None:
    june_day = _doc("d1", "OAuth1 deprecated on 2026-06-15.")
    dec_day = _doc("d2", "OAuth1 deprecated on 2026-12-01.")
    june_month = _doc("d3", "OAuth1 deprecated in June 2026.")

    day_conflict = compare_doc_claims(extract_claims(june_day), extract_claims(dec_day))
    assert len(day_conflict) == 1
    assert day_conflict[0][0].kind == "date"

    month_compatible = compare_doc_claims(extract_claims(june_day), extract_claims(june_month))
    assert month_compatible == []


def test_policy_extractor_flags_boolean_polarity_flips() -> None:
    req_doc = _doc("p1", "MFA authentication is required.\nBasic auth must be enabled.")
    opt_doc = _doc("p2", "MFA authentication is optional.\nBasic auth must not be enabled.")

    conflicts = compare_doc_claims(extract_claims(req_doc), extract_claims(opt_doc))
    assert len(conflicts) == 2
    assert all(c[0].kind == "policy" for c in conflicts)


def test_suggest_winner_ranks_non_deprecated_newer_and_more_linked_doc() -> None:
    deprecated_newer = _doc(
        "dep",
        "Old.",
        timestamp=NOW,
        extra={"status": "deprecated"},
    )
    active_older = _doc(
        "active",
        "Active.",
        timestamp=NOW - dt.timedelta(days=30),
    )
    winner, _ = suggest_winner(deprecated_newer, active_older, {}, {"dep": 0, "active": 0})
    assert winner == "active"

    newer = _doc("newer", "N.", timestamp=NOW)
    older = _doc("older", "O.", timestamp=NOW - dt.timedelta(days=20))
    winner_date, _ = suggest_winner(newer, older, {}, {"newer": 0, "older": 0})
    assert winner_date == "newer"

    a = _doc("a", "A.", timestamp=NOW)
    b = _doc("b", "B.", timestamp=NOW)
    winner_links, _ = suggest_winner(a, b, {}, {"a": 1, "b": 4})
    assert winner_links == "b"

    tie_winner, _ = suggest_winner(a, b, {}, {"a": 1, "b": 1})
    assert tie_winner is None


def test_llm_cache_persists_in_sqlite_wal_and_avoids_duplicate_requests(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "llm_cache.sqlite"
    calls = 0

    def fake_requester(
        url: str, headers: dict[str, str], payload: dict[str, Any]
    ) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "verdict": "contradiction",
                                "winner": "b",
                                "reason": "Doc b states a conflicting retry policy.",
                            }
                        )
                    }
                }
            ]
        }

    cache = LLMCache(db_path)
    judge = OpenAICompatJudge(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        model="llama-3.1-8b-instant",
        cache=cache,
        requester=fake_requester,
    )

    doc_a = _doc("a", "Retries use exponential jitter.")
    doc_b = _doc("b", "Retries are strictly disabled.")

    first = judge.adjudicate(doc_a, doc_b)
    second = judge.adjudicate(doc_a, doc_b)

    assert calls == 1
    assert first is not None and second is not None
    assert first.verdict == "contradiction"
    assert second.cached is True
    assert cache.journal_mode == "wal"
    cache.close()


def test_llm_excerpt_builder_enforces_groq_1500_token_cap() -> None:
    filler = " ".join(["background"] * 3800)
    doc_a = _doc("a", f"{filler}\nWebhook retry policy uses strict HMAC signatures.\n{filler}")
    doc_b = _doc("b", f"{filler}\nWebhook retry policy skips HMAC signatures locally.\n{filler}")

    ex_a, ex_b = build_pair_excerpts(doc_a, doc_b)
    prompt = format_judge_prompt(doc_a, doc_b, ex_a, ex_b)

    assert "HMAC" in ex_a and "HMAC" in ex_b
    assert estimate_tokens(prompt) < 1500


def test_detect_contradictions_invokes_llm_only_for_ambiguous_pairs(tmp_path: Path) -> None:
    calls = 0

    def fake_requester(
        url: str, headers: dict[str, str], payload: dict[str, Any]
    ) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        content = payload["messages"][1]["content"]
        assert "rule_a" not in content
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "verdict": "contradiction",
                                "winner": "amb_b",
                                "reason": "Conflicting deployment instructions.",
                            }
                        )
                    }
                }
            ]
        }

    docs = [
        _doc("rule_a", "Queue timeout: 30s.", tags=["queue"]),
        _doc("rule_b", "Queue timeout: 5000ms.", tags=["queue"]),
        _doc(
            "amb_a",
            "Deploy billing worker directly to bare-metal systemd hosts.",
            tags=["deploy"],
        ),
        _doc(
            "amb_b",
            "Deploy billing worker exclusively inside ephemeral Kubernetes pods.",
            tags=["deploy"],
        ),
    ]

    cache = LLMCache(tmp_path / "cache.sqlite")
    judge = OpenAICompatJudge(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        model="llama-3.1-8b-instant",
        cache=cache,
        requester=fake_requester,
    )

    findings = detect_contradictions(docs, llm_judge=judge)
    cache.close()

    assert calls == 1
    by_pair = {(f.doc_a, f.doc_b): f for f in findings}
    assert by_pair[("rule_a", "rule_b")].source == "rule"
    assert by_pair[("amb_a", "amb_b")].source == "llm"
