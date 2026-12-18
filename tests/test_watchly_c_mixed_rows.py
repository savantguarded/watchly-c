import asyncio

import pytest

from app.core.settings import CatalogConfig, get_default_settings
from app.models.library import LibraryCollection, StremioLibraryItem
from app.services.catalog_definitions import DynamicCatalogService
from app.services.recommendation.catalog_service import catalog_service
from app.watchly_c import mixed_rows
from app.watchly_c.mixed_rows import MIXED_ITEM_PREFIX, interleave, mixed_item_rows, mixed_recommendations


def lib_item(item_id: str, mtype: str, loved: bool = False, mtime: str = "2026-10-01T00:00:00Z") -> StremioLibraryItem:
    return StremioLibraryItem(
        _id=item_id, type=mtype, name=f"Title {item_id}", temp=False, removed=False, _is_loved=loved, _mtime=mtime
    )


LIBRARY = LibraryCollection(
    loved=[lib_item("tt1", "movie", True), lib_item("tt2", "series", True)],
    watched=[lib_item("tt3", "movie"), lib_item("tt4", "series"), lib_item("tt5", "movie"), lib_item("tt6", "series")],
    source="nuvio",
)


def rows_for(config: CatalogConfig, library: LibraryCollection = LIBRARY) -> list[dict]:
    service = DynamicCatalogService()
    return asyncio.run(
        mixed_item_rows(library, config, None, service.build_catalog_entry, service._parse_item_last_watched)
    )


def test_rows_are_counted_in_total_not_per_type():
    rows = rows_for(CatalogConfig(id="watchly.item", rows=4))

    assert len(rows) == 4
    assert len({r["id"] for r in rows}) == 4
    assert all(r["id"].startswith(MIXED_ITEM_PREFIX) for r in rows)


def slotted_rows(config: CatalogConfig, library: LibraryCollection = LIBRARY) -> tuple[list[dict], dict]:
    service = DynamicCatalogService()
    slots: dict[str, dict[str, str]] = {}
    rows = asyncio.run(
        mixed_item_rows(library, config, None, service.build_catalog_entry, service._parse_item_last_watched, slots)
    )
    return rows, slots


def test_rows_are_numbered_slots_under_one_type_so_their_ids_never_move():
    rows, slots = slotted_rows(CatalogConfig(id="watchly.item", rows=4))

    assert [r["id"] for r in rows] == [f"{MIXED_ITEM_PREFIX}{n}" for n in range(1, 5)]
    assert {r["type"] for r in rows} == {"movie"}
    assert set(slots) == {"movie"}


def test_each_slot_maps_to_its_seed_and_type_and_is_labelled_from_it():
    types = {i.id: i.type for i in LIBRARY.all_items()}
    rows, slots = slotted_rows(CatalogConfig(id="watchly.item", rows=4))
    for row in rows:
        slot = row["id"].removeprefix(MIXED_ITEM_PREFIX)
        seed_type, seed = slots["movie"][f"item.mix.{slot}"].split(".", 1)
        assert seed_type == types[seed]
        expected = "Because you loved" if seed in {"tt1", "tt2"} else "Because you watched"
        assert row["name"] == f"{expected} Title {seed}"


def test_series_only_declares_the_slots_under_series():
    rows, slots = slotted_rows(CatalogConfig(id="watchly.item", rows=4, enabled_movie=False))

    assert rows and {r["type"] for r in rows} == {"series"}
    assert set(slots) == {"series"}


def test_resolved_ids_parse_to_seed_type_and_id_and_legacy_ids_keep_the_request_type():
    assert mixed_rows.parse_mixed_id(f"{MIXED_ITEM_PREFIX}series.tt2", "movie") == ("series", "tt2")
    assert mixed_rows.parse_mixed_id(f"{MIXED_ITEM_PREFIX}tt2", "series") == ("series", "tt2")


