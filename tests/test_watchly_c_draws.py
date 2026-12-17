import asyncio
import random
from datetime import date, timedelta

from app.core.settings import get_default_settings
from app.models.profile import TasteProfile
from app.services.recommendation import creators
from app.services.recommendation.candidate_sources import CandidateFetcher
from app.services.recommendation.creators import CreatorsService
from app.watchly_c import draws

DAY = date(2026, 12, 18)


class Store:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ttl=None):
        self.values[key] = value
        return True


class FakeTMDB:
    def __init__(self):
        self.calls: list[dict] = []

    async def get_discover(self, mtype, **params):
        self.calls.append(params)
        return {"results": []}


PROFILE = TasteProfile(
    genre_scores={18: 10.0, 80: 8.0},
    keyword_scores={k: 30.0 - k for k in range(1, 26)},
    director_scores={d: 20.0 - d for d in range(1, 13)},
    director_frequency={d: 3 for d in range(1, 13)},
    cast_scores={c: 20.0 - c for c in range(100, 115)},
    cast_frequency={c: 2 for c in range(100, 115)},
)


def keywords_on(monkeypatch, day: date) -> set[str]:
    monkeypatch.setattr(draws, "today", lambda: day)
    tmdb = FakeTMDB()
    asyncio.run(CandidateFetcher(tmdb, get_default_settings()).fetch_discover_with_profile(PROFILE, "movie", "movie"))
    return {c["with_keywords"] for c in tmdb.calls if "with_keywords" in c}


def test_daily_picks_start_from_different_themes_each_day(monkeypatch):
    days = [frozenset(keywords_on(monkeypatch, DAY + timedelta(days=n))) for n in range(5)]
    assert len(set(days)) > 1
    assert keywords_on(monkeypatch, DAY) == keywords_on(monkeypatch, DAY)


def test_daily_picks_reach_past_the_top_five_keywords(monkeypatch):
    used = set()
    for n in range(10):
        for query in keywords_on(monkeypatch, DAY + timedelta(days=n)):
            used |= {int(k) for k in query.split("|")}
    assert used - {1, 2, 3, 4, 5}


def test_creators_lead_with_different_people_on_different_days(monkeypatch):
    service = CreatorsService(FakeTMDB(), get_default_settings())
    picks = set()
    for n in range(6):
        rng = random.Random(f"{DAY + timedelta(days=n)}|movie|creators")
        picks.add(tuple(d for d, _ in service._select_directors(PROFILE, rng)))
    assert len(picks) > 1
    assert all(len(p) == creators.DIRECTOR_LIMIT for p in picks)


def test_weighted_draw_favours_the_strong_without_fixing_them():
    pairs = [(n, 10.0 if n < 3 else 1.0) for n in range(20)]
    firsts = [draws.weighted_draw(pairs, 3, random.Random(n)) for n in range(200)]
    strong = sum(p[0][0] < 3 for p in firsts)
    assert 100 < strong < 200


def test_a_refresh_moves_the_draw_on_a_day_and_keeps_it_moved(monkeypatch):
    store = Store()
    monkeypatch.setattr(draws, "redis_service", store)
    monkeypatch.setattr(draws, "today", lambda: DAY)

    async def run():
        await draws.load_draw_shift("tok")
        before = draws.draw_date()
        await draws.redraw("tok")
        await draws.load_draw_shift("tok")
        return before, draws.draw_date()

    before, after = asyncio.run(run())
    assert (before, after) == (DAY, DAY + timedelta(days=1))
