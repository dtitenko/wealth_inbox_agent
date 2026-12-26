"""Generate the synthetic statement set: dNNN.pdf + dNNN.json (truth) + manifest.csv.

python -m evals.synth.generate --seed 42 --n 200
python -m evals.synth.generate --truth-only   # CI determinism check, skips PDF rendering
"""

import argparse
import calendar
import csv
import random
from datetime import date
from pathlib import Path

from evals.synth import noise
from evals.synth.layouts import LAYOUTS
from wia import isin
from wia.schema import DocType, Holding, Provider, Statement

OUT = Path(__file__).resolve().parents[1] / "data" / "synthetic"

# Invented products: (name, ISIN country, kind). kind "fund" gets fractional units.
PRODUCTS = [
    ("Northwind Global Equity UCITS ETF", "IE", "etf"),
    ("Meridian Euro Govt Bond UCITS ETF", "IE", "etf"),
    ("Alder World Small Cap ETF", "IE", "etf"),
    ("Brightwater Emerging Markets ETF", "IE", "etf"),
    ("Cobalt S&P-style 500 Tracker", "IE", "etf"),
    ("Harbourline Euro Stoxx Tracker", "LU", "etf"),
    ("Kestrel Semiconductors NV", "NL", "stock"),
    ("Polder Energy NV", "NL", "stock"),
    ("Tulipa Logistics NV", "NL", "stock"),
    ("Rijnmond Bank Holding NV", "NL", "stock"),
    ("Ostrava Rail AG", "DE", "stock"),
    ("Lindenhof Chemie AG", "DE", "stock"),
    ("Aurora Cloud Systems Inc", "US", "stock"),
    ("Pinecrest Medical Corp", "US", "stock"),
    ("Silverline Payments Inc", "US", "stock"),
    ("Granite Peak Mining Corp", "US", "stock"),
    ("Thamesbank Insurance plc", "GB", "stock"),
    ("Wexford Retail plc", "GB", "stock"),
    ("Zeeland Duurzaam Aandelenfonds", "NL", "fund"),
    ("Veluwe Mixfonds Neutraal", "NL", "fund"),
    ("Lumen Global Index Fund", "LU", "fund"),
    ("Stellar Euro Corporate Bond Fund", "LU", "fund"),
    ("Fjord Nordic Equity Fund", "LU", "fund"),
    ("Atlas Pensioen Lifecycle 2055", "NL", "fund"),
]
NOISE_SCHEDULE = ["scan"] * 8 + ["rotate"] * 4 + ["multicurrency"] * 4 + ["missing_total"] * 4 + ["clean"] * 30
SPEND = [
    "Albert Heijn",
    "Jumbo Supermarkten",
    "NS Reizigers",
    "Bol.com",
    "Eneco",
    "Vattenfall",
    "Gemeente Amsterdam belastingen",
    "Zilveren Kruis zorgverzekering",
    "Coolblue",
    "HEMA",
    "Etos",
    "Thuisbezorgd",
    "Kruidvat",
    "Basic-Fit",
    "Ziggo",
]


def _rand_day(rng, start, end):
    return date(start.year, start.month, rng.randint(start.day, end.day))


def product_isins(seed: int) -> dict[str, str]:
    return {name: isin.make(random.Random(f"{seed}-isin-{name}"), country) for name, country, _ in PRODUCTS}