def test_a_disabled_type_gives_no_seeds():
    rows, slots = slotted_rows(CatalogConfig(id="watchly.item", rows=4, enabled_series=False))

    assert rows and all(d.startswith("movie.") for d in slots["movie"].values())


def test_a_disabled_catalog_gives_no_rows():
    assert rows_for(CatalogConfig(id="watchly.item", rows=4, enabled=False)) == []


def test_the_upstream_seed_pool_still_works_with_weighting_off(monkeypatch):
    monkeypatch.setattr(mixed_rows.settings, "WEIGHTED_ITEM_SEEDS", False)

    rows = rows_for(CatalogConfig(id="watchly.item", rows=4))

    assert len(rows) == 4


def meta(item_id: str, mtype: str) -> dict:
    return {"id": item_id, "type": mtype}


def test_every_third_card_is_the_other_type():
    same = [meta(f"m{n}", "movie") for n in range(10)]
    cross = [meta(f"s{n}", "series") for n in range(10)]

    out = interleave(same, cross, 9)

    assert [m["type"] for m in out] == ["movie", "movie", "series"] * 3


def test_a_short_side_is_topped_up_from_the_other():
    out = interleave([meta("m0", "movie")], [meta(f"s{n}", "series") for n in range(5)], 4)

    assert [m["id"] for m in out] == ["m0", "s0", "s1", "s2"]


class FakeItemService:
    def __init__(self, user_settings, tmdb_service, same):
        self.user_settings = user_settings
        self.tmdb_service = tmdb_service
        self.same = same
        self.calls = []

    async def get_recommendations_for_item(
        self, item_id, content_type, watched_tmdb, watched_imdb, limit, seed_rating=None, profile=None
    ):
        self.calls.append((item_id, content_type))
        return self.same


def discovered(tmdb_id: int) -> dict:
    return {"id": tmdb_id, "vote_average": 7.5, "vote_count": 900, "first_air_date": "2020-01-01", "genre_ids": []}


class FakeTMDB:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.discovers = []

    async def find_by_imdb_id(self, imdb_id):
        return 550, "movie"

    async def get_movie_details(self, tmdb_id):
        if self.fail:
            raise RuntimeError("tmdb down")
        return {
            "genres": [{"id": 28}, {"id": 18}, {"id": 27}],
            "keywords": {"keywords": [{"id": 9, "name": "giant monster"}, {"id": 10, "name": "military"}]},
        }

    async def get_tv_details(self, tmdb_id):
        # 2 shares both telling keywords, 5 only a stock tag.
        keywords = {2: [9, 10], 5: [77]}.get(tmdb_id, [9])
        return {"id": tmdb_id, "genres": [], "keywords": {"results": [{"id": k} for k in keywords]}}

    async def get_discover(self, media_type, with_genres=None, sort_by="popularity.desc", page=1, **kwargs):
        self.discovers.append((media_type, with_genres, kwargs.get("with_keywords")))
        return {"results": [discovered(1), discovered(2), discovered(3), discovered(5)]}


async def fake_fetch_batch(tmdb_service, items, media_type, user_settings=None):
    return [
        {
            "id": f"tt{9000 + i['id']}",
            "type": "series" if media_type == "series" else "movie",
            "genre_ids": i.get("genre_ids", []),
            "keywords": {"results": [{"id": 9}]},
        }
        for i in items
    ]


@pytest.fixture
def patched(monkeypatch):
    monkeypatch.setattr(mixed_rows.RecommendationMetadata, "fetch_batch", fake_fetch_batch)
    # These check how cross-type cards are found; whether a keyword match alone may tie
    # one is test_a_keyword_match_alone_brings_no_cross_type_cards.
    monkeypatch.setattr(mixed_rows.settings, "TWO_LINK_TIE", False)

    async def no_watched(library, content_type, user_settings):
        return set()

    monkeypatch.setattr(mixed_rows, "watched_tmdb_ids", no_watched)


