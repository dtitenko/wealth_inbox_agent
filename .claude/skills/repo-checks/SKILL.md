---
name: repo-checks
description: Run this project's checks - lint, types, tests, dataset, Worker builds and evals - for the parts a change touches. Use after a code change, before a commit, or when asked to check or verify the project.
---

# Repo checks

CI (`.github/workflows/ci.yml`) is the reference. If it differs from this file, follow CI and fix this file.

## Always

Free and offline. Run from the repository root:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
```

## Depending on the change

| Changed | Also run |
| --- | --- |
| `evals/synth/`, `evals/data/synthetic/` | `uv run python -m evals.synth.generate --truth-only`, then `git diff --exit-code -- evals/data/synthetic` |
| `extractor/` | In `extractor/`: `npm ci`, then `npx tsc` |
| `app/` | In `app/`: `uv sync --locked`, then `uv run pywrangler deploy --dry-run` |
| `app/src/`, `assistant-worker/` | The same two commands in `assistant-worker/`: its code is in `app/src/` |
| `infra/` | `tofu fmt -check -recursive infra` |
| Templates or CSS | `uv run python -m scripts.demo`, then look at http://localhost:8787 |

Always keep `--dry-run`: without it the command deploys. mypy skips `bindings.py`, `entry.py` and
`assistant_entry.py`, so only the dry runs cover them. The extractor's container does not build on Windows; leave that
to CI.

## Evals

These call the Claude API and cost money, so ask first. Every pull request runs all three.

| Changed | Run |
| --- | --- |
| Prompt, schema or anything in `src/wia/extract/` | `uv run python -m evals.run --extractor pipeline --model claude-haiku-5-5 --subset smoke --name <new-name> --check`, and again with `--subset adversarial` and another name |
| MCP tools or their descriptions in `app/src/assistant.py` | `uv run python -m evals.mcp_run --model claude-haiku-5-5 --name <new-name> --check` |

Never lower `evals/thresholds.json` or change a label to make a run pass.

## Report

Say which checks ran, which failed with their output, and which were skipped.
