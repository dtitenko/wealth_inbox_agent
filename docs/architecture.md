# Architecture

Status: draft, 22 December 2026. Requirements and technology choices are in [PRD.md](../PRD.md); measured results are in [README.md](../README.md). This document covers how the parts fit together and what is still undecided.

**Built today:** extraction, validation, tracing and the eval harness. They run from the command line on synthetic PDFs. **Not built:** everything else in the diagram below. Sections marked *proposed* are design suggestions, not agreed decisions.

## System overview

Solid boxes exist; dashed boxes are planned.

```mermaid
flowchart LR
    inbox[Inbox<br/>email, upload] --> raw[(Raw store)]
    raw --> extract[Extraction<br/>LLM call + validation]
    extract --> review[Review<br/>user approves the diff]
    review --> ledger[(Ledger)]
    ledger --> mcp[MCP server]
    ledger --> agent[Proactive agent]
    mcp -->|propose_entry| review
    agent --> alerts[Alerts]
    assistant[Claude, ChatGPT] <--> mcp

    classDef planned stroke-dasharray: 5 5
    class inbox,raw,review,ledger,mcp,agent,alerts,assistant planned
```

Three rules shape the design:

1. **Only a user's approval writes to the ledger.** Extraction, the agent and the MCP server can only propose.
2. **Document text is data.** The model that reads documents has no tools and returns only a typed object.
3. **Code checks the model.** Arithmetic, checksums and quote matching are deterministic and never delegated to an LLM.

## Extraction (built)

`pipeline.run(pdf_bytes, model, effort)` in `src/wia/extract/pipeline.py` is the entry point. It stores nothing.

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

The checks cover ISIN checksums, duplicate or missing holdings, quantity × price, holdings plus cash against the stated total, period dates, and whether each quote contains its value and appears on the page.

**What the caller must handle**

- **API errors:** `run` raises them. The eval runner leaves the document for a rerun; an ingestion worker will need its own retry.
- **Rotated pages:** boxes use page coordinates before rotation, so the review UI must apply the page's rotation when it draws a highlight.
- **Money as floats:** amounts must become `Decimal` before they reach the ledger.

**Known limits**

- Validation is weakest on scans, where a quote cannot be compared with the page: 75.0% of injected faults are caught, against 95.3% overall.
- Checks prove that values are consistent and printed, not that they are honest. Hidden text with a coherent set of fake figures could pass, because the text layer includes text a reader cannot see. The planned adversarial set needs to cover this.
- Only PDFs from DEGIRO and ING are supported. The PRD also asks for CSV, XLSX, email bodies and pension statements.

## Hosting on Cloudflare (decided, not built)

```mermaid
flowchart LR
    mail[Email handler] --> r2[(R2<br/>raw files)]
    app[App Worker<br/>UI, upload, MCP] --> r2
    mail --> queue[Queue]
    app --> queue
    queue --> consumer[Queue consumer Worker]
    consumer <-->|PDF in, JSON out| box[Container<br/>pipeline.run]
    consumer --> d1[(D1<br/>ledger, proposals)]
    app <--> d1
    cron[Daily cron Worker] <--> d1
    box --> claude[Claude API]
```

| Part | Runs on | Notes |
| --- | --- | --- |
| Ledger, proposals, document states | D1 | SQLite, not Postgres. One database for v1; the limit is 10 GB per database |
| Raw files | R2 | Kept apart from the ledger, as the PRD requires |
| UI | Python Worker, FastAPI and Jinja2 | HTML rendered on the server, no separate frontend |
| Background jobs | Queue and consumer Worker | Failed jobs are retried, then moved to a dead letter queue |
| Extraction | Container | Runs today's Python code unchanged |
| Daily agent run | Cron trigger | |
| Inbound email (*proposed*) | Email Routing | Replaces Postmark or Mailgun. Messages are limited to 25 MiB |

**Why extraction needs a container.** Python Workers run on Pyodide, which causes three problems for the current code:

