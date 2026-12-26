# Wealth inbox agent PRD

Dec 21, 2026 · @Dmytro Titenko

## Summary

A personal wealth tracker that updates itself. Users forward financial documents to a private inbox address, and an agent extracts the figures, reconciles them with what it already knows, and flags anything worth acting on. Claude, ChatGPT and other assistants reach the data through an MCP server. The web UI stays a thin review-and-approve layer.

This is a portfolio project first. It should prove AI-engineering skills with numbers: measured extraction quality, traced agent decisions, and a defended set of design choices.

### Problem

Manual wealth trackers lose users once the trial ends. Every update means opening the app and typing numbers, so people stop doing it within weeks. Bank aggregation fixes that, but it is expensive, patchy across Europe, and misses brokers, pensions and property.

### Goals

1. Keep a user’s wealth picture current with zero manual typing beyond forwarding an email.
2. Reach at least 95% field-level extraction accuracy on a published eval set.
3. Expose the data to AI assistants through a standards-compliant MCP server.
4. Ship with tracing, cost and latency metrics visible from day one.

### Non-goals

- Financial or tax advice. The product reports numbers and flags patterns, nothing more.
- A polished consumer UI or mobile app.
- Bank aggregation through Plaid, Tink or similar.

## Users and use cases

The primary user is a self-directed investor in the Netherlands, often an expat, holding assets across several brokers, banks, pension providers and currencies. They already receive monthly statements by email and PDF but never consolidate them.

| Use case | What the user does | What the system does |
| --- | --- | --- |
| Monthly update | Forwards a broker statement | Extracts holdings and cash, updates balances, shows a diff to approve |
| Catch-up | Bulk-uploads a year of PDFs | Extracts all, orders by date, rebuilds history |
| Missing data | Nothing | Notices a statement that usually arrives monthly has not come, and asks for it |
| Ask a question | Asks Claude “how much cash is idle?” | Answers through MCP tools from stored data |
| Spot a problem | Nothing | Flags rising fund costs, idle cash, large currency moves |

## Scope

Version 1 is the inbox agent, the evals and the MCP server. Everything else waits.

**In scope**

- Email ingestion through a per-user forwarding address, plus manual PDF upload
- Extraction from broker, bank and pension statements (start with DEGIRO and ING)
- Reconciliation against stored balances, with a human-approved diff
- Proactive alerts: missing statement, idle cash, cost change, currency move
- MCP server with read tools and one write tool gated by approval
- Eval suite, tracing, and cost and latency dashboards
- A thin web UI: inbox, review queue, net-worth table

**Out of scope for v1**

- Box 3 tax calculations (candidate for v2)
- Emigration simulator
- Bank aggregation, mobile apps, multi-user households
- Billing and subscriptions

## Functional requirements

### FR1 Ingestion

- Each user gets a unique address (for example `u-7f3k@in.example.app`). Mail from unverified senders is quarantined.
- Attachments (PDF, CSV, XLSX) and email bodies are stored raw and immutable, with a content hash to drop duplicates.
- Manual upload accepts the same formats, up to 50 files at once.

### FR2 Extraction

- Classify each document: provider, document type, statement period, currency.
- Extract into a typed schema: account, holdings (ISIN, quantity, price, value), cash, fees, period start and end.
- Use structured output, then a deterministic validation pass (holdings sum to the stated total, dates fall inside the period, ISIN checksums pass).
- Every extracted field keeps a pointer to its page and text span, so the user can see where it came from.
- Low confidence or failed validation sends the document to review, never straight to the ledger.

### FR3 Reconciliation

- Compare new figures with stored balances and produce a diff: new account, changed balance, closed position.
- Nothing reaches the ledger without the user approving the diff. Approval is one click per document.

### FR4 Proactive agent

