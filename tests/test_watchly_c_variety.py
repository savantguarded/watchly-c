import asyncio
import random
from collections import Counter
from datetime import date, timedelta

from app.models.profile import TasteProfile
from app.services.row_generator import RowGeneratorService
from app.watchly_c.context_rows import SPECS, Today, choose_specs, keyword_families, spec_clusters
from app.watchly_c.theme_titles import KEYWORD_LINES, cluster_marker, keyword_clusters, keyword_family

CRIME = cluster_marker("crime")
HEROES = cluster_marker("heroes")
DAY = date(2026, 11, 30)


def _service(monkeypatch, names: dict[int, str]) -> RowGeneratorService:
    async def resolve(self, ids):
        return {k: names[k] for k in ids if k in names}

    monkeypatch.setattr(RowGeneratorService, "_resolve_keyword_names", resolve)
    return RowGeneratorService.__new__(RowGeneratorService)


def _keywords(rows) -> list[int]:
    ids = []
    for row in rows:
        for part in row.id.split(".")[2:]:
            _, _, value = part.partition(":")
            if value.startswith("k"):
                ids += [int(v) for v in value[1:].split("-") if v.isdigit()]
    return ids


def _genres(rows) -> list[int]:
    ids = []
    for row in rows:
        for part in row.id.split(".")[2:]:
            _, _, value = part.partition(":")
            if value.startswith("g"):
                ids += [int(v) for v in value[1:].split("-") if v.isdigit()]
    return ids


# A profile that lives on crime and superheroes, the way Charles's does.
CRIME_NAMES = {
    1: "murder",
    2: "detective",
    3: "serial killer",
    4: "heist",
    5: "superhero",
    6: "gangster",
    7: "spy",
    8: "revenge",
    9: "time travel",
    10: "zombie",
    11: "road trip",
    12: "pirate",
}
CRIME_PROFILE = TasteProfile(
    genre_scores={80: 9.0, 9648: 8.5, 53: 8.0, 28: 7.0, 18: 6.0, 35: 5.0, 878: 4.0, 12: 3.0},
    keyword_scores={n: 20.0 - n for n in CRIME_NAMES},
    country_scores={"US": 5.0},
)


def _crime_rows(row, names):
    return any(n in (80, 9648) for n in _genres([row])) or any(
        CRIME in keyword_clusters(names[k]) for k in _keywords([row])
    )


def test_one_crime_row_at_most_however_crime_heavy_the_profile(monkeypatch):
    service = _service(monkeypatch, CRIME_NAMES)
    for seed in range(40):
        random.seed(seed)
        taken: set[str] = set()
        movie = asyncio.run(service.generate_rows(CRIME_PROFILE, "movie", None, 4, avoid_families=taken))
        series = asyncio.run(service.generate_rows(CRIME_PROFILE, "series", None, 4, avoid_families=taken))
        rows = movie + series
        assert sum(_crime_rows(r, CRIME_NAMES) for r in rows) <= 1, [r.title for r in rows]
        assert sum(5 in _keywords([r]) for r in rows) <= 1


def test_a_crime_context_row_keeps_crime_off_the_keyword_rows(monkeypatch):
    service = _service(monkeypatch, CRIME_NAMES)
    for seed in range(40):
        random.seed(seed)
        taken = keyword_families(["crime"])
        rows = asyncio.run(service.generate_rows(CRIME_PROFILE, "movie", None, 4, avoid_families=taken))
        assert rows
        assert not any(_crime_rows(r, CRIME_NAMES) for r in rows), [r.title for r in rows]


def test_the_crime_cap_still_fills_every_row(monkeypatch):
    service = _service(monkeypatch, CRIME_NAMES)
    for seed in range(20):
        random.seed(seed)
        rows = asyncio.run(service.generate_rows(CRIME_PROFILE, "movie", None, 3, avoid_families=set()))
        assert len(rows) == 3


def test_contextual_rows_take_one_crime_and_one_heroes_row_a_day():
    shown: dict[str, str] = {}
    for n in range(60):
        today_ = Today(DAY + timedelta(days=n), False, True)
        picks = choose_specs(["movie", "series"], today_, shown, random.Random(n), 6)
        for spec in picks:
            shown[spec.key] = today_.day.isoformat()
        clusters = Counter(c for s in picks for c in spec_clusters(s))
        assert clusters[CRIME] <= 1 and clusters[HEROES] <= 1, [s.key for s in picks]


def test_crime_rows_are_tagged_as_crime():
    by_key = {s.key: s for s in SPECS}
    for key in ("crime", "heists", "whodunits", "spy_games", "noir_nights", "true_crime"):
        assert CRIME in spec_clusters(by_key[key]), key
    assert HEROES in spec_clusters(by_key["heroes"])
    assert not spec_clusters(by_key["folk_horror"])
    assert keyword_clusters("buddy comedy") == set()


# Every keyword with a row line outside the two clusters, ranked in that order.
QUIET = [k for k in KEYWORD_LINES if not keyword_clusters(k)]
DEEP_NAMES = dict(enumerate(dict.fromkeys(QUIET[:120]), start=1))
DEEP_PROFILE = TasteProfile(
    genre_scores={28: 9.0, 53: 8.0, 18: 7.0, 35: 6.0, 878: 5.0, 12: 3.0, 14: 2.0, 27: 1.0},
    keyword_scores={n: 500.0 - n for n in DEEP_NAMES},
    country_scores={"US": 5.0},
)


def test_the_explore_row_comes_from_below_the_usual_pool(monkeypatch):
    service = _service(monkeypatch, DEEP_NAMES)
    deep_days = 0
    for n in range(14):
        monkeypatch.setattr("app.services.row_generator.draw_date", lambda n=n: DAY + timedelta(days=n))
        random.seed(n)
        rows = asyncio.run(service.generate_rows(DEEP_PROFILE, "movie", None, 4, avoid_families=set(), explore=True))
        assert len(rows) == 4
        last = _keywords(rows[-1:])
        deep_days += bool(last) and last[0] > 30
    assert deep_days == 14


def test_the_explore_row_moves_on_each_day(monkeypatch):
    service = _service(monkeypatch, DEEP_NAMES)
    picks = []
    for n in range(7):
        monkeypatch.setattr("app.services.row_generator.draw_date", lambda n=n: DAY + timedelta(days=n))
        rows = asyncio.run(service.generate_rows(DEEP_PROFILE, "movie", None, 4, avoid_families=set(), explore=True))
        picks.append(keyword_family(DEEP_NAMES[_keywords(rows[-1:])[0]]))
    assert len(set(picks)) == 7


def test_no_explore_row_unless_asked(monkeypatch):
    service = _service(monkeypatch, DEEP_NAMES)
    rows = asyncio.run(service.generate_rows(DEEP_PROFILE, "movie", None, 4, avoid_families=set()))
    assert all(k <= 30 for k in _keywords(rows))
