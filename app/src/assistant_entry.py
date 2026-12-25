"""The assistant Worker: serves the MCP server at /mcp to whoever Cloudflare Access signed in."""

from urllib.parse import urlsplit

import assistant
import auth
from bindings import D1, get_json, settings
from mcp.server.transport_security import TransportSecuritySettings
from workers import Response, WorkerEntrypoint, asgi

SETTINGS = ("OWNER_EMAIL", "ACCESS_TEAM_DOMAIN", "ACCESS_AUD", "DEV_LOGIN")
MAX_BYTES = 1024 * 1024
# Access also accepts its browser cookie, so requests from any website are refused. Assistants send no Origin.
SECURITY = TransportSecuritySettings(validate_host=False, allowed_origins=[])

_servers = {}


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        url = urlsplit(request.url)
        if url.path != "/mcp":
            return Response("Not found", status=404)
        try:
            token = request.headers.get("cf-access-jwt-assertion")
            user = await auth.user(settings(self.env, SETTINGS), get_json, token, url.netloc)
        except auth.Denied as e:
            print(f"sign-in refused: {e}")
            return Response("Not signed in", status=403)
        if request.method != "POST":  # no sessions, so there is nothing to stream or delete
            return Response("Method not allowed", status=405, headers={"Allow": "POST"})
        if int(request.headers.get("content-length") or 0) > MAX_BYTES:
            return Response("Too large", status=413)
        if not (await self.env.LIMITER.limit(key=user)).success:
            print("rate limited")
            return Response("Too many requests", status=429, headers={"Retry-After": "60"})
        # shortcut: both Workers share a workers.dev subdomain; make this a setting before using a custom domain.
        review_url = f"https://{url.netloc.replace('-assistant.', '-app.', 1)}/review"
        # Kept by user, who is part of the server: building one per request costs about 9 MB in garbage.
        if user not in _servers:
            _servers.clear()
            _servers[user] = assistant.build(D1(self.env.DB), user, review_url)
        # The SDK's app can be started only once, so this one is per request.
        app = _servers[user].streamable_http_app(stateless_http=True, json_response=True, transport_security=SECURITY)
        return await asgi.fetch(app, request, self.env)