def make(rng: random.Random, layout: str, noise_kind: str, isins: dict) -> tuple[Statement, dict]:
    broker = layout != "ing_current"
    year, month = rng.choice([2025, 2026]), rng.randint(1, 12)
    start, end = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    fx = {"EUR": 1.0}
    if noise_kind == "multicurrency":
        fx |= {"USD": round(rng.uniform(0.85, 0.95), 4), "GBP": round(rng.uniform(1.12, 1.20), 4)}

    holdings, qty_dp, movements = [], {}, []
    if broker:
        for k, (name, _, kind) in enumerate(rng.sample(PRODUCTS, rng.randint(3, 10))):
            ccy = "EUR" if len(fx) == 1 else ("USD" if k == 0 else rng.choice(list(fx)))
            dp = 4 if kind == "fund" else 0
            qty = round(rng.uniform(1, 400), dp) if dp else float(rng.randint(1, 400))
            price = round(rng.uniform(5, 450), 2)
            holdings.append(
                Holding(
                    isin=isins[name],
                    name=name,
                    quantity=qty,
                    price=price,
                    value=round(qty * price, 2),
                    currency=ccy,
                )
            )
            qty_dp[isins[name]] = dp

    cash = round(rng.uniform(50, 25000), 2)
    if layout == "degiro_account":
        fee_lines = [round(rng.uniform(0.5, 4), 2) for _ in range(rng.randint(1, 3))]
        for amt in fee_lines:
            movements.append((_rand_day(rng, start, end), "DEGIRO Transactiekosten", -amt))
        movements.append((_rand_day(rng, start, end), "iDEAL storting", round(rng.uniform(100, 3000), 2)))
        for h in rng.sample(holdings, min(3, len(holdings))):
            movements.append(
                (
                    _rand_day(rng, start, end),
                    f"Koop {int(h.quantity) or 1} x {h.name}",
                    -round(rng.uniform(50, 2000), 2),
                )
            )
        fees = round(sum(fee_lines), 2)
    elif layout == "ing_current":
        fees = round(rng.uniform(1.5, 4.5), 2)
        movements.append((_rand_day(rng, start, end), "Salaris", round(rng.uniform(2500, 6000), 2)))
        movements.append((_rand_day(rng, start, end), "Kosten betaalpakket", -fees))
        for _ in range(rng.randint(10, 32)):
            movements.append((_rand_day(rng, start, end), rng.choice(SPEND), -round(rng.uniform(3, 250), 2)))
        if len(fx) > 1:
            for c in ("USD", "GBP"):
                foreign = round(rng.uniform(10, 120), 2)
                movements.append(
                    (_rand_day(rng, start, end), f"Betaalpas {c} {foreign} koers {fx[c]}", -round(foreign * fx[c], 2))
                )
    else:
        fees = 0.0 if rng.random() < 0.2 else round(rng.uniform(0.5, 15), 2)
    movements.sort(key=lambda m: m[0])

    total = round(sum(round(h.value * fx[h.currency], 2) for h in holdings) + cash, 2) if broker else cash
    s = Statement(
        provider=Provider.degiro if layout.startswith("degiro") else Provider.ing,
        doc_type=DocType.broker_statement if broker else DocType.bank_statement,
        account_id={
            "degiro_portfolio": str(rng.randint(10**7, 10**8 - 1)),
            "degiro_account": str(rng.randint(10**7, 10**8 - 1)),
            "ing_current": f"NL{rng.randint(10, 99)} INGB 0{rng.randint(10**8, 10**9 - 1)}",
            "ing_beleggen": str(rng.randint(10**6, 10**7 - 1)),
        }[layout],
        currency="EUR",
        period_start=start,
        period_end=end,
        holdings=holdings,
        cash=cash,
        fees=fees,
        total=None if noise_kind == "missing_total" else total,
    )
    extra = {
        "fx": fx,
        "qty_dp": qty_dp,
        "movements": movements,
        "opening": round(cash - sum(m[2] for m in movements), 2),
    }
    return s, extra


def main(seed: int = 42, n: int = 200, out: Path = OUT, truth_only: bool = False) -> None:
    out.mkdir(parents=True, exist_ok=True)
    layouts = list(LAYOUTS)
    isins = product_isins(seed)
    schedules = {}
    for lay in layouts:  # per-layout noise order, shuffled but fixed by seed
        sched = NOISE_SCHEDULE[:]
        random.Random(f"{seed}-sched-{lay}").shuffle(sched)
        schedules[lay] = sched
    rows, smoke_seen = [], set()
    for i in range(n):
        lay = layouts[i % len(layouts)]
        kind = schedules[lay][(i // len(layouts)) % len(NOISE_SCHEDULE)]
        doc_id = f"d{i + 1:03d}"
        s, extra = make(
            random.Random(f"{seed}-{doc_id}"), lay, kind, isins
        )  # per-doc rng: truth never depends on PDF rendering
        (out / f"{doc_id}.json").write_text(s.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
        if not truth_only:
            pdf = LAYOUTS[lay](s, extra)
            if kind in noise.APPLY:
                pdf = noise.APPLY[kind](pdf, random.Random(f"{seed}-{doc_id}-noise"))
            (out / f"{doc_id}.pdf").write_bytes(pdf)
        smoke = (lay, kind) not in smoke_seen  # first doc of each (layout, noise) pair: 4 x 5 = 20
        smoke_seen.add((lay, kind))
        rows.append(
            {
                "id": doc_id,
                "provider": s.provider.value,
                "doc_type": s.doc_type.value,
                "layout": lay,
                "noise": kind,
                "smoke": int(smoke),
            }
        )
    with open(out / "manifest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {n} docs to {out} ({len(smoke_seen)} smoke)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--truth-only", action="store_true")
    a = ap.parse_args()
    main(a.seed, a.n, a.out, a.truth_only)
