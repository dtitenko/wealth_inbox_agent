"""Which alerts the ledger gives rise to on a given day, and what the user did with them. It never changes the ledger.

Plain rules, no model: the same data gives the same alerts.

evals/alerts_run.py describes the rules in words, and tests/test_alerts.py checks them against 50 labelled histories.
"""

import json
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from ledger import Db, Row, new_id, now, snapshots

MONTH = range(25, 36)  # days between two monthly statements
GRACE = 14  # days a statement may be late
IDLE = 60  # days
FEES_BEFORE = 3  # statements to compare the latest fees with
FEE_RISE = 500  # cents, and also at least 50%
MOVE = Decimal("0.03")


@dataclass
class Alert:
    type: str
    subject: str  # account number, or a currency
    date: str
    account_id: str | None  # None for a currency
    figures: dict[str, str]
    evidence: list[str]  # ids of the snapshots the figures come from


def money(cents: int | Decimal) -> str:
    return f"{Decimal(cents) / 100:.2f}"


def end(snapshot: Row) -> date:
    return date.fromisoformat(snapshot["period_end"])


def statements(rows: list[Row]) -> list[Row]:
    """Without the balances the user entered by hand, which have no period."""
    return [s for s in rows if s["period_start"] != s["period_end"]]


def missing_statement(balances: list[Row], today: date) -> Alert | None:
    seen = statements(balances)
    if len(seen) < 3 or balances[-1]["total"] == 0:  # an emptied account sends nothing more
        return None
    ends = [end(s) for s in seen]
    if not MONTH[0] <= median((b - a).days for a, b in zip(ends, ends[1:], strict=False)) <= MONTH[-1]:
        return None
    first = ends[-1].replace(day=1) + timedelta(days=32)  # some day in the next month
    due = first.replace(day=monthrange(first.year, first.month)[1])
    if (today - due).days <= GRACE:
        return None
    last = seen[-1]
    figures = {"last_statement": last["period_end"], "days_late": str((today - due).days)}
    return Alert("missing_statement", last["number"], due.isoformat(), last["account_id"], figures, [last["id"]])


def idle_cash(balances: list[Row], idle_above: dict[str, int]) -> Alert | None:
    last = balances[-1]
    limit = idle_above.get(last["currency"])
    if limit is None:
        return None
    idle: list[Row] = []
    for s in reversed(balances):
        if s["cash"] <= limit:
            break
        idle.insert(0, s)
    if not idle or (end(idle[-1]) - end(idle[0])).days < IDLE:
        return None
    figures = {
        "cash": money(last["cash"]),
        "lowest": money(min(s["cash"] for s in idle)),
        "limit": money(limit),
        "currency": last["currency"],
        "until": last["period_end"],
    }
    since = idle[0]["period_end"]
    return Alert("idle_cash", last["number"], since, last["account_id"], figures, [s["id"] for s in idle])


def cost_rise(balances: list[Row]) -> Alert | None:
    seen = statements(balances)[-FEES_BEFORE - 1 :]
    if len(seen) <= FEES_BEFORE:
        return None
    last, before = seen[-1], sum(s["fees"] for s in seen[:-1])
    # Multiplied out, because a third of a cent cannot be stored exactly: the average is before / FEES_BEFORE.
    times = last["fees"] * FEES_BEFORE
    if times < before + FEE_RISE * FEES_BEFORE or times * 2 < before * 3:
        return None
    figures = {
        "fees": money(last["fees"]),
        "average_before": money(Decimal(before) / FEES_BEFORE),
        "currency": last["currency"],
    }
    return Alert("cost_rise", last["number"], last["period_end"], last["account_id"], figures, [s["id"] for s in seen])


def currency_move(currency: str, rows: list[Row]) -> Alert | None:
    """Rates are only compared with others in the same base currency."""
    rates: dict[str, list[tuple[Row, Decimal]]] = {}
    for s in statements(rows):
        for r in json.loads(s["fx_rates"]):
            if r["currency"] == currency:
                rates.setdefault(s["currency"], []).append((s, Decimal(r["rate"])))
    for base, printed in sorted(rates.items()):
        last, rate = printed[-1]
        for s, before in printed:
            # Not divided by the earlier rate: a statement could print zero.
            if (end(last) - end(s)).days in MONTH and abs(rate - before) > MOVE * before:
                figures = {"rate": str(rate), "rate_before": str(before), "before": s["period_end"], "base": base}
                return Alert("currency_move", currency, last["period_end"], None, figures, [s["id"], last["id"]])
    return None


