"""Cross-document contradiction candidate generation, extractors, and adjudication."""

from freshgraph.contradictions.adjudicator import (
    LLMCache,
    LLMVerdict,
    OpenAICompatJudge,
    build_pair_excerpts,
    detect_contradictions,
    estimate_tokens,
    format_judge_prompt,
    suggest_winner,
)
from freshgraph.contradictions.candidates import CandidateConfig, generate_candidates
from freshgraph.contradictions.extractors import (
    compare_doc_claims,
    extract_claims,
    extract_date_claims,
    extract_policy_claims,
    extract_quantity_claims,
    extract_version_claims,
)

__all__ = [
    "CandidateConfig",
    "LLMCache",
    "LLMVerdict",
    "OpenAICompatJudge",
    "build_pair_excerpts",
    "compare_doc_claims",
    "detect_contradictions",
    "estimate_tokens",
    "extract_claims",
    "extract_date_claims",
    "extract_policy_claims",
    "extract_quantity_claims",
    "extract_version_claims",
    "format_judge_prompt",
    "generate_candidates",
    "suggest_winner",
]
