import random
from contextvars import ContextVar
from datetime import date, timedelta
from typing import TypeVar

from app.core.config import settings
from app.core.constants import DRAW_SHIFT_KEY
from app.services.redis_service import redis_service
from app.watchly_c.seeds import today

T = TypeVar("T")

# Set once per request in load_user_context, so the row code that rolls its daily
# choices can read it without a token being passed down to it.
_shift: ContextVar[int] = ContextVar("draw_shift", default=0)


def draw_date() -> date:
    """The day a row's daily choices are rolled for: today, moved on a day for every
    dashboard Refresh. The shift is never reset, so after a Refresh tomorrow's draw is
    still one the user hasn't seen, and anything walking through a pool a day at a
    time (theme slices, Watch it again) keeps its place in the walk."""
    return today() + timedelta(days=_shift.get())


async def load_draw_shift(token: str) -> None:
    if settings.REDRAW_ON_REFRESH:
        _shift.set(int(await redis_service.get(DRAW_SHIFT_KEY.format(token=token)) or 0))


async def redraw(token: str) -> None:
    key = DRAW_SHIFT_KEY.format(token=token)
    shift = int(await redis_service.get(key) or 0) + 1
    if not await redis_service.set(key, str(shift)):
        raise RuntimeError("Could not save the draw shift")


def weighted_draw(pairs: list[tuple[T, float]], k: int, rng: random.Random) -> list[tuple[T, float]]:
    """k of `pairs` without replacement, likelier the higher the weight, best first.
    The strongest still turn up most days, but not the same ones every day."""
    keyed = sorted(pairs, key=lambda p: rng.random() ** (1 / max(p[1], 1e-6)), reverse=True)
    return sorted(keyed[:k], key=lambda p: p[1], reverse=True)
