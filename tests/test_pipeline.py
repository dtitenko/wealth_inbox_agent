from datetime import date
from pathlib import Path

import pytest

from wia.extract import baseline, pipeline
from wia.extract.locate import locate, page_words
from wia.extract.validate import dates, numbers, validate
from wia.schema import Extraction, Source, Statement

DATA = Path(__file__).resolve().parents[1] / "evals" / "data" / "synthetic"

ROWS = [
    ("IE00B4L5Y983", "A Fund", 10.5, 2.0, 21.0, "EUR", "A Fund IE00B4L5Y983 10.5000 2.00 EUR 21.00"),
    ("NL0010273215", "B NV", 3, 100.0, 300.0, "USD", "B NV NL0010273215 3 100.00 USD 300.00"),
]
LINES = {
    "provider": "DEGIRO",
    "account_id": "Account 12345678",
    "period_start": "Period 01-01-2026 - 31-01-2026",
    "period_end": "Period 01-01-2026 - 31-01-2026",
    "cash": "Cash balance (EUR): 1,050.00",
    "fees": "Fees this period (EUR): 1.25",
    "total": "Total portfolio value (EUR): 1,341.00",
}


def _extraction(**kw) -> Extraction:
    base = dict(
        provider="degiro",
        doc_type="broker_statement",
        account_id="12345678",
        currency="EUR",
        period_start="2026-01-01",
        period_end="2026-01-31",
        holdings=[dict(isin=i, name=n, quantity=q, price=p, value=v, currency=c) for i, n, q, p, v, c, _ in ROWS],
        cash=1050.0,
        fees=1.25,
        total=1341.0,
        fx_rates=[{"currency": "USD", "rate": 0.9}],
        sources=[{"field": f, "page": 1, "quote": q} for f, q in LINES.items()]
        + [{"field": r[0], "page": 1, "quote": r[6]} for r in ROWS],
    )
    return Extraction.model_validate(base | kw)


# One "word" per token, in reading order, as page_words() returns them.
PAGE = [
    (float(i), float(y), i + 1.0, y + 1.0, w)
    for y, line in enumerate(dict.fromkeys([*LINES.values(), *(r[6] for r in ROWS)]))
    for i, w in enumerate(line.split())
]


def _flags(ex: Extraction, page=PAGE) -> list[str]:
    return validate(ex, [locate(s, [page]) for s in ex.sources], [page])


def test_good_extraction_has_no_flags():
    assert _flags(_extraction()) == []
    assert _flags(_extraction(), page=[]) == []  # a scan: nothing to look the quotes up in


def _holding(i: int, **kw) -> list:
    hs = [h.model_dump() for h in _extraction().holdings]
    hs[i] |= kw
    return hs


@pytest.mark.parametrize(
    "change, flag",
    [
        (dict(holdings=_holding(0, isin="IE00B4L5Y984")), "isin:IE00B4L5Y984"),
        (dict(holdings=_holding(1, isin="IE00B4L5Y983")), "isin_duplicate"),
        (dict(holdings=_holding(0)[:1]), "holding_missing:NL0010273215"),
        (dict(holdings=_holding(0, quantity=11.5)), "holding_value:IE00B4L5Y983"),
        (dict(holdings=_holding(0, name="C Fund")), "source:IE00B4L5Y983"),
        (dict(cash=1051.0), "total"),
        (dict(fx_rates=[]), "fx_missing:USD"),
        (dict(doc_type="bank_statement"), "bank_holdings"),
        (dict(doc_type="bank_statement", holdings=[]), "total"),
        (dict(period_start="2026-02-01"), "period"),
        (dict(period_end="2999-01-31"), "period"),
        (dict(fees=2.25), "source:fees"),
        (dict(account_id="12345679"), "source:account_id"),
        (dict(sources=[]), "source:cash"),
    ],
)
def test_each_check_fires(change, flag):
    assert flag in _flags(_extraction(**change))


def test_quote_must_be_on_the_page():
    ex = _extraction(fees=9.99)
    next(s for s in ex.sources if s.field == "fees").quote = "Fees this period (EUR): 9.99"
    assert _flags(ex) == ["quote_not_on_page:fees"]
    assert _flags(ex, page=[]) == []  # cannot be told on a scan


def test_page_out_of_range_is_flagged():
    ex = _extraction()
    ex.sources[0].page = 2
    assert _flags(ex) == ["source:provider"]


def test_null_total_and_zero_fees_need_no_source():
    keep = [s.model_dump() for s in _extraction().sources if s.field not in ("total", "fees")]
    assert _flags(_extraction(total=None, fees=0, sources=keep)) == []


def test_numbers_in_both_notations():
    assert numbers("Total (EUR): 1,234,567.89") == [1234567.89]
    assert numbers("Eindsaldo: 1.234.567,89") == [1234567.89]
    assert numbers("Bedrag -1.228,70.") == [-1228.70]
    assert set(numbers("1.234")) == {1.234, 1234.0}
    assert numbers("LU0QLP7KM1T7 352.3660") == [352.366]


def test_dates_in_all_statement_formats():
    d = date(2026, 3, 1)
    for text in ["01-03-2026", "2026-03-01", "1 mrt 2026", "1 Mar 2026", "1 maart 2026", "1 March 2026"]:
        assert dates(f"Periode {text} t/m") == [d], text
    assert dates("31-02-2026") == []


def _doc(doc_id: str) -> tuple[Statement, list]:
    truth = Statement.model_validate_json((DATA / f"{doc_id}.json").read_text(encoding="utf-8"))
    return truth, page_words((DATA / f"{doc_id}.pdf").read_bytes())


@pytest.mark.parametrize("doc_id", ["d003", "d007"])  # clean and rotated ING current accounts
def test_locate_on_committed_pdfs(doc_id):
    truth, pages = _doc(doc_id)
    box = locate(Source(field="account_id", page=1, quote=f"IBAN {truth.account_id}"), pages)
    assert box and box[0] < box[2] and box[1] < box[3] and box[3] - box[1] < 20  # one line high
    assert locate(Source(field="account_id", page=2, quote="IBAN"), pages) is None
    assert locate(Source(field="cash", page=1, quote="not printed here"), pages) is None


def test_scan_has_no_words():
    scan = next(
        line.split(",")[0]
        for line in (DATA / "manifest.csv").read_text(encoding="utf-8").splitlines()
        if ",scan," in line
    )
    truth, pages = _doc(scan)
    assert pages and not any(pages)


def test_failed_extraction_goes_to_review(monkeypatch):
    monkeypatch.setattr(baseline, "extract", lambda *_: (None, {}, 1.0, "refusal"))
    assert pipeline.run(b"", "m")[4] == ["extraction_failed"]
