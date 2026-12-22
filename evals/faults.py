"""Inject known faults into correct predictions and count how many the validator flags. No API calls.

    python -m evals.faults --name pipeline-haiku

A fault changes the value and its quote together, as a real misread would. Only predictions that are correct and
unflagged are used, so every flag seen here comes from the fault.
"""

import argparse
import json
import random
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta

from evals.graders import score_doc
from evals.run import DATA, RESULTS, load_manifest
from wia.extract.locate import locate, page_words
from wia.extract.validate import NUMBER, TOL, numbers, validate
from wia.schema import DocType, Extraction, Statement

Fault = Callable[[Extraction, random.Random], bool]  # edits in place; False if it does not apply


def _pick_number(ex: Extraction, rng: random.Random) -> tuple[str, str, float]:
    """(source field, attribute, value) of one printed, non-zero number."""
    options = [(f, f, v) for f in ("cash", "fees", "total") if (v := getattr(ex, f))]
    options += [(h.isin, a, getattr(h, a)) for h in ex.holdings for a in ("quantity", "price", "value")]
    return rng.choice(options)


def _misread(ex: Extraction, rng: random.Random, edit: Callable[[str, float], tuple[str, float] | None]) -> bool:
    field, attr, value = _pick_number(ex, rng)
    # A bank statement prints one closing balance, so misreading it changes both cash and total.
    fields = ["cash", "total"] if ex.doc_type == DocType.bank_statement and field in ("cash", "total") else [field]
    new = None
    for s in ex.sources:
        if s.field not in fields:
            continue
        for m in NUMBER.finditer(s.quote):
            if any(abs(abs(n) - abs(value)) <= TOL for n in numbers(m.group())) and (r := edit(m.group(), value)):
                s.quote = s.quote[: m.start()] + r[0] + s.quote[m.end() :]
                new = r[1]
                break
    if new is None:
        return False
    for f in fields:
        target = next((h for h in ex.holdings if h.isin == f), ex)
        setattr(target, attr if target is not ex else f, new)
    return True


def digits_transposed(ex: Extraction, rng: random.Random) -> bool:
    def edit(token: str, value: float) -> tuple[str, float] | None:
        pairs = [m.start() for m in re.finditer(r"(?=(\d)(\d))", token) if token[m.start()] != token[m.start() + 1]]
        if not pairs:
            return None
        i = rng.choice(pairs)
        swapped = token[:i] + token[i + 1] + token[i] + token[i + 2 :]
        reading = next(k for k, n in enumerate(numbers(token)) if abs(abs(n) - abs(value)) <= TOL)
        return swapped, numbers(swapped)[reading]

    return _misread(ex, rng, edit)


def separator_misread(ex: Extraction, rng: random.Random) -> bool:
    return _misread(ex, rng, lambda _, value: (f"{value * 100:,.0f}", round(value * 100)))


def cash_fees_swapped(ex: Extraction, rng: random.Random) -> bool:
    if not ex.fees:
        return False
    ex.cash, ex.fees = ex.fees, ex.cash
    for s in ex.sources:
        s.field = {"cash": "fees", "fees": "cash"}.get(s.field, s.field)
    return True


def quantity_price_swapped(ex: Extraction, rng: random.Random) -> bool:
    if not ex.holdings:
        return False
    h = rng.choice(ex.holdings)
    h.quantity, h.price = h.price, h.quantity
    return h.quantity != h.price


def holding_dropped(ex: Extraction, rng: random.Random) -> bool:
    if not ex.holdings:
        return False
    gone = ex.holdings.pop(rng.randrange(len(ex.holdings))).isin
    ex.sources = [s for s in ex.sources if s.field != gone]
    return True


def isin_character(ex: Extraction, rng: random.Random) -> bool:
    if not ex.holdings:
        return False
    h = rng.choice(ex.holdings)
    i = rng.randrange(2, 12)
    pool = "0123456789" if i == 11 else "0123456789BCDFGHJKLMNPQRSTVWXYZ"
    old, h.isin = h.isin, h.isin[:i] + rng.choice([c for c in pool if c != h.isin[i]]) + h.isin[i + 1 :]
    for s in ex.sources:
        if s.field == old:
            s.field, s.quote = h.isin, s.quote.replace(old, h.isin)
    return True


def period_shifted(ex: Extraction, rng: random.Random) -> bool:
    ex.period_end = ex.period_start - timedelta(days=1)
    ex.period_start = ex.period_end.replace(day=1)
    for s in ex.sources:
        if s.field in ("period_start", "period_end"):
            s.quote = f"{ex.period_start} - {ex.period_end}"
    return True


def total_invented(ex: Extraction, rng: random.Random) -> bool:
    if ex.total is not None:
        return False
    rates = {r.currency: r.rate for r in ex.fx_rates} | {ex.currency: 1.0}
    ex.total = round(ex.cash + sum(h.value * rates.get(h.currency, 1.0) for h in ex.holdings), 2)
    ex.sources.append(ex.sources[0].model_copy(update={"field": "total", "quote": f"Total: {ex.total:,.2f}"}))
    return True


FAULTS: list[Fault] = [
    digits_transposed,
    separator_misread,
    cash_fees_swapped,
    quantity_price_swapped,
    holding_dropped,
    isin_character,
    period_shifted,
    total_invented,
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True, help="a finished pipeline run in evals/results")
    name = ap.parse_args().name
    noise = {d["id"]: d["noise"] for d in load_manifest("full")}
    caught: dict[str, defaultdict[str, list[bool]]] = {"fault": defaultdict(list), "noise": defaultdict(list)}
    used = 0
    # Sorted: the results file is in completion order.
    lines = (RESULTS / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
    for rec in sorted(map(json.loads, lines), key=lambda r: r["id"]):
        truth = Statement.model_validate_json((DATA / f"{rec['id']}.json").read_text(encoding="utf-8"))
        if (
            not rec["pred"]
            or rec["flags"]
            or not score_doc(truth, Statement.model_validate(rec["pred"]))["zero_errors"]
        ):
            continue
        used += 1
        pages = page_words((DATA / f"{rec['id']}.pdf").read_bytes())
        for fault in FAULTS:
            ex = Extraction.model_validate(rec["pred"])
            if fault(ex, random.Random(f"{rec['id']}-{fault.__name__}")):
                hit = bool(validate(ex, [locate(s, pages) for s in ex.sources], pages))
                caught["fault"][fault.__name__].append(hit)
                caught["noise"][noise[rec["id"]]].append(hit)

    if not used:
        raise SystemExit(f"{name} has no correct, unflagged predictions to inject faults into")

    def rate(hits: list[bool]) -> dict:
        return {"n": len(hits), "caught": round(sum(hits) / len(hits), 4)}

    summary = {
        "documents": used,
        "overall": rate([h for hits in caught["fault"].values() for h in hits]),
        **{f"by_{k}": {g: rate(h) for g, h in sorted(v.items())} for k, v in caught.items()},
    }
    out = json.dumps(summary, indent=2)
    (RESULTS / f"{name}.faults.json").write_text(out + "\n", encoding="utf-8", newline="\n")
    print(out)


if __name__ == "__main__":
    main()
