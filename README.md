# wealth_inbox_agent

A personal wealth tracker that updates itself: forward a financial statement, and an agent extracts the figures, reconciles them and flags anything worth acting on. See [PRD.md](PRD.md).

Evals come first. This repo starts with the eval harness and a plain-prompt baseline, and every later change has to beat it.

## Phase 1: eval harness

| Piece | Where |
| --- | --- |
| Extraction schema | `src/wia/schema.py` |
| Synthetic statement generator (4 layouts, 2 providers) | `evals/synth/` |
| Dataset: 200 PDFs plus truth JSON, committed | `evals/data/synthetic/` |
| Graders (exact match, no LLM judge) | `evals/graders.py` |
| Runner and experiments log | `evals/run.py`, `evals/experiments.csv` |
| Plain-prompt baseline extractor | `src/wia/extract/baseline.py` |

**Dataset.** 50 documents per layout (DEGIRO portfolio overview, DEGIRO account statement, ING current account, ING investment statement). Each layout has 30 clean documents, 8 fake scans (rasterised, skewed, blurred, JPEG), 4 with a rotated page, 4 multi-currency and 4 with no stated total. All documents are synthetic, with invented products and valid-checksum ISINs. No real documents ever enter this repo. The 20-document smoke subset has one document per (layout, noise) pair.

**Metrics.** Classification accuracy (provider and document type), field-level F1 (holdings matched by ISIN, numbers within 0.005), share of documents with zero errors, p50 cost in € per document and p95 latency. Results are broken down by noise type and layout.

## Reproduce

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest                                     # graders, ISIN, dataset consistency
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run python scripts/check_independence.py
ant auth login                                    # or set ANTHROPIC_API_KEY
uv run python -m evals.run --model claude-haiku-5-5 --subset smoke --name my-run
```

Optional pre-commit hook running the independence check: `git config core.hooksPath scripts/hooks`.

`uv run python -m evals.synth.generate --seed 42` rebuilds the dataset. The truth JSON is reproducible exactly. Scan PDF bytes are not, so the committed PDFs are the reference.

## Baseline (plain prompt, effort medium)

| Model | Classification | Field F1 | Zero-error docs | € / doc p50 | Latency p95 |
| --- | --- | --- | --- | --- | --- |
| Claude Opus 5.5 | pending | pending | pending | pending | pending |
| Claude Haiku 5.5 | pending | pending | pending | pending | pending |

The v1 targets in the PRD are 99% classification, 95% field F1, 85% zero-error documents, under €0.01 per document and under 20 s p95.

## CI

Every push runs ruff, mypy, the unit tests and the independence check, and checks that the truth data regenerates identically. Every PR also runs the smoke subset on Haiku against `evals/thresholds.json`. A manual dispatch runs the full 200 on a chosen model. Both eval jobs sign in with GitHub's OIDC token through Anthropic workload identity federation, so no API key is stored in the repo.
