import random

import pytest

from evals.faults import FAULTS, total_invented
from evals.graders import pointer_scores
from tests.test_pipeline import PAGE, _extraction, _flags
from wia.extract.locate import locate


@pytest.mark.parametrize("fault", FAULTS, ids=lambda f: f.__name__)
def test_each_fault_changes_the_statement_and_is_caught(fault):
    for seed in range(20):
        ex = _extraction()
        if fault is total_invented:
            ex.total, ex.sources = None, [s for s in ex.sources if s.field != "total"]
        before = ex.model_copy(deep=True)
        assert _flags(before) == []
        applied = fault(ex, random.Random(seed))
        exclude = {"sources"}
        assert applied == (ex.model_dump(exclude=exclude) != before.model_dump(exclude=exclude))
        if applied:
            assert _flags(ex), (seed, ex)


def test_pointer_scores_count_only_located_true_values():
    truth = _extraction()
    boxes = [locate(s, [PAGE]) for s in truth.sources]
    assert pointer_scores(truth, truth, boxes) == (9, 9)
    assert pointer_scores(truth, truth, [None, *boxes[1:]]) == (8, 9)
    wrong = truth.model_copy(deep=True)
    wrong.sources[4].quote = "Fees this period (EUR): 1.25"  # the cash pointer aims at the fees line
    assert pointer_scores(truth, wrong, boxes) == (8, 9)
