import asyncio
import random

from app.models.profile import TasteProfile
from app.services.row_generator import RowGeneratorService
from app.watchly_c.context_rows import SPECS, keyword_families
from app.watchly_c.theme_titles import KEYWORD_LINES, keyword_family

# Superhero and its relatives top this profile, with plain themes below them.
NAMES = {
    1: "superhero",
    2: "superpower",
    3: "based on comic",
    4: "dark comedy",
    5: "black comedy",
    6: "heist",
    7: "revenge",
    8: "zombie",
    9: "pirate",
    10: "western",
}
PROFILE = TasteProfile(
    genre_scores={28: 9.0, 53: 8.0, 18: 7.0, 35: 6.0, 878: 5.0, 80: 4.0, 12: 3.0},
    keyword_scores={n: 20.0 - n for n in NAMES},
    country_scores={"US": 5.0},
)


def _service(monkeypatch) -> RowGeneratorService:
    async def resolve(self, ids):
        return {k: NAMES[k] for k in ids if k in NAMES}

    monkeypatch.setattr(RowGeneratorService, "_resolve_keyword_names", resolve)
    return RowGeneratorService.__new__(RowGeneratorService)


def _keyword_ids(rows) -> list[int]:
    ids = []
    for row in rows:
        for part in row.id.split(".")[2:]:
            _, _, value = part.partition(":")
            if value.startswith("k"):
                ids += [int(v) for v in value[1:].split("-") if v.isdigit()]
    return ids


def test_related_keywords_share_a_family():
    assert keyword_family("superpower") == keyword_family("Superhero") == keyword_family("based on comic")
    assert keyword_family("black comedy") == keyword_family("dark comedy")
    assert keyword_family("heist") != keyword_family("revenge")
    assert keyword_family("not on any list") == "not on any list"


def test_the_heroes_context_row_claims_the_superhero_family():
    assert keyword_family("superhero") in keyword_families(["heroes"])
    assert keyword_family("time loop") in keyword_families(["time_twists"])
    assert keyword_families(["no_such_row", "decade:1990"]) <= set()


def test_every_fixed_context_keyword_with_a_row_line_is_claimable():
    # A context row built on a keyword that also has a genre/keyword row line must name it,
    # or the two could still run side by side.
    claimed = keyword_families([s.key for s in SPECS])
    overlapping = {
        k
        for k in KEYWORD_LINES
        if any(k in look.keywords for s in SPECS for looks in s.looks.values() for look in looks)
    }
    assert {keyword_family(k) for k in overlapping} <= claimed


def test_one_superhero_row_a_day_however_many_relatives_the_profile_has(monkeypatch):
    service = _service(monkeypatch)
    for seed in range(30):
        random.seed(seed)
        taken: set[str] = set()
        movie = asyncio.run(service.generate_rows(PROFILE, "movie", llm_config=None, count=6, avoid_families=taken))
        series = asyncio.run(service.generate_rows(PROFILE, "series", llm_config=None, count=6, avoid_families=taken))
        families = [keyword_family(NAMES[k]) for k in _keyword_ids(movie + series)]
        assert len(families) == len(set(families)), families


def test_no_superhero_keyword_row_while_the_heroes_context_row_runs(monkeypatch):
    service = _service(monkeypatch)
    for seed in range(30):
        random.seed(seed)
        rows = asyncio.run(
            service.generate_rows(
                PROFILE, "movie", llm_config=None, count=6, avoid_families=keyword_families(["heroes"])
            )
        )
        assert not {1, 2, 3} & set(_keyword_ids(rows))
        assert all(r.title not in KEYWORD_LINES["superhero"] for r in rows)
