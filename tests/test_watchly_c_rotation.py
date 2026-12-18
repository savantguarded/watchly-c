import asyncio
from datetime import date, timedelta

import pytest

from app.watchly_c import rotation

START = date(2026, 12, 16)


class Store:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ttl):
        self.values[key] = value
        return True


@pytest.fixture
def row_on(monkeypatch):
    monkeypatch.setattr(rotation, "redis_service", Store())

    def run(offset, pool=range(1, 300), limit=20):
        monkeypatch.setattr(rotation, "draw_date", lambda: START + timedelta(days=offset))

        async def build(out):
            left = [n for n in pool if n not in out.get("movie", set())]
            return [{"type": "movie", "_tmdb_id": n} for n in left[:limit]]

        return [m["_tmdb_id"] for m in asyncio.run(rotation.rotated("tok", "watchly.rec", {}, limit, build))]

    return run


def test_a_rebuild_on_the_same_day_keeps_the_row(row_on):
    assert row_on(0) == row_on(0)


def test_every_title_is_new_the_next_day(row_on):
    rows = [set(row_on(d)) for d in range(5)]
    for d in range(1, 5):
        assert not rows[d] & set().union(*rows[:d])


def test_a_title_returns_after_its_month_off(row_on):
    assert 3 in row_on(0)
    assert 3 not in row_on(1)
    assert 3 in row_on(40)


def test_a_small_pool_never_leaves_the_row_short(row_on):
    for d in range(12):
        assert len(row_on(d, pool=range(1, 26))) == 20


def test_a_short_row_is_topped_up_in_turn_not_by_the_same_favourite(row_on):
    rows = [row_on(d, pool=range(1, 45)) for d in range(8)]
    assert not any(1 in a and 1 in b for a, b in zip(rows, rows[1:]))
    assert all(len(row) == 20 for row in rows)