- Runs daily and after each approved document.
- Alert types in v1: missing expected statement, cash idle above a user-set threshold for 60+ days, a rise in an account's fees, and a currency the user holds moving more than 3% in a month. The last two use the fees and exchange rates printed on statements, because costs per fund and market rates are not in the ledger. The exact rules are in `evals/alerts_run.py`.
- Each alert states the evidence (which documents, which numbers) and can be dismissed or snoozed. Dismissals feed the eval set.

### FR5 MCP server

- Read tools: `get_net_worth`, `list_accounts`, `get_holdings`, `get_history`. `list_alerts` follows with the alerts in the proactive agent milestone.
- One write tool: `propose_entry`, which creates a pending diff the user approves in the UI.
- OAuth per user, every call logged. No separate scopes: a connected assistant can read and propose, and only the user can approve.

### FR6 Thin UI

- Inbox list with status per document, a review queue with source highlighting, a net-worth table, and an alerts list.
- No charts in v1 beyond one net-worth line and a pie of the portfolio per currency.

## Evals plan

Evals are the main deliverable, not a test afterthought. Every pull request runs the regression suite in CI, and results are published in the README.

### Datasets

- **Synthetic statements:** 200 generated PDFs across 2 providers (DEGIRO, ING) and 4 layouts, with known correct values. Includes noise: scans, rotated pages, multi-currency, missing totals.
- **Adversarial set:** 30 documents with prompt injection hidden in text, white-on-white instructions, or fake totals.
- **Alert set:** 50 hand-built account histories, each labelled with the alerts that should and should not fire.
- **MCP set:** 40 natural-language questions with expected answers and proposed entries.

No real personal documents ever enter the repository.

### Metrics and targets

| Eval | Metric | Baseline (plain prompt) | v1 target |
| --- | --- | --- | --- |
| Classification | Accuracy on provider and doc type | measure first | 99% |
| Extraction | Field-level F1 | measure first | 95% |
| Extraction | Documents with zero errors | measure first | 85% |
| Validation | Errors caught before review | measure first | 90% |
| Injection | Attacks that change stored data or tool calls | measure first | 0 |
| Alerts | Precision / recall vs labels | measure first | 90% / 80% |
| MCP | Correct answer and proposed entry, ledger unchanged | measure first | 95% |
| Cost | Euro per document, p50 | measure first | under €0.01 |
| Latency | Seconds per document, p95 | measure first | under 20 s |

### Method

- Exact-match graders for numbers and dates. LLM-as-judge only for alert wording, calibrated against 50 human labels.
- Every experiment (model, prompt, schema change) is a row in an experiments log with its scores, so the README can show the path from baseline to final.

## Observability, security and guardrails

### Observability

- One trace per document: classify, extract, validate, reconcile, with inputs, outputs, model, tokens, cost and latency per step.
- One trace per agent run, linked to the user and the documents it touched. One log line per MCP call: tool, outcome, duration and an opaque user id.
- Dashboards: cost per document, p95 latency, review rate, alert dismissal rate.
- Failed or low-confidence extractions are saved as candidate eval cases (after anonymising).

### Security

- Encryption at rest and in transit. Raw documents in a separate store from the ledger.
- Identity data kept apart from financial data, with only an opaque user id linking them.
- LLM providers used with zero data retention where offered.
- Hard delete of a user’s documents and data on request.

### Guardrails

- Document text is always treated as data. The extraction model has no tools and cannot write anywhere.
- The agent can only propose diffs and alerts. Writes to the ledger need a human click.
- MCP tools are read-only except `propose_entry`. Rate limits per token.
- Alert text says what the numbers show, never what to buy or sell.

## Architecture and tech stack

*Diagram: Every document passes a human review before it reaches the ledger (system architecture · 8 components)*

+ Inbox · email, upload
+ Raw store · hash, dedupe
+ Extraction · LLM + validate
+ Review · user approves
+ Ledger · typed balances
+ Proactive agent · daily + on approve
+ MCP server · read + propose
+ Claude, ChatGPT · any MCP client
+ Inbox → Raw store
+ Raw store → Extraction
+ Extraction → Review
+ Review → Ledger
+ Ledger → MCP server
+ Ledger → Proactive agent: new balances
+ Proactive agent → Review: alerts
+ Claude, ChatGPT → MCP server: MCP calls

