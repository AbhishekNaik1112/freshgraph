"""Conflict adjudication, winner heuristic, sqlite3 WAL cache, and optional LLM tie-breaker."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from freshgraph.contradictions.candidates import CandidateConfig, generate_candidates
from freshgraph.contradictions.extractors import compare_doc_claims, extract_claims
from freshgraph.links import resolved_links
from freshgraph.models import ContradictionFinding, Document, GitFileStats

PROMPT_VERSION = "v1"
_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_DEFAULT_CACHE_PATH = Path.home() / ".cache" / "freshgraph" / "llm_cache.sqlite"

RequesterFn = Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]]


def _is_deprecated(doc: Document) -> bool:
    if doc.extra.get("deprecated") is True:
        return True
    status = str(doc.extra.get("status", "")).strip().lower()
    if status in {"deprecated", "archived", "obsolete"}:
        return True
    superseded = doc.extra.get("superseded_by")
    return superseded is not None and bool(str(superseded).strip())


def _doc_timestamp(doc: Document, git_stats: Mapping[str, GitFileStats]) -> dt.datetime | None:
    if doc.timestamp is not None:
        return doc.timestamp
    stats = git_stats.get(doc.rel_path)
    return stats.last_commit_at if stats is not None else None


def suggest_winner(
    doc_a: Document,
    doc_b: Document,
    git_stats: Mapping[str, GitFileStats],
    incoming_links: Mapping[str, int],
) -> tuple[str | None, str]:
    """Heuristically pick which doc should win (`+3` non-deprecated, `+2` newer, `+1` links)."""
    score_a = 0
    score_b = 0
    reasons: list[str] = []

    dep_a = _is_deprecated(doc_a)
    dep_b = _is_deprecated(doc_b)
    if dep_a != dep_b:
        if not dep_a:
            score_a += 3
            reasons.append(f"{doc_a.id} is active while {doc_b.id} is deprecated")
        else:
            score_b += 3
            reasons.append(f"{doc_b.id} is active while {doc_a.id} is deprecated")

    ts_a = _doc_timestamp(doc_a, git_stats)
    ts_b = _doc_timestamp(doc_b, git_stats)
    if ts_a is not None and ts_b is not None:
        diff_days = abs((ts_a - ts_b).total_seconds()) / 86400.0
        if diff_days >= 1.0:
            if ts_a > ts_b:
                score_a += 2
                reasons.append(f"{doc_a.id} is newer ({ts_a.date().isoformat()})")
            else:
                score_b += 2
                reasons.append(f"{doc_b.id} is newer ({ts_b.date().isoformat()})")
    elif ts_a is not None and ts_b is None:
        score_a += 2
        reasons.append(f"{doc_a.id} has a known timestamp")
    elif ts_b is not None and ts_a is None:
        score_b += 2
        reasons.append(f"{doc_b.id} has a known timestamp")

    in_a = incoming_links.get(doc_a.id, 0)
    in_b = incoming_links.get(doc_b.id, 0)
    if in_a != in_b:
        if in_a > in_b:
            score_a += 1
            reasons.append(f"{doc_a.id} has more incoming links ({in_a} > {in_b})")
        else:
            score_b += 1
            reasons.append(f"{doc_b.id} has more incoming links ({in_b} > {in_a})")

    if score_a > score_b:
        return doc_a.id, "; ".join(reasons)
    if score_b > score_a:
        return doc_b.id, "; ".join(reasons)
    return None, "tied freshness and authority signals"


def estimate_tokens(text: str) -> int:
    """Conservative ~4 chars/token estimate for budget enforcement."""
    return max(1, (len(text) + 3) // 4)


def build_pair_excerpts(
    doc_a: Document,
    doc_b: Document,
    *,
    max_chars_per_doc: int = 2000,
) -> tuple[str, str]:
    """Select the highest-overlap lines from both docs within a strict character budget."""
    terms_a = set(_TOKEN_RE.findall(doc_a.body.lower()))
    terms_b = set(_TOKEN_RE.findall(doc_b.body.lower()))
    shared = terms_a & terms_b

    def _select(body: str) -> str:
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        if not lines:
            return ""
        scored: list[tuple[int, int, str]] = []
        for idx, line in enumerate(lines):
            tokens = set(_TOKEN_RE.findall(line.lower()))
            overlap = len(tokens & shared)
            scored.append((overlap, -idx, line))
        scored.sort(reverse=True)

        chosen_indices: list[int] = []
        used_chars = 0
        for _, neg_idx, line in scored:
            cost = len(line) + 1
            if used_chars + cost > max_chars_per_doc and chosen_indices:
                continue
            if used_chars + cost > max_chars_per_doc:
                return line[:max_chars_per_doc]
            chosen_indices.append(-neg_idx)
            used_chars += cost

        chosen_indices.sort()
        return "\n".join(lines[i] for i in chosen_indices)

    return _select(doc_a.body), _select(doc_b.body)


def format_judge_prompt(
    doc_a: Document,
    doc_b: Document,
    excerpt_a: str,
    excerpt_b: str,
) -> str:
    """Format a compact JSON-only contradiction prompt (<1,500 tokens)."""
    return (
        "Compare the two documentation excerpts below for direct factual contradictions.\n"
        'Respond ONLY with JSON: {"verdict":"contradiction|compatible|uncertain",'
        '"winner":"doc_a|doc_b|none","reason":"short explanation"}.\n\n'
        f"[doc_a: {doc_a.id}]\n{excerpt_a}\n\n"
        f"[doc_b: {doc_b.id}]\n{excerpt_b}"
    )


@dataclass(slots=True, frozen=True)
class LLMVerdict:
    """Parsed and optionally cached verdict from an OpenAI-compatible judge."""

    verdict: str  # "contradiction" | "compatible" | "uncertain"
    winner: str | None
    reason: str
    cached: bool = False


class LLMCache:
    """Persistent sqlite3 WAL cache keyed by prompt version, model, and excerpt hash."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or _DEFAULT_CACHE_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        mode_row = self._conn.execute("PRAGMA journal_mode=WAL;").fetchone()
        self.journal_mode = str(mode_row[0]).lower() if mode_row else ""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_verdicts (
                cache_key TEXT PRIMARY KEY,
                model TEXT NOT NULL,
                prompt_version TEXT NOT NULL,
                verdict TEXT NOT NULL,
                winner TEXT,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def make_key(
        model: str,
        doc_a_id: str,
        doc_b_id: str,
        excerpt_a: str,
        excerpt_b: str,
    ) -> str:
        payload = "\x1f".join([PROMPT_VERSION, model, doc_a_id, doc_b_id, excerpt_a, excerpt_b])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, key: str) -> LLMVerdict | None:
        row = self._conn.execute(
            "SELECT verdict, winner, reason FROM llm_verdicts WHERE cache_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        return LLMVerdict(verdict=str(row[0]), winner=row[1], reason=str(row[2]), cached=True)

    def put(self, key: str, model: str, verdict: LLMVerdict) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO llm_verdicts
            (cache_key, model, prompt_version, verdict, winner, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key,
                model,
                PROMPT_VERSION,
                verdict.verdict,
                verdict.winner,
                verdict.reason,
                dt.datetime.now(dt.UTC).isoformat(),
            ),
        )
        self._conn.commit()


