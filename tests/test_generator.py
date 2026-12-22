import csv
import json
from pathlib import Path

from evals.synth.generate import main
from wia.isin import is_valid
from wia.schema import Statement

DATA = Path(__file__).resolve().parents[1] / "evals" / "data" / "synthetic"


def test_committed_truth_is_self_consistent():
    rows = list(csv.DictReader(open(DATA / "manifest.csv", encoding="utf-8")))
    assert len(rows) == 200 and sum(int(r["smoke"]) for r in rows) == 20
    for r in rows:
        s = Statement.model_validate_json((DATA / f"{r['id']}.json").read_text(encoding="utf-8"))
        assert s.period_start <= s.period_end
        assert (s.total is None) == (r["noise"] == "missing_total")
        for h in s.holdings:
            assert is_valid(h.isin), h.isin
            assert abs(h.quantity * h.price - h.value) <= 0.005 + 1e-9, (r["id"], h)
        if s.doc_type.value == "bank_statement":
            assert not s.holdings
            assert s.total in (None, s.cash)
        assert (DATA / f"{r['id']}.pdf").exists()


def test_same_seed_same_truth(tmp_path):
    main(seed=42, n=8, out=tmp_path, truth_only=True)
    for f in sorted(tmp_path.glob("*.json")):
        assert json.loads(f.read_text()) == json.loads((DATA / f.name).read_text()), f.name
