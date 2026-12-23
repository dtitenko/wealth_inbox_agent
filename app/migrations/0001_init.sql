-- Money is integer cents. Quantities, prices, holding values and rates are decimal text inside JSON. Never REAL.
CREATE TABLE documents (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  filename TEXT NOT NULL,
  sender TEXT, -- NULL for an upload
  received_at TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('received', 'quarantined', 'pending_review', 'failed', 'approved', 'rejected')),
  error TEXT,
  job_id TEXT NOT NULL, -- the current job; results of any other job are ignored
  queued_at TEXT NOT NULL,
  UNIQUE (user_id, sha256)
);

CREATE TABLE extractions (
  job_id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents (id),
  output TEXT NOT NULL,
  flags TEXT NOT NULL,
  model TEXT NOT NULL,
  prompt TEXT NOT NULL,
  text_layer INTEGER NOT NULL,
  page_count INTEGER NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE proposals (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  document_id TEXT NOT NULL REFERENCES documents (id),
  job_id TEXT NOT NULL UNIQUE REFERENCES extractions (job_id),
  provider TEXT NOT NULL,
  account_number TEXT NOT NULL,
  account_key TEXT NOT NULL, -- account_number without spaces or case
  currency TEXT NOT NULL,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  cash INTEGER NOT NULL,
  fees INTEGER NOT NULL,
  total INTEGER, -- NULL when it is not printed and cannot be calculated
  total_calculated INTEGER NOT NULL,
  holdings TEXT NOT NULL,
  fx_rates TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'approved', 'rejected')),
  decided_at TEXT,
  token TEXT UNIQUE -- written by the approval that won
);
CREATE INDEX proposals_document ON proposals (document_id);

CREATE TABLE accounts (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  provider TEXT NOT NULL,
  number TEXT NOT NULL,
  account_key TEXT NOT NULL,
  UNIQUE (user_id, provider, account_key)
);

CREATE TABLE snapshots (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts (id),
  proposal_id TEXT NOT NULL UNIQUE REFERENCES proposals (id),
  currency TEXT NOT NULL,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  cash INTEGER NOT NULL,
  fees INTEGER NOT NULL,
  total INTEGER,
  total_calculated INTEGER NOT NULL,
  holdings TEXT NOT NULL,
  fx_rates TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1 -- 0 once a correction for the same period replaced it
);
CREATE UNIQUE INDEX snapshots_active ON snapshots (account_id, period_end) WHERE active = 1;
