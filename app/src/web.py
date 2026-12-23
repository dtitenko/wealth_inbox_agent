"""The review UI: net worth, inbox, review queue and document pages, rendered on the server."""

from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote, urlsplit

import auth
import jobs
import ledger
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader

HERE = Path(__file__).parent / "templates"
# Document text is untrusted, so autoescaping must stay on.
templates = Environment(loader=FileSystemLoader(HERE), autoescape=True, trim_blocks=True, lstrip_blocks=True)

FLAGS = {
    "isin": "ISIN is not valid",
    "isin_duplicate": "The same ISIN appears twice",
    "holding_value": "Quantity × price does not equal the value",
    "holding_missing": "An ISIN in the document is missing from the holdings",
    "bank_holdings": "A bank statement should not list holdings",
    "total": "The amounts do not add up to the stated total",
    "fx_missing": "An exchange rate is missing",
    "period": "The period is reversed or ends in the future",
    "source": "No matching text was quoted for this value",
    "quote_not_on_page": "The quoted text was not found on the page",
}
ERRORS = {
    "password_protected": "The PDF is password-protected.",
    "unreadable": "The PDF cannot be opened.",
    "too_many_pages": "The PDF has more than 100 pages.",
    "too_large": "The file is larger than 20 MB.",
    "extraction_failed": "The model returned no figures.",
    "invalid_figures": "The model returned figures that cannot be stored exactly.",
    "file_missing": "The stored file is gone.",
    "gave_up": "Extraction kept failing. Try again later.",
}


def money(cents: int | None) -> str:
    if cents is None:
        return "unknown"
    whole, part = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{whole:,}.{part:02}"


def flag_text(flag: str) -> str:
    check, _, field = flag.partition(":")
    return FLAGS.get(check, check) + (f" ({field.replace('_', ' ')})" if field else "")


templates.filters |= {"money": money, "flag": flag_text, "error": lambda e: ERRORS.get(e, e)}


def services() -> jobs.Services:
    raise NotImplementedError  # entry.py and the tests supply this


S = Annotated[jobs.Services, Depends(services)]


async def signed_in(request: Request, s: S) -> str:
    host = request.headers.get("host", "")
    # Access uses a cookie, so another site could otherwise submit forms on the user's behalf.
    if request.method not in ("GET", "HEAD") and urlsplit(request.headers.get("origin", "")).netloc != host:
        raise HTTPException(403, "Cross-origin request refused")
    try:
        return await auth.user(s, request.headers.get("cf-access-jwt-assertion"), host)
    except auth.Denied as e:
        print(f"sign-in refused: {e}")
        raise HTTPException(403, "Not signed in") from None


User = Annotated[str, Depends(signed_in)]
app = FastAPI(dependencies=[Depends(signed_in)], docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self';"
        " form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def page(name: str, **values: Any) -> HTMLResponse:
    return HTMLResponse(templates.get_template(name).render(**values))


async def find(s: jobs.Services, user: str, doc_id: str) -> ledger.Row:
    doc = await ledger.document(s.db, user, doc_id)
    if doc is None:
        raise HTTPException(404, "No such document")
    return doc


@app.get("/")
async def net_worth(s: S, user: User):
    accounts = await ledger.latest_snapshots(s.db, user)
    totals: dict[str, int | None] = {}  # per currency: converting between them needs a rate source we do not have
    for a in accounts:
        known = totals.get(a["currency"], 0)
        totals[a["currency"]] = None if known is None or a["total"] is None else known + a["total"]
    return page("net_worth.html", accounts=accounts, totals=totals)


@app.get("/inbox")
async def inbox(s: S, user: User):
    docs = await ledger.documents(s.db, user)
    return page("inbox.html", title="Inbox", docs=docs, upload=True, can_rerun=ledger.can_rerun)


@app.get("/review")
async def review(s: S, user: User):
    docs = await ledger.documents(s.db, user, pending_only=True)
    return page("inbox.html", title="To review", docs=docs, upload=False, can_rerun=ledger.can_rerun)


@app.post("/documents")
async def upload(request: Request, s: S, user: User):
    """One file per request, as the raw body."""
    if int(request.headers.get("content-length") or 0) > jobs.MAX_BYTES:
        return JSONResponse({"error": "The file is larger than 20 MB."}, 422)
    try:
        doc, new = await jobs.ingest(s, user, await request.body(), unquote(request.headers.get("x-filename", "")))
    except jobs.Refused as e:
        return JSONResponse({"error": str(e)}, 422)
    return {"url": f"/documents/{doc['id']}", "new": new}


@app.get("/documents/{doc_id}")
async def document(doc_id: str, s: S, user: User, outdated: bool = False):
    doc = await find(s, user, doc_id)
    proposal = await ledger.proposal(s.db, user, doc)
    pending = proposal is not None and proposal["state"] == "pending"
    base = await ledger.base(s.db, user, proposal["id"]) if proposal and pending else None
    return page(
        "document.html",
        doc=doc,
        p=proposal,
        base=base,
        # Once decided, comparing with today's ledger would show a change that never happened.
        diff=ledger.diff(proposal, base) if proposal else None,
        pending=pending,
        outdated=outdated,
        can_rerun=ledger.can_rerun(doc),
    )


@app.get("/documents/{doc_id}/pages/{number}")
async def page_image(doc_id: str, number: int, s: S, user: User):
    image = await s.files.get(jobs.page_key(await find(s, user, doc_id), number))
    if image is None:
        raise HTTPException(404, "No such page")
    return Response(image, media_type="image/jpeg")


@app.post("/documents/{doc_id}/approve")
async def approve(doc_id: str, proposal: str, s: S, user: User, base: str = ""):
    if await ledger.approve(s.db, user, proposal, base or None):
        return RedirectResponse("/review", 303)
    return RedirectResponse(f"/documents/{(await find(s, user, doc_id))['id']}?outdated=1", 303)


@app.post("/documents/{doc_id}/reject")
async def reject(doc_id: str, proposal: str, s: S, user: User):
    await ledger.reject(s.db, user, proposal)
    return RedirectResponse(f"/documents/{(await find(s, user, doc_id))['id']}", 303)


@app.post("/documents/{doc_id}/rerun")
async def rerun(doc_id: str, s: S, user: User):
    doc = await find(s, user, doc_id)
    await jobs.rerun(s, user, doc)
    return RedirectResponse(f"/documents/{doc['id']}", 303)


@app.get("/static/{name}")
async def static(name: str):
    kinds = {"app.js": "text/javascript", "app.css": "text/css"}
    if name not in kinds:
        raise HTTPException(404)
    return Response((HERE / name).read_text(encoding="utf-8"), media_type=kinds[name])
