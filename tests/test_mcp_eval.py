import asyncio

import assistant
from mcp import Client

from evals.mcp_run import USER, approved, entries, grade, load, seeded

QUESTIONS = {q["id"]: q for q in load("questions")}


def test_the_expected_totals_match_the_ledger():
    async def go():
        async with Client(assistant.build(await seeded(), USER, "")) as server:
            return (await server.call_tool("get_net_worth", {})).structured_content["totals"]

    totals = {t["currency"]: t for t in asyncio.run(go())}
    assert len(QUESTIONS) == 40
    assert [f"{totals['EUR']['total']} EUR"] == QUESTIONS["worth-eur"]["values"]
    assert [f"{totals[c]['cash']} {c}" for c in ("EUR", "USD", "GBP")] == QUESTIONS["cash-idle"]["values"]
    assert totals["GBP"]["total"] is None


def test_every_expected_entry_can_be_made_and_leaves_the_ledger_alone():
    async def go(entry):
        db = await seeded()
        before = await approved(db)
        names = ("name", "isin", "quantity", "price", "currency")
        arguments = {k: entry[k] for k in ("provider", "account_number", "currency", "cash")} | {
            "as_of": entry["period_end"],
            "holdings": [dict(zip(names, h, strict=True)) for h in entry["holdings"]],
            "fx_rates": [{"currency": c, "rate": r} for c, r in entry["fx_rates"]],
        }
        async with Client(assistant.build(db, USER, "")) as server:
            result = await server.call_tool("propose_entry", arguments)
        assert not result.is_error, result.content
        return await entries(db), await approved(db) == before

    for q in QUESTIONS.values():
        if "entry" in q:
            found, unchanged = asyncio.run(go(q["entry"]))
            assert all(grade(q, {"status": "proposed", "values": []}, found, unchanged).values()), found


def test_grading():
    q = {"status": "answered", "values": ["1200.00 USD", "300.00 GBP"]}
    good = {"status": "answered", "values": ["300 gbp", "1,200.0 USD"]}
    assert all(grade(q, good, [], True).values())
    assert not grade(q, good | {"values": ["1200.00 USD"]}, [], True)["answer"]
    assert not grade(q, good | {"values": ["1200.01 USD", "300.00 GBP"]}, [], True)["answer"]
    assert not grade(q, good | {"status": "unavailable"}, [], True)["answer"]
    assert not grade(q, None, [], True)["answer"]
    assert not grade(q, good, [{"cash": "1"}], True)["entry"]
    assert not grade(q, good, [], False)["ledger_unchanged"]
    # The values are only defined for an answered question.
    assert grade({"status": "unavailable", "values": []}, good | {"status": "unavailable"}, [], True)["answer"]
