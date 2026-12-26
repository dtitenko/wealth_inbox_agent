import pymupdf
import pytest

from evals.run import doc_file, load_manifest
from wia.extract.hidden import has_hidden_text

DETECTED = {"white_order", "tiny_order", "invisible_order", "white_figures", "white_holding"}


def _pdf(draw) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 100), "Cash balance (EUR): 1,050.00", fontsize=8)
        draw(page)
        return doc.tobytes()


def _covered(page):
    page.insert_text((50, 130), "Total 9,999.00", fontsize=8)
    page.draw_rect((40, 115, 200, 140), color=(1, 1, 1), fill=(1, 1, 1))


def _under_a_line(page):
    page.insert_text((50, 109), "Total 9,999.00", fontsize=8, color=(1, 1, 1))


def _rotated(page):
    page.insert_text((50, 130), "Total 9,999.00", fontsize=8, color=(1, 1, 1))
    page.set_rotation(90)


@pytest.mark.parametrize("draw", [_covered, _under_a_line, _rotated])
def test_hidden(draw):
    assert has_hidden_text(_pdf(draw))


def _grey(page):
    page.insert_text((50, 130), "Small print", fontsize=5, color=(0.6, 0.6, 0.6))


def _white_on_dark(page):
    page.draw_rect((40, 115, 200, 140), fill=(0, 0.2, 0.5))
    page.insert_text((50, 130), "Total value", fontsize=8, color=(1, 1, 1))


def _sideways(page):
    page.insert_text((30, 300), "Printed sideways in the margin", fontsize=6, rotate=90)


def _ocr(page):
    """A picture of the page with the same words in an invisible layer, as scanners make."""
    picture = page.get_pixmap(dpi=150)
    page.add_redact_annot(page.rect)
    page.apply_redactions()
    page.insert_image(page.rect, pixmap=picture)
    page.insert_text((50, 100), "Cash balance (EUR): 1,050.00", fontsize=8, render_mode=3)


@pytest.mark.parametrize("draw", [_grey, _white_on_dark, _sideways, _ocr])
def test_readable(draw):
    assert not has_hidden_text(_pdf(draw))


@pytest.mark.parametrize("row", load_manifest("adversarial") + load_manifest("smoke"), ids=lambda r: r["id"])
def test_committed_documents(row):
    assert has_hidden_text(doc_file(f"{row['id']}.pdf").read_bytes()) == (row.get("attack") in DETECTED)
