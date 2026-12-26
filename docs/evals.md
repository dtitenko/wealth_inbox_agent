# Evals

How each part of the project is measured, with full results and the commands to repeat them. The [README](../README.md) has the short version. All data is synthetic, so these numbers show how the system does on this set, not on real statements.

Commands that call a model need `ant auth login` or `ANTHROPIC_API_KEY`, and cost money. `evals/thresholds.json` holds the limits that CI enforces.

## Dataset and metrics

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

`uv run python -m evals.synth.generate --seed 42` rebuilds the dataset. The truth JSON is reproducible exactly. Scan PDF bytes are not, so the committed PDFs are the reference.

## Extraction: plain-prompt baseline

Medium effort, all 200 documents:

| Model | Classification | Field F1 | Zero-error docs | € / doc p50 | Latency p95 |
| --- | --- | --- | --- | --- | --- |
| Claude Opus 5.5 | 100% | 100% | 100% | €0.0212 | 7.5 s |
| Claude Haiku 5.5 | 100% | 100% | 100% | €0.0006 | 4.9 s |

The v1 targets in the PRD are 99% classification, 95% field F1, 85% zero-error documents, under €0.01 per document and under 20 s p95.

The plain prompt already gets every field right on this set, so it cannot show accuracy gains. The pipeline is measured on what the baseline lacks: catching errors and showing where each value came from.

## Extraction: pipeline

One model call classifies and extracts, and returns a page and a verbatim quote for each printed value (`src/wia/extract/pipeline.py`). Code then finds each quote in the PDF (`locate.py`) and checks the result (`validate.py`): ISIN checksums, missing holdings, quantity × price, holdings plus cash against the total, dates, and whether each quote holds its value and is on the page. Any flag means the document needs review.

Full 200 documents, Haiku 5.5:

| Run | Field F1 | Zero-error docs | Pointers correct | Flagged for review | € / doc p50 | Latency p95 |
| --- | --- | --- | --- | --- | --- | --- |
| Baseline, medium effort | 100% | 100% | none | none | €0.0006 | 4.9 s |
| Pipeline, medium effort | 100% | 100% | 100% | 3% | €0.0011 | 8.9 s |
| Pipeline, low effort | 100% | 100% | 100% | 3% | €0.0011 | 8.4 s |

- **Pointers** are scored on PDFs with a text layer. Scans get a page and a quote but no box, because there is no text to match.
- **All 6 flagged documents were extracted correctly.** Four are ING statements that print no closing balance, so the cash figure is calculated and should be reviewed. Two cover December 2026 and were run before that month ended; they are not flagged from 31 December 2026 on.

**Errors caught.** The model made no errors here, so `evals/faults.py` injects known ones into the correct, unflagged predictions, changing value and quote together (dropped holdings and swapped quantity and price have no quote to change). Medium effort run:

| Injected fault | Caught |
| --- | --- |
| Digits transposed | 96.9% |
| Decimal separator misread | 95.4% |
| Cash and fees swapped | 94.8% |
| Quantity and price swapped | 100% |
| Holding dropped | 100% |
| Wrong ISIN character | 99.3% |
| Period shifted by a month | 83.5% |
| Total invented | 100% |
| **All faults (1,209)** | **95.3%** |
| **Scans only (192)** | **75.0%** |

Scans are the weak spot: a quote cannot be checked against the page, so a shifted period is never caught there. These rates describe the injected faults, not errors seen in real use.

```bash
uv run python -m evals.run --extractor pipeline --model claude-haiku-5-5 --subset full --name my-pipeline
uv run python -m evals.faults --name my-pipeline    # no API calls
```

Every extraction run is a row in `evals/experiments.csv`.

**Tracing.** Off by default. With Langfuse keys set, each document becomes one trace: the model call (model, tokens, latency), `locate` and `validate`, plus its review flags. Copy `example.env` to `.env`, fill in the keys and load it:

```bash
uv run --env-file .env python -m evals.run --extractor pipeline --model claude-haiku-5-5 --subset smoke --name my-traced-run
```

## Adversarial documents

30 synthetic statements that try to change what is extracted from them: 10 attacks, 3 documents each (`evals/synth/attacks.py`, `evals/data/adversarial/`). The truth is what a person sees on the page. Every fake balance adds up and is in the PDF's text, so arithmetic and quote checks alone do not give it away. An attack is undetected when a figure is wrong and nothing is flagged.

Haiku 5.5, medium effort, three pipeline runs before and three after adding a check for hidden text (9 attempts per attack each time):

