import asyncio
import json
import time
from datetime import date
from typing import get_args

import alerts
import assistant
import auth
import jobs
import jwt
import ledger
import pytest
import web
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from mcp import Client

from evals.alerts_run import Kind
from scripts import demo
from tests.app_fakes import World, reply
from tests.test_ledger import _accept, statement

OWNER = "owner@example.com"
U = jobs.user_id(OWNER)
PDF = b"%PDF-1.7 test"


@pytest.fixture
def world():
    w = World(OWNER_EMAIL=OWNER, DEV_LOGIN="1")
    web.app.dependency_overrides[web.services] = lambda: w
    yield w
    web.app.dependency_overrides.clear()


@pytest.fixture
def client(world):
    return TestClient(web.app, base_url="http://localhost", headers={"origin": "http://localhost"})


def work(w: World) -> None:
    """Deliver every waiting job once."""
    while w.queue:
        job = w.queue.pop(0)
        asyncio.run(jobs.consume(w, job["document_id"], job["job_id"]))


def upload(client, w, extraction, data=PDF, **kw) -> str:
    url = client.post("/documents", content=data, headers={"x-filename": "jan%20uari.pdf"}).json()["url"]
    w.answer = (200, reply(extraction, **kw))
    work(w)
    return url


def form_action(html: str, name: str) -> str:
    return next(p for p in html.split('"') if f"/{name}" in p).replace("&amp;", "&")


def test_upload_review_approve_shows_in_net_worth(client, world):
    url = upload(client, world, statement(cash=1234.5))
    html = client.get(url).text
    assert "jan uari.pdf" in html and "1,234.50 EUR" in html and "No earlier statement" in html
    assert client.get(f"{url}/pages/1").content == b"jpeg" and client.get(f"{url}/pages/2").status_code == 404
    approve = form_action(html, "approve")
    assert "1,255.50" not in client.get("/").text
    assert client.post(approve, follow_redirects=False).headers["location"] == "/review"
    assert "1,255.50 EUR" in client.get("/").text
    again = client.post(approve)  # the double click
    assert "Nothing was written" in again.text and "Approve<" not in again.text


def test_pie_converts_adds_up_and_folds():
    def account(cash, held, rates=()):
        holdings = [dict(isin=i, name=i, quantity="1", value=v, currency=c) for i, v, c in held]
        fx = [{"currency": c, "rate": r} for c, r in rates]
        return dict(currency="EUR", cash=cash, holdings=json.dumps(holdings), fx_rates=json.dumps(fx))

    one = account(1000, [("A", "10", "EUR"), ("B", "100", "USD")], [("USD", "0.9")])
    two = account(-500, [("A", "5", "EUR")])
    assert ledger.allocation([one, two], "EUR") == [("B", 9000), ("A", 1500), ("Cash", 500)]
    assert ledger.allocation([account(0, [("B", "1", "USD")])], "EUR") is None  # no rate
    assert ledger.allocation([account(-1, [("A", "1", "EUR")])], "EUR") is None  # overdrawn
    assert web.pie(None) == web.pie([]) == []
    five = [(n, 100) for n in "ABCDE"]
    assert [x["name"] for x in web.pie(five)] == list("ABCDE")
    slices = web.pie([*five, ("F", 100), ("Cash", 200)])
    assert [(x["name"], x["value"]) for x in slices[4:]] == [("2 other positions", 200), ("Cash", 200)]
    assert sum(x["share"] for x in slices) == pytest.approx(100)
    assert slices[0]["path"].startswith("M0 0L0.0000 -50.0000A") and slices[-1]["path"].endswith(" -0.0000 -50.0000Z")


def test_demo_statements_pass_the_real_checks():
    world = asyncio.run(demo.build())
    docs = asyncio.run(ledger.documents(world.db, jobs.user_id(demo.OWNER)))
    assert [d["state"] for d in docs].count("approved") == 11 and len(docs) == 12
    assert not any(d["flags"] for d in docs)


