"""Documents, proposals and the ledger. Only approve() writes to accounts and snapshots.

Nothing here depends on Cloudflare. D1 has no interactive transactions, so every check that guards a write is part of
the SQL, and statements that belong together go through one atomic batch.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Protocol
from uuid import uuid4

from pydantic import BaseModel, Field, StringConstraints

Row = dict[str, Any]
Statement = tuple[str, tuple]
STUCK_AFTER = timedelta(minutes=15)


class Db(Protocol):
    async def rows(self, sql: str, *params: Any) -> list[Row]: ...
    async def batch(self, statements: list[Statement]) -> None:
        """All or nothing, in order."""


Money = Annotated[Decimal, Field(max_digits=14, decimal_places=2)]
Number = Annotated[Decimal, Field(max_digits=24)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class Holding(BaseModel):
    isin: str  # empty for something without one, such as a house
    name: str
    quantity: Number
    price: Number
    value: Number
    currency: Currency


class FxRate(BaseModel):
    currency: Currency
    rate: Number


class Extracted(BaseModel):
    """What the extractor or an assistant returned, read again here so that no amount ever passes through a float."""

    provider: Annotated[str, StringConstraints(min_length=1, max_length=40, strip_whitespace=True, to_lower=True)]
    account_id: Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
    currency: Currency
    period_start: date
    period_end: date
    holdings: list[Holding]
    cash: Money
    fees: Money
    total: Money | None
    fx_rates: list[FxRate]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid4().hex


def cents(amount: Decimal) -> int:
    return int((amount * 100).quantize(Decimal(1), ROUND_HALF_UP))


def text(number: Decimal) -> str:
    return format(number.normalize(), "f")


def calculated_total(ex: Extracted) -> int | None:
    """Statements round each converted position to the cent, so do the same. None if a rate is missing."""
    rates = {r.currency: r.rate for r in ex.fx_rates} | {ex.currency: Decimal(1)}
    if any(h.currency not in rates for h in ex.holdings):
        return None
    return cents(ex.cash) + sum(cents(h.value * rates[h.currency]) for h in ex.holdings)


# --- documents ---


async def add_document(
    db: Db,
    user: str,
    doc_id: str,
    sha256: str,
    filename: str,
    sender: str | None = None,
    quarantined: bool = False,
    source: str = "file",
) -> Row:
    """The stored document, which is an earlier one if this user already sent the same file."""
    state = "quarantined" if quarantined else "received"
    await db.batch(
        [
            (
                "INSERT INTO documents (id, user_id, sha256, filename, sender, received_at, state, job_id, queued_at,"
                " source) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?6, ?9) ON CONFLICT DO NOTHING",
                (doc_id, user, sha256, filename, sender, now(), state, new_id(), source),
            )
        ]
    )
    return (await db.rows("SELECT * FROM documents WHERE user_id = ?1 AND sha256 = ?2", user, sha256))[0]


async def document(db: Db, user: str, doc_id: str) -> Row | None:
    rows = await db.rows("SELECT * FROM documents WHERE id = ?1 AND user_id = ?2", doc_id, user)
    return rows[0] if rows else None


async def documents(db: Db, user: str, pending_only: bool = False) -> list[Row]:
    """Newest first. In the review queue, documents with flags come first."""
    rows = await db.rows(
        "SELECT d.*, e.flags, p.provider, p.account_number, p.period_end FROM documents d"
        " LEFT JOIN extractions e ON e.job_id = d.job_id LEFT JOIN proposals p ON p.job_id = d.job_id"
        " WHERE d.user_id = ?1 AND (?2 = 0 OR d.state = 'pending_review') ORDER BY d.received_at DESC, d.id",
        user,
        int(pending_only),
    )
    for r in rows:
        r["flags"] = json.loads(r["flags"] or "[]")
    return sorted(rows, key=lambda r: not r["flags"]) if pending_only else rows


def can_rerun(doc: Row) -> bool:
    if doc["source"] == "assistant":  # there is no file to extract
        return False
    stuck = datetime.now(UTC) - datetime.fromisoformat(doc["queued_at"]) > STUCK_AFTER
    return doc["state"] in ("failed", "rejected", "quarantined") or (doc["state"] == "received" and stuck)


async def restart(db: Db, user: str, doc: Row) -> str | None:
    """Give the document a new job. None if another request got there first."""
    job = new_id()
    await db.batch(
        [
            (
                "UPDATE documents SET state = 'received', error = NULL, job_id = ?1, queued_at = ?2"
                " WHERE id = ?3 AND user_id = ?4 AND job_id = ?5 AND state = ?6",
                (job, now(), doc["id"], user, doc["job_id"], doc["state"]),
            )
        ]
    )
    current = await document(db, user, doc["id"])
    return job if current and current["job_id"] == job else None


async def current_job(db: Db, doc_id: str, job: str) -> Row | None:
    """The document, if this job is still the one it waits for."""
    rows = await db.rows("SELECT * FROM documents WHERE id = ?1 AND job_id = ?2 AND state = 'received'", doc_id, job)
    return rows[0] if rows else None


async def fail(db: Db, doc_id: str, job: str, error: str) -> None:
    sql = "UPDATE documents SET state = 'failed', error = ?3 WHERE id = ?1 AND job_id = ?2 AND state = 'received'"
    await db.batch([(sql, (doc_id, job, error))])
    print(f"job {job} failed: {error}")  # the Grafana dashboard and alert match this text


# --- proposals ---


async def propose(db: Db, doc_id: str, job: str, reply: Row) -> None:
    """Store an extraction and what it proposes. Does nothing if the job is finished or superseded.

    reply: the extractor's JSON, parsed with parse_float=Decimal, or the same built by assistant.py.
    Raises ValidationError if it cannot be stored exactly.
    """
    ex = Extracted.model_validate(reply["extraction"])
    total = cents(ex.total) if ex.total is not None else calculated_total(ex)
    holdings = [
        h.model_dump() | {"quantity": text(h.quantity), "price": text(h.price), "value": text(h.value)}
        for h in ex.holdings
    ]
    rates = [{"currency": r.currency, "rate": text(r.rate)} for r in ex.fx_rates]
    waiting = "FROM documents WHERE id = ?1 AND job_id = ?2 AND state = 'received'"
    await db.batch(
        [
            (
                f"INSERT INTO extractions SELECT ?2, ?1, ?3, ?4, ?5, ?6, ?7, ?8, ?9 {waiting}",
                (
                    doc_id,
                    job,
                    json.dumps(reply["extraction"], default=str),
                    json.dumps(reply["flags"]),
                    reply["model"],
                    reply["prompt"],
                    int(reply["text_layer"]),
                    len(reply["pages"]),
                    now(),
                ),
            ),
            (
                "INSERT INTO proposals (id, user_id, document_id, job_id, provider, account_number, account_key,"
                " currency, period_start, period_end, cash, fees, total, total_calculated, holdings, fx_rates)"
                f" SELECT ?3, user_id, ?1, ?2, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15 {waiting}",
                (
                    doc_id,
                    job,
                    new_id(),
                    ex.provider,
                    ex.account_id,
                    "".join(ex.account_id.split()).casefold(),
                    ex.currency,
                    ex.period_start.isoformat(),
                    ex.period_end.isoformat(),
                    cents(ex.cash),
                    cents(ex.fees),
                    total,
                    int(ex.total is None),
                    json.dumps(holdings),
                    json.dumps(rates),
                ),
            ),
            (
                "UPDATE documents SET state = 'pending_review' WHERE id = ?1 AND job_id = ?2 AND state = 'received'",
                (doc_id, job),
            ),
        ]
    )


async def proposal(db: Db, user: str, doc: Row) -> Row | None:
    rows = await db.rows(
        "SELECT p.*, e.flags, e.text_layer, e.page_count, e.model FROM proposals p"
        " JOIN extractions e ON e.job_id = p.job_id WHERE p.job_id = ?1 AND p.user_id = ?2",
        doc["job_id"],
        user,
    )
    return rows[0] | {"flags": json.loads(rows[0]["flags"])} if rows else None


# The snapshot a proposal is compared with: same account, latest period up to and including its own.
_BASE = (
    "SELECT s.{column} FROM snapshots s JOIN accounts a ON a.id = s.account_id"
    " WHERE a.user_id = proposals.user_id AND a.provider = proposals.provider"
    " AND a.account_key = proposals.account_key AND s.active = 1 AND s.period_end <= proposals.period_end"
    " ORDER BY s.period_end DESC LIMIT 1"
)


async def base(db: Db, user: str, proposal_id: str) -> Row | None:
    sql = f"SELECT * FROM snapshots WHERE id = (SELECT ({_BASE.format(column='id')}) FROM proposals"
    rows = await db.rows(sql + " WHERE proposals.id = ?1 AND proposals.user_id = ?2)", proposal_id, user)
    return rows[0] if rows else None


async def approve(db: Db, user: str, proposal_id: str, base_id: str | None) -> bool:
    """Write the proposal to the ledger. False if it was already decided or base_id is no longer what it compares with.

    The first statement claims the proposal with a token; the others only act on the proposal holding that token.
    """
    token = new_id()
    columns = "currency, period_start, period_end, cash, fees, total, total_calculated, holdings, fx_rates"
    await db.batch(
        [
            (
                "UPDATE proposals SET state = 'approved', token = ?1, decided_at = ?2"
                f" WHERE id = ?3 AND user_id = ?4 AND state = 'pending' AND ({_BASE.format(column='id')}) IS ?5",
                (token, now(), proposal_id, user, base_id),
            ),
            (
                "INSERT INTO accounts (id, user_id, provider, number, account_key)"
                " SELECT ?2, user_id, provider, account_number, account_key FROM proposals WHERE token = ?1"
                " ON CONFLICT DO NOTHING",
                (token, new_id()),
            ),
            (
                "UPDATE snapshots SET active = 0 WHERE active = 1 AND EXISTS (SELECT 1 FROM proposals p"
                " JOIN accounts a ON a.user_id = p.user_id AND a.provider = p.provider"
                " AND a.account_key = p.account_key"
                " WHERE p.token = ?1 AND a.id = snapshots.account_id AND p.period_end = snapshots.period_end)",
                (token,),
            ),
            (
                f"INSERT INTO snapshots (id, account_id, proposal_id, {columns})"
                f" SELECT ?2, a.id, p.id, {', '.join('p.' + c for c in columns.split(', '))} FROM proposals p"
                " JOIN accounts a ON a.user_id = p.user_id AND a.provider = p.provider"
                " AND a.account_key = p.account_key"
                " WHERE p.token = ?1",
                (token, new_id()),
            ),
            (
                "UPDATE documents SET state = 'approved'"
                " WHERE id = (SELECT document_id FROM proposals WHERE token = ?1)",
                (token,),
            ),
        ]
    )
    return bool(await db.rows("SELECT 1 AS won FROM proposals WHERE token = ?1", token))


async def reject(db: Db, user: str, proposal_id: str) -> None:
    await db.batch(
        [
            (
                "UPDATE proposals SET state = 'rejected', decided_at = ?3"
                " WHERE id = ?1 AND user_id = ?2 AND state = 'pending'",
                (proposal_id, user, now()),
            ),
            (
                "UPDATE documents SET state = 'rejected' WHERE state = 'pending_review' AND job_id ="
                " (SELECT job_id FROM proposals WHERE id = ?1 AND user_id = ?2 AND state = 'rejected')",
                (proposal_id, user),
            ),
        ]
    )


# --- reading ---


def positions(snapshot: Row | None) -> dict[tuple[str, str], Row]:
    """Holdings by ISIN (or name) and currency. A repeated line is added up, so none can disappear from the diff."""
    out: dict[tuple[str, str], Row] = {}
    for h in json.loads(snapshot["holdings"]) if snapshot else []:
        quantity, value = Decimal(h["quantity"]), Decimal(h["value"])
        key = (h["isin"] or h["name"], h["currency"])
        if seen := out.get(key):
            seen["quantity"] += quantity
            seen["value"] += value
        else:
            out[key] = {"isin": h["isin"], "name": h["name"], "quantity": quantity, "value": value}
    return out


def diff(new: Row, old: Row | None) -> Row:
    """What approving `new` changes compared with `old`. Closed positions are listed last."""
    before, after = positions(old), positions(new)
    lines = []
    for key in [*after, *(k for k in before if k not in after)]:
        a, b = after.get(key), before.get(key)
        kind = "closed" if not a else "new" if not b else "unchanged" if a == b | {"name": a["name"]} else "changed"
        either = a or b or {}
        lines.append(
            {"isin": either["isin"], "currency": key[1], "name": either["name"], "kind": kind, "new": a, "old": b}
        )
    return {
        "first": old is None,
        "correction": bool(old and old["period_end"] == new["period_end"]),
        "amounts": [(k, old[k] if old else None, new[k]) for k in ("cash", "fees", "total")],
        "positions": lines,
    }


async def snapshots(db: Db, user: str, until: str = "9999-12-31") -> list[Row]:
    """Every approved snapshot up to a date, oldest first."""
    return await db.rows(
        "SELECT a.provider, a.number, s.* FROM accounts a JOIN snapshots s ON s.account_id = a.id AND s.active = 1"
        " WHERE a.user_id = ?1 AND s.period_end <= ?2 ORDER BY s.period_end, a.provider, a.number",
        user,
        until,
    )


async def latest_snapshots(db: Db, user: str, until: str = "9999-12-31") -> list[Row]:
    """The most recent snapshot of every account, up to a date."""
    return await db.rows(
        "SELECT a.provider, a.number, s.* FROM accounts a JOIN snapshots s ON s.account_id = a.id AND s.active = 1"
        " WHERE a.user_id = ?1 AND s.period_end = (SELECT MAX(period_end) FROM snapshots"
        " WHERE account_id = a.id AND active = 1 AND period_end <= ?2) ORDER BY a.provider, a.number",
        user,
        until,
    )


def totals(snapshots: list[Row]) -> dict[str, int | None]:
    """Per currency: converting between them needs a rate source we do not have. None if any part is unknown."""
    out: dict[str, int | None] = {}
    for s in snapshots:
        known = out.get(s["currency"], 0)
        out[s["currency"]] = None if known is None or s["total"] is None else known + s["total"]
    return out


def allocation(snapshots: list[Row], currency: str) -> list[tuple[str, int]] | None:
    """What the accounts in one currency hold, in cents: positions from large to small, then cash.

    Other currencies are converted at the rates printed on the same statement. None if a rate is missing or a part is
    negative, because such parts are not shares of a whole.
    """
    names: dict[str, str] = {}
    amounts: dict[str, int] = {}
    cash = 0
    for s in snapshots:
        if s["currency"] != currency:
            continue
        rates = {r["currency"]: Decimal(r["rate"]) for r in json.loads(s["fx_rates"])} | {currency: Decimal(1)}
        cash += s["cash"]
        for (key, held_in), h in positions(s).items():
            if held_in not in rates:
                return None
            names[key] = h["name"]
            amounts[key] = amounts.get(key, 0) + cents(h["value"] * rates[held_in])
    parts = sorted(((names[k], v) for k, v in amounts.items()), key=lambda p: -p[1]) + [("Cash", cash)]
    return None if any(v < 0 for _, v in parts) else [p for p in parts if p[1]]
