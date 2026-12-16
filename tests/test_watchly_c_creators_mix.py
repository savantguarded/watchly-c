import asyncio

from app.core.config import settings
from app.core.settings import get_default_settings
from app.models.profile import TasteProfile
from app.services.recommendation.creators import CreatorsService


def title(tmdb_id, language, votes):
    return {
        "id": tmdb_id,
        "title": f"T{tmdb_id}",
        "vote_average": 8.4 if language == "ko" else 7.9,
        "vote_count": votes,
        "genre_ids": [18],
        "original_language": language,
        "release_date": "2015-01-01",
    }


KOREAN = [title(n, "ko", 8000) for n in range(1, 41)]
ENGLISH = [title(n, "en", 900 if n % 3 == 0 else 8000) for n in range(101, 141)]


class FakeTMDB:
    async def get_discover(self, mtype, **params):
        if params.get("with_original_language") == "en":
            return {"results": ENGLISH}
        return {"results": KOREAN + ENGLISH[:5]}

    async def get_movie_details(self, tmdb_id):
        item = next(i for i in KOREAN + ENGLISH if i["id"] == tmdb_id)
        return {**item, "genres": [{"id": 18, "name": "Drama"}], "external_ids": {"imdb_id": f"tt{tmdb_id}"}}

    async def get_images_for_title(self, *args, **kwargs):
        return {}


def test_creators_row_holds_foreign_language_to_one_in_seven(monkeypatch):
    monkeypatch.setattr(settings, "DIGITAL_RELEASE_ONLY", False)
    profile = TasteProfile(genre_scores={18: 10.0}, director_scores={1: 5.0}, director_frequency={1: 4})
    service = CreatorsService(FakeTMDB(), get_default_settings())

    row = asyncio.run(service.get_recommendations_from_creators(profile, "movie", set(), set()))

    languages = [m["original_language"] for m in row[:12]]
    assert len(languages) == 12
    assert languages.count("ko") <= 1
