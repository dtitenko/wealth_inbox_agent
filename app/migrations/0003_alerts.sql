-- One row per alert, however often it is found. 'resolved': no longer true, for example because the statement came.
CREATE TABLE alerts (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  type TEXT NOT NULL,
  subject TEXT NOT NULL, -- account number, or a currency
  date TEXT NOT NULL,
  account_id TEXT NOT NULL, -- empty for a currency
  figures TEXT NOT NULL,
  evidence TEXT NOT NULL, -- ids of the snapshots the figures come from
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'dismissed', 'resolved')),
  snoozed_until TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  decided_at TEXT,
  UNIQUE (user_id, type, subject, date, account_id)
);

-- Cash above this is reported as idle after 60 days. Integer cents. No row means no such alert.
CREATE TABLE cash_limits (
  user_id TEXT NOT NULL,
  currency TEXT NOT NULL,
  amount INTEGER NOT NULL,
  PRIMARY KEY (user_id, currency)
);
