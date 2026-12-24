"""Who is asking. Cloudflare Access signs the user in; this checks its token, and refuses when in doubt."""

from collections.abc import Awaitable, Callable
from typing import Any

import jwt
from jobs import user_id

_keys: dict[str, Any] = {}  # Access signing keys by id; they rotate, so an unknown id triggers a reload


class Denied(Exception):
    pass


async def user(
    settings: dict[str, str], get_json: Callable[[str], Awaitable[Any]], token: str | None, host: str
) -> str:
    owner = settings.get("OWNER_EMAIL")
    if not owner:
        raise Denied("OWNER_EMAIL is not set")
    if settings.get("DEV_LOGIN") == "1" and host.split(":")[0] in ("localhost", "127.0.0.1"):
        return user_id(owner)
    team, audience = settings.get("ACCESS_TEAM_DOMAIN"), settings.get("ACCESS_AUD")
    if not (token and team and audience):
        raise Denied("no Access token, or Access is not configured")
    issuer = f"https://{team}"
    try:
        kid = jwt.get_unverified_header(token).get("kid", "")
        if kid not in _keys:
            found = jwt.PyJWKSet.from_dict(await get_json(f"{issuer}/cdn-cgi/access/certs"))
            _keys.clear()
            _keys.update({k.key_id: k for k in found.keys if k.key_id})
        if kid not in _keys:
            raise Denied("unknown signing key")
        claims = jwt.decode(
            token,
            _keys[kid].key,
            algorithms=["RS256"],
            audience=audience,
            issuer=issuer,
            options={"require": ["exp", "aud", "iss"]},
        )
    except jwt.PyJWTError as e:
        raise Denied(type(e).__name__) from None
    # Checked here too, in case the Access policy is ever wider than intended.
    if str(claims.get("email", "")).casefold() != owner.strip().casefold():
        raise Denied("not the owner")
    return user_id(owner)
