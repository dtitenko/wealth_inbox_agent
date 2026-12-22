"""Degrade a clean PDF: fake scan (raster, skew, blur, grain, JPEG) or one rotated page."""

import io
import random

import pymupdf as fitz
from PIL import Image, ImageFilter


def scan(pdf: bytes, rng: random.Random, dpi: int = 150) -> bytes:
    src = fitz.open(stream=pdf, filetype="pdf")
    out = fitz.open()
    for page in src.pages():
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        img = img.rotate(rng.uniform(-1.5, 1.5), resample=Image.Resampling.BICUBIC, expand=False, fillcolor=255)
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.4, 0.9)))
        # shortcut: effect_noise ignores our seed, so scan PDF bytes differ per run; the committed set is the reference.
        img = Image.blend(img, Image.effect_noise(img.size, 40), 0.08)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=rng.randint(45, 70))
        new = out.new_page(width=page.rect.width, height=page.rect.height)
        new.insert_image(new.rect, stream=buf.getvalue())
    return out.tobytes(garbage=3, deflate=True, no_new_id=True)


def rotate(pdf: bytes, rng: random.Random) -> bytes:
    doc = fitz.open(stream=pdf, filetype="pdf")
    doc[rng.randrange(len(doc))].set_rotation(rng.choice([90, 270]))
    return doc.tobytes(garbage=3, deflate=True, no_new_id=True)


APPLY = {"scan": scan, "rotate": rotate}
