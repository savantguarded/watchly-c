from app.watchly_c.relevance import Seed, by_match, content_match

ACTION, SCIFI, CRIME, THRILLER, DRAMA, MYSTERY, COMEDY = 28, 878, 80, 53, 18, 9648, 35
KAIJU, ALIEN, MURDER = 1, 2, 3


def title(genres, keywords=(), director=None):
    return {
        "genres": [{"id": g} for g in genres],
        "keywords": {"keywords": [{"id": k} for k in keywords]},
        "credits": {"crew": [{"id": director, "job": "Director"}] if director else [], "cast": []},
    }


PACIFIC_RIM = Seed(
    genres=(ACTION, SCIFI),
    language="en",
    year=2013,
    keywords=(KAIJU, MURDER),
    every_keyword=frozenset({KAIJU, MURDER}),
    telling=(KAIJU,),
    crew=frozenset({7}),
)


def test_kill_bill_is_not_in_a_pacific_rim_row():
    assert not content_match(title([ACTION, CRIME, THRILLER], [77]), PACIFIC_RIM)[1]


def test_a_telling_keyword_ties_a_title():
    assert content_match(title([SCIFI], [KAIJU]), PACIFIC_RIM)[1]


def test_one_shared_keyword_without_the_genres_does_not_tie():
    # Pirates-style leak: a lone telling keyword on an otherwise unrelated crime thriller.
    assert not content_match(title([CRIME, DRAMA, THRILLER, MYSTERY], [KAIJU]), PACIFIC_RIM)[1]


KAIJU_ALIEN = Seed(genres=(ACTION, SCIFI), language="en", year=2013, keywords=(KAIJU, ALIEN), telling=(KAIJU, ALIEN))


def test_two_shared_telling_keywords_tie_with_the_lead_genre_alone():
    assert content_match(title([ACTION, DRAMA, CRIME, THRILLER], [KAIJU, ALIEN]), KAIJU_ALIEN)[1]


def test_two_shared_telling_keywords_without_the_genres_do_not_tie():
    # Kill Bill: Vol. 2 shared "daughter" and "sword fight" with Dead Man's Chest.
    assert not content_match(title([DRAMA, CRIME, THRILLER], [KAIJU, ALIEN]), KAIJU_ALIEN)[1]


def test_three_shared_telling_keywords_tie_with_any_genre_in_common():
    seed = Seed(genres=(ACTION, SCIFI), language="en", year=2013, keywords=(), telling=(KAIJU, ALIEN, MURDER))
    assert content_match(title([SCIFI, DRAMA, CRIME, MYSTERY], [KAIJU, ALIEN, MURDER]), seed)[1]


def test_one_shared_keyword_needs_the_lead_genre_when_overlap_is_partial():
    seed = Seed(genres=(ACTION, SCIFI, THRILLER), language="en", year=2013, keywords=(), telling=(KAIJU,))
    assert content_match(title([ACTION, THRILLER, DRAMA, CRIME], [KAIJU]), seed)[1]
    assert not content_match(title([SCIFI, THRILLER, DRAMA, CRIME], [KAIJU]), seed)[1]


def test_one_shared_keyword_and_a_minor_genre_do_not_tie():
    # 24 shared "kidnapping" and one of Pirates of the Caribbean's genres.
    assert not content_match(title([SCIFI, DRAMA], [KAIJU]), PACIFIC_RIM)[1]


def test_another_franchise_holds_at_most_two_cards():
    def film(i, collection):
        return {**title([ACTION, SCIFI], [KAIJU]), "belongs_to_collection": {"id": collection} if collection else None}

    candidates = [{"id": i, "vote_average": 7.5, "vote_count": 1000} for i in range(1, 6)]
    details = {1: film(1, 50), 2: film(2, 50), 3: film(3, 50), 4: film(4, None), 5: film(5, 60)}
    kept = [i["id"] for i in by_match(candidates, details, PACIFIC_RIM, "movie")]
    assert sorted(kept) == [1, 2, 4, 5]


def test_two_shared_genres_alone_no_longer_tie_a_title():
    assert not content_match(title([ACTION, SCIFI, THRILLER]), PACIFIC_RIM)[1]


def test_a_stock_tag_with_the_genres_needs_tmdb_to_tie_it_too():
    shared_tag = title([ACTION, SCIFI], [MURDER])

    assert not content_match(shared_tag, PACIFIC_RIM)[1]
    assert content_match(shared_tag, PACIFIC_RIM, signal=0.8)[1]


def test_the_same_director_ties_a_title():
    assert content_match(title([DRAMA], director=7), PACIFIC_RIM)[1]


def test_rashomon_is_not_in_an_alien_row():
    alien = Seed(genres=(SCIFI, THRILLER), language="en", year=1979, keywords=(ALIEN,), telling=(ALIEN,))
    assert not content_match(title([CRIME, DRAMA, MYSTERY], [5]), alien)[1]


def test_more_in_common_scores_higher():
    loose = content_match(title([SCIFI], [KAIJU]), PACIFIC_RIM)[0]
    close = content_match(title([ACTION, SCIFI], [KAIJU, MURDER], director=7), PACIFIC_RIM)[0]
    assert close > loose


def test_a_seed_with_no_telling_keyword_leans_on_tmdb_and_the_genres():
    sparse = Seed(genres=(DRAMA, CRIME), language="en", year=2008, keywords=())

    assert content_match(title([DRAMA, CRIME]), sparse, signal=0.8)[1]
    assert not content_match(title([DRAMA, CRIME]), sparse, signal=0.3)[1]
