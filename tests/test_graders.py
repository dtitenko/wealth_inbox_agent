from datetime import date

from evals.graders import aggregate, field_scores, score_doc, values_match
from wia.schema import Holding, Statement


def _stmt(**kw) -> Statement:
    base = dict(
        provider="degiro",
        doc_type="broker_statement",
        account_id="12345678",
        currency="EUR",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
        holdings=[
            Holding(isin="IE00B4L5Y983", name="A Fund", quantity=10.5, price=2.0, value=21.0, currency="EUR"),
            Holding(isin="NL0010273215", name="B NV", quantity=3, price=100.0, value=300.0, currency="EUR"),
        ],
        cash=50.0,
        fees=1.25,
        total=371.0,
    )
    return Statement.model_validate(base | kw)


N_FIELDS = 9 + 2 * 5  # top-level fields + 5 per holding


def test_perfect_prediction():
    s = _stmt()
    assert field_scores(s, s) == (N_FIELDS, 0, 0)
    assert score_doc(s, s)["zero_errors"]


def test_one_wrong_quantity_is_one_fp_one_fn():
    t = _stmt()
    p = t.model_copy(deep=True)
    p.holdings[0].quantity = 11.5
    assert field_scores(t, p) == (N_FIELDS - 1, 1, 1)


def test_reordered_holdings_still_match():
    t = _stmt()
    p = t.model_copy(update={"holdings": list(reversed(t.holdings))})
    assert field_scores(t, p) == (N_FIELDS, 0, 0)


def test_none_prediction_is_all_fn():
    t = _stmt()
    assert field_scores(t, None) == (0, 0, N_FIELDS)
    assert not score_doc(t, None)["class_ok"]


def test_missing_and_extra_holding():
    t = _stmt()
    extra = Holding(isin="US0378331005", name="X", quantity=1, price=1, value=1, currency="USD")
    p = t.model_copy(update={"holdings": [t.holdings[0], extra]})
    assert field_scores(t, p) == (N_FIELDS - 5, 5, 5)


def test_tolerance_and_normalisation():
    assert values_match(100.0, 100.004)
    assert not values_match(100.0, 100.01)
    assert values_match("NL98 INGB 0925125336", "nl98ingb0925125336")
    assert values_match(None, None)
    assert not values_match(None, 0.0)


def test_null_total_must_be_predicted_null():
    t = _stmt(total=None)
    assert field_scores(t, _stmt(total=None))[1] == 0
    assert field_scores(t, _stmt(total=371.0)) == (N_FIELDS - 1, 1, 1)


def test_aggregate():
    t = _stmt()
    rows = [
        score_doc(t, t) | {"cost_eur": 0.01, "latency_s": 2.0},
        score_doc(t, None) | {"cost_eur": 0.03, "latency_s": 4.0},
    ]
    m = aggregate(rows)
    assert m["classification_acc"] == 0.5
    assert m["zero_error_rate"] == 0.5
    assert m["field_precision"] == 1.0 and m["field_recall"] == 0.5
    assert abs(m["field_f1"] - 2 / 3) < 1e-9
    assert m["cost_eur_p50"] == 0.02
