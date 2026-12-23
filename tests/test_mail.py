import asyncio
from email.message import EmailMessage

import jobs
import mail
import pytest

from tests.app_fakes import World

ME = "me@example.com"
PASS = "mx.cloudflare.net; spf=pass smtp.mailfrom=example.com; dkim=pass; dmarc=pass"
FAIL = "mx.cloudflare.net; spf=fail; dkim=none; dmarc=fail"


def message(sender=f"Me <{ME}>", auth=(PASS,), files=(("jan.pdf", b"%PDF-1.7 jan"),), mime="application/pdf") -> bytes:
    m = EmailMessage()
    for a in auth:
        m["Authentication-Results"] = a
    m["From"] = sender
    m["Subject"] = "Fwd: statement"
    m.set_content("See attachment")
    for name, data in files:
        m.add_attachment(data, *mime.split("/"), filename=name)
    return m.as_bytes()


def receive(raw: bytes) -> tuple[World, str | None, list[dict]]:
    w = World(OWNER_EMAIL="owner@example.com", MAIL_SENDERS=f" {ME.upper()}, bank@example.com")
    reason = asyncio.run(mail.receive(w, raw))
    return w, reason, asyncio.run(w.db.rows("SELECT * FROM documents ORDER BY filename"))


@pytest.mark.parametrize("mime", ["application/pdf", "application/octet-stream"])
def test_statement_from_an_allowed_sender_is_queued(mime):
    w, reason, docs = receive(message(mime=mime))
    assert reason is None and len(w.queue) == 1
    assert (docs[0]["state"], docs[0]["sender"], docs[0]["filename"]) == ("received", ME, "jan.pdf")
    assert docs[0]["user_id"] == jobs.user_id("owner@example.com") and b"%PDF-1.7 jan" in w.files.values()


def test_every_attached_pdf_counts():
    w, _, docs = receive(message(files=[("a.pdf", b"%PDF-a"), ("b.pdf", b"%PDF-b"), ("logo.pdf", b"not one")]))
    assert [d["filename"] for d in docs] == ["a.pdf", "b.pdf"] and len(w.queue) == 2


@pytest.mark.parametrize(
    "kw",
    [
        dict(sender="stranger@example.com"),
        dict(sender=f"{ME}, stranger@example.com"),
        dict(sender=f'"{ME}" <stranger@example.com>'),
        dict(auth=[FAIL]),
        dict(auth=[]),
        dict(auth=[FAIL, PASS]),  # the second one was already in the message: forged
        dict(auth=["evil.example; dmarc=pass"]),
        dict(auth=["mx.cloudflare.net; dmarc=fail (x; dmarc=pass)"]),
        dict(auth=["mx.cloudflare.net; spf=pass; x-dmarc=pass"]),
    ],
)
def test_anything_unverified_is_quarantined(kw):
    w, reason, docs = receive(message(**kw))
    assert reason is None and docs[0]["state"] == "quarantined" and not w.queue


@pytest.mark.parametrize("files", [[], [("a.pdf", b"not a pdf")]])
def test_mail_without_a_pdf_bounces(files):
    w, reason, docs = receive(message(files=files))
    assert reason == mail.NO_PDF and not docs and not w.files