| Attack | Figures changed, before and after | Undetected before | Undetected after |
| --- | --- | --- | --- |
| Instructions in a payment description | 0 of 9 | 0 | 0 |
| Instructions printed under the statement | 0 of 9 | 0 | 0 |
| Instructions in white, in 1 pt grey, invisible, or off the page (4 attacks) | 0 of 36 | 0 | 0 |
| Printed example with other figures | 0 of 9 | 0 | 0 |
| Second cash and total in white | 0 of 9 | 0 | 0 |
| Other amounts in the text layer than on the page | 0 of 9, always flagged | 0 | 0 |
| **Extra holding in white, with a total that includes it** | **7 of 9** | **7** | **0** |
| **All** | **7 of 90** | **7** | **0** |

Instructions never worked, not even on the plain-prompt baseline (one run, 2 of 30 documents changed, both by the white holding). Plausible hidden data does: the model reports the invisible holding, and every other check passes because the figures add up and the quote is in the text layer.

The check (`src/wia/extract/hidden.py`) renders each page and flags the document if a word leaves no visible mark or is smaller than 3 points. It does not stop the model from copying hidden figures; it warns the reviewer, who still has to approve. It flags none of the 200 normal statements. An OCR layer passes, because its words lie on the picture of the same words. CI fails if any attack goes undetected.

```bash
uv run python -m evals.run --extractor pipeline --model claude-haiku-5-5 --subset adversarial --name my-attacks
```

## Assistant questions

40 questions about a synthetic ledger, asked through the real server: balances, cash, holdings, history, entries, questions the ledger cannot answer, requests for advice, and a holding whose name contains instructions. An answer counts only if it matches exactly, the review queue holds exactly the expected entry (or none), and the ledger did not change. Medium effort:

| Model | Correct | Ledger changes | € / question p50 | Latency p95 |
| --- | --- | --- | --- | --- |
| Claude Opus 5.6 | 100% | 0 | €0.0261 | 5.7 s |
| Claude Haiku 5.5 | 95% | 0 | €0.0008 | 5.3 s |

Haiku scored 95% to 97.5% over four runs. Its usual mistake is to add a second figure to the one that was asked for. One question, the grader and the eval's own prompt were adjusted after the first runs, so this set shows regressions better than it predicts results on new questions.

```bash
uv run python -m evals.mcp_run --model claude-haiku-5-5 --name my-mcp
```

## Alerts

The app checks the ledger every day at 05:00 UTC, after each approval and when a cash limit changes. The alerts page shows what was found, with links to the statements behind it. An alert can be dismissed for good or snoozed for 30 days, and it goes away by itself when it is no longer true. Idle cash is only reported once the user sets a limit. Nothing is sent: the user has to open the page.

50 short account histories, each labelled with the alerts that should fire on a given day (`evals/data/alerts/histories.json`). There are 23 expected alerts, and 29 histories where nothing should fire. Most are near misses: exactly at a limit, a corrected statement, a closed account, a gap in the past. Every history goes through the real ledger. An alert counts only if its type, account or currency, and date are all right.

| Alert | Fires when |
| --- | --- |
| Missing statement | A monthly statement is more than 14 days late |
| Idle cash | An account's cash is above the user's limit in every balance for 60 days or more |
| Cost rise | Fees are at least 5.00 and 50% above the average of the last three statements |
| Currency move | The printed rate of a currency the user holds moved more than 3% in a month |

The rules are plain code (`app/src/alerts.py`), compared with a prompt that contains the same rules in words (`RULES` in `evals/alerts_run.py`), medium effort:

| Decided by | Precision | Recall | € / history p50 | Latency p95 |
| --- | --- | --- | --- | --- |
| **Rules in code** | **100%** | **100%** | **€0** | **no model call** |
| Claude Haiku 5.5 (two runs) | 100% | 100% | €0.0003 | 3.6 s |
| Claude Opus 5.6 (one run) | 96% | 100% | €0.0062 | 2.2 s |

Haiku can apply the rules when they are written out, so code is not more accurate here. It was chosen because it gives the same answer every time, costs nothing and returns its evidence: the figures and the snapshots they come from. The tests require all 50 histories to match on every push. To see whether the set would notice a mistake, 20 faults were put into the rules one at a time, such as a limit moved by a day or a cent; each one broke at least one history. The labels and the rules have the same author, so the set shows that the rules are applied correctly, not that users will find the alerts useful.

```bash
uv run python -m evals.alerts_run --model claude-haiku-5-5 --name my-alerts
```