def _default_requester(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    try:
        import httpx

        resp = httpx.post(url, headers=headers, json=payload, timeout=30.0)
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        return data
    except ImportError:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30.0) as resp:  # noqa: S310
            loaded: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            return loaded


class OpenAICompatJudge:
    """Optional free-tier OpenAI-compatible REST judge with WAL caching and 429 backoff."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        cache: LLMCache | None = None,
        requester: RequesterFn | None = None,
        max_retries: int = 2,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.model = model
        self.cache = cache
        self.requester = requester or _default_requester
        self.max_retries = max_retries
        self.sleep_fn = sleep_fn

    def adjudicate(self, doc_a: Document, doc_b: Document) -> LLMVerdict | None:
        excerpt_a, excerpt_b = build_pair_excerpts(doc_a, doc_b)
        if not excerpt_a and not excerpt_b:
            return None

        cache_key = LLMCache.make_key(self.model, doc_a.id, doc_b.id, excerpt_a, excerpt_b)
        if self.cache is not None:
            hit = self.cache.get(cache_key)
            if hit is not None:
                return hit

        prompt = format_judge_prompt(doc_a, doc_b, excerpt_a, excerpt_b)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.0,
            "messages": [
                {
                    "role": "system",
                    "content": "You detect factual contradictions in docs and output strict JSON.",
                },
                {"role": "user", "content": prompt},
            ],
        }

        raw_response: dict[str, Any] | None = None
        for attempt in range(self.max_retries + 1):
            try:
                raw_response = self.requester(self.endpoint, headers, payload)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < self.max_retries:
                    self.sleep_fn(float(2**attempt))
                    continue
                return None
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status == 429 and attempt < self.max_retries:
                    self.sleep_fn(float(2**attempt))
                    continue
                return None

        if raw_response is None:
            return None

        verdict = self._parse_response(raw_response, doc_a.id, doc_b.id)
        if verdict is not None and self.cache is not None:
            self.cache.put(cache_key, self.model, verdict)
        return verdict

    @staticmethod
    def _parse_response(
        raw: dict[str, Any],
        doc_a_id: str,
        doc_b_id: str,
    ) -> LLMVerdict | None:
        try:
            content = str(raw["choices"][0]["message"]["content"]).strip()
            if content.startswith("```"):
                content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.DOTALL)
            parsed = json.loads(content)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError):
            return None

        verdict_val = str(parsed.get("verdict", "uncertain")).strip().lower()
        if verdict_val not in {"contradiction", "compatible", "uncertain"}:
            verdict_val = "uncertain"

        raw_winner = str(parsed.get("winner", "none")).strip()
        if raw_winner == "doc_a":
            winner: str | None = doc_a_id
        elif raw_winner == "doc_b":
            winner = doc_b_id
        elif raw_winner in {doc_a_id, doc_b_id}:
            winner = raw_winner
        else:
            winner = None

        reason = str(parsed.get("reason", "")).strip()
        return LLMVerdict(verdict=verdict_val, winner=winner, reason=reason, cached=False)


def detect_contradictions(
    docs: Sequence[Document],
    git_stats: Mapping[str, GitFileStats] | None = None,
    *,
    candidate_config: CandidateConfig | None = None,
    llm_judge: OpenAICompatJudge | None = None,
) -> list[ContradictionFinding]:
    """Detect cross-document contradictions using rules first and optional LLM tie-breaker."""
    if len(docs) < 2:
        return []

    stats_map = git_stats or {}
    docs_by_id = {d.id: d for d in docs}
    claims_by_id = {d.id: extract_claims(d) for d in docs}

    incoming_links: dict[str, int] = {d.id: 0 for d in docs}
    for doc in docs:
        for target, _ in resolved_links(doc.id, doc.body):
            if target in incoming_links and target != doc.id:
                incoming_links[target] += 1

    candidates = generate_candidates(docs, config=candidate_config)
    findings: list[ContradictionFinding] = []

    for pair in candidates:
        doc_a = docs_by_id[pair.doc_a]
        doc_b = docs_by_id[pair.doc_b]
        winner, winner_reason = suggest_winner(doc_a, doc_b, stats_map, incoming_links)

        rule_conflicts = compare_doc_claims(claims_by_id[pair.doc_a], claims_by_id[pair.doc_b])
        if rule_conflicts:
            for ca, cb, confidence, explanation in rule_conflicts:
                findings.append(
                    ContradictionFinding(
                        doc_a=pair.doc_a,
                        doc_b=pair.doc_b,
                        kind=ca.kind,
                        subject=ca.subject,
                        claim_a=ca.raw_value,
                        claim_b=cb.raw_value,
                        confidence=confidence,
                        suggested_winner=winner,
                        winner_reason=winner_reason,
                        source="rule",
                        explanation=explanation,
                    )
                )
            continue

        if llm_judge is not None:
            verdict = llm_judge.adjudicate(doc_a, doc_b)
            if verdict is not None and verdict.verdict == "contradiction":
                findings.append(
                    ContradictionFinding(
                        doc_a=pair.doc_a,
                        doc_b=pair.doc_b,
                        kind="llm",
                        subject="semantic_conflict",
                        claim_a=doc_a.title or doc_a.id,
                        claim_b=doc_b.title or doc_b.id,
                        confidence=0.75,
                        suggested_winner=verdict.winner or winner,
                        winner_reason=winner_reason,
                        source="llm",
                        explanation=verdict.reason or "LLM detected conflicting statements",
                    )
                )

    findings.sort(key=lambda f: (-f.confidence, f.doc_a, f.doc_b, f.kind))
    return findings
