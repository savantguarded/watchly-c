import json
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

from app.core.constants import TOP_PICKS_LOG_KEY
from app.services.redis_service import redis_service
from app.watchly_c.byw_memory import merged
from app.watchly_c.draws import draw_date

REST_DAYS = 30
# Rested at least this many draws, tried in turn before any resting title is allowed.
REFILL_GAPS = (3, 1)

# type -> TMDB id -> the days it was in the row
ShownLog = dict[str, dict[str, list[str]]]


def prune(log: ShownLog, day: date) -> ShownLog:
    cutoff = (day - timedelta(days=REST_DAYS)).isoformat()
    return {t: {i: days for i, days in titles.items() if days[-1] > cutoff} for t, titles in log.items()}


def resting(log: ShownLog, day: date) -> dict[str, set[int]]:
    """Every title shown on an earlier draw. One already in this draw's row isn't resting,
    so a rebuild on the same draw keeps it."""
    now = day.isoformat()
    return {t: {int(i) for i, days in titles.items() if now not in days} for t, titles in log.items()}


def shown_since(log: ShownLog, since: date) -> dict[str, set[int]]:
    start = since.isoformat()
    return {t: {int(i) for i, days in titles.items() if days[-1] >= start} for t, titles in log.items()}


async def rotated(
    token: str,
    catalog_id: str,
    claimed: dict[str, set[int]],
    limit: int,
    build: Callable[[dict[str, set[int]]], Awaitable[list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    key = TOP_PICKS_LOG_KEY.format(token=token, catalog_id=catalog_id)
    day = draw_date()
    raw = await redis_service.get(key)
    log = prune(json.loads(raw), day) if raw else {}
    out_today = resting(log, day)

    row = await build({t: claimed.get(t, set()) | out_today.get(t, set()) for t in claimed.keys() | out_today.keys()})
    # A short row is topped up from resting titles, first leaving out the last few days'
    # so the top-up rotates: built from all of them, the best-scored resting title topped
    # up the row every day, which is how one film came back daily on a small library.
    windows = [merged(claimed, shown_since(log, day - timedelta(days=gap))) for gap in REFILL_GAPS]
    for out in (*windows, claimed):
        if len(row) >= limit or not any(out_today.values()):
            break
        have = {(m["type"], m.get("_tmdb_id")) for m in row}
        spare = [m for m in await build(out) if (m["type"], m.get("_tmdb_id")) not in have]
        spare.sort(key=lambda m: log.get(m["type"], {}).get(str(m.get("_tmdb_id")), [""])[-1])
        row += spare[: limit - len(row)]

    for meta in row:
        if meta.get("_tmdb_id"):
            days = log.setdefault(meta["type"], {}).setdefault(str(meta["_tmdb_id"]), [])
            if day.isoformat() not in days:
                days.append(day.isoformat())
    if row:
        await redis_service.set(key, json.dumps(log), (REST_DAYS + 5) * 86400)
    return row
