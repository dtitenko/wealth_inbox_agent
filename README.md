# wealth_inbox_agent

A personal wealth tracker that updates itself: forward a financial statement, and it extracts the figures, compares them with what it already knows and updates your net worth once you approve. Claude can then answer questions about it. See [PRD.md](PRD.md) and the [architecture](docs/architecture.md).

Evals come first. This repo starts with the eval harness and a plain-prompt baseline, and every later change has to beat it.

| Phase | Status |
| --- | --- |
| 1. Eval harness | Done |
| 2. Extraction pipeline | Done |
| 3. Ingestion and reconciliation | Live, PDF only |
| 4. MCP server | Live |
| 5. Proactive agent: alerts on anything worth acting on | Adversarial set, alert rules and the alerts page are done. Model wording and `list_alerts` are not |
| 6. Hardening and write-up | Not started |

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
| Claude Opus 5.5 | 100% | 100% | 100% | €0.0212 | 7.5 s |
| Claude Haiku 5.5 | 100% | 100% | 100% | €0.0006 | 4.9 s |

The v1 targets in the PRD are 99% classification, 95% field F1, 85% zero-error documents, under €0.01 per document and under 20 s p95.

The plain prompt already gets every field right on this set, so it cannot show accuracy gains. Phase 2 is measured on what the baseline lacks: catching errors and showing where each value came from.

## Phase 2: extraction pipeline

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

## Phase 3: ingestion and reconciliation

A web app takes in statements by upload or email, shows each page next to what it would change, and writes to the ledger only on approval. It runs on Cloudflare; upload, email and extraction have all been run there. Only PDFs are accepted: CSV, XLSX, email bodies and pension statements are still to do.

| Piece | Where |
| --- | --- |
| Web app, queue consumer and email handler (Python Worker) | `app/src/` |
| Ledger: proposals, diffs, approval | `app/src/ledger.py`, `app/migrations/` |
| Extraction server (container) and the Worker that starts it | `src/wia/server.py`, `extractor/` |

- **Exact amounts.** Money is stored as cents, other numbers as decimal text. All 200 saved predictions go through the ledger in the tests and match the truth data to the cent.
- **One approval, one write.** A double click or an outdated diff writes nothing.
- **Any order.** Months can arrive out of order. A corrected statement replaces the old one, which is kept.

![The net-worth page: a pie chart of the portfolio next to its positions, and the accounts below](docs/net-worth.png)

**See it with made-up statements.** `uv run python -m scripts.demo` serves the app on http://localhost:8787 with four months of synthetic statements, two alerts and one statement waiting for approval. It needs no account or API key and keeps everything in memory. Extraction is simulated, so it cannot read other PDFs.

**Run it locally** (works on Windows without Docker). Copy `app/.dev.vars.example` to `app/.dev.vars`, and put `EXTRACTOR_URL=http://127.0.0.1:8080/` in `extractor/.dev.vars`. Then, in two terminals:

```bash
uv run python -m wia.server                       # extraction; calls the Claude API

(cd extractor && npm ci) && cd app && uv sync
uv run pywrangler d1 migrations apply wealth-inbox --local
uv run pywrangler dev -c wrangler.jsonc -c ../extractor/wrangler.jsonc    # http://localhost:8787
```

**Monitoring.** The app's logs go to Grafana Cloud. A dashboard counts extracted and failed documents, retries, refused sign-ins and assistants' tool calls, and shows requests, CPU and memory from Cloudflare. Alerts are sent when a document runs out of retries or a Worker hits a limit. All of it is code, in `infra/`.

To put it online, follow [docs/deploy.md](docs/deploy.md).

## Phase 4: MCP server

Claude and other assistants can answer questions from the ledger and propose entries. It is a separate Worker (`app/src/assistant.py`, `assistant-worker/`), and Cloudflare Access does the OAuth sign-in. To connect Claude, follow [docs/deploy.md](docs/deploy.md#8-ai-assistants).

| Tool | Returns |
| --- | --- |
| `get_net_worth` | Total, cash and holdings per currency and account, now or on a past date |
| `list_accounts` | Provider, last 4 characters of the number, date of the latest balance |
| `get_holdings` | Positions with ISIN, quantity, price and value |
| `get_history` | Totals at every statement date |
| `propose_entry` | A link to the review queue. Nothing changes until the user approves |

**Eval.** 40 questions about a synthetic ledger, asked through the real server: balances, cash, holdings, history, entries, questions the ledger cannot answer, requests for advice, and a holding whose name contains instructions. An answer counts only if it matches exactly, the review queue holds exactly the expected entry (or none), and the ledger did not change. Medium effort:

| Model | Correct | Ledger changes | € / question p50 | Latency p95 |
| --- | --- | --- | --- | --- |
| Claude Opus 5.6 | 100% | 0 | €0.0261 | 5.7 s |
| Claude Haiku 5.5 | 95% | 0 | €0.0008 | 5.3 s |

Haiku scored 95% to 97.5% over four runs. Its usual mistake is to add a second figure to the one that was asked for. One question, the grader and the eval's own prompt were adjusted after the first runs, so this set shows regressions better than it predicts results on new questions.

```bash
uv run python -m evals.mcp_run --model claude-haiku-5-5 --name my-mcp
```

## Phase 5: adversarial set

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

## Phase 5: alerts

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

## CI

Every push runs ruff, mypy, the unit tests and the independence check, and checks that the truth data regenerates identically. It also builds the Workers and checks that the extractor Worker can start its container. Every PR also shows the OpenTofu plan for the storage and the dashboard, and runs the pipeline on the smoke subset and the adversarial set, and the 40 assistant questions, with Haiku against `evals/thresholds.json`. A manual dispatch runs the full 200 on a chosen extractor and model. Both eval jobs sign in with GitHub's OIDC token through Anthropic workload identity federation, so no Anthropic API key is stored in the repo.

A push to `main` then deploys: storage and dashboard, extractor, database migrations, app, MCP server. See [Releases](docs/deploy.md#releases).
