from datetime import datetime, timedelta, timezone

import pytest

from app.models.history import WatchHistory, WatchHistoryItem
from app.services.profile.evidence import EvidenceCalculator
from app.services.profile.scoring import ScoringService
from app.services.stremio.library import watch_history_to_library_collection
from app.services.user_cache import user_cache
from app.watchly_c.ratings import without_disliked


def library(rating, days_ago=0):
    item = WatchHistoryItem(
        imdb_id="tt1",
        type="movie",
        name="x",
        rating=rating,
        completion=1.0,
        last_watched=datetime.now(timezone.utc) - timedelta(days=days_ago),
        source="nuvio",
    )
    return watch_history_to_library_collection(WatchHistory(items=[item], source="nuvio"))


def weight(rating, days_ago=0):
    scored = ScoringService().process_item(library(rating, days_ago).all_items()[0])
    return EvidenceCalculator.calculate_evidence_weight(scored)


@pytest.mark.parametrize("rating", [1, 2, 3, 4])
def test_a_low_rating_counts_against_a_title(rating):
    assert weight(rating) < 0


def test_every_step_up_the_scale_counts_for_more():
    weights = [weight(r) for r in range(1, 11)]
    assert weights == sorted(set(weights))


def test_an_unrated_finish_stays_positive():
    assert weight(None) > 0


def test_a_rerating_inside_one_bucket_changes_the_bucket_map():
    assert user_cache.bucket_map(library(6)) != user_cache.bucket_map(library(2))


def test_disliked_titles_are_not_used_to_find_candidates():
    assert without_disliked(library(2)).all_items() == []
    assert len(without_disliked(library(6)).all_items()) == 1
    assert len(without_disliked(library(None)).all_items()) == 1


def test_an_old_favourite_keeps_most_of_its_weight():
    assert weight(10, days_ago=400) == pytest.approx(weight(10) * 0.6)


def test_an_old_middling_title_still_fades():
    assert weight(6, days_ago=400) == pytest.approx(weight(6) * 0.1)
