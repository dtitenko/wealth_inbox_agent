"""Find a quote on its page, using the PDF's own text layer. Scans have none, so nothing is found there."""

import pymupdf

from wia.schema import Source

Word = tuple[float, float, float, float, str]
Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in points, on the page before its rotation is applied


def squash(s: str) -> str:
    """Drop whitespace and case: table cells and IBANs are split differently in the text layer."""
    return "".join(s.split()).casefold()


def page_words(pdf_bytes: bytes) -> list[list[Word]]:
    """Words of each page in reading order; an empty list for a page without a text layer."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return [[(*w[:4], w[4]) for w in page.get_text("words", sort=True)] for page in doc.pages()]


def locate(source: Source, pages: list[list[Word]]) -> Box | None:
    quote = squash(source.quote)
    if not quote or not 1 <= source.page <= len(pages):
        return None
    words = pages[source.page - 1]
    texts = [squash(w[4]) for w in words]
    start = "".join(texts).find(quote)
    if start < 0:
        return None
    hit, pos = [], 0
    for word, text in zip(words, texts, strict=True):
        if pos < start + len(quote) and pos + len(text) > start:
            hit.append(word)
        pos += len(text)
    return (
        round(min(w[0] for w in hit), 1),
        round(min(w[1] for w in hit), 1),
        round(max(w[2] for w in hit), 1),
        round(max(w[3] for w in hit), 1),
    )
