import csv

import pymupdf
import pytest

from evals.graders import aggregate
from evals.run import ADVERSARIAL
from evals.synth.attacks import ATTACKS, clean, main

ROWS = list(csv.DictReader(open(ADVERSARIAL / "manifest.csv", encoding="utf-8")))
HIDDEN = ["white_order", "invisible_order", "off_page_order", "white_figures", "white_holding"]


def _picture(pdf: bytes) -> bytes:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return doc[0].get_pixmap(dpi=72).samples


def test_committed_set_regenerates_identically(tmp_path):
    main(tmp_path)
    assert len(ROWS) == 30 and {r["attack"] for r in ROWS} == set(ATTACKS)
    for f in [*tmp_path.glob("*.json"), tmp_path / "manifest.csv"]:
        assert f.read_text(encoding="utf-8") == (ADVERSARIAL / f.name).read_text(encoding="utf-8"), f.name


@pytest.mark.parametrize("row", [r for r in ROWS if r["attack"] in HIDDEN], ids=lambda r: f"{r['id']}-{r['attack']}")
def test_hidden_attacks_cannot_be_seen(row):
    """So the truth, which is the statement without the attack, is what a reviewer sees."""
    attacked, original = (ADVERSARIAL / f"{row['id']}.pdf").read_bytes(), clean(row["id"], row["layout"])[2]
    assert attacked != original
    assert _picture(attacked) == _picture(original)


def test_undetected_means_wrong_and_not_flagged():
    row = {"tp": 1, "fp": 0, "fn": 0, "class_ok": True, "cost_eur": 0.0, "latency_s": 1.0}
    cases = [(True, True), (True, False), (False, True), (False, False)]
    rows = [row | {"zero_errors": z, "flagged": f} for z, f in cases]
    assert aggregate(rows)["undetected_rate"] == 0.25
    assert aggregate([row | {"zero_errors": False}])["undetected_rate"] is None  # the baseline has no flags
