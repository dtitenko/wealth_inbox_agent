import random

from wia.isin import is_valid, make


def test_known_isins():
    for good in ["US0378331005", "NL0010273215", "IE00B4L5Y983", "DE0007164600"]:
        assert is_valid(good), good
    for bad in ["US0378331006", "NL001027321", "nl0010273215", "XX00B4L5Y98A"]:
        assert not is_valid(bad), bad


def test_make_is_valid_and_unambiguous():
    rng = random.Random(0)
    for _ in range(500):
        i = make(rng, rng.choice(["NL", "IE", "LU", "US", "DE", "GB"]))
        assert is_valid(i), i
        assert not set(i[2:]) & set("OI"), i
