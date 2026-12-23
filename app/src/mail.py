"""Statements by email. Only PDFs from senders on the allowlist, confirmed by DMARC, are extracted."""

import re
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses

import jobs

MAX_ATTACHMENTS = 10
NO_PDF = "No PDF statement attached."


def sender(mail: EmailMessage) -> str:
    """The address in the From header, or nothing if there is not exactly one."""
    found = getaddresses([str(h) for h in mail.get_all("From", [])])
    return found[0][1].casefold() if len(found) == 1 else ""


def dmarc_passed(mail: EmailMessage) -> bool:
    """Cloudflare puts its own result on top. Any further down came with the message and may be forged."""
    results = [str(h) for h in mail.get_all("Authentication-Results", [])]
    if not results:
        return False
    # Comments in brackets can hold text chosen by the sender.
    server, *checks = re.sub(r"\([^()]*\)", "", results[0]).split(";")
    return server.strip().casefold() == "mx.cloudflare.net" and any(
        re.match(r"\s*dmarc\s*=\s*pass\b", c, re.I) for c in checks
    )


def pdfs(mail: EmailMessage) -> list[tuple[str, bytes]]:
    out = []
    for part in mail.walk():
        name = part.get_filename() or ""
        if part.get_content_type() == "application/pdf" or name.casefold().endswith(".pdf"):
            data = part.get_payload(decode=True)
            if isinstance(data, bytes):
                out.append((name or "statement.pdf", data))
    return out[:MAX_ATTACHMENTS]


async def receive(s: jobs.Services, raw: bytes) -> str | None:
    """Store the attached PDFs. Returns a reason if the message should bounce, so none vanishes silently."""
    owner = s.settings.get("OWNER_EMAIL")
    if not owner:
        return "This address is not set up."
    mail = message_from_bytes(raw, policy=policy.default)
    allowed = {a.strip().casefold() for a in s.settings.get("MAIL_SENDERS", "").split(",") if a.strip()}
    address = sender(mail)
    trusted = address in allowed and dmarc_passed(mail)
    stored = 0
    for name, data in pdfs(mail):
        try:
            await jobs.ingest(s, jobs.user_id(owner), data, name, address or "unknown sender", quarantined=not trusted)
            stored += 1
        except jobs.Refused:
            continue
    return None if stored else NO_PDF
