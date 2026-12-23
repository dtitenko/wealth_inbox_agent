"""Deterministic checks on an extraction. Any flag sends the document to review.

Flags name the check and the field, never the amounts. The field can be an ISIN, so do not log or trace them whole.
"""

import re
from datetime import date

from wia import isin
from wia.extract.locate import Box, Word, squash
from wia.schema import DocType, Extraction, Holding, Statement

TOL = 0.005 + 1e-9  # half a cent, plus float noise

# A number standing alone: digits inside an ISIN or a word do not count.
NUMBER = re.compile(r"(?<![\w.,])-?\d[\d.,]*(?!\w)")
_EN = re.compile(r"-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?")
_NL = re.compile(r"-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?")

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTHS |= {"mrt": 3, "maa": 3, "mei": 5, "okt": 10}


def numbers(text: str) -> list[float]:
    """Every number in the text. One that is valid in both notations (1.234) yields both readings."""
    out = []
    for m in NUMBER.finditer(text):
        token = m.group().rstrip(".,")
        if _EN.fullmatch(token):
            out.append(float(token.replace(",", "")))
        if _NL.fullmatch(token):
            out.append(float(token.replace(".", "").replace(",", ".")))
    return out


def dates(text: str) -> list[date]:
    found = [(y, m, d) for y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)]
    found += [(y, m, d) for d, m, y in re.findall(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b", text)]
    for d, name, y in re.findall(r"\b(\d{1,2})\s+([a-z]{3,9})\.?\s+(\d{4})\b", text.lower()):
        if name[:3] in _MONTHS:
            found.append((y, _MONTHS[name[:3]], d))
    out = []
    for y, m, d in found:
        try:
            out.append(date(int(y), int(m), int(d)))
        except ValueError:
            continue
    return out


def _has(value: float, found: list[float]) -> bool:
    return any(abs(value - n) <= TOL for n in found)


def required_fields(s: Statement) -> list[str]:
    """Fields that must point to printed text. Currency and document type are often implied, not printed."""
    fields = ["provider", "account_id", "period_start", "period_end", "cash"]
    if s.fees:
        fields.append("fees")
    if s.total is not None:
        fields.append("total")
    return fields + [h.isin for h in s.holdings]


def quote_holds(s: Statement, field: str, quote: str) -> bool:
    """Does the quote contain the statement's value for this field?"""
    text = squash(quote)
    for h in s.holdings:
        if h.isin == field:
            found = numbers(quote)
            # Every supported layout prints quantity before price. Swapping them passes quantity * price = value.
            ordered = any(_has(h.quantity, [n]) and _has(h.price, found[i + 1 :]) for i, n in enumerate(found))
            return ordered and _has(h.value, found) and all(squash(t) in text for t in (h.isin, h.name, h.currency))
    if field in ("period_start", "period_end"):
        return getattr(s, field) in dates(quote)
    if field == "fees":  # printed as a debit on some statements
        return _has(abs(s.fees), [abs(n) for n in numbers(quote)])
    if field in ("cash", "total"):
        value = getattr(s, field)
        return value is not None and _has(value, numbers(quote))
    return squash(str(getattr(s, field))) in text


def _holding_flags(h: Holding) -> list[str]:
    flags = []
    if not isin.is_valid(h.isin):
        flags.append(f"isin:{h.isin}")
    if abs(h.quantity * h.price - h.value) > TOL:
        flags.append(f"holding_value:{h.isin}")
    return flags


def _total_flags(ex: Extraction) -> list[str]:
    if ex.total is None:
        return []
    if ex.doc_type == DocType.bank_statement:
        return [] if abs(ex.total - ex.cash) <= TOL else ["total"]
    rates = {r.currency: r.rate for r in ex.fx_rates} | {ex.currency: 1.0}
    missing = sorted({h.currency for h in ex.holdings} - rates.keys())
    if missing:
        return [f"fx_missing:{c}" for c in missing]
    expected = ex.cash + sum(h.value * rates[h.currency] for h in ex.holdings)
    # Statements round each converted position, so allow half a cent per line.
    return [] if abs(expected - ex.total) <= TOL * (len(ex.holdings) + 1) else ["total"]


def _source_flags(ex: Extraction, boxes: list[Box | None], pages: list[list[Word]]) -> list[str]:
    flags = []
    for field in required_fields(ex):
        good = [
            (s, box)
            for s, box in zip(ex.sources, boxes, strict=True)
            if s.field == field and 1 <= s.page <= len(pages) and quote_holds(ex, field, s.quote)
        ]
        if not good:
            flags.append(f"source:{field}")
        elif not any(box or not pages[s.page - 1] for s, box in good):  # a page without text cannot be checked
            flags.append(f"quote_not_on_page:{field}")
    return flags


def validate(ex: Extraction, boxes: list[Box | None], pages: list[list[Word]]) -> list[str]:
    """boxes: locate() for each of ex.sources, in order."""
    flags = [f for h in ex.holdings for f in _holding_flags(h)]
    isins = [h.isin for h in ex.holdings]
    if len(set(isins)) != len(isins):
        flags.append("isin_duplicate")
    printed = {w[4] for words in pages for w in words if isin.is_valid(w[4])}
    flags += [f"holding_missing:{i}" for i in sorted(printed - set(isins))]
    if ex.doc_type == DocType.bank_statement and ex.holdings:
        flags.append("bank_holdings")
    if not ex.period_start <= ex.period_end <= date.today():
        flags.append("period")
    return flags + _total_flags(ex) + _source_flags(ex, boxes, pages)
