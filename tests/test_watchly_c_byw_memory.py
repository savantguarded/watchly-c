import asyncio
from datetime import date, timedelta

from app.watchly_c import byw_memory, draws

DAY = date(2026, 12, 18)


class FakeClient:
    def __init__(self):
        self.hashes: dict[str, dict[str, str]] = {}

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    async def hdel(self, key, *fields):
        for f in fields:
            self.hashes.get(key, {}).pop(f, None)

    async def expire(self, key, ttl):
        return True


class FakeRedis:
    def __init__(self):
        self.client = FakeClient()

    async def get_client(self):
        return self.client


def on_day(monkeypatch, offset):
    monkeypatch.setattr(draws, "today", lambda: DAY + timedelta(days=offset))


def test_titles_rest_for_two_weeks_across_every_row(monkeypatch):
    monkeypatch.setattr(byw_memory, "redis_service", FakeRedis())
    on_day(monkeypatch, 0)
    asyncio.run(byw_memory.remember("tok", [{"type": "movie", "_tmdb_id": 7}, {"type": "series", "_tmdb_id": 9}]))

    assert asyncio.run(byw_memory.recently_shown("tok")) == {}
    on_day(monkeypatch, 1)
    assert asyncio.run(byw_memory.recently_shown("tok")) == {"movie": {7}, "series": {9}}
    on_day(monkeypatch, 14)
    assert asyncio.run(byw_memory.recently_shown("tok")) == {"movie": {7}, "series": {9}}
    on_day(monkeypatch, 15)
    assert asyncio.run(byw_memory.recently_shown("tok")) == {}


def test_old_entries_are_cleared_when_a_row_is_remembered(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(byw_memory, "redis_service", fake)
    on_day(monkeypatch, 0)
    asyncio.run(byw_memory.remember("tok", [{"type": "movie", "_tmdb_id": 7}]))
    on_day(monkeypatch, 20)
    asyncio.run(byw_memory.remember("tok", [{"type": "movie", "_tmdb_id": 8}]))

    assert set(next(iter(fake.client.hashes.values()))) == {"movie:8"}
