import asyncio

import assistant
import ledger
from mcp import Client

from tests.app_fakes import SqliteDb
from tests.test_ledger import U, _accept, _count, statement


def call(db, tool, user=U, **arguments):
    async def go():
        async with Client(assistant.build(db, user)) as client:
            return await client.call_tool(tool, arguments)

    result = asyncio.run(go())
    assert not result.is_error, result.content
    return result.structured_content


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
        {"currency": "EUR", "total": "1042.30", "cash": "1000.30"},
        {"currency": "USD", "total": "5.00", "cash": "5.00"},
    ]
    assert [(a["number_ends_with"], a["date"]) for a in r["accounts"]] == [
        ("5678", "2026-02-28"),
        ("9999", "2026-01-28"),
        ("lars", "2026-01-28"),
    ]


def test_unknown_total_is_null_not_zero():
    dollars = [dict(isin="US0378331005", name="N", quantity=1, price=10, value=10, currency="USD")]
    db = ledger_with(statement(holdings=()) | {"holdings": dollars, "total": None}, statement(account_id="other"))
    assert call(db, "get_net_worth")["totals"] == [{"currency": "EUR", "total": None, "cash": "200.00"}]


def test_users_and_pending_statements_stay_out():
    db = ledger_with(statement(), user="user-2")

    async def pending():
        doc = await ledger.add_document(db, U, "d", "sha", "f.pdf")
        assert doc["state"] == "received"

    asyncio.run(pending())
    assert call(db, "get_net_worth") == {"totals": [], "accounts": []} and _count(db) == 1


def test_account_numbers_are_never_shown_in_full():
    assert "1234" not in str(call(ledger_with(statement()), "get_net_worth"))
