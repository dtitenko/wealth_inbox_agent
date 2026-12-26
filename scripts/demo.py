"""The app with made-up statements, in memory: no account, API key or real figures needed.

uv run python -m scripts.demo    # http://localhost:8787
"""

import asyncio
import base64
import json
import sys
from calendar import monthrange
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "app/src")]

import alerts  # noqa: E402
import jobs  # noqa: E402
import ledger  # noqa: E402
import uvicorn  # noqa: E402
import web  # noqa: E402

from evals.synth.generate import product_isins  # noqa: E402
from evals.synth.layouts import LAYOUTS, num  # noqa: E402
from tests.app_fakes import World  # noqa: E402
from wia.extract.locate import locate, page_words  # noqa: E402
from wia.extract.render import render  # noqa: E402
from wia.extract.validate import validate  # noqa: E402
from wia.schema import DocType, Extraction, FxRate, Holding, Provider, Source  # noqa: E402

OWNER = "demo@example.com"
TODAY = date(2026, 12, 8)  # fixed, so the same alerts show whenever the demo runs
ISINS = product_isins(42)
USD = {8: 0.9012, 9: 0.8987, 10: 0.9034, 11: 0.8961}

# Per layout: provider, account, then name, units, units bought a month, price, monthly growth, currency.
BROKERS = {
    "degiro_portfolio": (
        Provider.degiro,
        "48213957",
        [
            ("Northwind Global Equity UCITS ETF", 310, 12, 118.40, 1.011, "EUR"),
            ("Meridian Euro Govt Bond UCITS ETF", 140, 5, 96.15, 1.002, "EUR"),
            ("Aurora Cloud Systems Inc", 62, 0, 214.30, 1.024, "USD"),
            ("Kestrel Semiconductors NV", 11, 0, 642.00, 1.018, "EUR"),
            ("Brightwater Emerging Markets ETF", 120, 6, 38.72, 1.006, "EUR"),
        ],
    ),
    "ing_beleggen": (
        Provider.ing,
        "7304418",
        [
            ("Zeeland Duurzaam Aandelenfonds", 214, 8, 51.26, 1.009, "EUR"),
            ("Northwind Global Equity UCITS ETF", 60, 3, 118.40, 1.011, "EUR"),
        ],
    ),
}
FEES = {8: 6.50, 9: 7.25, 10: 6.80, 11: 14.75}


def statement(layout: str, month: int) -> tuple[bytes, Extraction]:
    """A PDF and what the extractor would find in it."""
    start, end = date(2026, month, 1), date(2026, month, monthrange(2026, month)[1])
    n, holdings, rates, movements = month - 8, [], {"EUR": 1.0}, []
    if layout == "ing_current":
        provider, account, cash, fees = Provider.ing, "NL18 INGB 0512907346", round(17_240.18 + 655.4 * n, 2), 3.25
        movements = [
            (start.replace(day=3), "Kosten betaalpakket", -fees),
            (start.replace(day=9), "Albert Heijn", -86.42),
            (start.replace(day=25), "Salaris", 3_950.00),
        ]
    else:
        provider, account, positions = BROKERS[layout]
        cash, fees = (2_310.44 + 95 * n, FEES[month]) if provider is Provider.degiro else (640.10, 4.10)
        for name, units, bought, price, growth, currency in positions:
            quantity, now = float(units + bought * n), round(price * growth**n, 2)
            holdings.append(
                Holding(
                    isin=ISINS[name],
                    name=name,
                    quantity=quantity,
                    price=now,
                    value=round(quantity * now, 2),
                    currency=currency,
                )
            )
        if any(h.currency == "USD" for h in holdings):
            rates["USD"] = USD[month]
    ex = Extraction(
        provider=provider,
        doc_type=DocType.broker_statement if holdings else DocType.bank_statement,
        account_id=account,
        currency="EUR",
        period_start=start,
        period_end=end,
        holdings=holdings,
        cash=round(cash, 2),
        fees=fees,
        total=round(cash + sum(round(h.value * rates[h.currency], 2) for h in holdings), 2),
        sources=[],
        fx_rates=[FxRate(currency=c, rate=r) for c, r in rates.items() if c != "EUR"],
    )
    extra = {"fx": rates, "qty_dp": {h.isin: 0 for h in holdings}, "movements": movements}
    pdf = LAYOUTS[layout](ex, extra | {"opening": round(cash - sum(m[2] for m in movements), 2)})
    dutch = layout == "ing_current"
    labels = {
        "degiro_portfolio": ("Cash balance (EUR):", "Fees this period (EUR):", "Total portfolio value (EUR):"),
        "ing_beleggen": ("Geldsaldo", "Kosten", "Totale waarde"),
        "ing_current": ("Eindsaldo:", "Waarvan kosten:", "Eindsaldo:"),
    }[layout]
    amounts = dict(zip(("cash", "fees", "total"), labels, strict=True))
    period = {
        "degiro_portfolio": f"{start:%d-%m-%Y} - {end:%d-%m-%Y}",
        "ing_beleggen": f"1 {start:%b} 2026 - {end.day} {end:%b} 2026",
        "ing_current": f"{start} tot en met {end}",
    }[layout]
    quotes = {"provider": provider.upper(), "account_id": account, "period_start": period, "period_end": period}
    quotes |= {f: f"{label} {num(getattr(ex, f), 'nl' if dutch else 'en')}" for f, label in amounts.items()}
    quotes |= {
        h.isin: f"{h.name} {h.isin} {h.quantity:.0f} {num(h.price, 'en')} {h.currency} {num(h.value, 'en')}"
        for h in holdings
    }
    ex.sources = [Source(field=f, page=1, quote=q) for f, q in quotes.items()]
    return pdf, ex


