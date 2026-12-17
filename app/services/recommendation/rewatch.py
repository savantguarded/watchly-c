import asyncio
import hashlib
from datetime import date, datetime, timedelta, timezone
from typing import Any

from loguru import logger

from app.core.constants import DEFAULT_CATALOG_LIMIT
from app.core.settings import UserSettings
from app.models.library import LibraryCollection, StremioLibraryItem
from app.models.profile import TasteProfile
from app.services.profile.scorer import ProfileScorer
from app.services.profile.scoring import ScoringService
from app.services.recommendation.filtering import RecommendationFiltering
from app.services.recommendation.metadata import RecommendationMetadata
from app.services.recommendation.scoring import RecommendationScoring
from app.services.recommendation.utils import content_type_to_mtype, resolve_tmdb_id
from app.services.tmdb.service import TMDBService
from app.watchly_c.draws import draw_date
from app.watchly_c.seeds import rating_of

COOLDOWN = timedelta(days=180)
# A type with fewer cooled titles than this many days' worth also takes in newer ones,
# so there is still something to rotate through.
SHORT_COOLDOWN = timedelta(days=60)
DAYS_OF_CHOICE = 3
# Looked up beyond the row's size, to cover titles that are excluded or fail to resolve.
SPARES = 4
# A title rated below this is not one to suggest watching again.
REWATCH_RATING_FLOOR = 5.0
REACTION_BOOST = {"loved": 1.2, "liked": 1.1, "watched": 1.0}


def todays_slice(ids: list[str], size: int, day: date) -> list[str]:
    """The day's turn through the history: a fixed scrambled order, read `size` at a
    time, so every title comes round before any comes back."""
    if len(ids) <= size:
        return list(ids)
    order = sorted(ids, key=lambda i: hashlib.sha1(i.encode()).hexdigest())
    start = day.toordinal() * size % len(order)
    return [order[(start + n) % len(order)] for n in range(size)]


class RewatchService:
    """Titles the user has already watched, ranked by how well they fit the taste profile."""

    def __init__(self, tmdb_service: TMDBService, user_settings: UserSettings):
        self.tmdb_service = tmdb_service
        self.user_settings = user_settings
        self.scorer = ProfileScorer()

    async def get_rewatch_picks(
        self,
        library_items: LibraryCollection,
        content_type: str,
        profile: TasteProfile | None,
        limit: int = DEFAULT_CATALOG_LIMIT,
    ) -> list[dict[str, Any]]:
        typed = library_items.for_type(content_type)
        # Strongest reaction first, so a title in two lists keeps the better one.
        history: dict[str, tuple[StremioLibraryItem, str]] = {}
        for reaction, items in (("loved", typed.loved), ("liked", typed.liked), ("watched", typed.watched)):
            for i in items:
                rating = rating_of(i)
                if rating is None or rating >= REWATCH_RATING_FLOOR:
                    history.setdefault(i.id, (i, reaction))

        size = limit + SPARES
        now = datetime.now(timezone.utc)

        def cooled(cooldown: timedelta) -> list[str]:
            kept = []
            for item_id, (i, _) in history.items():
                last = i.state.lastWatched
                # Stremio timestamps without an offset parse naive; treat them as UTC.
                if not last or last.replace(tzinfo=last.tzinfo or timezone.utc) < now - cooldown:
                    kept.append(item_id)
            return kept

        pool = cooled(COOLDOWN)
        if len(pool) < size * DAYS_OF_CHOICE:
            pool = cooled(SHORT_COOLDOWN)
        if not pool:
            # Everything was watched recently; a row of recent titles beats a blank shelf.
            logger.info(f"All {content_type} history is inside the rewatch cooldown, ignoring it")
            pool = list(history)
        if not pool:
            return []

        scoring = ScoringService()
        sampled = [scoring.process_item(history[item_id][0]) for item_id in todays_slice(pool, size, draw_date())]

        mtype = content_type_to_mtype(content_type)
        tmdb_ids = await asyncio.gather(*(resolve_tmdb_id(s.item.id, self.tmdb_service) for s in sampled))
        fetch = self.tmdb_service.get_movie_details if mtype == "movie" else self.tmdb_service.get_tv_details
        resolved = [(s, tid) for s, tid in zip(sampled, tmdb_ids) if tid]
        details_list = await asyncio.gather(*(fetch(tid) for _, tid in resolved), return_exceptions=True)

        failed = sum(1 for d in details_list if isinstance(d, Exception))
        if failed:
            logger.warning(f"Rewatch: {failed}/{len(resolved)} {content_type} detail fetches failed, skipping them")

        excluded = set(RecommendationFiltering.get_excluded_genre_ids(self.user_settings, content_type))
        scored: list[tuple[float, dict[str, Any]]] = []
        for (sampled_item, _), details in zip(resolved, details_list):
            if isinstance(details, Exception) or not details:
                continue
            # A copy: the details dict is the alru_cache entry. Full details carry
            # `genres`, the scorer reads `genre_ids`.
            item = {**details, "genre_ids": [g["id"] for g in details.get("genres", [])]}
            if excluded.intersection(item["genre_ids"]):
                continue
            if profile:
                score = RecommendationScoring.calculate_final_score(item, profile, self.scorer, mtype)
            else:
                score = sampled_item.score
            scored.append((score * REACTION_BOOST[history[sampled_item.item.id][1]], item))

        # Spares fall off the end of the day's slice, not off the bottom of the ranking,
        # so a title that scores low still gets its turn.
        picked = sorted(scored[:limit], key=lambda x: x[0], reverse=True)

        return await RecommendationMetadata.fetch_batch(
            self.tmdb_service,
            [item for _, item in picked],
            content_type,
            user_settings=self.user_settings,
            released_only=False,
        )
