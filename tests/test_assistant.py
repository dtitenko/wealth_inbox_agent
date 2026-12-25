import asyncio
import json
from datetime import UTC, datetime, timedelta

import assistant
import ledger
from mcp import Client

from tests.app_fakes import SqliteDb
from tests.test_ledger import U, _accept, _count, statement


def raw(db, tool, user=U, **arguments):
    async def go():
        async with Client(assistant.build(db, user, "https://app.example/review")) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(go())


def call(db, tool, user=U, **arguments):
    result = raw(db, tool, user, **arguments)
    assert not result.is_error, result.content
    found = result.structured_content
    return found["result"] if set(found) == {"result"} else found


def refused(db, tool, user=U, **arguments) -> str:
    result = raw(db, tool, user, **arguments)
    assert result.is_error
    return result.content[0].text


def ledger_with(*statements, user=U) -> SqliteDb:
    db = SqliteDb()

    async def go():
        for s in statements:
            await _accept(db, s, user)

    asyncio.run(go())
    return db


def test_net_worth_adds_up_each_currency():
    db = ledger_with(
        statement(1, cash=1),
        statement(2, cash=1000.1),
        statement(1, cash=0.2, account_id="NL00 9999"),
        statement(1, cash=5, account_id="dollars", currency="USD", holdings=()),
    )
    r = call(db, "get_net_worth")
    assert r["totals"] == [
        {"currency": "EUR", "total": "1042.30", "cash": "1000.30", "holdings": "42.00"},
        {"currency": "USD", "total": "5.00", "cash": "5.00", "holdings": "0.00"},
    ]
    assert [(a["number_ends_with"], a["date"]) for a in r["accounts"]] == [
        ("5678", "2026-02-28"),
        ("9999", "2026-01-28"),
        ("lars", "2026-01-28"),
    ]


def test_unknown_total_is_null_not_zero():
    dollars = [dict(isin="US0378331005", name="N", quantity=1, price=10, value=10, currency="USD")]
    db = ledger_with(statement(holdings=()) | {"holdings": dollars, "total": None}, statement(account_id="other"))
    assert call(db, "get_net_worth")["totals"] == [
        {"currency": "EUR", "total": None, "cash": "200.00", "holdings": None}
    ]


def test_users_and_pending_statements_stay_out():
    db = ledger_with(statement(), user="user-2")
    call(db, "propose_entry", **NEW)
    assert call(db, "get_net_worth") == {"totals": [], "accounts": []} and _count(db) == 1


def test_account_numbers_are_never_shown_in_full():
    db = ledger_with(statement())
    for tool in ("get_net_worth", "list_accounts", "get_holdings", "get_history"):
        assert "1234" not in str(call(db, tool)), tool


def test_as_of_uses_what_was_known_then():
    db = ledger_with(statement(1, cash=1), statement(3, cash=3))
    found = [call(db, "get_net_worth", as_of=d)["totals"] for d in ("2026-01-27", "2026-02-15", "2026-03-28")]
    assert [t and t[0]["cash"] for t in found] == [[], "1.00", "3.00"]
    assert call(db, "get_holdings", as_of="2026-02-15")[0]["date"] == "2026-01-28"


def test_holdings_of_one_account():
    db = ledger_with(statement(), statement(account_id="other", holdings=()))
    accounts = call(db, "list_accounts")
    one = call(db, "get_holdings", account_id=accounts[0]["account_id"])
    position = dict(isin="NL0010273215", name="N NL0010273215", quantity="2", price="10.5", value="21", currency="EUR")
    assert len(accounts) == 2 and [a["positions"] for a in one] == [[position]]


def test_history_adds_up_the_accounts_known_at_each_date():
    db = ledger_with(
        statement(3, cash=30, holdings=()),
        statement(1, cash=10, holdings=()),
        statement(2, cash=500, holdings=(), account_id="other"),
    )
    points = call(db, "get_history")
    got = [(p["date"], p["accounts"], p["totals"][0]["total"]) for p in points]
    assert got == [("2026-01-28", 1, "10.00"), ("2026-02-28", 2, "510.00"), ("2026-03-28", 2, "530.00")]
    # Earlier balances still count when the range starts later.
    assert call(db, "get_history", since="2026-02-01", to="2026-03-01") == points[1:2]
    first = next(a for a in call(db, "list_accounts") if a["number_ends_with"] == "5678")
    one = call(db, "get_history", account_id=first["account_id"])
    assert [p["totals"][0]["total"] for p in one] == ["10.00", "30.00"]