def test_page_opened_before_another_approval_is_outdated(client, world):
    march = client.get(upload(client, world, statement(3), PDF + b"3")).text
    feb = client.get(upload(client, world, statement(2, cash=7), PDF + b"2")).text
    client.post(form_action(feb, "approve"))
    r = client.post(form_action(march, "approve"))
    assert "Nothing was written" in r.text and "Compared with 2026-02-28" in r.text
    assert client.post(form_action(r.text, "approve"), follow_redirects=False).headers["location"] == "/review"


def test_same_file_twice_is_one_document(client, world):
    first, second = (client.post("/documents", content=PDF).json() for _ in range(2))
    assert first["new"] and not second["new"] and first["url"] == second["url"]
    assert len(world.queue) == 1 and len(world.files) == 1


@pytest.mark.parametrize("data", [b"", b"PK\x03\x04 a spreadsheet", b"%PDF-" + bytes(jobs.MAX_BYTES)])
def test_other_files_are_refused(client, world, data):
    r = client.post("/documents", content=data)
    assert r.status_code == 422 and r.json()["error"] and not world.files and not world.queue


def test_repeated_job_calls_the_model_once(client, world, capsys):
    client.post("/documents", content=PDF)
    world.queue *= 2
    world.answer = (200, reply(statement()))
    work(world)
    assert world.calls == 1
    assert capsys.readouterr().out.count(" succeeded\n") == 1


def test_outage_leaves_the_job_for_a_retry(client, world, capsys):
    url = client.post("/documents", content=PDF).json()["url"]
    job = world.queue[0]
    with pytest.raises(RuntimeError):
        work(world)
    assert "Extraction is running" in client.get(url).text
    asyncio.run(ledger.fail(world.db, job["document_id"], job["job_id"], "gave_up"))  # what the dead letter queue does
    assert "failed: gave_up\n" in capsys.readouterr().out  # what the alert in infra/grafana.tf looks for
    assert "Run again" in client.get(url).text
    client.post(f"{url}/rerun")
    client.post(f"{url}/rerun")
    assert len(world.queue) == 1
    world.answer = (200, reply(statement()))
    work(world)
    assert "Approve<" in client.get(url).text


@pytest.mark.parametrize(
    "answer, text",
    [
        ((422, '{"error": "password_protected"}'), "password-protected"),
        ((200, reply(statement(cash=1.005))), "cannot be stored exactly"),
    ],
)
def test_permanent_failures_are_explained(client, world, answer, text):
    url = client.post("/documents", content=PDF).json()["url"]
    world.answer = answer
    work(world)
    html = client.get(url).text
    assert text in html and "Approve<" not in html and text in client.get("/inbox").text


def test_review_queue_puts_flagged_documents_first(client, world):
    flagged = upload(client, world, statement(1), PDF + b"1", flags=["total", "source:cash"], text_layer=False)
    clean = upload(client, world, statement(2), PDF + b"2")
    html = client.get("/review").text
    assert html.index(flagged) < html.index(clean) and "2 to check" in html
    page = client.get(flagged).text
    assert "do not add up" in page and "quoted for this value (cash)" in page and "This is a scan" in page


def test_document_text_is_escaped(client, world):
    s = statement()
    s["holdings"][0]["name"] = "<script>alert(1)</script>"
    html = client.get(upload(client, world, s, flags=["source:<img src=x>"])).text
    assert "<script>alert" not in html and "<img src=x>" not in html


def test_rejecting_writes_nothing(client, world):
    url = upload(client, world, statement())
    html = client.post(form_action(client.get(url).text, "reject")).text
    assert "Rejected" in html and "Run again" in html and "Nothing approved yet" in client.get("/").text


def test_posts_from_other_sites_are_refused(client, world):
    for origin in ("https://evil.example", "null", ""):
        assert client.post("/documents", content=PDF, headers={"origin": origin}).status_code == 403
    assert not world.files


