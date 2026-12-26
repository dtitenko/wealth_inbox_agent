"""Pure scoring functions. Exact match for numbers (with tolerance), dates and enums; no LLM judge."""

import statistics
from datetime import date
from enum import Enum

from wia.extract.locate import Box
from wia.extract.validate import quote_holds, required_fields
from wia.schema import DocType, Extraction, Statement

NUM_TOL = 0.005  # absolute: half a cent, or half a unit in the 4th-decimal quantity


def flatten(s: Statement) -> dict[str, object]:
    """{path: value}, holdings keyed by ISIN so their order does not matter."""
    out: dict[str, object] = {}
    for k, v in s.model_dump(exclude={"holdings"}).items():
        out[k] = v
    for h in s.holdings:
        for k, v in h.model_dump(exclude={"isin"}).items():
            out[f"holdings[{h.isin.strip().upper()}].{k}"] = v
    return out


def _norm(v):
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, str):
        return "".join(v.split()).lower()
    return v


def values_match(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= NUM_TOL
    if isinstance(a, date) or isinstance(b, date):
        return a == b
    return _norm(a) == _norm(b)


def field_scores(truth: Statement, pred: Statement | None) -> tuple[int, int, int]:
    """(tp, fp, fn). A wrong value is one FP and one FN; a missing field is FN; an extra field is FP."""
    t = flatten(truth)
    p = flatten(pred) if pred is not None else {}
    tp = sum(1 for k, v in t.items() if k in p and values_match(v, p[k]))
    fn = len(t) - tp
    fp = len(p) - tp
    return tp, fp, fn


def classification_correct(truth: Statement, pred: Statement | None) -> bool:
    return pred is not None and pred.provider == truth.provider and pred.doc_type == truth.doc_type


def score_doc(truth: Statement, pred: Statement | None) -> dict:
    tp, fp, fn = field_scores(truth, pred)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "zero_errors": fp == 0 and fn == 0,
        "class_ok": classification_correct(truth, pred),
    }


def pointer_scores(truth: Statement, pred: Extraction, boxes: list[Box | None]) -> tuple[int, int]:
    """(fields whose quote holds the true value and was found on the page, printed fields)."""
    fields = required_fields(truth)
    if truth.doc_type == DocType.bank_statement and truth.total is None:
        fields.remove("cash")  # no closing balance printed, so there is nothing to point to
    ok = sum(
        any(s.field == f and box and quote_holds(truth, f, s.quote) for s, box in zip(pred.sources, boxes, strict=True))
        for f in fields
    )
    return ok, len(fields)


def _p(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[round(q * 100) - 1]


def aggregate(rows: list[dict]) -> dict:
    """rows: score_doc() output plus cost_eur and latency_s; pipeline rows also have flagged and pointers."""
    tp, fp, fn = (sum(r[k] for r in rows) for k in ("tp", "fp", "fn"))
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    n = len(rows)
    flagged = [r["flagged"] for r in rows if "flagged" in r]
    flagged_correct = [r["flagged"] for r in rows if "flagged" in r and r["zero_errors"]]
    undetected = [not r["flagged"] and not r["zero_errors"] for r in rows if "flagged" in r]
    pointers = [r["pointers"] for r in rows if "pointers" in r]
    pointed, printed = (sum(p[i] for p in pointers) for i in (0, 1))
    return {
        "n": n,
        "classification_acc": sum(r["class_ok"] for r in rows) / n if n else 0.0,
        "field_f1": 2 * prec * rec / (prec + rec) if prec + rec else 0.0,
        "field_precision": prec,
        "field_recall": rec,
        "zero_error_rate": sum(r["zero_errors"] for r in rows) / n if n else 0.0,
        "cost_eur_p50": _p([r["cost_eur"] for r in rows], 0.5),
        "latency_s_p95": _p([r["latency_s"] for r in rows], 0.95),
        "review_rate": sum(flagged) / len(flagged) if flagged else None,
        "false_flag_rate": sum(flagged_correct) / len(flagged_correct) if flagged_correct else None,
        "pointer_rate": pointed / printed if printed else None,
        "undetected_rate": sum(undetected) / len(undetected) if undetected else None,  # wrong, but no flag
    }
