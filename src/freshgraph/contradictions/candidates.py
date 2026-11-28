"""Candidate document-pair generation using BM25, internal links, and shared tags."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import bm25s

from freshgraph.links import resolved_links
from freshgraph.models import CandidatePair, Document

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "with",
    }
)


@dataclass(slots=True, frozen=True)
class CandidateConfig:
    """Thresholds controlling candidate pair expansion."""

    top_k: int = 5
    min_bm25_score: float = 0.5
    max_pairs: int = 200
    max_tag_doc_ratio: float = 0.5


def _tokenize_doc(doc: Document) -> list[str]:
    parts: list[str] = []
    if doc.title:
        parts.extend([doc.title, doc.title])
    if doc.tags:
        parts.extend(doc.tags)
    parts.append(doc.body)
    tokens = [
        t
        for t in _TOKEN_RE.findall(" ".join(parts).lower())
        if len(t) > 1 and t not in _STOPWORDS
    ]
    return tokens if tokens else ["__empty__"]


def _canonical_pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def generate_candidates(
    docs: Sequence[Document],
    *,
    config: CandidateConfig | None = None,
) -> list[CandidatePair]:
    """Generate deduplicated topically similar document pairs (`doc_a < doc_b`)."""
    cfg = config or CandidateConfig()
    if len(docs) < 2:
        return []

    doc_ids = [d.id for d in docs]
    known_ids = set(doc_ids)

    pair_reasons: dict[tuple[str, str], set[str]] = {}
    pair_scores: dict[tuple[str, str], float] = {}

    def _add_pair(a: str, b: str, reason: str, score_boost: float) -> None:
        if a == b:
            return
        key = _canonical_pair(a, b)
        pair_reasons.setdefault(key, set()).add(reason)
        prev = pair_scores.get(key, 0.0)
        pair_scores[key] = max(prev, score_boost) if reason == "bm25" else prev + score_boost

    # 1. Internal links
    for doc in docs:
        for target, _ in resolved_links(doc.id, doc.body):
            if target in known_ids and target != doc.id:
                _add_pair(doc.id, target, "link", 1.5)

    # 2. Shared non-ubiquitous tags
    by_tag: dict[str, list[str]] = {}
    for doc in docs:
        for tag in doc.tags:
            by_tag.setdefault(tag, []).append(doc.id)

    max_tag_docs = max(2, int(len(docs) * cfg.max_tag_doc_ratio))
    for tagged_ids in by_tag.values():
        if len(tagged_ids) < 2 or len(tagged_ids) > max_tag_docs:
            continue
        for i, a in enumerate(tagged_ids):
            for b in tagged_ids[i + 1 :]:
                _add_pair(a, b, "tag", 1.0)

    # 3. Lexical similarity via bm25s
    corpus_tokens = [_tokenize_doc(d) for d in docs]
    retriever = bm25s.BM25()
    retriever.index(corpus_tokens, show_progress=False)
    k = min(cfg.top_k + 1, len(docs))
    indices, scores = retriever.retrieve(corpus_tokens, k=k, show_progress=False)

    for src_idx, src_id in enumerate(doc_ids):
        row_idx = indices[src_idx]
        row_scores = scores[src_idx]
        for j in range(len(row_idx)):
            tgt_idx = int(row_idx[j])
            bm25_score = float(row_scores[j])
            if tgt_idx == src_idx or bm25_score < cfg.min_bm25_score:
                continue
            tgt_id = doc_ids[tgt_idx]
            key = _canonical_pair(src_id, tgt_id)
            pair_reasons.setdefault(key, set()).add("bm25")
            pair_scores[key] = max(pair_scores.get(key, 0.0), bm25_score)

    candidates = [
        CandidatePair(
            doc_a=a,
            doc_b=b,
            score=round(pair_scores[(a, b)], 4),
            reasons=tuple(sorted(pair_reasons[(a, b)])),
        )
        for a, b in pair_reasons
    ]
    candidates.sort(key=lambda p: (-p.score, p.doc_a, p.doc_b))
    return candidates[: cfg.max_pairs]
