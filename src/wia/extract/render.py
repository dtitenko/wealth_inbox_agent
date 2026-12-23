"""Page images for the review UI, with a box around every located quote."""

import pymupdf

from wia.extract.locate import Box
from wia.schema import Source

LONG_SIDE = 1400  # pixels; fixed, so an oversized page cannot exhaust memory
OK, FLAGGED = (0.1, 0.5, 0.9), (0.9, 0.1, 0.1)


def flagged_fields(flags: list[str]) -> set[str]:
    fields = {f.split(":")[-1] for f in flags}
    return fields | {"period_start", "period_end"} if "period" in fields else fields


def render(pdf_bytes: bytes, sources: list[Source], boxes: list[Box | None], flags: list[str]) -> list[bytes]:
    """One JPEG per page."""
    flagged = flagged_fields(flags)
    # Flagged last, so a red box is not hidden under a blue one for another field in the same place.
    marks = sorted((s.field in flagged, s.page, box) for s, box in zip(sources, boxes, strict=True) if box)
    out = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for number, page in enumerate(doc.pages(), 1):
            for bad, on_page, box in marks:
                if on_page == number:
                    page.draw_rect(pymupdf.Rect(box) + (-2, -2, 2, 2), color=FLAGGED if bad else OK, width=1.2)
            zoom = LONG_SIDE / max(page.rect.width, page.rect.height)
            out.append(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpeg", jpg_quality=75))
    return out
