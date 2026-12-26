# Architecture

Status: 25 December 2026. Requirements and technology choices are in [PRD.md](../PRD.md); measured results are in [README.md](../README.md). This document covers how the parts fit together and what is still undecided.

**Built:** ingestion, extraction, review, the ledger, the MCP server, the alerts and the eval harness. **Not built:** the rest of the proactive agent, which is wording by a model and `list_alerts`. Items marked *proposed* are suggestions, not agreed decisions.

## System overview

```mermaid
flowchart LR
    inbox[Inbox<br/>email, upload] --> raw[(Raw store)]
    raw --> extract[Extraction<br/>LLM call + validation]
    extract --> review[Review<br/>user approves the diff]
    review --> ledger[(Ledger)]
    ledger --> mcp[MCP server]
    ledger --> agent[Alert rules<br/>daily, on approval]
    mcp -->|propose_entry| review
    agent --> alerts[Alerts page]
    assistant[Claude, ChatGPT] <--> mcp

```

Three rules shape the design:

1. **Only a user's approval writes to the ledger.** Extraction, the agent and the MCP server can only propose.
2. **Document text is data.** The model that reads documents has no tools and returns only a typed object.
3. **Code checks the model.** Arithmetic, checksums and quote matching are deterministic and never delegated to an LLM.

## Extraction (built)

`pipeline.run(pdf_bytes, model, effort)` in `src/wia/extract/pipeline.py` is the entry point. It stores nothing. `src/wia/server.py` serves it over HTTP in the container.

```mermaid
flowchart LR
    pdf[PDF bytes] --> call[Model call<br/>baseline.extract]
    call -->|Extraction| locate[locate<br/>find quotes in the PDF]
    locate -->|boxes| validate[validate]
    validate --> out[Extraction, flags, boxes]
    call -->|refused or truncated| failed[flag: extraction_failed]
```

| Step | Module | What it does |
| --- | --- | --- |
| Model call | `baseline.py` | Sends the PDF once and gets back an `Extraction`: the statement, printed exchange rates, and a page and verbatim quote per value |
| Locate | `locate.py` | Finds each quote in the PDF's text layer and returns its box. Scans have no text layer, so they get no box |
| Validate | `validate.py` | Returns review flags. An empty list means every check passed |

The checks cover ISIN checksums, duplicate or missing holdings, quantity × price, holdings plus cash against the stated total, period dates, whether each quote contains its value and appears on the page, and whether the PDF holds text a reader cannot see (`hidden.py`).

**What the caller must handle**

- **API errors:** `run` raises them. The eval runner leaves the document for a rerun; the server answers 503 and the queue tries again.
- **Rotated pages:** boxes use page coordinates before rotation. `render.py` draws them onto the page with PyMuPDF, which applies the rotation.
- **Money as floats:** the app parses the server's JSON straight into `Decimal`, so the ledger never sees a float.

**Known limits**

- Validation is weakest on scans, where a quote cannot be compared with the page: 75.0% of injected faults are caught, against 95.3% overall.
- Checks prove that values are consistent and printed, not that they are honest. The model still copies some hidden text: in the adversarial set, a white holding with a matching total changed the figures in 7 of 9 attempts. Such a document is always flagged, but only the reviewer can stop it.
- Only PDFs from DEGIRO and ING are supported. The PRD also asks for CSV, XLSX, email bodies and pension statements.

## Hosting on Cloudflare

```mermaid
flowchart LR
    app[App Worker, Python<br/>UI, upload, email, queue consumer] --> r2[(R2<br/>raw files, page images)]
    app <--> queue[Queue]
    app <--> d1[(D1<br/>ledger, proposals)]
    app <-->|PDF in, JSON out| wrap[Extractor Worker<br/>TypeScript, not public]
    wrap <--> box[Container<br/>pipeline.run]
    box --> claude[Claude API]
```

