"""What both Workers need from Cloudflare. Needs the Workers runtime, so it is not covered by the tests."""

import json

from workers import fetch


class D1:
    def __init__(self, binding):
        self.d1 = binding

    async def rows(self, sql, *params):
        return [dict(r) for r in (await self.d1.prepare(sql).bind(*params).all()).results]

    async def batch(self, statements):
        await self.d1.batch([self.d1.prepare(sql).bind(*params) for sql, params in statements])


async def get_json(url):
    return json.loads(await (await fetch(url)).text())


def settings(env, names):
    return {name: value for name in names if (value := getattr(env, name, None))}