- PyMuPDF is a compiled package. It is not in Pyodide's package list, and its own Pyodide build is [experimental](https://pymupdf.readthedocs.io/en/latest/pyodide.html).
- Pyodide [cannot start threads](https://pyodide.org/en/stable/usage/wasm-constraints.html), and the trace exporter (`BatchSpanProcessor`) uses one.
- A Worker has [128 MB of memory](https://developers.cloudflare.com/workers/platform/limits/), which is tight for a large PDF plus its base64 copy.

The container gets a PDF and returns JSON. It has the Claude API and Langfuse keys but no access to D1 or R2, so a malicious PDF that exploits the parser cannot reach the ledger. Containers need the Workers Paid plan.

**What D1 changes in the design**

- **No decimal type:** store money as integer minor units (cents), and quantities, prices and exchange rates as decimal text. Never use `REAL` for them.
- **No interactive transactions:** a Worker cannot read, decide and then write inside one transaction. [`batch()`](https://developers.cloudflare.com/d1/worker-api/d1-database/#batch) is atomic, so the approval checks must be part of the SQL itself (see [Stored data](#stored-data)).
- **Deletion is not immediate:** [Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/) can restore a paid database to any minute in the last 30 days. Deleted figures stay recoverable for that long, and the privacy text must say so.

**Jobs can run twice.** Queues deliver [at least once](https://developers.cloudflare.com/queues/reference/delivery-guarantees/). Each message carries a job ID, and that ID is unique on the extraction record, so a repeat delivery cannot create a second proposal. It can still cost a second model call.

**EU location.** Create D1, R2 and Queues with the `eu` jurisdiction, and constrain the container to it. For D1 this can [only be set at creation](https://developers.cloudflare.com/d1/configuration/data-location/). It covers storage and the container, not everything: Workers can run outside the EU, and documents still go to the Claude API and traces to Langfuse.

## Ingestion to ledger (proposed)

### Document states

```mermaid
stateDiagram-v2
    [*] --> received: stored and hashed
    [*] --> quarantined: unverified sender
    received --> pending_review: extraction finished
    received --> failed: retries exhausted
    failed --> received: retry
    pending_review --> approved: user approves
    pending_review --> rejected: user rejects
    approved --> [*]
    rejected --> [*]
```

Every document waits for approval, flagged or not. Flags decide what the reviewer sees first and which fields are highlighted. A refused or truncated extraction also goes to review, with nothing filled in.

### Stored data

| Record | Holds | Key point |
| --- | --- | --- |
| Document | Hash, sender, received time, state, raw file location | Unique on user and hash, so a repeat upload is dropped without revealing that another user has the same file |
| Extraction | Job ID, output, flags, boxes, model, prompt hash | Kept separately from the document, so a rerun does not overwrite the earlier result |
| Proposal | Diff, origin (document or `propose_entry`), decision, time | The only route into the ledger |
| Account | Provider, account number, base currency | Matched on user, provider and account number |
| Snapshot | Account, period end, cash, fees, total, holdings | One active per account and period end, linked to its proposal. A correction marks the old one as replaced |

**Store snapshots, not a running balance.** A user can upload a year of statements in any order. With dated snapshots, the current balance is the latest one and history needs no rebuilding. The diff compares a document with the closest earlier snapshot of the same account.

**Approval is one D1 batch.** Every statement in it applies only if the proposal is still pending and the snapshot it was compared with has not changed. The batch writes the new snapshot and marks the proposal approved. If no rows change, the UI says the diff is out of date and reloads it. A double click or a stale diff therefore cannot write twice.

A condition that matches no rows is not an error and does not roll the batch back, so every statement needs the check. This needs a test for a double approval and one for a stale diff.

## Ledger readers (planned)

- **MCP server:** five read tools, plus `propose_entry`, which creates a proposal. The user comes from the OAuth token, never from a tool argument.
- **Proactive agent:** runs daily and after each approval. *Proposed:* rules in code decide whether an alert fires, and the model only writes the wording. That makes precision and recall testable without a judge model. Alerts never change the ledger.

## Trust boundaries

| Input | Risk | Control |
| --- | --- | --- |
| Email | Forged sender, unwanted files | Quarantine unverified senders; limit type and size (*proposed*) |
| Document text | Prompt injection, fake figures | No tools, typed output, validation, user approval |
| MCP client | Reading another user's data, unwanted writes | OAuth scopes, user taken from the token, proposals only, rate limits |
| Trace backend | Financial data leaving the system | Prompts and responses are off by default |

**To fix before real documents are traced:** review flags are sent to Langfuse, and some contain ISINs (`holding_value:<ISIN>`, `holding_missing:<ISIN>`). They hold no amounts, but they do show what a user owns.

## Tracing and evals (built)

- **Tracing:** each document is one OpenTelemetry trace with the model call, `locate` and `validate`, plus the document hash and flags. It is off unless the Langfuse keys are set.
- **Evals:** `evals/run.py` calls the same `pipeline.run` that production will use. Each pull request runs the 20-document smoke set against `evals/thresholds.json`. `evals/faults.py` measures how many injected errors validation catches.

## Decisions

Made on 22 December 2026.

| Question | Decision |
| --- | --- |
| Database and background jobs | Cloudflare D1, Queues and Workers, with a container for extraction |
| Approval state | D1 only. LangGraph is used only where a flow needs it, and nothing in this design does yet |
| Correcting an approved snapshot | A new proposal replaces it. The old snapshot is kept as history |
| Deleting a document | The user chooses: delete only the file, or the figures too. Deleting the account removes everything |
| UI | Server-rendered templates |
| Region | EU |

## Open questions

| Question | Suggestion | Needed by |
| --- | --- | --- |
| Can the queue consumer be written in Python? | Test it first. Cloudflare's container examples are JavaScript and TypeScript only, so this may be a small TypeScript Worker | Phase 3 |
| How do users sign in to the UI? | Cloudflare Access while you are the only user; revisit before adding others | Phase 3 |
| Do the MCP Python SDK and its OAuth flow run on a Python Worker? | Test with one tool before building the rest. The fallback is a container | MCP milestone |
