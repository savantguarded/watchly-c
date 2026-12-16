import asyncio

from app.core.config import settings
from app.core.settings import get_default_settings
from app.models.profile import TasteProfile
from app.services.profile.scorer import ProfileScorer
from app.services.profile.scoring import ScoringService
from app.services.recommendation.candidate_sources import CandidateFetcher
from app.watchly_c.top_picks import FLOOR, arrange, cap_foreign, rank, rank_in_full


class FitScorer:
    def __init__(self, fits: dict[int, float]):
        self.fits = fits

    def score_item(self, item, profile):
        return self.fits[item["id"]]


def title(tmdb_id, avg, votes=2000, popularity=50):
    return {"id": tmdb_id, "vote_average": avg, "vote_count": votes, "popularity": popularity}


def test_titles_under_the_floor_are_dropped_however_well_they_fit():
    items = [title(1, 6.0), title(2, 8.0), title(3, 9.0, votes=40)]
    scorer = FitScorer({1: 1.0, 2: 0.5, 3: 1.0})
    assert [i["id"] for _, i in rank(items, None, scorer, "movie")] == [2]
    assert FLOOR > 6.5


def test_a_better_rated_title_beats_a_slightly_closer_one():
    items = [title(1, 6.9), title(2, 8.2)]
    scorer = FitScorer({1: 0.80, 2: 0.70})
    assert [i["id"] for _, i in rank(items, None, scorer, "movie")] == [2, 1]


def test_popularity_earns_nothing():
    items = [title(1, 7.6, popularity=900), title(2, 7.6, popularity=20)]
    scorer = FitScorer({1: 0.6, 2: 0.6})
    scores = [s for s, _ in rank(items, None, scorer, "movie")]
    assert scores[0] == scores[1]


class RecordingTMDB:
    def __init__(self):
        self.sorts = []

    def get_discover(self, mtype, **params):
        self.sorts.append(params["sort_by"])


def test_top_picks_discover_sorts_by_rating_when_on_and_popularity_when_off():
    user = get_default_settings()
    user.popularity = "balanced"
    try:
        for on, expected in ((True, "vote_average.desc"), (False, "popularity.desc")):
            settings.QUALITY_TOP_PICKS = on
            tmdb = RecordingTMDB()
            CandidateFetcher(tmdb, user, ScoringService())._add_discover_task([], "movie", None)
            assert tmdb.sorts == [expected]
    finally:
        settings.QUALITY_TOP_PICKS = True


def scored(n, votes=20000, language="en", genre=18, start=0, score=1.0):
    return [
        (
            score - k / 1000,
            {"id": start + k, "vote_average": 7.8, "vote_count": votes, "original_language": language, "genre_ids": [genre]},
        )
        for k in range(n)
    ]


DRAMA = TasteProfile(genre_scores={18: 10.0})


def test_every_other_pick_is_a_gem():
    out = arrange(scored(12, votes=8000) + scored(8, votes=900, start=100, score=0.5), DRAMA, "movie")
    first = [item["id"] >= 100 for _, item in out[:12]]
    assert first == [False, True] * 6


def test_foreign_language_is_held_to_one_in_seven_even_when_it_scores_best():
    out = arrange(scored(30, score=0.5) + scored(30, language="ko", start=100), DRAMA, "movie")
    languages = [item["original_language"] for _, item in out]
    for length in range(1, 31):
        assert languages[:length].count("ko") <= length // 7


def test_foreign_language_outside_the_strong_genres_is_left_out():
    out = arrange(scored(20) + scored(5, language="ja", genre=10749, start=100), DRAMA, "movie")
    assert {item["original_language"] for _, item in out} == {"en"}


class DetailsTMDB:
    async def get_movie_details(self, tmdb_id):
        return {
            "id": tmdb_id,
            "original_language": "en",
            "genres": [{"id": 18}],
            "keywords": {"keywords": [{"id": 555 if tmdb_id == 2 else 999}]},
            "credits": {},
        }


def test_keywords_decide_between_titles_that_look_alike_in_a_list_result():
    profile = TasteProfile(genre_scores={18: 10.0}, keyword_scores={555: 10.0})
    items = [{**title(n, 7.8, votes=20000), "genre_ids": [18]} for n in (1, 2)]
    out = asyncio.run(rank_in_full(DetailsTMDB(), items, profile, ProfileScorer(), "movie"))
    assert [item["id"] for _, item in out] == [2, 1]


def test_a_new_release_is_not_a_hidden_gem():
    from app.watchly_c.top_picks import is_gem, today

    old = {"vote_average": 8.0, "vote_count": 900, "release_date": "2015-01-01"}
    new = {**old, "release_date": today().isoformat()}
    assert is_gem(old, "movie") and not is_gem(new, "movie")


def test_famous_titles_get_at_most_one_place_in_four():
    out = arrange(scored(20, votes=50000) + scored(20, votes=8000, start=100, score=0.5), DRAMA, "movie")
    famous = [item["vote_count"] > 15000 for _, item in out[:16]]
    for length in range(1, 17):
        assert sum(famous[:length]) * 4 <= length + 3


def test_the_final_row_holds_foreign_language_to_one_in_seven():
    row = [{"id": n, "original_language": "en" if n % 3 else "tr"} for n in range(30)]
    languages = [m["original_language"] for m in cap_foreign(row)]
    for length in range(1, len(languages) + 1):
        assert languages[:length].count("tr") * 7 <= length


class SettledTMDB(DetailsTMDB):
    async def get_movie_details(self, tmdb_id):
        return {**await super().get_movie_details(tmdb_id), "vote_average": 5.7, "vote_count": 400}


def test_a_title_is_judged_on_its_full_rating_not_the_list_one():
    items = [{**title(1, 8.1, votes=400), "genre_ids": [18]}]
    assert asyncio.run(rank_in_full(SettledTMDB(), items, DRAMA, ProfileScorer(), "movie")) == []