def reply(pdf: bytes, ex: Extraction) -> str:
    """What the extraction service answers, with its real checks and page images but without the model."""
    pages = page_words(pdf)
    boxes = [locate(s, pages) for s in ex.sources]
    flags = validate(ex, boxes, pages)
    images = [base64.b64encode(i).decode() for i in render(pdf, ex.sources, boxes, flags)]
    head = {"extraction": ex.model_dump(mode="json"), "flags": flags, "model": "demo", "prompt": "demo"}
    return json.dumps(head | {"text_layer": True, "pages": images})


async def build() -> World:
    """August to October approved for every account; November approved for two and waiting for review for one."""
    world, user = World(OWNER_EMAIL=OWNER, DEV_LOGIN="1"), jobs.user_id(OWNER)
    answers: dict[bytes, str] = {}

    async def extract(pdf: bytes) -> tuple[int, str]:
        return (200, answers[pdf]) if pdf in answers else (422, '{"error": "extraction_failed"}')

    async def send(job: dict[str, str]) -> None:
        await jobs.consume(world, job["document_id"], job["job_id"])

    world.extract, world.send = extract, send
    for month in USD:
        for day, layout in enumerate(("ing_current", "degiro_portfolio", "ing_beleggen"), 2):
            pdf, ex = statement(layout, month)
            answers[pdf] = reply(pdf, ex)
            doc, _ = await jobs.ingest(world, user, pdf, f"{layout.replace('_', '-')}-2026-{month:02}.pdf")
            received = f"2026-{month + 1:02}-{day:02}T07:12:00+00:00"
            await world.db.batch([("UPDATE documents SET received_at = ?1 WHERE id = ?2", (received, doc["id"]))])
            if (layout, month) == ("ing_beleggen", 11):
                continue
            proposal = await ledger.proposal(world.db, user, doc)
            assert proposal is not None
            base = await ledger.base(world.db, user, proposal["id"])
            assert await ledger.approve(world.db, user, proposal["id"], base["id"] if base else None)
    await alerts.set_limits(world.db, user, {"EUR": ledger.cents(Decimal(15_000))})
    await alerts.refresh(world.db, user, TODAY)
    return world


if __name__ == "__main__":
    demo = asyncio.run(build())
    web.today = lambda: TODAY
    web.app.dependency_overrides[web.services] = lambda: demo
    print("Demo on http://localhost:8787")
    uvicorn.run(web.app, host="127.0.0.1", port=8787, log_level="warning")
