"""Synthetic planted-fault benchmark verifying rules-only precision/recall floors."""

from __future__ import annotations

from tests.benchmark.corpus_builder import run_benchmark


def test_rules_only_synthetic_benchmark_meets_regression_floors() -> None:
    metrics = run_benchmark()
    print(
        "\n=== FreshGraph Synthetic Benchmark (Rules-Only, $0, 0 LLM calls) ===\n"
        f"Docs: {metrics.doc_count} | Planted conflicts: {metrics.planted_contradictions} | "
        f"Predicted: {metrics.predicted_contradictions}\n"
        f"TP={metrics.tp} FP={metrics.fp} FN={metrics.fn} | "
        f"Precision={metrics.contradiction_precision:.4f} "
        f"Recall={metrics.contradiction_recall:.4f} F1={metrics.contradiction_f1:.4f}\n"
        f"Staleness Priority: NDCG@10={metrics.staleness_ndcg_at_10:.4f} "
        f"Recall@10={metrics.staleness_recall_at_10:.4f}\n"
        f"FP pairs={metrics.false_positive_pairs} FN pairs={metrics.false_negative_pairs}"
    )

    assert metrics.contradiction_precision >= 0.80
    assert metrics.contradiction_recall >= 0.80
    assert metrics.contradiction_f1 >= 0.80
    assert metrics.staleness_ndcg_at_10 >= 0.85
    assert metrics.staleness_recall_at_10 >= 0.80
