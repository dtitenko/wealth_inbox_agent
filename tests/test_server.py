import base64
import csv
import json
from pathlib import Path

import anthropic
import pymupdf
import pytest

from wia import server
from wia.extract import baseline
from wia.extract.locate import page_words
from wia.extract.render import render
from wia.schema import Extraction, Source

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evals" / "data" / "synthetic"
SAVED = {
    r["id"]: r
    for r in map(json.loads, (ROOT / "evals/results/pipeline-haiku.jsonl").read_text(encoding="utf-8").splitlines())
}
NOISE = {r["id"]: r["noise"] for r in csv.DictReader(open(DATA / "manifest.csv", encoding="utf-8"))}


def _pdf(pages: int = 1, **save) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    return doc.tobytes(**save)


@pytest.mark.parametrize(
    "pdf, error",
    [
        (b"%PDF-1.7 broken", "unreadable"),
        (b"", "unreadable"),
        (_pdf(server.MAX_PAGES + 1), "too_many_pages"),
        (_pdf(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y"), "password_protected"),
    ],
)
def test_hopeless_pdfs_are_refused_without_a_model_call(monkeypatch, pdf, error):
    monkeypatch.setattr(baseline, "extract", lambda *_: pytest.fail("model was called"))
    assert server.handle(pdf) == (422, {"error": error})


def test_model_outage_is_retryable(monkeypatch):
    def down(*_):
        raise anthropic.APIConnectionError(request=None)  # type: ignore[arg-type]

    monkeypatch.setattr(baseline, "extract", down)
    assert server.handle(_pdf()) == (503, {"error": "model_unavailable"})


def test_reply_holds_figures_flags_and_pages(monkeypatch):
    pred = Extraction.model_validate(SAVED["d001"]["pred"])
    monkeypatch.setattr(baseline, "extract", lambda *_: (pred, {}, 1.0, "end_turn"))
    status, body = server.handle((DATA / "d001.pdf").read_bytes())
    assert status == 200 and body["extraction"] == SAVED["d001"]["pred"] and body["flags"] == []
    assert body["text_layer"] and base64.b64decode(body["pages"][0]).startswith(b"\xff\xd8")
    assert body["prompt"] == SAVED["d001"]["prompt"]  # moving prompt_hash must not invalidate saved results
    json.dumps(body)


def test_refused_extraction_is_a_permanent_failure(monkeypatch):
    monkeypatch.setattr(baseline, "extract", lambda *_: (None, {}, 1.0, "refusal"))
    assert server.handle(_pdf()) == (422, {"error": "extraction_failed"})


@pytest.mark.parametrize("noise", ["clean", "rotate"])
def test_boxes_surround_the_right_words(noise):
    doc_id = next(i for i, n in NOISE.items() if n == noise)
    pdf = (DATA / f"{doc_id}.pdf").read_bytes()
    word = page_words(pdf)[0][0]
    box = word[:4]
    source = Source(field="cash", page=1, quote=word[4])
    with pymupdf.open(stream=pdf) as doc:
        page = doc[0]
        zoom = 1400 / max(page.rect.width, page.rect.height)
        # The middle of the box's left edge, where a reader of the (rotated) page sees it.
        edge = pymupdf.Point(box[0] - 2, (box[1] + box[3]) / 2) * page.rotation_matrix * zoom
    for flags, blue in (([], True), (["source:cash"], False)):
        img = pymupdf.Pixmap(render(pdf, [source], [box], flags)[0])
        near = [img.pixel(round(edge.x) + dx, round(edge.y) + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
        assert max((b - r if blue else r - b) for r, _, b in near) > 60, (flags, near)
