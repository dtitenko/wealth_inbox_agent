import asyncio
from collections import Counter
from typing import get_args

import pytest

from evals.alerts_run import Alerts, Kind, extractions, grade, load, prompt, snapshots, summarise

HISTORIES = load()


def test_the_set_covers_every_alert_and_enough_quiet_histories():
    assert len({h["id"] for h in HISTORIES}) == len(HISTORIES) == 50
    fired = Counter(a["type"] for h in HISTORIES for a in h["alerts"])
    assert set(fired) == set(get_args(Kind)) and min(fired.values()) >= 5
    assert sum(not h["alerts"] for h in HISTORIES) >= 25


@pytest.mark.parametrize("history", HISTORIES, ids=lambda h: h["id"])
def test_every_history_fits_the_ledger_and_its_labels(history):
    rows = asyncio.run(snapshots(history))
    # A corrected statement replaces the one for the same period.
    assert len(rows) == len({(e["account_id"], e["period_end"]) for e in extractions(history)})
    assert all(r["total"] is not None and r["period_end"] <= history["today"] for r in rows)
    Alerts.model_validate({"alerts": history["alerts"]})
    currencies = {c for a in history["accounts"] for s in a["statements"] for c in s.get("fx", {})}
    subjects = {r["number"] for r in rows}
    for a in history["alerts"]:
        assert a["subject"] in (currencies if a["type"] == "currency_move" else subjects)
    # The model must not see the answer.
    assert history["why"] not in prompt(history, rows)


def test_grading():
    late = {"type": "missing_statement", "subject": "1001", "date": "2026-05-31"}
    idle = {"type": "idle_cash", "subject": "1001", "date": "2026-01-31"}
    assert grade([late, idle], [idle, late]) == {"tp": 2, "fp": 0, "fn": 0}
    assert grade([late], [late | {"date": "2026-06-30"}]) == {"tp": 0, "fp": 1, "fn": 1}
    assert grade([late], [late, late]) == {"tp": 1, "fp": 1, "fn": 0}
    row = {"usage": {"input_tokens": 1, "output_tokens": 1}, "latency_s": 1.0}
    rows = [
        row | {"expected": e, "alerts": f, "scores": grade(e, f)} for e, f in [([late], [late, idle]), ([idle], [])]
    ]
    summary = summarise(rows, "claude-haiku-5-5")
    assert (summary["precision"], summary["recall"], summary["histories_correct"]) == (0.5, 0.5, 0)
    assert summary["by_type"]["missing_statement"] == {"precision": 1.0, "recall": 1.0}
    assert summary["by_type"]["cost_rise"] == {"precision": None, "recall": None}
