"""ISIN check digit (ISO 6166): letters -> numbers (A=10..Z=35), then Luhn."""

import random
import string


def _check_digit(body: str) -> str:
    digits = "".join(str(int(c, 36)) for c in body)
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2 == 0:  # rightmost digit of the body gets doubled, since the check digit follows it
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return str((10 - total % 10) % 10)


def is_valid(isin: str) -> bool:
    return (
        len(isin) == 12
        and isin[:2].isalpha()
        and isin[:2].isupper()
        and isin[2:11].isalnum()
        and isin[11].isdigit()
        and _check_digit(isin[:11]) == isin[11]
    )


# No vowels (like SEDOLs): avoids O/0 and I/1 pairs a scan cannot tell apart.
_NSIN_CHARS = string.digits + "BCDFGHJKLMNPQRSTVWXYZ"


def make(rng: random.Random, country: str) -> str:
    body = country + "0" + "".join(rng.choices(_NSIN_CHARS, k=8))
    return body + _check_digit(body)
