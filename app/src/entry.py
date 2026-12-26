"""The Worker: connects the app to Cloudflare. Everything testable without Cloudflare lives in the other modules."""

import json
from datetime import UTC, datetime

import alerts
import jobs
import js
import ledger
import mail
import web
from bindings import D1, get_json, settings
from fastapi import Request
from workers import Response, asgi

SETTINGS = ("OWNER_EMAIL", "ACCESS_TEAM_DOMAIN", "ACCESS_AUD", "DEV_LOGIN", "MAIL_SENDERS")
DEAD_LETTERS = "wealth-inbox-dead"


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

    return jobs.Services(D1(env.DB), R2(env.FILES), env.JOBS.send, extract, get_json, settings(env, SETTINGS))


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

    async def scheduled(self, *_):
        await alerts.refresh_all(D1(self.env.DB), datetime.now(UTC).date())

    async def email(self, message, *_):
        raw = (await js.Response.new(message.raw).arrayBuffer()).to_bytes()
        if reason := await mail.receive(services(self.env), raw):
            message.setReject(reason)