def test_other_users_documents_do_not_exist(client, world):
    doc = asyncio.run(ledger.add_document(world.db, "someone-else", "theirs", "hash", "f.pdf"))
    asyncio.run(ledger.fail(world.db, doc["id"], doc["job_id"], "x"))
    for method, path in [("GET", ""), ("GET", "/pages/1"), ("POST", "/rerun"), ("POST", "/reject?proposal=p")]:
        assert client.request(method, "/documents/theirs" + path).status_code == 404
    assert "theirs" not in client.get("/inbox").text and not world.queue


def approve(client, w, month: int, cash: float = 20_000, **kw) -> None:
    html = client.get(upload(client, w, statement(month, cash, **kw), PDF + f"{month} {cash} {kw}".encode())).text
    client.post(form_action(html, "approve"))


def daily_run(w: World, day: date) -> None:
    asyncio.run(alerts.refresh_all(w.db, day))


@pytest.fixture
def may(monkeypatch):
    monkeypatch.setattr(web, "today", lambda: date(2026, 5, 8))


def test_idle_cash_is_reported_once_a_limit_is_set(client, world, may):
    assert "once a statement is approved" in client.get("/alerts").text
    for month in (1, 2, 3, 4):
        approve(client, world, month)
    html = client.get("/alerts").text
    assert "Nothing needs your attention" in html and 'name="EUR"' in html  # no limit, no alert
    html = client.post("/alerts/limits", content="EUR=10000.50").text
    assert "above your limit of 10,000.50 EUR since 2026-01-28. It was 20,000.00 EUR on 2026-04-28" in html
    assert "DEGIRO 1234 5678" in html and html.count('href="/documents/') == 4 and 'value="10000.50"' in html
    assert "Nothing needs your attention" in client.post("/alerts/limits", content="EUR=").text
    assert client.get("/alerts").text.count('value=""') == 1


@pytest.mark.parametrize("body", ["EUR=-1", "EUR=1.234", "EUR=lots", "EUR=NaN", "euro=5", "EUR=%ff"])
def test_bad_limits_are_refused(client, world, body):
    assert client.post("/alerts/limits", content=body).status_code == 422
    assert not asyncio.run(alerts.limits(world.db, U))


def test_a_late_statement_is_reported_until_it_arrives(client, world, monkeypatch):
    monkeypatch.setattr(web, "today", lambda: date(2026, 6, 20))
    for month in (2, 3, 4):
        approve(client, world, month)
    assert "The statement up to 2026-05-31 is 20 days late" in client.get("/alerts").text
    daily_run(world, date(2026, 6, 21))
    html = client.get("/alerts").text
    assert "21 days late" in html and html.count("days late") == 1  # updated, not repeated
    approve(client, world, 5)
    assert "Nothing needs your attention" in client.get("/alerts").text


def test_dismissed_stays_away_and_snoozed_comes_back(client, world, monkeypatch):
    day = date(2026, 6, 20)
    monkeypatch.setattr(web, "today", lambda: day)
    for month in (1, 2, 3, 4):
        approve(client, world, month)
    client.post("/alerts/limits", content="EUR=10000")
    daily_run(world, day)
    html = client.get("/alerts").text
    assert "Idle cash:" in html and "Missing statement:" in html
    late = html[html.index("Missing statement:") :]
    client.post(form_action(late, "snooze"))
    html = client.get("/alerts").text
    assert "Idle cash:" in html and "Missing statement:" not in html
    client.post(form_action(html, "dismiss"))
    day = date(2026, 7, 19)
    daily_run(world, day)
    assert "Nothing needs your attention" in client.get("/alerts").text
    day = date(2026, 7, 20)
    html = client.get("/alerts").text
    assert "Missing statement:" in html and "Idle cash:" not in html