def run_mixed(user_settings, tmdb, library=LIBRARY, limit=9):
    same = [meta(f"tt{100 + n}", "movie") for n in range(10)]
    service = FakeItemService(user_settings, tmdb, same)
    out = asyncio.run(mixed_recommendations(service, f"{MIXED_ITEM_PREFIX}tt1", "movie", set(), set(), library, limit))
    return out, service


def test_cross_type_picks_come_from_the_seeds_keywords_and_mapped_genres(patched):
    tmdb = FakeTMDB()
    out, service = run_mixed(get_default_settings(), tmdb)

    assert service.calls == [("tt1", "movie")]
    # The telling keywords, together, apart, and within Action mapped to Action & Adventure.
    assert ("series", None, "9|10") in tmdb.discovers
    assert ("series", None, "9,10") in tmdb.discovers
    assert ("series", "10759", "9") in tmdb.discovers
    assert all(keywords for _, _, keywords in tmdb.discovers)
    series = [m["id"] for m in out if m["type"] == "series"]
    # The closest match leads, and a title tied by nothing telling never shows.
    assert series[0] == "tt9002"
    assert "tt9005" not in series
    assert [m["type"] for m in out] == ["movie", "movie", "series"] * 3


def test_watched_titles_of_the_other_type_are_left_out(patched):
    library = LibraryCollection(watched=[lib_item("tt9003", "series")], source="nuvio")
    out, _ = run_mixed(get_default_settings(), FakeTMDB(), library=library)

    assert "tt9003" not in {m["id"] for m in out}


def test_no_cross_picks_when_the_other_type_is_switched_off(patched):
    user_settings = get_default_settings()
    next(c for c in user_settings.catalogs if c.id == "watchly.item").enabled_series = False
    tmdb = FakeTMDB()

    out, _ = run_mixed(user_settings, tmdb)

    assert tmdb.discovers == []
    assert all(m["type"] == "movie" for m in out)


def test_a_cross_type_failure_still_serves_the_same_type_row(patched):
    out, _ = run_mixed(get_default_settings(), FakeTMDB(fail=True))

    assert len(out) == 9 and all(m["type"] == "movie" for m in out)


def test_mixed_ids_pass_validation_and_slot_resolution():
    catalog_id = f"{MIXED_ITEM_PREFIX}tt0468569"
    catalog_service._validate_inputs("tok", "series", catalog_id)

    assert asyncio.run(catalog_service._resolve_slot("tok", "series", catalog_id)) == catalog_id


def test_watched_titles_of_the_other_type_are_dropped_before_the_cut(patched, monkeypatch):
    async def watched(library, content_type, user_settings):
        return {3} if content_type == "series" else set()

    monkeypatch.setattr(mixed_rows, "watched_tmdb_ids", watched)
    out, _ = run_mixed(get_default_settings(), FakeTMDB())

    assert {m["id"] for m in out if m["type"] == "series"} == {"tt9001", "tt9002"}


def test_a_short_seed_pool_still_declares_every_slot_and_maps_only_the_filled_ones():
    short = LibraryCollection(
        loved=[lib_item("tt1", "movie", True)], watched=[lib_item("tt3", "movie")], source="nuvio"
    )
    rows, slots = slotted_rows(CatalogConfig(id="watchly.item", rows=4), short)

    assert [r["id"] for r in rows] == [f"{MIXED_ITEM_PREFIX}{n}" for n in range(1, 5)]
    assert set(slots["movie"]) == {"item.mix.1", "item.mix.2"}


class WarShipTMDB(FakeTMDB):
    """A war thriller (Crimson Tide's shape) whose keyword search also turns up a vampire drama."""

    async def get_movie_details(self, tmdb_id):
        return {
            "genres": [{"id": 28}, {"id": 80}, {"id": 18}, {"id": 10752}],
            "original_language": "en",
            "keywords": {"keywords": [{"id": 9, "name": "submarine"}]},
        }

    async def get_discover(self, media_type, with_genres=None, sort_by="popularity.desc", page=1, **kwargs):
        def show(tmdb_id, genres, lang="en"):
            return {**discovered(tmdb_id), "genre_ids": genres, "original_language": lang}

        if kwargs.get("with_keywords"):
            return {"results": [show(1, [18, 10765]), show(2, [10759, 80]), show(3, [10759, 80], "ko")]}
        return {"results": []}


