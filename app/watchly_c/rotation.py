import json
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

from app.core.constants import TOP_PICKS_LOG_KEY
from app.services.redis_service import redis_service
from app.watchly_c.seeds import today

REST_DAYS = 30

# type -> TMDB id -> the days it was in the row
ShownLog = dict[str, dict[str, list[str]]]


def days_allowed(tmdb_id: int) -> int:
    """2 to 4, by id, so titles that arrived together don't all leave together."""
    return 2 + tmdb_id % 3


def prune(log: ShownLog, day: date) -> ShownLog:
    cutoff = (day - timedelta(days=REST_DAYS)).isoformat()
    return {t: {i: days for i, days in titles.items() if days[-1] > cutoff} for t, titles in log.items()}


def resting(log: ShownLog, day: date) -> dict[str, set[int]]:
    """A title already in today's row isn't resting, so a rebuild the same day keeps it."""
    now = day.isoformat()
    return {
        t: {int(i) for i, days in titles.items() if now not in days and len(days) >= days_allowed(int(i))}
        for t, titles in log.items()
    }


async def rotated(
    token: str,
    catalog_id: str,
    claimed: dict[str, set[int]],
    limit: int,
    build: Callable[[dict[str, set[int]]], Awaitable[list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    key = TOP_PICKS_LOG_KEY.format(token=token, catalog_id=catalog_id)
    day = today()
    raw = await redis_service.get(key)
    log = prune(json.loads(raw), day) if raw else {}
    out_today = resting(log, day)

    row = await build({t: claimed.get(t, set()) | out_today.get(t, set()) for t in claimed.keys() | out_today.keys()})
    if len(row) < limit and any(out_today.values()):
        have = {(m["type"], m.get("_tmdb_id")) for m in row}
        spare = [m for m in await build(claimed) if (m["type"], m.get("_tmdb_id")) not in have]
        row += spare[: limit - len(row)]

    for meta in row:
        if meta.get("_tmdb_id"):
            days = log.setdefault(meta["type"], {}).setdefault(str(meta["_tmdb_id"]), [])
            if day.isoformat() not in days:
                days.append(day.isoformat())
    if row:
        await redis_service.set(key, json.dumps(log), (REST_DAYS + 5) * 86400)
    return row
