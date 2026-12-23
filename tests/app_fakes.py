"""Stand-ins for the Cloudflare services. The database is real SQLite, with the real migration."""

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SqliteDb:
    def __init__(self) -> None:
        self.con = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")  # as D1 does
        self.con.executescript((ROOT / "app/migrations/0001_init.sql").read_text(encoding="utf-8"))

    async def rows(self, sql, *params):
        return [dict(r) for r in self.con.execute(sql, params)]

    async def batch(self, statements):
        self.con.execute("BEGIN")
        try:
            for sql, params in statements:
                self.con.execute(sql, params)
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")
