from datetime import timedelta
from typing import Any

from app.core.constants import BYW_SHOWN_KEY
from app.services.redis_service import redis_service
from app.watchly_c.draws import draw_date

REST_DAYS = 14
KEY_TTL_SECONDS = (REST_DAYS + 7) * 86400


def _resting(shown: dict[str, str]) -> dict[str, set[int]]:
    """Titles any "Because you" row showed on the last REST_DAYS draws. Today's draw is
    left out: other rows showing a title today is the claims' job, and a row rebuilt on
    the same draw keeps its own titles."""
    now = draw_date()
    cutoff = (now - timedelta(days=REST_DAYS)).isoformat()
    out: dict[str, set[int]] = {}
    for field, day in shown.items():
        if cutoff <= day < now.isoformat():
            content_type, _, tmdb_id = field.partition(":")
            out.setdefault(content_type, set()).add(int(tmdb_id))
    return out


async def recently_shown(token: str) -> dict[str, set[int]]:
    client = await redis_service.get_client()
    return _resting(await client.hgetall(BYW_SHOWN_KEY.format(token=token)))


async def remember(token: str, metas: list[dict[str, Any]]) -> None:
    """A hash, one field per title, so rows built at the same moment can't overwrite each
    other's entries the way a whole-value write would."""
    fields = {f"{m['type']}:{m['_tmdb_id']}": draw_date().isoformat() for m in metas if m.get("_tmdb_id")}
    if not fields:
        return
    key = BYW_SHOWN_KEY.format(token=token)
    client = await redis_service.get_client()
    cutoff = (draw_date() - timedelta(days=REST_DAYS)).isoformat()
    stale = [f for f, day in (await client.hgetall(key)).items() if day < cutoff and f not in fields]
    if stale:
        await client.hdel(key, *stale)
    await client.hset(key, mapping=fields)
    await client.expire(key, KEY_TTL_SECONDS)


def merged(a: dict[str, set[int]], b: dict[str, set[int]]) -> dict[str, set[int]]:
    return {t: a.get(t, set()) | b.get(t, set()) for t in a.keys() | b.keys()}
