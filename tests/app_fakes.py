"""Stand-ins for the Cloudflare services. The database is real SQLite, with the real migrations."""

import base64
import json
import sqlite3
from pathlib import Path

from jobs import Services

ROOT = Path(__file__).resolve().parents[1]


class SqliteDb:
    def __init__(self) -> None:
        self.con = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")  # as D1 does
        for migration in sorted((ROOT / "app/migrations").glob("*.sql")):
            self.con.executescript(migration.read_text(encoding="utf-8"))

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


class MemoryFiles(dict):
    async def put(self, key, data, content_type):
        self[key] = data

    async def get(self, key):
        return super().get(key)

    async def delete(self, key):
        self.pop(key, None)


def reply(extraction: dict, flags=(), text_layer=True) -> str:
    """The extractor's answer, as JSON text."""
    pages = [base64.b64encode(b"jpeg").decode()]
    head = {"extraction": extraction, "flags": list(flags), "model": "m", "prompt": "p"}
    return json.dumps(head | {"text_layer": text_layer, "pages": pages})


class World(Services):
    """All services in memory. Jobs wait in `queue`; `answer` is what the extractor returns next."""

    def __init__(self, **settings) -> None:
        self.queue: list[dict] = []
        self.answer: tuple[int, str] = (503, "")
        self.calls = 0
        self.jwks: dict = {"keys": []}

        async def send(job):
            self.queue.append(job)

        async def extract(pdf):
            self.calls += 1
            return self.answer

        async def get_json(url):
            return self.jwks

        super().__init__(SqliteDb(), MemoryFiles(), send, extract, get_json, settings)
