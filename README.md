# FreshGraph

[![CI](https://github.com/AbhishekNaik1112/freshgraph/actions/workflows/ci.yml/badge.svg)](https://github.com/AbhishekNaik1112/freshgraph/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e)](LICENSE)
[![SARIF v2.1.0](https://img.shields.io/badge/SARIF-v2.1.0-0ea5e9)](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html)
[![MCP stdio](https://img.shields.io/badge/MCP-stdio-8b5cf6)](https://modelcontextprotocol.io/)

*A CPU-light, deterministic-first knowledge freshness and contradiction auditor for AI agent and RAG knowledge bases.*

**Repository:** <https://github.com/AbhishekNaik1112/freshgraph>

---

## What FreshGraph Is

**FreshGraph** is an open-source CLI tool, CI gate, OASIS SARIF v2.1.0 reporter, and `stdio` MCP server that audits Markdown and [OKF (Open Knowledge Format)](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md) knowledge bases for **usage-weighted staleness** and **cross-document contradictions**—without a database, GPU, or paid API keys.

Most evaluation tools inspect what an LLM *generated at runtime*. FreshGraph audits the underlying **knowledge corpus before retrieval fails**:

1. **Which stale docs are agents actually retrieving most often?** (`staleness_score × retrieval_usage_weight`)
2. **Which docs silently contradict each other on timeouts, limits, versions, dates, or policies?**

---

## The Idea Behind It

### Why Vector Search Alone Breaks Over Time
Vector similarity has no sense of time. When a deprecated runbook or an old API guide shares high semantic overlap with a user query, your retriever happily surfaces the stale chunk ahead of newer guidance—causing agents to quote retired endpoints, wrong timeouts, or superseded security rules with high confidence.

### Why Naive "LLM-for-Everything" Auditors Don't Scale
- **Cost & Rate-Limit Explosion:** Checking $O(N^2)$ document pairs with an LLM hits free-tier TPM/RPD ceilings fast (e.g., Groq's 8,000 TPM text limit).
- **Flaky & Non-Deterministic CI:** Running an LLM judge on every pull request makes CI slow, expensive, and noisy.
- **Blind to Traffic:** A 300-day-old archive note that nobody queries is low-risk; a 180-day-old doc retrieved at rank 1 twenty times a day is an active production incident.

### FreshGraph's Approach: Deterministic-First + Usage-Weighted
Inspired by right-sizing engineering principles (rules where determinism wins, AI only where ambiguity remains):

- **Rules handle the predictable 90%+ offline for \$0:** Git history + filesystem timestamps, deprecation banners, dangling internal links, unit-normalized numbers (`30s` vs `5000ms`), `packaging` semver comparisons, lifecycle dates, and boolean polarity flips (`required` vs `optional`).
- **Usage weighting focuses human cleanup:** Optional JSONL retrieval logs boost priority on frequently retrieved rank-1 documents so teams fix high-impact rot first.
- **Optional cached LLM tie-breaker:** Only when `--llm` is enabled *and* a topically similar pair yields no deterministic verdict does FreshGraph send `<1,500`-token excerpts to a free OpenAI-compatible API (Groq, Gemini, OpenRouter `:free`, or local Ollama), cached persistently in `sqlite3` WAL mode.

---

## Use Cases

- **RAG & Agent KB Hygiene:** Catch conflicting limits, versions, and deprecated runbooks across engineering wikis before embeddings go stale.
- **Coding-Agent Workspace Audits (`AGENTS.md` / Docs Vaults):** Expose live freshness and conflict diagnostics directly to Claude Code, Cursor, or any MCP client via `freshgraph mcp`.
- **Pull-Request CI Gates & GitHub Code Scanning:** Fail PRs that introduce or leave high-priority stale/conflicting docs (`--fail-on high|contradiction`) and surface inline annotations via OASIS SARIF v2.1.0.
- **Zero-Coupling Companion to [Knowledge Atlas](https://github.com/AbhishekNaik1112/knowledge-atlas):** Audit live Knowledge Atlas bundles directly via `--atlas-url` (`GET /export.zip`) or local `.zip` exports without running Postgres or `pgvector`.

---

## How It Works

```text
  Markdown / OKF Dir (.git) ─┐
  Portable .zip Bundle      ─┼─► Parser & Link Graph ─► Git History (batched) / mtime
  Atlas GET /export.zip     ─┘          │                        │
                                        ▼                        ▼
  JSONL Retrieval Logs ───────► Usage Weighting        Deterministic Staleness Scorer
  (ts, chunk_id, rank)          1 + log1p(hits) ─────► priority = staleness × usage
                                        │
                                        ▼
                        Candidate Pairs (links + tags + bm25s)
                                        │
                                        ▼
                 Deterministic Extractors (units, semver, dates, policy)
                                        │
                    ┌───────────────────┴───────────────────┐
                    ▼ (rule match)                          ▼ (ambiguous + --llm)
          Suggested Winner Heuristic            <1,500-tok Excerpt + sqlite3 WAL Cache
                    │                                       │
                    └───────────────────┬───────────────────┘
                                        ▼
           Rich Console | JSON | Markdown | SARIF v2.1.0 | CI Exit (0/1/2) | stdio MCP
```

### Pipeline Stages
1. **Bundle & Graph Loader (`parser.py`, `links.py`, `bundle.py`):** Parses YAML frontmatter (`type` optional by default, strict with `--require-type`), falls back to ATX H1 titles outside fenced code blocks, normalizes timestamps to UTC, skips structural files (`index.md`, `log.md`), and validates `.zip` archives with file-count (500), size (20 MiB), and path-traversal guards.
2. **Batched Git History (`git_history.py`):** Runs a single batched `git log` call per audit (avoiding Windows handle leaks), falling back gracefully to filesystem `mtime` on untracked files, `--no-git`, shallow clones, or `.zip` exports.
3. **Usage-Weighted Staleness (`retrieval_logs.py`, `staleness.py`):**
   - Maps `chunk_id` / `doc_id` (`#anchor`, `::chunkN`, `:chunkN`, `@chunkN`) to parent document IDs.
   - Scores each hit by rank discount $1 / \log_2(\text{rank} + 1)$ and 30-day exponential recency half-life, yielding `usage_weight = 1 + log1p(weighted_hits)` (`1.0` when `--logs` is omitted).
   - Combines 5 explainable staleness signals: **age decay**, **deprecation/WIP markers** (ignoring fenced code blocks), **dangling internal links**, **git-vs-frontmatter churn mismatch**, and **linked neighbor drift**.
4. **Contradiction Engine (`contradictions/`):**
   - **Candidates (`candidates.py`):** Pairs documents sharing internal links, non-ubiquitous tags, or high `bm25s` lexical similarity.
   - **Extractors (`extractors.py`):** Normalizes units (`ms/s/min/h/d`, `B/KB/MB/GB/TB`, `KiB/MiB/GiB/TiB`, `%`, `$`), validates versions via `packaging.version.Version` (ignoring `"upgraded from ..."` notes), compares lifecycle dates at day vs. month granularity, and detects boolean/requirement polarity flips.
   - **Adjudicator (`adjudicator.py`):** Suggests the likely canonical winner (`+3` active vs. deprecated, `+2` newer timestamp, `+1` higher incoming links) and optionally calls an OpenAI-compatible REST judge cached in `~/.cache/freshgraph/llm_cache.sqlite` (WAL mode).

---

## Quickstart & CLI Reference

### Installation

Run zero-install with `uvx` (from GitHub or local checkout), or install via `uv` / `pip`:

```bash
# Run directly without installing
uvx --from "git+https://github.com/AbhishekNaik1112/freshgraph.git" freshgraph check ./docs

# Core CLI install (55.74 MB site-packages, zero DB/GPU)
pip install "git+https://github.com/AbhishekNaik1112/freshgraph.git"

# Optional extras
pip install "freshgraph[mcp] @ git+https://github.com/AbhishekNaik1112/freshgraph.git"    # stdio MCP server
pip install "freshgraph[llm] @ git+https://github.com/AbhishekNaik1112/freshgraph.git"    # httpx REST client for --llm
pip install "freshgraph[embed] @ git+https://github.com/AbhishekNaik1112/freshgraph.git"  # CPU ONNX embeddings (v0.2)
```

### CLI Commands

```bash
# Audit a Markdown directory with JSONL retrieval logs and fail CI on high/critical staleness
freshgraph check ./docs --logs ./logs/retrieval.jsonl --fail-on high

# Strict OKF validation + JSON report file
freshgraph check ./okf-bundle --require-type --format json --output report.json

# Generate OASIS SARIF v2.1.0 and fail on any detected contradiction
freshgraph check ./docs --format sarif --output freshgraph.sarif --fail-on contradiction

# Audit a Knowledge Atlas instance via GET /export.zip
FRESHGRAPH_ATLAS_TOKEN=... freshgraph check --atlas-url https://atlas.example.com --atlas-bundle mcp

# Optional cached LLM tie-breaker (Groq / OpenRouter :free / Gemini / local Ollama)
FRESHGRAPH_LLM_BASE_URL=https://api.groq.com/openai/v1 \
FRESHGRAPH_LLM_MODEL=llama-3.1-8b-instant \
FRESHGRAPH_LLM_API_KEY=... \
freshgraph check ./docs --llm

# Start local stdio MCP server
freshgraph mcp ./docs --logs ./logs/retrieval.jsonl
```

**Exit codes:** `0` = passed CI gate · `1` = `--fail-on` threshold breached · `2` = invalid target, flag, or configuration error.

---

## GitHub Actions + SARIF Setup

```yaml
name: Knowledge Freshness Audit
on: [pull_request]

jobs:
  freshgraph:
    runs-on: ubuntu-latest
    permissions:
      security-events: write
      contents: read
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0  # Preserve git history for commit churn & age scoring
      - uses: AbhishekNaik1112/freshgraph@main
        with:
          target: docs
          fail-on: high
          format: sarif
          output: freshgraph.sarif
          upload-sarif: "true"
```

---

## Stdio MCP Server

Install the `[mcp]` extra and expose three read-only tools over `stdin`/`stdout` JSON-RPC 2.0:

- `get_freshness(doc)` — staleness score, usage-weighted priority score, signals, and retrieval stats for a document ID or relative path.
- `list_stale(limit=10, min_score=0.0)` — top usage-weighted stale documents ordered by priority.
- `contradictions(doc=None)` — active conflict pairs with evidence claims and suggested winners (optionally filtered to one doc).

Example MCP client config:

```json
{
  "mcpServers": {
    "freshgraph": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/AbhishekNaik1112/freshgraph.git[mcp]", "freshgraph", "mcp", "./docs"]
    }
  }
}
```

---

## Verified Benchmarks & Dogfooding

Measured locally on Python 3.12 (Windows, CPU-only, `$0` API spend):

| Evaluation | Dataset / Scope | Measured Result |
| --- | --- | --- |
| **Planted-fault synthetic benchmark** (`tests/benchmark/test_benchmark.py`) | 44 docs, 12 planted conflicts, 8 adversarial compatible pairs, JSONL usage log (rules-only, 0 LLM calls) | **Precision = 1.0000**, **Recall = 1.0000**, **F1 = 1.0000** (`TP=12, FP=0, FN=0`); Staleness **NDCG@10 = 0.9952**, **Recall@10 = 0.9000** |
| **Knowledge Atlas `demo/web-dev-atlas`** | 69 cross-linked Markdown docs (including 1,508-line `large-system-design-guide.md`) | Completed in **3.69s** (`0` crashes, `0` structural issues, `3` TLS 1.3 vs TLS 1.2 version findings) |
| **Knowledge Atlas `crypto_bitcoin`** (`--require-type`) | 3 OKF concept docs + 3 structural `index.md` files | `1` high stale (`0.60`), `2` medium stale (`0.55`, `0.45`), `6` dangling links (`tables/inputs`, `tables/outputs`) |
| **Core install footprint** | `freshgraph` core-only `site-packages` (without optional extras) | **55.74 MB** across 19 packages |

---

## Roadmap

- **`v0.1` (Current):** Core CLI (`check`, `mcp`), batched git/`mtime` staleness, JSONL usage weighting, `bm25s` + deterministic contradiction extractors, optional `sqlite3`-cached `[llm]` tie-breaker, Rich/JSON/MD/SARIF v2.1.0, composite GitHub Action, `stdio` MCP server, Knowledge Atlas `/export.zip` bridge, planted-fault benchmark.
- **`v0.2` (Next):** `[embed]` `fastembed` (`bge-small-en-v1.5`) hybrid retrieval benchmarked vs `bm25s`, incremental `sqlite3` file-hash/git-SHA cache, `.freshgraphignore` + `freshgraph baseline`, self-contained HTML report, Langfuse/Phoenix log adapters.
- **`v0.3` (Planned):** Read-only Notion / Google Docs / Confluence adapters, Knowledge Atlas `POST /mcp` enrichment, temporal claim timelines, human-in-the-loop fix proposals.
- **`Stretch / v1.0` (Conditional):** Fine-tuned small NLI judge (`ModernBERT-base` / `DeBERTa-v3-small` on Kaggle `T4 x 2`) exported to ONNX; hosted tier only if OSS adoption validates demand.

---

## Development

```bash
uv sync --extra dev --extra mcp
uv run ruff check src tests
uv run mypy src
uv run pytest -v
```

Licensed under the [MIT License](LICENSE).