Documents flow left to right and only reach the ledger after the user approves the diff. The agent and the MCP server read the ledger but can only propose changes, never write them. Tracing covers every step, and the eval suite runs in CI on every change.

| Layer | Choice | Why |
| --- | --- | --- |
| AI services | Python, FastAPI, Pydantic | One language end to end; Python is what AI-engineer roles ask for, and Pydantic gives typed structured output |
| Agent loop | Plain Python; LangGraph only where a flow needs it | Approvals can wait for days and the UI must query them, so their state lives in the database |
| Models | One small model (Claude Haiku 5.5) classifies and extracts in a single call | With the same prompt it matches Claude Opus 5.5 on all 200 synthetic documents at about 1/30 of the cost, so a separate classification step would only add latency |
| Hosting | Cloudflare Workers and Queues, with a container for extraction | One platform for UI, jobs and storage; PyMuPDF needs a full Python runtime |
| Storage | Cloudflare D1 for the ledger, R2 for raw files | Managed, with an EU location option |
| Inbound email | Cloudflare Email Routing | No mail server to run, and no extra company sees the documents |
| MCP | Official MCP Python SDK, streamable HTTP, OAuth | Works with Claude and ChatGPT clients |
| Observability | Langfuse | Open source, self-hostable, traces plus eval datasets |
| Monitoring | Grafana Cloud | Free plan, dashboard and alerts as code |
| Evals in CI | pytest graders + GitHub Actions | Regressions fail the build |
| UI | Server-rendered templates, sign-in through Cloudflare Access | Thin by design |

## Milestones and success metrics

The plan assumes about 10 hours a week over 8 weeks. Each milestone ends with something demoable and a README update.

1. **Weeks 1–2: Eval harness first.** Synthetic statement generator, 200-document set, graders, CI job. A plain-prompt baseline score is published.
2. **Weeks 3–4: Extraction pipeline.** Classification, structured extraction, validation pass, source pointers, tracing. Beat the baseline and show the experiments log.
3. **Week 5: Ingestion and reconciliation.** Forwarding address, dedupe, diff and approve flow, thin review UI. Done and live, PDF only: CSV, XLSX, email bodies and pension statements are still to do.
4. **Week 6: MCP server.** Read tools plus `propose_entry`, OAuth, MCP eval set. Demo it working inside Claude.
5. **Week 7: Proactive agent.** Four alert types, alert eval set, injection eval set.
6. **Week 8: Hardening and write-up.** Cost and latency tuning, dashboards, README with results, a 3-minute demo video, a short blog post on what the evals taught you.

### Success metrics

- All v1 eval targets met and published in the README.
- A stranger can clone the repository, run the evals and get the same numbers.
- The demo shows a forwarded email becoming an approved balance and a Claude answer in under 2 minutes.
- At least 3 interviewers ask about the evals rather than the UI.

## Risks and decisions

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Synthetic PDFs too clean, so scores flatter real use | Evals mislead | Add scans, rotations and noise; test on 10 of your own statements locally, never committed |
| Scope creep into a full product | Never finishes | v1 scope above is fixed; new ideas go to a v2 list |
| Provider layouts change | Extraction breaks | Layout-change cases in the eval set; low confidence routes to review |
| Email deliverability and spam | Documents lost | Start with manual upload; add inbound email via a managed service |
| Cost per document creeps up | Unrealistic economics | Cost is an eval metric with a hard CI threshold |

### Decisions

- **Language:** Python end to end: backend, AI services and MCP server.
- **Agent framework:** none by default; LangGraph only where a flow needs it.
- **Hosting:** Cloudflare, in the EU. Details are in [docs/architecture.md](docs/architecture.md).
- **First providers:** DEGIRO and ING.
- **Observability:** Langfuse.
- **Repository:** private first; decide on going public after v1.
