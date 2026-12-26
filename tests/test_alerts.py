import asyncio
import copy
from datetime import date
from decimal import Decimal

import alerts
import pytest

from evals.alerts_run import load, snapshots

HISTORIES = {h["id"]: h for h in load()}


def _check(history: dict) -> list[alerts.Alert]:
    limits = {c: int(Decimal(v) * 100) for c, v in history["idle_above"].items()}
    return alerts.check(asyncio.run(snapshots(history)), date.fromisoformat(history["today"]), limits)


@pytest.mark.parametrize("history", HISTORIES.values(), ids=lambda h: h["id"])
def test_the_rules_match_every_label(history):
    """This is the eval gate: the target is all 50, with nothing missed and nothing extra."""
    found = [{"type": a.type, "subject": a.subject, "date": a.date} for a in _check(history)]
    assert sorted(found, key=str) == sorted(history["alerts"], key=str)


@pytest.mark.parametrize(
    "history, figures, evidence",
    [
        ("missing-late", {"last_statement": "2026-04-30", "days_late": "20"}, ["2026-04-30"]),
        (
            "idle-since-february",
            {"cash": "12000.00", "lowest": "12000.00", "limit": "10000.00", "currency": "EUR", "until": "2026-04-30"},
            ["2026-02-28", "2026-03-31", "2026-04-30"],
        ),
        (
            "cost-gradual",
            {"fees": "14.00", "average_before": "8.00", "currency": "EUR"},
            ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30"],
        ),
        (
            "currency-up",
            {"rate": "0.94", "rate_before": "0.9", "before": "2026-02-28", "base": "EUR"},
            ["2026-02-28", "2026-03-31"],
        ),
    ],
)
def test_an_alert_states_its_evidence(history, figures, evidence):
    rows = asyncio.run(snapshots(HISTORIES[history]))
    limits, today = {"EUR": 1_000_000}, date.fromisoformat(HISTORIES[history]["today"])
    (alert,) = alerts.check(rows, today, limits)
    assert alert.figures == figures
    assert [r["period_end"] for r in rows if r["id"] in alert.evidence] == evidence


def _two_accounts(**second) -> dict:
    history = copy.deepcopy(HISTORIES["currency-small"])
    history["accounts"].append(copy.deepcopy(history["accounts"][0]) | second)
    return history


def test_rates_in_different_base_currencies_are_not_compared():
    history = _two_accounts(number="2002", currency="GBP")
    for s in history["accounts"][1]["statements"]:
        s["fx"] = {"USD": "0.75"}
    assert _check(history) == []


def test_a_rate_of_zero_does_not_stop_the_other_alerts():
    history = copy.deepcopy(HISTORIES["currency-up"])
    history["accounts"][0]["statements"][1]["fx"] = {"USD": "0"}
    assert [a.type for a in _check(history)] == ["currency_move"]


def test_accounts_with_the_same_number_at_two_providers_are_kept_apart():
    history = copy.deepcopy(HISTORIES["idle-split"])
    history["accounts"][1]["number"] = history["accounts"][0]["number"]
    assert _check(history) == []
    for s in history["accounts"][1]["statements"]:
        s["cash"] = "15000.00"
    (alert,) = _check(history)
    assert alert.type == "idle_cash" and alert.figures["cash"] == "15000.00"
