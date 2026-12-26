"""Find text that is in the PDF but that a reader cannot see: white, invisible, covered or tiny."""

import pymupdf

from wia.extract.render import LONG_SIDE

MIN_SIZE = 3  # points; the smallest print on real statements is about 5
MIN_CONTRAST = 40  # of 255, between the darkest and lightest pixel of a word


def contrasts(page: pymupdf.Page) -> list[tuple[int, str]]:
    """(contrast, word) for each word with a letter or digit."""
    zoom = LONG_SIDE / max(page.rect.width, page.rect.height)
    image = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
    samples, out = image.samples, []
    for *box, word in (w[:5] for w in page.get_text("words")):
        if not any(c.isalnum() for c in word):
            continue
        x0, y0, x1, y1 = box
        margin = (y1 - y0) / 4 if x1 - x0 > y1 - y0 else 0
        # Only the middle of the line: the box also reaches into the lines above and below.
        rect = pymupdf.Rect(x0, y0 + margin, x1, y1 - margin) * page.rotation_matrix * zoom
        area = pymupdf.IRect(rect) & image.irect
        rows = [samples[y * image.stride + area.x0 : y * image.stride + area.x1] for y in range(area.y0, area.y1)]
        pixels = b"".join(rows)
        out.append((max(pixels) - min(pixels) if pixels else 0, word))
    return out


def has_hidden_text(pdf_bytes: bytes) -> bool:
    """An OCR text layer is not hidden: it is invisible, but lies on the picture of the same words."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc.pages():
            spans = [s for b in page.get_text("dict")["blocks"] for ln in b.get("lines", []) for s in ln["spans"]]
            if any(s["size"] < MIN_SIZE and s["text"].strip() for s in spans):
                return True
            if any(contrast < MIN_CONTRAST for contrast, _ in contrasts(page)):
                return True
    return False
