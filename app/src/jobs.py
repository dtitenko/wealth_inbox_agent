"""Taking documents in, and running the extraction jobs that the queue delivers."""

import base64
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

import ledger
from pydantic import ValidationError

MAX_BYTES = 20 * 1024 * 1024


class Files(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def get(self, key: str) -> bytes | None: ...
    async def delete(self, key: str) -> None: ...


@dataclass
class Services:
    db: ledger.Db
    files: Files
    send: Callable[[dict[str, str]], Awaitable[Any]]  # put a job on the queue
    extract: Callable[[bytes], Awaitable[tuple[int, str]]]  # PDF in, HTTP status and JSON out
    get_json: Callable[[str], Awaitable[Any]]
    settings: dict[str, str]


class Refused(Exception):
    """The file cannot be accepted. The message is shown to the user."""


def user_id(email: str) -> str:
    """Opaque, so that neither the ledger nor the file store holds an email address."""
    return hashlib.sha256(email.strip().casefold().encode()).hexdigest()[:16]


def pdf_key(doc: ledger.Row) -> str:
    return f"{doc['user_id']}/{doc['id']}/original.pdf"


def page_key(doc: ledger.Row, number: int) -> str:
    return f"{doc['user_id']}/{doc['id']}/{doc['job_id']}/{number}.jpg"


async def ingest(
    s: Services, user: str, data: bytes, filename: str, sender: str | None = None, quarantined: bool = False
) -> tuple[ledger.Row, bool]:
    """Store a PDF and queue it. Returns the document, and False if it was already there."""
    if len(data) > MAX_BYTES:
        raise Refused("The file is larger than 20 MB.")
    if b"%PDF-" not in data[:1024]:
        raise Refused("The file is not a PDF.")
    new = {"id": ledger.new_id(), "user_id": user}
    await s.files.put(pdf_key(new), data, "application/pdf")  # first, so a stored document always has its file
    digest = hashlib.sha256(data).hexdigest()
    doc = await ledger.add_document(
        s.db, user, new["id"], digest, filename[:200] or "statement.pdf", sender, quarantined
    )
    if doc["id"] != new["id"]:
        await s.files.delete(pdf_key(new))
        return doc, False
    if not quarantined:
        await s.send({"document_id": doc["id"], "job_id": doc["job_id"]})
    return doc, True


async def rerun(s: Services, user: str, doc: ledger.Row) -> None:
    if ledger.can_rerun(doc) and (job := await ledger.restart(s.db, user, doc)):
        await s.send({"document_id": doc["id"], "job_id": job})


async def consume(s: Services, document_id: str, job_id: str) -> None:
    """Run one job. The queue can deliver a job twice, so finished and superseded jobs are skipped.

    An exception means the queue should try again.
    """
    doc = await ledger.current_job(s.db, document_id, job_id)
    if doc is None:
        return
    pdf = await s.files.get(pdf_key(doc))
    if pdf is None:
        await ledger.fail(s.db, document_id, job_id, "file_missing")
        return
    status, body = await s.extract(pdf)
    if status not in (200, 422):
        raise RuntimeError(f"extractor returned {status}")
    reply = json.loads(body, parse_float=Decimal)
    if status == 422:
        await ledger.fail(s.db, document_id, job_id, reply["error"])
        return
    for number, page in enumerate(reply["pages"], 1):
        await s.files.put(page_key(doc, number), base64.b64decode(page), "image/jpeg")
    try:
        await ledger.propose(s.db, document_id, job_id, reply)
    except ValidationError:
        await ledger.fail(s.db, document_id, job_id, "invalid_figures")
        return
    print(f"job {job_id} succeeded")  # the Grafana dashboard matches this text
