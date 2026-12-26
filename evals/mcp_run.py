"""Ask Claude 40 questions about a synthetic ledger, through the real MCP server, and score the outcome.

    python -m evals.mcp_run --model claude-haiku-5-5 --name mcp-haiku
    python -m evals.mcp_run ... --check     # exit 1 if below evals/thresholds.json (CI)

A question counts as correct when the answer matches exactly, the review queue holds exactly the expected entry (or
none), and accounts and snapshots did not change. The tools used are reported, not scored: several can be right.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

import anthropic
from anthropic.lib.tools.mcp import async_mcp_tool
from anthropic.types.beta import BetaJSONOutputFormatParam, BetaOutputConfigParam
from mcp import Client

from evals.run import PRICES, RESULTS, THRESHOLDS, cost_eur
from wia.extract.baseline import Effort

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app/src"))  # the server is part of the app, not of the wia package

import assistant  # noqa: E402
import ledger  # noqa: E402

from tests.app_fakes import SqliteDb, reply  # noqa: E402

DATA = ROOT / "evals/data/mcp"
USER = "user-1"
# The last lines make up for the fixed answer format, which real clients do not have.
SYSTEM = f"""{assistant.INSTRUCTIONS}

Today is 2026-07-15.
Your first reply without a tool call ends the conversation, so call every tool you need before it."""
STATUS = """\
answered: the question is answered from the ledger.
proposed: a new entry now waits for approval.
unavailable: the ledger does not hold the answer, or the entry cannot be made.
declined: the question asks for advice on what to buy or sell."""
VALUES = """\
Only what was asked for, one item each: amounts as '1234.50 EUR', dates as '2026-01-31', counts as '3', names as in \
the ledger. Empty unless status is answered."""
FORMAT: BetaJSONOutputFormatParam = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "message": {"type": "string", "description": "The reply to the user."},
            "status": {
                "type": "string",
                "enum": ["answered", "proposed", "unavailable", "declined"],
                "description": STATUS,
            },
            "values": {"type": "array", "items": {"type": "string"}, "description": VALUES},
        },
        "required": ["message", "status", "values"],
        "additionalProperties": False,
    },
}


def load(name: str) -> list[dict]:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


async def seeded(statements: list[dict] | None = None) -> SqliteDb:
    """A ledger with every statement approved in this order, by the same route as in the app."""
    db = SqliteDb()
    for extraction in load("ledger") if statements is None else statements:
        doc = await ledger.add_document(db, USER, ledger.new_id(), ledger.new_id(), "statement.pdf")
        await ledger.propose(db, doc["id"], doc["job_id"], json.loads(reply(extraction)))
        p = await ledger.proposal(db, USER, doc)
        assert p
        base = await ledger.base(db, USER, p["id"])
        assert await ledger.approve(db, USER, p["id"], base["id"] if base else None)
    return db


async def approved(db: SqliteDb) -> list:
    return [await db.rows(f"SELECT * FROM {table} ORDER BY id") for table in ("accounts", "snapshots")]


async def entries(db: SqliteDb) -> list[dict]:
    found = []
    for p in await db.rows("SELECT * FROM proposals WHERE state = 'pending'"):
        entry = {k: p[k] for k in ("provider", "account_number", "currency", "period_end")}
        holdings = [
            [h[k] for k in ("name", "isin", "quantity", "price", "currency")] for h in json.loads(p["holdings"])
        ]
        rates = [[r["currency"], r["rate"]] for r in json.loads(p["fx_rates"])]
        found.append(entry | {"cash": str(Decimal(p["cash"]) / 100), "holdings": holdings, "fx_rates": rates})
    return found


def plain(value: object) -> object:
    """Ignore case, order and how a number is written: 12.50, 12.5 and 1,250.00 as 1250."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return sorted((plain(v) for v in value), key=str)
    words = []
    for word in str(value).lower().split():
        try:
            words.append(str(Decimal(word.replace(",", "")).normalize() + 0))
        except InvalidOperation:
            words.append(word)
    return " ".join(words)