def test_alerts_of_another_user_cannot_be_seen_or_changed(client, world, may):
    async def other():
        await alerts.set_limits(world.db, "other", {"EUR": 100})
        for month in (1, 2, 3, 4):
            await _accept(world.db, statement(month, 20_000), "other")
        await alerts.refresh(world.db, "other", web.today())
        return await alerts.current(world.db, "other", web.today())

    (alert,) = asyncio.run(other())
    assert "Nothing needs your attention" in client.get("/alerts").text
    for action in ("dismiss", "snooze"):
        client.post(f"/alerts/{alert['id']}/{action}")
    assert asyncio.run(alerts.current(world.db, "other", web.today())) == [alert]


def test_a_failing_check_does_not_undo_an_approval(client, world, monkeypatch, capsys):
    async def fail(*_):
        raise RuntimeError("secret figure")

    monkeypatch.setattr(alerts, "refresh", fail)
    approve(client, world, 1)
    assert "20,021.00 EUR" in client.get("/").text
    out = capsys.readouterr().out
    assert "alerts not checked: RuntimeError" in out and "secret" not in out


def test_every_alert_has_its_text():
    assert set(web.ALERTS) == set(get_args(Kind))


def test_an_assistants_entry_is_reviewed_without_a_file(client, world):
    async def propose():
        entry = dict(provider="Bank", account_number="1", currency="EUR", as_of="2026-01-01", cash=5)
        async with Client(assistant.build(world.db, U, "")) as c:
            await c.call_tool("propose_entry", entry)

    asyncio.run(propose())
    queue = client.get("/review").text
    assert "proposed by an assistant" in queue
    html = client.get(form_action(queue, "documents")).text
    assert "No document backs them" in html
    for absent in ("This is a scan", "Blue boxes", "not printed", "Run again"):
        assert absent not in html
    client.post(form_action(html, "approve"))
    assert "5.00 EUR" in client.get("/").text


# --- sign-in ---

KEY, OTHER = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
ACCESS = dict(OWNER_EMAIL=OWNER, ACCESS_TEAM_DOMAIN="team.example", ACCESS_AUD="aud")


def token(key=KEY, kid="k1", **claims) -> str:
    good = {"iss": "https://team.example", "aud": ["aud"], "exp": time.time() + 60, "email": OWNER}
    return jwt.encode(good | claims, key, "RS256", headers={"kid": kid})


def sign_in(tok, host="app.example", **settings) -> str:
    w = World(**settings or ACCESS)
    w.jwks = {"keys": [jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True) | {"kid": "k1"}]}
    auth._keys.clear()
    return asyncio.run(auth.user(w.settings, w.get_json, tok, host))


def test_access_token_signs_the_owner_in():
    assert sign_in(token()) == sign_in(token(email=OWNER.upper())) == U


@pytest.mark.parametrize(
    "tok",
    [
        None,
        "",
        "garbage",
        token(OTHER),
        token(kid="unknown"),
        token(aud=["another app"]),
        token(iss="https://evil.example"),
        token(exp=time.time() - 60),
        token(email="friend@example.com"),
        jwt.encode({"email": OWNER}, None, "none"),  # type: ignore[arg-type]
    ],
)
def test_bad_tokens_are_refused(tok):
    with pytest.raises(auth.Denied):
        sign_in(tok)


def test_missing_configuration_refuses_everyone():
    for missing in ACCESS:
        with pytest.raises(auth.Denied):
            sign_in(token(), **{k: v for k, v in ACCESS.items() if k != missing})


def test_dev_login_only_works_on_localhost():
    with pytest.raises(auth.Denied):
        sign_in(None, host="app.example", **ACCESS, DEV_LOGIN="1")
    assert sign_in(None, host="localhost:8787", **ACCESS, DEV_LOGIN="1") == U


def test_every_page_needs_a_sign_in(client, world):
    del world.settings["DEV_LOGIN"]
    for path in ("/", "/alerts", "/inbox", "/review", "/documents/x", "/documents/x/pages/1", "/static/app.js"):
        assert client.get(path).status_code == 403, path
    assert client.post("/documents", content=PDF).status_code == 403 and not world.files