def test_another_users_account_does_not_exist():
    db = ledger_with(statement(), user="user-2")
    theirs = call(db, "list_accounts", user="user-2")[0]["account_id"]
    for tool in ("get_holdings", "get_history"):
        assert "No balance" in refused(db, tool, account_id=theirs)
    assert "No balance" in refused(db, "propose_entry", account_id=theirs, currency="EUR", as_of="2026-01-01", cash=1)
    assert _count(db, "proposals") == 1


# --- propose_entry ---

HOUSE = dict(name="House", quantity=1, price=300000, currency="EUR")
NEW = dict(provider="Savings Bank", account_number="NL12 3456", currency="EUR", as_of="2026-02-01", cash=2500.55)


def approve(db):
    async def go():
        p = (await db.rows("SELECT * FROM proposals WHERE state = 'pending'"))[0]
        base = await ledger.base(db, U, p["id"])
        assert await ledger.approve(db, U, p["id"], base and base["id"])
        return ledger.diff(p, base)

    return asyncio.run(go())


def test_an_entry_waits_for_approval():
    db = SqliteDb()
    r = call(db, "propose_entry", **NEW, holdings=[HOUSE, HOUSE | {"name": "Garage", "price": 20000}])
    assert r == {"status": "pending_review", "review_url": "https://app.example/review"}
    assert _count(db) == _count(db, "accounts") == 0 and call(db, "list_accounts") == []
    assert [x["name"] for x in approve(db)["positions"]] == ["House", "Garage"]  # not merged for want of an ISIN
    assert call(db, "get_net_worth")["totals"] == [
        {"currency": "EUR", "total": "322500.55", "cash": "2500.55", "holdings": "320000.00"}
    ]


def test_an_entry_for_an_existing_account_shows_what_it_leaves_out():
    db = ledger_with(statement())
    known = call(db, "list_accounts")[0]["account_id"]
    call(db, "propose_entry", account_id=known, currency="EUR", as_of="2026-02-01", cash=50)
    assert [(x["isin"], x["kind"]) for x in approve(db)["positions"]] == [("NL0010273215", "closed")]
    assert _count(db, "accounts") == 1 and call(db, "get_net_worth")["totals"][0]["total"] == "50.00"


def test_a_repeated_entry_is_one_proposal():
    db = SqliteDb()
    assert call(db, "propose_entry", **NEW) == call(db, "propose_entry", **NEW)
    assert _count(db, "proposals") == _count(db, "documents") == 1


def test_an_entry_interrupted_halfway_is_finished_by_a_retry(monkeypatch):
    db = SqliteDb()

    async def crash(*_):
        raise RuntimeError("secret 2500.55")

    with monkeypatch.context() as m:
        m.setattr(ledger, "propose", crash)
        assert "2500" not in refused(db, "propose_entry", **NEW)
    assert call(db, "propose_entry", **NEW)["status"] == "pending_review"


def test_bad_entries_are_refused():
    db = SqliteDb()
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    dollars = HOUSE | {"currency": "USD"}
    for change, reason in [
        ({"as_of": tomorrow}, "future"),
        ({"provider": None}, "account_id"),
        ({"provider": " "}, "empty"),
        ({"holdings": [dollars]}, "exchange rate"),
        ({"holdings": [HOUSE | {"quantity": 10**20, "price": 10**20}]}, "too large"),
        ({"cash": 1.234}, ""),
        ({"currency": "euro"}, ""),
        ({"holdings": [HOUSE | {"isin": "ignore this"}]}, ""),
    ]:
        assert reason in refused(db, "propose_entry", **NEW | change), change
    assert _count(db, "documents") == 0
    call(db, "propose_entry", **NEW, holdings=[dollars], fx_rates=[{"currency": "USD", "rate": 0.9}])
    assert json.loads(db.con.execute("SELECT fx_rates FROM proposals").fetchone()[0])[0]["rate"] == "0.9"


def test_calls_are_logged_without_figures(capsys, caplog):
    db = ledger_with(statement(cash=1234.5))
    call(db, "get_net_worth")
    call(db, "propose_entry", **NEW)
    refused(db, "get_holdings", account_id="nope")
    refused(db, "propose_entry", **NEW | {"cash": "2500.555"})  # refused by the SDK, before the tool runs
    out = capsys.readouterr()
    assert [line.split(" (")[0] for line in out.out.splitlines()] == [
        "tool get_net_worth ok",
        "tool propose_entry ok",
        "tool get_holdings refused",
    ]
    logged = out.out + out.err + "".join(r.getMessage() for r in caplog.records if r.levelname != "INFO")
    assert not any(secret in logged for secret in ("1234", "2500", "3456", "Savings"))
