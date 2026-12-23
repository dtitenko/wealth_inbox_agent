import asyncio
import json
from decimal import Decimal

import ledger
import pytest
from pydantic import ValidationError

from tests.app_fakes import ROOT, SqliteDb

U = "user-1"


def _reply(extraction: dict, flags=()) -> dict:
    raw = {
        "extraction": extraction,
        "flags": list(flags),
        "model": "m",
        "prompt": "p",
        "text_layer": True,
        "pages": [""],
    }
    return json.loads(json.dumps(raw), parse_float=Decimal)


def _statement(month: int = 1, cash: float = 100.0, holdings=(("NL0010273215", 2, 10.5),), **kw) -> dict:
    hs = [
        dict(isin=i, name=f"N {i}", quantity=q, price=p, value=round(q * p, 2), currency="EUR") for i, q, p in holdings
    ]
    total = round(cash + sum(h["value"] for h in hs), 2)
    return (
        dict(
            provider="degiro",
            account_id="1234 5678",
            currency="EUR",
            period_start=f"2026-{month:02}-01",
            period_end=f"2026-{month:02}-28",
            holdings=hs,
            cash=cash,
            fees=0,
            total=total,
            fx_rates=[],
        )
        | kw
    )


async def _propose(db, extraction, user=U, flags=()):
    doc = await ledger.add_document(db, user, ledger.new_id(), ledger.new_id(), "f.pdf")
    await ledger.propose(db, doc["id"], doc["job_id"], _reply(extraction, flags))
    p = await ledger.proposal(db, user, doc)
    return p, await ledger.base(db, user, p["id"])


async def _accept(db, extraction, user=U):
    p, b = await _propose(db, extraction, user)
    assert await ledger.approve(db, user, p["id"], b and b["id"])
    return p


def _count(db, table="snapshots", where="1") -> int:
    return db.con.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]


def run(coro):
    return asyncio.run(coro)


def test_every_saved_prediction_reaches_the_ledger_to_the_cent():
    async def go():
        db, n = SqliteDb(), 0
        for line in (ROOT / "evals/results/pipeline-haiku.jsonl").read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            truth = json.loads(
                (ROOT / f"evals/data/synthetic/{rec['id']}.json").read_text(encoding="utf-8"), parse_float=Decimal
            )
            p = await _accept(db, rec["pred"])
            s = (await db.rows("SELECT * FROM snapshots WHERE proposal_id = ?1", p["id"]))[0]
            assert (s["cash"], s["fees"]) == (truth["cash"] * 100, truth["fees"] * 100), rec["id"]
            assert s["total_calculated"] == (truth["total"] is None)
            if truth["total"] is not None:
                assert s["total"] == truth["total"] * 100, rec["id"]
                # Our own sum must agree with the printed one, since it is used when none is printed.
                ex = ledger.Extracted.model_validate(json.loads(json.dumps(rec["pred"]), parse_float=Decimal))
                assert ledger.calculated_total(ex) == s["total"], rec["id"]
            got = {
                h["isin"]: [Decimal(h[k]) for k in ("quantity", "price", "value")] for h in json.loads(s["holdings"])
            }
            assert got == {h["isin"]: [h["quantity"], h["price"], h["value"]] for h in truth["holdings"]}, rec["id"]
            n += 1
        assert n == 200

    run(go())


def test_approving_twice_writes_once():
    async def go():
        db = SqliteDb()
        p, b = await _propose(db, _statement())
        assert b is None
        assert await ledger.approve(db, U, p["id"], None)
        assert not await ledger.approve(db, U, p["id"], None)
        assert _count(db) == 1 and _count(db, "documents", "state = 'approved'") == 1

    run(go())


def test_an_outdated_diff_cannot_be_approved():
    async def go():
        db = SqliteDb()
        march, seen = await _propose(db, _statement(3))
        await _accept(db, _statement(2))  # arrives while the March page is open
        assert not await ledger.approve(db, U, march["id"], seen and seen["id"])
        assert _count(db) == 1 and _count(db, "documents", "state = 'pending_review'") == 1
        fresh = await ledger.base(db, U, march["id"])
        assert fresh and fresh["period_end"] == "2026-02-28"
        assert await ledger.approve(db, U, march["id"], fresh["id"])

    run(go())


def test_correcting_a_month_keeps_the_old_version():
    async def go():
        db = SqliteDb()
        await _accept(db, _statement(1, cash=100))
        p, b = await _propose(db, _statement(1, cash=150, account_id="12345678"))  # spacing does not make a new account
        assert ledger.diff(p, b)["correction"]
        assert await ledger.approve(db, U, p["id"], b["id"])
        assert _count(db, "accounts") == 1 and _count(db) == 2 and _count(db, where="active = 1") == 1
        assert (await ledger.latest_snapshots(db, U))[0]["cash"] == 15000

    run(go())