def test_a_seed_with_no_telling_keyword_gets_no_cross_type_cards(patched):
    class StockTagsOnly(FakeTMDB):
        async def get_movie_details(self, tmdb_id):
            return {"genres": [{"id": 28}], "keywords": {"keywords": [{"id": 77, "name": "murder"}]}}

    tmdb = StockTagsOnly()
    out, _ = run_mixed(get_default_settings(), tmdb)

    assert tmdb.discovers == []
    assert all(m["type"] == "movie" for m in out)


def test_cross_type_picks_must_share_one_of_the_seeds_leading_genres_and_its_language(patched):
    out, _ = run_mixed(get_default_settings(), WarShipTMDB())

    series = {m["id"] for m in out if m["type"] == "series"}
    assert "tt9002" in series
    assert not series & {"tt9001", "tt9003"}


class FranchiseTMDB:
    # tt1 and tt3 are films of one franchise; tt5 stands alone.
    collections = {1: 50, 3: 50, 5: None}

    async def find_by_imdb_id(self, imdb_id):
        return int(imdb_id.removeprefix("tt")), "movie"

    async def get_movie_details(self, tmdb_id):
        franchise = self.collections[tmdb_id]
        return {"id": tmdb_id, "belongs_to_collection": {"id": franchise} if franchise else None}


def seed_check(monkeypatch, row_lengths, recent=None):
    monkeypatch.setattr(mixed_rows, "get_tmdb_service", lambda **_: FranchiseTMDB())
    monkeypatch.setattr(mixed_rows.settings, "WATCHED_TMDB_IDS", False)

    async def shown(token):
        return recent or {}

    async def no_profile(token, content_type):
        return None

    async def row(service, catalog_id, seed_type, watched_tmdb, watched_imdb, library, limit, claimed, profile):
        titles = range(row_lengths[catalog_id.rsplit(".", 1)[-1]])
        return [{} for n in titles if n not in (claimed or {}).get("movie", set())]

    monkeypatch.setattr(mixed_rows, "recently_shown", shown)
    monkeypatch.setattr(mixed_rows.user_cache, "get_profile", no_profile)
    monkeypatch.setattr(mixed_rows, "mixed_recommendations", row)
    return mixed_rows.seed_row_check(get_default_settings(), LIBRARY, "tok")


def test_a_seed_whose_row_would_repeat_recent_rows_gives_way(monkeypatch):
    holds = seed_check(monkeypatch, {"tt1": 20}, recent={"movie": set(range(15))})
    assert asyncio.run(holds(lib_item("tt1", "movie"))) is False


def test_a_second_seed_from_the_same_franchise_is_passed_over(monkeypatch):
    holds = seed_check(monkeypatch, {"tt1": 20, "tt3": 20, "tt5": 20})

    async def together():
        return await asyncio.gather(*(holds(lib_item(s, "movie")) for s in ("tt1", "tt3", "tt5")))

    assert asyncio.run(together()) == [True, False, True]


def test_a_franchise_whose_seed_came_up_short_is_free_again(monkeypatch):
    holds = seed_check(monkeypatch, {"tt1": 3, "tt3": 20})

    async def in_turn():
        return [await holds(lib_item("tt1", "movie")), await holds(lib_item("tt3", "movie"))]

    assert asyncio.run(in_turn()) == [False, True]


def test_a_keyword_match_alone_brings_no_cross_type_cards(patched, monkeypatch):
    monkeypatch.setattr(mixed_rows.settings, "TWO_LINK_TIE", True)
    out, _ = run_mixed(get_default_settings(), FakeTMDB())
    assert out and all(m["type"] == "movie" for m in out)
