"""Score alerts against 50 labelled account histories. Here a prompt decides; the app uses app/src/alerts.py.

    python -m evals.alerts_run --model claude-haiku-5-5 --name alerts-baseline-haiku

Every history goes through the real ledger first, so corrections and late arrivals are resolved as in the app.
An alert counts only if its type, subject and date all match a label.
"""

import argparse
import asyncio
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal, get_args

import anthropic
from pydantic import BaseModel, Field

from evals.mcp_run import USER, ledger, seeded
from evals.run import PRICES, RESULTS, cost_eur
from wia.extract.baseline import Effort

HISTORIES = Path(__file__).resolve().parent / "data" / "alerts" / "histories.json"

# The labels follow these rules, and app/src/alerts.py implements them.
RULES = """\
missing_statement: a monthly statement is late. Only for an account with at least 3 statements, a median of 25 to 35 \
days between their end dates, and a latest total that is not zero. The next statement is due at the end of the month \
after the latest one. Alert when today is more than 14 days after that. Subject: account number. Date: the end of \
that first missing month.
idle_cash: cash has stayed above the user's limit for that account's currency. Go back from the account's latest \
balance for as long as every balance is above the limit; alert when the first and last of these are at least 60 days \
apart. No limit for a currency means no alert. Subject: account number. Date: the first of these balances.
cost_rise: the fees on an account's latest statement are at least 5.00 higher and at least 50% higher than the \
average of the 3 statements before it. No alert with fewer than 3 before it. Subject: account number. Date: the end \
of the latest statement.
currency_move: the latest printed exchange rate of a currency differs by more than 3%, up or down, from a rate printed \
25 to 35 days before it. Only if a position in that currency is in the latest balance of some account. One alert per \
currency, not per account. Subject: the currency. Date: the date of the latest rate.
A balance the user entered by hand (manual) is not a statement: it counts for idle_cash only."""

PROMPT = """Which alerts apply to these accounts today? Return each one, or an empty list.

{rules}

Today: {today}
Cash limits: {limits}
Balances, oldest first:
{balances}"""


Kind = Literal["missing_statement", "idle_cash", "cost_rise", "currency_move"]


class Alert(BaseModel):
    type: Kind
    subject: str = Field(description="Account number, or the currency code for currency_move")
    date: date


class Alerts(BaseModel):
    alerts: list[Alert]


def load() -> list[dict]:
    return json.loads(HISTORIES.read_text(encoding="utf-8"))


def extractions(history: dict) -> list[dict]:
    """The file's short notation, as the extractor or an assistant would return it."""
    return [
        {
            "provider": account["provider"],
            "account_id": account["number"],
            "currency": account["currency"],
            "period_start": s["end"] if s.get("manual") else s["end"][:8] + "01",
            "period_end": s["end"],
            "holdings": [
                {"name": f"{c} position", "isin": "", "quantity": "1", "price": v, "value": v, "currency": c}
                for c, v in s.get("held", {}).items()
            ],
            "cash": s["cash"],
            "fees": s.get("fees", "0"),
            "total": None,
            "fx_rates": [{"currency": c, "rate": r} for c, r in s.get("fx", {}).items()],
        }
        for account in history["accounts"]
        for s in account["statements"]
    ]


async def snapshots(history: dict) -> list[dict]:
    return await ledger.snapshots(await seeded(extractions(history)), USER)


def prompt(history: dict, rows: list[dict]) -> str:
    balances = [
        {
            "account": r["number"],
            "provider": r["provider"],
            "currency": r["currency"],
            "date": r["period_end"],
            "manual": r["period_start"] == r["period_end"],
            **{k: None if r[k] is None else str(Decimal(r[k]) / 100) for k in ("cash", "fees", "total")},
            "positions": {h["currency"]: h["value"] for h in json.loads(r["holdings"])},
            "exchange_rates": {f["currency"]: f["rate"] for f in json.loads(r["fx_rates"])},
        }
        for r in rows
    ]
    return PROMPT.format(
        rules=RULES,
        today=history["today"],
        limits=json.dumps(history["idle_above"]),
        balances="\n".join(map(json.dumps, balances)),
    )


def grade(expected: list[dict], found: list[dict]) -> dict:
    want, got = ({(a["type"], a["subject"], a["date"]) for a in alerts} for alerts in (expected, found))
    # A repeated alert is a false one: the user would see it twice.
    return {"tp": len(want & got), "fp": len(found) - len(want & got), "fn": len(want - got)}


def summarise(rows: list[dict], model: str) -> dict:
    def rates(scores: list[dict]) -> dict:
        tp, fp, fn = (sum(s[k] for s in scores) for k in ("tp", "fp", "fn"))
        return {
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        }

    def only(kind: str) -> list[dict]:
        return [
            grade(*([a for a in r[k] if a["type"] == kind] for k in ("expected", "alerts")))  # type: ignore[arg-type]
            for r in rows
        ]

    return {
        "n": len(rows),
        **rates([r["scores"] for r in rows]),
        "histories_correct": sum(not r["scores"]["fp"] and not r["scores"]["fn"] for r in rows) / len(rows),
        "by_type": {kind: rates(only(kind)) for kind in get_args(Kind)},
        "cost_eur_p50": statistics.median(cost_eur(model, r["usage"]) for r in rows),
        "latency_s_p95": sorted(r["latency_s"] for r in rows)[int(0.95 * (len(rows) - 1))],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--name", required=True, help="results go to evals/results/<name>.jsonl")
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--workers", type=int, default=10)
    a = ap.parse_args()
    claude, effort = anthropic.Anthropic(max_retries=5), a.effort

    def ask(history: dict, effort: Effort = effort) -> dict:
        text = prompt(history, asyncio.run(snapshots(history)))
        start = time.monotonic()
        reply = claude.messages.parse(
            model=a.model,
            max_tokens=16000,
            output_config={"effort": effort},
            output_format=Alerts,
            messages=[{"role": "user", "content": text}],
        )
        found = reply.parsed_output.model_dump(mode="json")["alerts"] if reply.parsed_output else []
        return {
            "id": history["id"],
            "model": a.model,
            "effort": effort,
            "stop_reason": reply.stop_reason,
            "expected": history["alerts"],
            "alerts": found,
            "scores": grade(history["alerts"], found),
            "usage": {"input_tokens": reply.usage.input_tokens, "output_tokens": reply.usage.output_tokens},
            "latency_s": round(time.monotonic() - start, 3),
        }

    with ThreadPoolExecutor(a.workers) as pool:
        rows = list(pool.map(ask, load()))
    summary = summarise(rows, a.model)
    RESULTS.mkdir(exist_ok=True)
    for suffix, content in {
        "jsonl": "".join(json.dumps(r) + "\n" for r in rows),
        "summary.json": json.dumps(summary, indent=2) + "\n",
    }.items():
        (RESULTS / f"{a.name}.{suffix}").write_text(content, encoding="utf-8", newline="\n")
    for r in rows:
        if r["scores"]["fp"] or r["scores"]["fn"]:
            print(f"{r['id']}: expected {json.dumps(r['expected'])}, got {json.dumps(r['alerts'])}")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
