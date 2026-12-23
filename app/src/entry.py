"""The Worker: connects the app to Cloudflare. Everything testable without Cloudflare lives in the other modules."""

import json

import jobs
import js
import ledger
import mail
import web
from fastapi import Request
from workers import Response, asgi, fetch

SETTINGS = ("OWNER_EMAIL", "ACCESS_TEAM_DOMAIN", "ACCESS_AUD", "DEV_LOGIN", "MAIL_SENDERS")
DEAD_LETTERS = "wealth-inbox-dead"


class D1:
    def __init__(self, binding):
        self.d1 = binding

    async def rows(self, sql, *params):
        return [dict(r) for r in (await self.d1.prepare(sql).bind(*params).all()).results]

    async def batch(self, statements):
        await self.d1.batch([self.d1.prepare(sql).bind(*params) for sql, params in statements])


class R2:
    def __init__(self, binding):
        self.r2 = binding

    async def put(self, key, data, content_type):
        await self.r2.put(key, data, httpMetadata={"contentType": content_type})

    async def get(self, key):
        found = await self.r2.get(key)
        return None if found is None else await (await found.blob()).bytes()

    async def delete(self, key):
        await self.r2.delete(key)


def services(env) -> jobs.Services:
    async def extract(pdf):
        r = await env.EXTRACTOR.fetch("http://extractor/", method="POST", body=pdf)
        return r.status, await r.text()

    async def get_json(url):
        return json.loads(await (await fetch(url)).text())

    settings = {name: value for name in SETTINGS if (value := getattr(env, name, None))}
    return jobs.Services(D1(env.DB), R2(env.FILES), env.JOBS.send, extract, get_json, settings)


def from_request(request: Request) -> jobs.Services:
    return services(request.scope["env"])


web.app.dependency_overrides[web.services] = from_request


class Default(asgi.entrypoint(web.app)):
    async def fetch(self, request):
        # Checked before the body is read into this Worker's 128 MB of memory.
        if int(request.headers.get("content-length") or 0) > jobs.MAX_BYTES:
            return Response(json.dumps({"error": "The file is larger than 20 MB."}), status=422)
        return await super().fetch(request)

    async def queue(self, batch, env, ctx):
        s = services(self.env)
        for message in batch.messages:
            job = message.body
            if batch.queue == DEAD_LETTERS:
                await ledger.fail(s.db, job["document_id"], job["job_id"], "gave_up")
                continue
            try:
                await jobs.consume(s, job["document_id"], job["job_id"])
            except Exception as e:
                print(f"job {job['job_id']} will be retried: {type(e).__name__}")  # no message: it could hold figures
                message.retry()

    async def email(self, message, *_):
        raw = (await js.Response.new(message.raw).arrayBuffer()).to_bytes()
        if reason := await mail.receive(services(self.env), raw):
            message.setReject(reason)
