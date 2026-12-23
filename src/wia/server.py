"""HTTP wrapper around the pipeline: POST a PDF, get JSON. Runs in the container and stores nothing.

422 means the document can never be processed; 503 means try again later.
"""

import base64
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic
import pymupdf

from wia import tracing
from wia.extract import baseline, pipeline
from wia.extract.locate import page_words
from wia.extract.render import render
from wia.schema import Extraction

MODEL = "claude-haiku-5-5"
MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 100


def problem(pdf: bytes) -> str | None:
    """Why this PDF cannot be processed, checked before paying for a model call."""
    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            if doc.needs_pass:
                return "password_protected"
            if not doc.page_count:
                return "unreadable"
            return "too_many_pages" if doc.page_count > MAX_PAGES else None
    except (pymupdf.FileDataError, pymupdf.EmptyFileError):
        return "unreadable"


def handle(pdf: bytes) -> tuple[int, dict]:
    if error := problem(pdf):
        return 422, {"error": error}
    try:
        pred, _, _, _, flags, boxes = pipeline.run(pdf, MODEL)
    except anthropic.APIError as e:
        print(f"model call failed: {type(e).__name__}", flush=True)
        return 503, {"error": "model_unavailable"}
    if pred is None:
        return 422, {"error": "extraction_failed"}
    return 200, {
        "extraction": pred.model_dump(mode="json"),
        "flags": flags,
        "model": MODEL,
        "prompt": baseline.prompt_hash(pipeline.PROMPT, Extraction),
        "text_layer": all(page_words(pdf)),  # without one, quotes were not compared with the page
        "pages": [base64.b64encode(p).decode() for p in render(pdf, pred.sources, boxes, flags)],
    }


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._reply(200, {"ok": True})

    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size <= MAX_BYTES:
            self._reply(422, {"error": "too_large" if size else "unreadable"})
            return
        self._reply(*handle(self.rfile.read(size)))


if __name__ == "__main__":
    tracing.setup()
    # Local by default: anyone who can reach this port can spend API credit.
    ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), 8080), Handler).serve_forever()
