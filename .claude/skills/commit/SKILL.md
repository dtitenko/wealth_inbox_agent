---
name: commit
description: Commit work in this repository - branch, staged files, private data, checks, message. Use when asked to commit.
---

# Commit

Merging to `main` deploys to production, so work goes through a branch and a pull request.

1. On `main`, create a branch first. Name it after the change, such as `adversarial-set`.
2. Stage files by path. Keep one change per commit, with its tests and docs.
3. Read `git diff --cached` and look for private data:
   - Real statements, or names, account numbers and balances taken from one. Test data comes from `evals/synth/`.
   - Keys and tokens. They belong in `.env` and `.dev.vars`, which git ignores.
4. Run the `repo-checks` skill. Fix what fails; do not skip or loosen a check.
5. If behaviour or a measured number changed, update `README.md`, `docs/evals.md` and `docs/architecture.md`.
   Copy numbers from a run in `evals/results/`, never from memory.
6. Write the subject as an instruction that says what changes for the reader, such as "Flag statements with text a
   reader cannot see". Add a body only if the reason is not obvious.

Push only when asked.
