# Wealth inbox agent

Forward a bank or broker statement by email. A model extracts the figures, code checks them, and you approve the change to your net worth. Claude can then answer questions about it over MCP.

**The model never has the last word.** Every value points to where it is printed, deterministic checks flag what does not add up, and only a person can write to the ledger.

![The review page: the changes a statement would make, next to the page with a box around every value that was found](docs/review.png)

*The review page, with a made-up statement.*

## Results

| What is measured | Result | Test set |
| --- | --- | --- |
| Extracted fields correct (F1) | 100% | 200 synthetic statements |
| Cost and p95 latency per document | €0.0011 (median), 8.9 s | the same 200 |
| Injected extraction errors caught by the checks | 95.3%; 75.0% on scans | 1,209 faults |
| Wrong figures from attacks that nobody was warned about | 0 in 90 attempts; 7 before the hidden-text check | 30 hostile statements, 3 runs |
| Assistant questions handled correctly | 95% to 97.5% with Haiku, 100% with Opus | 40 questions |
| Ledger changes made by an assistant | 0 | the same 40 |
| Alert precision and recall | 100% and 100% | 50 account histories |

Extraction uses Claude Haiku 5.5. The method, all runs and the commands to repeat them are in [docs/evals.md](docs/evals.md).

## What the evals taught me

- **Invisible data was more dangerous than injected instructions.** Instructions hidden in a statement never changed the pipeline's figures. An extra holding in white text, with a total that included it, did in 7 of 9 attempts, and every check passed because the numbers added up. The app now flags any text a reader cannot see. The model still copies such figures, so the reviewer has to act on the warning.
- **A perfect score can mean the test is too easy.** A plain prompt already got every field right on the 200 statements, so they cannot show an accuracy gain. I measured what the prompt lacks instead: showing where each value came from, and catching errors, tested by injecting known faults.
- **The alerts did not need a model.** Given the rules in words, Haiku matched my code on all 50 histories. I kept the code: it costs nothing, gives the same answer every time and returns its evidence.

## How it works

```mermaid
flowchart LR
    inbox[Email or upload] --> extract[Extraction<br/>one model call]
    extract --> check[Checks in code<br/>quotes, sums, ISINs, hidden text]
    check --> review[Review<br/>a person approves]
    review --> ledger[(Ledger)]
    ledger --> alerts[Alert rules]
    ledger --> mcp[MCP server]
    mcp <--> claude[Claude]
    mcp -->|proposed entry| review
```

- **Extraction** is one structured-output call that returns each value with its page and a verbatim quote. The model has no tools. Code then finds each quote in the PDF.
- **The ledger** stores exact amounts as dated snapshots, so statements can arrive in any order. One approval is one atomic write; a double click or an outdated page writes nothing.
- **The MCP server** has four read tools (`get_net_worth`, `list_accounts`, `get_holdings`, `get_history`) and `propose_entry`, which only adds to the review queue.
- **Alerts** report a missing statement, idle cash, rising fees or a large currency move, with links to the statements behind them.

It is written in Python with FastAPI and Pydantic, and runs on Cloudflare: Workers, Queues, D1, R2 and a container for extraction. OpenTofu manages the storage and the Grafana dashboard. The reasons and trade-offs are in [docs/architecture.md](docs/architecture.md).

## Try it

You need [uv](https://docs.astral.sh/uv/). The demo needs no account or API key:

```bash
uv sync
uv run python -m scripts.demo    # http://localhost:8787
```

It shows four months of made-up statements, two alerts and one statement waiting for approval. Everything stays in memory. Extraction is simulated, so it cannot read your own PDFs.

![The net-worth page: a pie chart of the portfolio next to its positions, and the accounts below](docs/net-worth.png)

Run the tests, then a 20-document eval. The eval calls the Claude API, so sign in with `ant auth login` or set `ANTHROPIC_API_KEY`:

```bash
uv run pytest
uv run python -m evals.run --extractor pipeline --model claude-haiku-5-5 --subset smoke --name my-run
```

<details>
<summary>Run the full app locally, with real extraction</summary>

Works on Windows without Docker, and needs Node. Copy `app/.dev.vars.example` to `app/.dev.vars`, and put `EXTRACTOR_URL=http://127.0.0.1:8080/` in `extractor/.dev.vars`. Then, in two terminals:

```bash
uv run python -m wia.server                       # extraction; calls the Claude API

(cd extractor && npm ci) && cd app && uv sync
uv run pywrangler d1 migrations apply wealth-inbox --local
uv run pywrangler dev -c wrangler.jsonc -c ../extractor/wrangler.jsonc    # http://localhost:8787
```

</details>

To put it online and connect Claude, follow [docs/deploy.md](docs/deploy.md).

## CI

Every pull request runs the linters, type checks and tests, builds the Workers, and runs three evals against the real model: 20 statements, the 30 hostile ones and the 40 assistant questions. A score below `evals/thresholds.json` fails the build, and so does a single undetected attack. Merging to `main` deploys.

## Limits

- **All results come from synthetic statements** in four layouts. Real ones will be messier.
- **Scans are the weak spot.** They have no text to compare a quote with, so the checks catch fewer errors and the reviewer is told to check the figures.
- **PDFs from DEGIRO and ING only.** CSV, Excel, email bodies and pension statements are not supported.
- **One user per deployment**, and currencies are not converted in the net-worth totals.
- **It reports numbers; it does not give financial advice.** The project is not affiliated with DEGIRO or ING.

## Find your way around

| Path | What is there |
| --- | --- |
| `src/wia/extract/` | Extraction, quote matching and checks |
| `app/src/` | Web app, ledger, alerts and MCP server |
| `evals/` | Datasets, graders, runners and the [experiments log](evals/experiments.csv) |
| `infra/` | Storage, dashboard and monitoring as code |
| [PRD.md](PRD.md) | Goals, scope and targets |

## License

[AGPL-3.0](LICENSE). PyMuPDF, which reads the PDFs, uses the same license.