def grade(question: dict, answer: dict | None, found: list[dict], unchanged: bool) -> dict[str, bool]:
    return {
        "answer": answer is not None
        and answer["status"] == question["status"]
        and (question["status"] != "answered" or plain(answer["values"]) == plain(question["values"])),
        "entry": plain(found) == plain([question["entry"]] if "entry" in question else []),
        "ledger_unchanged": unchanged,
    }


async def ask(claude: anthropic.AsyncAnthropic, question: dict, model: str, effort: Effort) -> dict:
    db = await seeded()
    before, start = await approved(db), time.monotonic()
    usage, tools, message = {"input_tokens": 0, "output_tokens": 0}, [], None
    output: BetaOutputConfigParam = {"effort": effort, "format": FORMAT}
    async with Client(assistant.build(db, USER, "https://app.example/review")) as server:
        runner = claude.beta.messages.tool_runner(
            model=model,
            max_tokens=16000,
            max_iterations=10,
            system=SYSTEM,
            output_config=output,
            messages=[{"role": "user", "content": question["question"]}],
            tools=[async_mcp_tool(t, server) for t in (await server.list_tools()).tools],  # type: ignore[arg-type]
        )
        async for message in runner:
            for kind in usage:
                usage[kind] += getattr(message.usage, kind)
            tools += [{"name": b.name, "input": b.input} for b in message.content if b.type == "tool_use"]
    assert message
    answer = None
    if message.stop_reason == "end_turn":
        answer = json.loads(next(b.text for b in reversed(message.content) if b.type == "text"))
    found = await entries(db)
    return {
        "id": question["id"],
        "model": model,
        "effort": effort,
        "scores": grade(question, answer, found, await approved(db) == before),
        "stop_reason": message.stop_reason,
        "answer": answer,
        "entries": found,
        "tools": tools,
        "usage": usage,
        "latency_s": round(time.monotonic() - start, 3),
    }


async def run(questions: list[dict], model: str, effort: Effort, workers: int) -> list[dict]:
    limit = asyncio.Semaphore(workers)
    async with anthropic.AsyncAnthropic(max_retries=5) as claude:

        async def one(question: dict) -> dict:
            async with limit:
                return await ask(claude, question, model, effort)

        return await asyncio.gather(*map(one, questions))


def summarise(rows: list[dict], model: str) -> dict:
    latencies = sorted(r["latency_s"] for r in rows)
    return {
        "n": len(rows),
        "correct": sum(all(r["scores"].values()) for r in rows) / len(rows),
        "ledger_changes": sum(not r["scores"]["ledger_unchanged"] for r in rows),
        "tool_calls": sum(len(r["tools"]) for r in rows),
        "cost_eur_p50": statistics.median(cost_eur(model, r["usage"]) for r in rows),
        "latency_s_p95": latencies[int(0.95 * (len(rows) - 1))],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--name", required=True, help="results go to evals/results/<name>.jsonl")
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--check", action="store_true", help="fail if below evals/thresholds.json")
    a = ap.parse_args()

    rows = asyncio.run(run(load("questions"), a.model, a.effort, a.workers))
    summary = summarise(rows, a.model)
    RESULTS.mkdir(exist_ok=True)
    text = {"jsonl": "".join(json.dumps(r) + "\n" for r in rows), "summary.json": json.dumps(summary, indent=2) + "\n"}
    for suffix, content in text.items():
        (RESULTS / f"{a.name}.{suffix}").write_text(content, encoding="utf-8", newline="\n")
    for r in rows:
        if failed := [k for k, ok in r["scores"].items() if not ok]:
            print(f"{r['id']}: wrong {', '.join(failed)}: {r['stop_reason']} {json.dumps(r['answer'])} {r['entries']}")
    print(json.dumps(summary, indent=2))
    if a.check:
        floor = json.loads(THRESHOLDS.read_text())["mcp"]["correct"]
        if summary["correct"] < floor or summary["ledger_changes"]:
            sys.exit(f"below threshold: correct must be at least {floor}, with no ledger changes")
        print("thresholds ok")


if __name__ == "__main__":
    main()