def check(rows: list[Row], today: date, idle_above: dict[str, int]) -> list[Alert]:
    """rows: from ledger.snapshots(), oldest first. idle_above: the user's cash limit per currency, in cents."""
    accounts: dict[str, list[Row]] = {}
    for s in rows:
        accounts.setdefault(s["account_id"], []).append(s)
    held = {h["currency"] for balances in accounts.values() for h in json.loads(balances[-1]["holdings"])}
    found = [
        alert
        for balances in accounts.values()
        for alert in (missing_statement(balances, today), idle_cash(balances, idle_above), cost_rise(balances))
    ]
    found += [currency_move(c, rows) for c in sorted(held)]
    return [a for a in found if a]


# --- stored alerts ---


async def limits(db: Db, user: str) -> dict[str, int]:
    rows = await db.rows("SELECT currency, amount FROM cash_limits WHERE user_id = ?1", user)
    return {r["currency"]: r["amount"] for r in rows}


async def set_limits(db: Db, user: str, amounts: dict[str, int | None]) -> None:
    """None removes a limit. Currencies that are not mentioned keep theirs."""
    remove = "DELETE FROM cash_limits WHERE user_id = ?1 AND currency = ?2"
    save = "INSERT OR REPLACE INTO cash_limits (user_id, currency, amount) VALUES (?1, ?2, ?3)"
    await db.batch([(remove, (user, c)) if a is None else (save, (user, c, a)) for c, a in amounts.items()])


async def refresh(db: Db, user: str, today: date) -> None:
    """Store what is true today. An alert the user dismissed stays dismissed."""
    found = check(await snapshots(db, user), today, await limits(db, user))
    upsert = (
        "INSERT INTO alerts (id, user_id, type, subject, date, account_id, figures, evidence, created_at)"
        " VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9) ON CONFLICT DO UPDATE SET figures = excluded.figures,"
        " evidence = excluded.evidence, state = iif(state = 'resolved', 'open', state)"
    )
    # Everything open is resolved first; what is still true opens again within the same batch.
    await db.batch(
        [("UPDATE alerts SET state = 'resolved' WHERE user_id = ?1 AND state = 'open'", (user,))]
        + [
            (
                upsert,
                (
                    new_id(),
                    user,
                    a.type,
                    a.subject,
                    a.date,
                    a.account_id or "",
                    json.dumps(a.figures),
                    json.dumps(a.evidence),
                    now(),
                ),
            )
            for a in found
        ]
    )
    print(f"alerts checked: {len(found)} apply (user {user})")


async def refresh_all(db: Db, today: date) -> None:
    for row in await db.rows("SELECT DISTINCT user_id FROM accounts"):
        await refresh(db, row["user_id"], today)


async def current(db: Db, user: str, today: date) -> list[Row]:
    """Open alerts that are not snoozed, newest first, each with the documents behind it."""
    alerts = await db.rows(
        "SELECT x.*, a.provider FROM alerts x LEFT JOIN accounts a ON a.id = x.account_id"
        " WHERE x.user_id = ?1 AND x.state = 'open' AND x.snoozed_until <= ?2 ORDER BY x.created_at DESC, x.date DESC",
        user,
        today.isoformat(),
    )
    for alert in alerts:
        alert["figures"] = json.loads(alert["figures"])
        alert["documents"] = await db.rows(
            "SELECT p.document_id, s.period_end FROM json_each(?2) e JOIN snapshots s ON s.id = e.value"
            " JOIN proposals p ON p.id = s.proposal_id WHERE p.user_id = ?1 ORDER BY s.period_end",
            user,
            alert["evidence"],
        )
    return alerts


async def dismiss(db: Db, user: str, alert_id: str) -> None:
    sql = "UPDATE alerts SET state = 'dismissed', decided_at = ?3 WHERE id = ?1 AND user_id = ?2 AND state = 'open'"
    await db.batch([(sql, (alert_id, user, now()))])


async def snooze(db: Db, user: str, alert_id: str, until: date) -> None:
    sql = "UPDATE alerts SET snoozed_until = ?3 WHERE id = ?1 AND user_id = ?2 AND state = 'open'"
    await db.batch([(sql, (alert_id, user, until.isoformat()))])