| Part | Runs on | Notes |
| --- | --- | --- |
| Ledger, proposals, document states | D1 | SQLite, not Postgres. One database for v1; the limit is 10 GB per database |
| Raw files | R2 | Kept apart from the ledger, as the PRD requires |
| UI | Python Worker, FastAPI and Jinja2 | HTML rendered on the server, no separate frontend |
| Background jobs | Queue, consumed by the app Worker | Failed jobs are retried three times, then marked as failed through a dead letter queue |
| Extraction | Container behind a small TypeScript Worker | Cloudflare documents containers only for JavaScript and TypeScript |
| Inbound email | Email Routing, handled by the app Worker | Messages are limited to 25 MiB |
| Sign-in | Cloudflare Access | The app also checks the token itself, and refuses when anything is missing |
| Daily alert check | Cron trigger of the app Worker | 05:00 UTC. A failed run counts as a failed invocation on the dashboard |

**Why extraction needs a container.** Python Workers run on Pyodide, which causes three problems for the current code:

- PyMuPDF is a compiled package. It is not in Pyodide's package list, and its own Pyodide build is [experimental](https://pymupdf.readthedocs.io/en/latest/pyodide.html).
- Pyodide [cannot start threads](https://pyodide.org/en/stable/usage/wasm-constraints.html), and the trace exporter (`BatchSpanProcessor`) uses one.
- A Worker has [128 MB of memory](https://developers.cloudflare.com/workers/platform/limits/), which is tight for a large PDF plus its base64 copy.

The container gets a PDF and returns JSON. It has the Claude API and Langfuse keys but no access to D1 or R2, so a malicious PDF that exploits the parser cannot reach the ledger. It could still leak those keys, because the container needs internet access. Containers need the Workers Paid plan.

**What D1 changes in the design**

- **No decimal type:** store money as integer minor units (cents), and quantities, prices and exchange rates as decimal text. Never use `REAL` for them.
- **No interactive transactions:** a Worker cannot read, decide and then write inside one transaction. [`batch()`](https://developers.cloudflare.com/d1/worker-api/d1-database/#batch) is atomic, so the approval checks must be part of the SQL itself (see [Stored data](#stored-data)).
- **Deletion is not immediate:** [Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/) can restore a paid database to any minute in the last 30 days. Deleted figures stay recoverable for that long, and the privacy text must say so.

**Jobs can run twice.** Queues deliver [at least once](https://developers.cloudflare.com/queues/reference/delivery-guarantees/). Each message carries a job ID, and the document remembers which job it waits for. Results of a finished or replaced job are ignored. Two deliveries at the same moment can still cost a second model call.

**EU location.** Create D1, R2 and Queues with the `eu` jurisdiction, and constrain the container to it. For D1 this can [only be set at creation](https://developers.cloudflare.com/d1/configuration/data-location/). It covers storage and the container, not everything: Workers can run outside the EU, and documents still go to the Claude API, traces to Langfuse and the app's logs to Grafana.

## Ingestion to ledger

### Document states

```mermaid
stateDiagram-v2
    [*] --> received: stored and hashed
    [*] --> quarantined: unverified sender
    received --> pending_review: extraction finished
    received --> failed: retries exhausted
    received --> received: stuck for 15 minutes, user runs it again
    failed --> received: user runs it again
    quarantined --> received: user accepts it
    pending_review --> approved: user approves
    pending_review --> rejected: user rejects
    approved --> [*]
    rejected --> received: user runs it again
```

Every document waits for approval, flagged or not. Flags decide what the reviewer sees first and which fields are highlighted. A document without usable figures (locked, unreadable, or refused by the model) is marked failed, with the reason.

### Stored data

| Record | Holds | Key point |
| --- | --- | --- |
| Document | Hash, sender, received time, state, current job | Unique on user and hash, so a repeat upload is dropped without revealing that another user has the same file |
| Extraction | Job ID, output, flags, model, prompt hash | Kept separately from the document, so a rerun does not overwrite the earlier result |
| Proposal | Proposed snapshot, decision, time | The only route into the ledger. The diff is computed when shown, not stored |
| Account | Provider, account number | Matched on user, provider and account number, ignoring spaces and case |
| Snapshot | Account, period end, cash, fees, total, holdings | One active per account and period end, linked to its proposal. A correction marks the old one as replaced |
| Alert | Type, account or currency, date, figures, snapshots behind it, state | One per user, type, subject and date, so a repeated check updates it |
| Cash limit | User, currency, amount | No limit means no idle-cash alert |

**Store snapshots, not a running balance.** A user can upload a year of statements in any order. With dated snapshots, the current balance is the latest one and history needs no rebuilding. The diff compares a document with the closest earlier snapshot of the same account.

**Approval is one D1 batch.** Its first statement claims the proposal by writing a random token, and only if the proposal is still pending and the snapshot it was compared with is still the current one. A condition that matches no rows does not roll the batch back, so every later statement acts only on the proposal holding that token. A double click or an outdated diff therefore writes nothing, and the UI shows the current version.

**Net worth** is the latest snapshot of each account, added up per currency. Currencies are not converted, because there is no rate source yet. The pie chart shows what one currency's accounts hold; a position in another currency is converted at the rate printed on its own statement.

## Ledger readers

- **MCP server (built):** four read tools, plus `propose_entry`, which creates a proposal that the user reviews like any statement. It is a Worker of its own, because the app has no memory left for it. Cloudflare Access does the OAuth sign-in and passes on a signed token. The user comes from that token, never from a tool argument. Assistants see the last 4 characters of an account number.
- **Alerts (built):** checked daily and after each approval. Rules in code (`app/src/alerts.py`) decide whether an alert fires, so precision and recall are tested without a judge model. Each check first marks every open alert as resolved, then opens the ones that still apply, in one batch. A dismissed alert stays dismissed. If the check after an approval fails, the approval stands and the daily run checks again. *Proposed:* a model writes the wording; for now it is a fixed sentence per type. Alerts never change the ledger.

## Trust boundaries

| Input | Risk | Control |
| --- | --- | --- |
| Email | Forged sender, unwanted files | Extract only from allowlisted senders that pass DMARC, quarantine the rest; limit type and size |
| Browser | Requests forged by another site | Same-origin check on every change, strict content security policy |
| Document text | Prompt injection, fake figures | No tools, typed output, validation, user approval |
| MCP client | Reading another user's data, unwanted writes | Access policy for one address, user taken from the token, proposals only, 60 requests a minute |
| Assistant provider | Balances leaving the system | Only assistants the user connects; what they read goes to their provider |
| Trace backend | Financial data leaving the system | Prompts and responses are off by default |
| Log backend | Personal data leaving the system | Our messages hold only job IDs, error codes, tool names and an opaque user ID; request and email records are off |

Traces carry only the names of failed checks. The full flags contain ISINs, which show what a user owns.

## Tracing, monitoring and evals (built)

- **Tracing:** each document is one OpenTelemetry trace with the model call, `locate` and `validate`, plus the document hash and the names of failed checks. It is off unless the Langfuse keys are set.
- **Monitoring:** Cloudflare exports the logs of the app and the MCP server to Grafana Cloud. Grafana queries Cloudflare's analytics API for requests, CPU and memory. The dashboard and the alerts are in `infra/`; those about jobs and tool calls match the text of the log lines.
- **Evals:** `evals/run.py` calls the same `pipeline.run` as production. Each pull request runs the 20-document smoke set and the 30-document adversarial set against `evals/thresholds.json`. `evals/faults.py` measures how many injected errors validation catches. `evals/mcp_run.py` asks 40 questions through the real MCP server, also on each pull request.

## Decisions

Made on 22 December 2026.

| Question | Decision |
| --- | --- |
| Database and background jobs | Cloudflare D1, Queues and Workers, with a container for extraction |
| Approval state | D1 only. LangGraph is used only where a flow needs it, and nothing in this design does yet |
| Correcting an approved snapshot | A new proposal replaces it. The old snapshot is kept as history |
| Deleting a document (not built) | The user chooses: delete only the file, or the figures too. Deleting the account removes everything |
| UI | Server-rendered templates |
| Region | EU |
| Queue consumer | Python, in the app Worker. Only the container wrapper is TypeScript |
| Sign-in | Cloudflare Access for a single user, also for assistants (Managed OAuth); revisit before adding others |
| Assistant permissions | No separate scopes: every connected assistant can read and propose |
| MCP server | The official Python SDK on a Python Worker. It runs close to the 128 MB limit; the fallback is a container |