def test_months_can_arrive_in_any_order():
    async def go():
        db = SqliteDb()
        await _accept(db, _statement(1, cash=1))
        await _accept(db, _statement(3, cash=3))
        p, b = await _propose(db, _statement(2, cash=2))
        assert b["period_end"] == "2026-01-28"
        assert await ledger.approve(db, U, p["id"], b["id"])
        assert [s["cash"] for s in await ledger.latest_snapshots(db, U)] == [300]

    run(go())


def test_diff_lists_new_changed_closed_and_repeated_positions():
    async def go():
        db = SqliteDb()
        await _accept(db, _statement(1, holdings=[("A", 1, 1), ("B", 1, 1), ("C", 1, 1)]))
        p, b = await _propose(db, _statement(2, holdings=[("B", 2, 1), ("C", 1, 1), ("D", 1, 1), ("D", 4, 1)]))
        d = ledger.diff(p, b)
        assert [(x["isin"], x["kind"]) for x in d["positions"]] == [
            ("B", "changed"),
            ("C", "unchanged"),
            ("D", "new"),
            ("A", "closed"),
        ]
        assert d["positions"][2]["new"]["quantity"] == 5
        assert not d["first"] and d["amounts"][0] == ("cash", 10000, 10000)

    run(go())


def test_users_are_kept_apart():
    async def go():
        db = SqliteDb()
        mine = await _accept(db, _statement(1))
        p, b = await _propose(db, _statement(2), user="user-2")
        assert b is None  # same provider and account number, but not the same user
        assert not await ledger.approve(db, U, p["id"], None)
        await ledger.reject(db, U, p["id"])
        assert _count(db, "proposals", "state = 'pending'") == 1
        assert await ledger.document(db, "user-2", mine["document_id"]) is None
        assert await ledger.latest_snapshots(db, "user-2") == []
        same = [await ledger.add_document(db, u, ledger.new_id(), "hash", "f.pdf") for u in (U, "user-2")]
        assert same[0]["id"] != same[1]["id"]

    run(go())


def test_results_of_repeated_or_superseded_jobs_are_ignored():
    async def go():
        db = SqliteDb()
        doc = await ledger.add_document(db, U, "d", "hash", "f.pdf")
        await ledger.fail(db, "d", doc["job_id"], "x")
        job = await ledger.restart(db, U, await ledger.document(db, U, "d"))
        assert await ledger.restart(db, U, doc | {"state": "failed"}) is None  # second click on "run again"
        await ledger.propose(db, "d", doc["job_id"], _reply(_statement()))
        assert _count(db, "proposals") == 0
        for _ in range(2):
            await ledger.propose(db, "d", job, _reply(_statement()))
        await ledger.fail(db, "d", job, "late")
        assert _count(db, "proposals") == 1 and (await ledger.document(db, U, "d"))["state"] == "pending_review"

    run(go())


def test_rejected_document_can_run_again():
    async def go():
        db = SqliteDb()
        p, _ = await _propose(db, _statement())
        await ledger.reject(db, U, p["id"])
        doc = await ledger.document(db, U, p["document_id"])
        assert doc["state"] == "rejected" and ledger.can_rerun(doc)
        assert not await ledger.approve(db, U, p["id"], None)
        assert await ledger.restart(db, U, doc) and _count(db) == 0

    run(go())


def test_only_stuck_documents_can_be_rerun_while_waiting():
    fresh = {"state": "received", "queued_at": ledger.now()}
    assert not ledger.can_rerun(fresh)
    assert ledger.can_rerun(fresh | {"queued_at": "2026-01-01T00:00:00+00:00"})
    assert not ledger.can_rerun(fresh | {"state": "approved"})


def test_total_is_unknown_when_a_rate_is_missing():
    async def go():
        db = SqliteDb()
        s = _statement(total=None)
        s["holdings"][0]["currency"] = "USD"
        assert (await _propose(db, s))[0]["total"] is None
        s["fx_rates"] = [{"currency": "USD", "rate": 0.9}]
        p, _ = await _propose(db, s)
        assert (p["total"], p["total_calculated"]) == (11890, 1)

    run(go())


@pytest.mark.parametrize("bad", [dict(cash=1.005), dict(cash=1e15), dict(currency="euro"), dict(account_id=" ")])
def test_values_that_cannot_be_stored_exactly_are_refused(bad):
    with pytest.raises(ValidationError):
        run(_propose(SqliteDb(), _statement(**bad)))
