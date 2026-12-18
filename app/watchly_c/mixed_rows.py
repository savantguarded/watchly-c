import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from loguru import logger

from app.core.config import settings
from app.core.constants import DEFAULT_CATALOG_LIMIT, DISCOVER_ONLY_EXTRA
from app.core.settings import CatalogConfig, UserSettings, resolve_tmdb_api_key
from app.models.library import LibraryCollection, StremioLibraryItem
from app.models.profile import TasteProfile
from app.services.recommendation.filtering import (
    RecommendationFiltering,
    apply_discover_filters,
    filter_by_genres,
    filter_items_by_settings,
    filter_watched_by_imdb,
)
from app.services.recommendation.item_based import ItemBasedService
from app.services.recommendation.metadata import RecommendationMetadata
from app.services.recommendation.utils import content_type_to_mtype, resolve_tmdb_id
from app.services.tmdb.genre import movie_genres, series_genres
from app.services.tmdb.service import TMDBService, get_tmdb_service
from app.services.user_cache import user_cache
from app.watchly_c.byw_memory import recently_shown
from app.watchly_c.relevance import (
    RankedItemService,
    Seed,
    by_match,
    clears_floor,
    collection_of,
    details_for,
    has_off_topic,
    language_ok,
    quality,
    rating_floor,
)
from app.watchly_c.row_slots import fill_slots
from app.watchly_c.seeds import choose_seeds, rating_of
from app.watchly_c.watched_tmdb import watched_tmdb_ids

# Mixed rows are served as stable slots (`watchly.item.mix.1`..`.4`), all declared under
# one type, so a client that orders its home screen by catalog id (Nuvio does) keeps each
# row where the user put it. The slot map holds what a slot points at today, as
# `<seed type>.<seed id>`. Ids that carry a seed directly (`watchly.item.mix.tt123`) are
# from manifests installed before this and still resolve.
MIXED_ITEM_PREFIX = "watchly.item.mix."
OTHER_TYPE = {"movie": "series", "series": "movie"}
# Every third card in a row comes from the other type.
CROSS_EVERY = 3
CROSS_KEYWORDS = 6
# A checked seed's row must clear the hidden-row bar by this much: other rows claim some
# of its titles once it is served.
CLAIM_MARGIN = 2

_SHARED_GENRES = {gid: [gid] for gid in movie_genres.keys() & series_genres.keys()}
# TMDB splits genres differently per type; these are the ones with a clear partner.
MOVIE_TO_SERIES_GENRES: dict[int, list[int]] = {
    **_SHARED_GENRES,
    28: [10759],
    12: [10759],
    14: [10765],
    878: [10765],
    10752: [10768],
}
SERIES_TO_MOVIE_GENRES: dict[int, list[int]] = {
    **_SHARED_GENRES,
    10759: [28, 12],
    10765: [878, 14],
    10768: [10752],
    10762: [10751],
}


def _item_config(user_settings: UserSettings) -> CatalogConfig | None:
    return next((c for c in user_settings.catalogs if c.id == "watchly.item"), None)


def seed_row_check(
    user_settings: UserSettings, library: LibraryCollection, token: str
) -> Callable[[StremioLibraryItem], Awaitable[bool]]:
    """Whether a seed's row would hold enough titles to be shown, built the way the
    catalog request builds it, and its film isn't from a franchise another of the day's
    seeds already stands for (Dead Man's Chest and At World's End made two near-identical
    rows). Its TMDB pages are cached, so the real build that follows on the same instance
    is mostly free.

    With BYW_MEMORY the check leaves out what the rows showed lately, as the build will:
    a seed whose row would mostly repeat a recent seed's comes up short and gives way."""
    tmdb_service = get_tmdb_service(language=user_settings.language, api_key=resolve_tmdb_api_key(user_settings))
    service = (RankedItemService if settings.RELEVANCE_RANKING else ItemBasedService)(tmdb_service, user_settings)
    watched_imdb = library.all_imdb_ids()
    watched: dict[str, asyncio.Task] = {}
    franchises: set[int] = set()
    resting: list[asyncio.Task] = []
    profiles: dict[str, asyncio.Task] = {}

    async def holds(seed: StremioLibraryItem) -> bool:
        franchise = None
        if seed.type == "movie":
            tmdb_id = await resolve_tmdb_id(seed.id, tmdb_service)
            franchise = collection_of(await tmdb_service.get_movie_details(tmdb_id)) if tmdb_id else None
        if franchise in franchises:
            logger.info(f"Seed {seed.id} passed over: another seed is from its franchise")
            return False
        # Claimed before the build awaits, so a seed checked alongside this one sees it.
        if franchise is not None:
            franchises.add(franchise)
        if settings.WATCHED_TMDB_IDS and seed.type not in watched:
            watched[seed.type] = asyncio.ensure_future(watched_tmdb_ids(library, seed.type, user_settings))
        watched_tmdb = await watched[seed.type] if seed.type in watched else set()
        if settings.BYW_MEMORY and not resting:
            resting.append(asyncio.ensure_future(recently_shown(token)))
        if settings.BYW_TASTE and seed.type not in profiles:
            profiles[seed.type] = asyncio.ensure_future(user_cache.get_profile(token, seed.type))
        row = await mixed_recommendations(
            service,
            f"{MIXED_ITEM_PREFIX}{seed.type}.{seed.id}",
            seed.type,
            watched_tmdb,
            watched_imdb,
            library,
            DEFAULT_CATALOG_LIMIT,
            await resting[0] if resting else None,
            await profiles[seed.type] if seed.type in profiles else None,
        )
        enough = len(row) >= settings.MIN_ROW_TITLES + CLAIM_MARGIN
        if not enough:
            logger.info(f"Seed {seed.id} passed over: its row holds {len(row)} titles")
            franchises.discard(franchise)
        return enough

    return holds


async def mixed_item_rows(
    library: LibraryCollection,
    item_config: CatalogConfig | None,
    token: str | None,
    build_entry: Callable[..., dict[str, Any]],
    last_watched: Callable[[StremioLibraryItem], datetime],
    row_slots: dict[str, dict[str, str]] | None = None,
    holds: Callable[[StremioLibraryItem], Awaitable[bool]] | None = None,
) -> list[dict[str, Any]]:
    """`item_config.rows` "Because you watched/loved" rows in all, from seeds of either
    type. Every row is declared under the same type and a numbered slot, so its id never
    changes when the seed does; its cards mix movies and series either way."""
    if not item_config or not item_config.enabled:
        return []
    types = {t for t, on in (("movie", item_config.enabled_movie), ("series", item_config.enabled_series)) if on}
    pool = [i for i in library.loved + library.liked + library.watched if i.type in types]

    if settings.WEIGHTED_ITEM_SEEDS:
        seeds = await choose_seeds(token, pool, item_config.rows, "mixed", last_watched, holds)
    else:
        loved = sorted((i for i in pool if i.is_loved), key=last_watched, reverse=True)[:3]
        watched = sorted((i for i in pool if not i.is_loved), key=last_watched, reverse=True)[:3]
        seeds = random.sample(loved + watched, k=min(item_config.rows, len(loved + watched)))

    home_type = "movie" if item_config.enabled_movie else "series"
    rows = []
    for slot, seed in enumerate(seeds, start=1):
        label = "Because you loved" if seed.is_loved else "Because you watched"
        entry = build_entry(seed, label, "watchly.item", item_config.display_at_home)
        if row_slots is not None:
            row_slots.setdefault(home_type, {})[f"item.mix.{slot}"] = f"{entry['type']}.{seed.id}"
        entry["id"] = f"{MIXED_ITEM_PREFIX}{slot}"
        entry["type"] = home_type
        rows.append(entry)
    if settings.FIXED_ROW_SLOTS:
        extra = [] if item_config.display_at_home else DISCOVER_ONLY_EXTRA
        rows = fill_slots(rows, MIXED_ITEM_PREFIX, {home_type: item_config.rows}, item_config.name, extra)
    return rows


def parse_mixed_id(catalog_id: str, content_type: str) -> tuple[str, str]:
    """(seed type, seed id) from a resolved mixed id. Pre-slot ids carry no type: their
    row was declared under the seed's own type, so the request's type is the seed's."""
    rest = catalog_id.removeprefix(MIXED_ITEM_PREFIX)
    for mtype in ("movie", "series"):
        if rest.startswith(f"{mtype}."):
            return mtype, rest.removeprefix(f"{mtype}.")
    return content_type, rest


async def mixed_recommendations(
    item_service: ItemBasedService,
    catalog_id: str,
    seed_type: str,
    watched_tmdb: set[int],
    watched_imdb: set[str],
    library: LibraryCollection,
    limit: int,
    claimed: dict[str, set[int]] | None = None,
    profile: TasteProfile | None = None,
) -> list[dict[str, Any]]:
    """The seed's own-type picks from the item engine, with every third card swapped
    for a title of the other type that shares the seed's keywords or genres. `claimed`
    holds the titles other rows are already showing, per type. `profile` is the seed
    type's, and shapes only the seed-type picks."""
    seed_type, seed_id = parse_mixed_id(catalog_id, seed_type)
    claimed = claimed or {}
    user_settings: UserSettings = item_service.user_settings
    other = OTHER_TYPE[seed_type]
    config = _item_config(user_settings)
    cross_wanted = bool(config and (config.enabled_series if other == "series" else config.enabled_movie))

    seed = next((i for i in library.all_items() if i.id == seed_id), None)
    seed_rating = rating_of(seed) if seed else None
    # The ranked engine is the only one that takes the seed's rating.
    extra = {"seed_rating": seed_rating, "profile": profile} if settings.RELEVANCE_RANKING else {}
    same_task = item_service.get_recommendations_for_item(
        seed_id, seed_type, watched_tmdb | claimed.get(seed_type, set()), watched_imdb, limit, **extra
    )
    if not cross_wanted:
        return (await same_task)[:limit]

    cross_count = limit // CROSS_EVERY + 1
    same, cross = await asyncio.gather(
        same_task,
        _cross_type(
            item_service.tmdb_service,
            user_settings,
            seed_id,
            seed_type,
            library,
            watched_imdb,
            cross_count,
            claimed.get(other, set()),
            seed_rating,
        ),
        return_exceptions=True,
    )
    if isinstance(same, BaseException):
        raise same
    if isinstance(cross, BaseException):
        logger.warning(f"Cross-type picks for {seed_id} failed: {type(cross).__name__}")
        cross = []
    logger.info(f"Mixed row for {seed_id}: {len(same)} {seed_type}, {len(cross)} {other}")
    return interleave(same, cross, limit)


def interleave(
    same: list[dict[str, Any]], cross: list[dict[str, Any]], limit: int, every: int = CROSS_EVERY
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    same_iter, cross_iter = iter(same), iter(cross)
    while len(out) < limit:
        want_cross = len(out) % every == every - 1
        first, second = (cross_iter, same_iter) if want_cross else (same_iter, cross_iter)
        item = next(first, None) or next(second, None)
        if item is None:
            break
        if item.get("id") not in seen:
            seen.add(item.get("id"))
            out.append(item)
    return out


async def _cross_type(
    tmdb_service: TMDBService,
    user_settings: UserSettings,
    seed_id: str,
    seed_type: str,
    library: LibraryCollection,
    watched_imdb: set[str],
    count: int,
    claimed: set[int],
    seed_rating: float | None,
) -> list[dict[str, Any]]:
    """Titles of the other type found through TMDB discover on the seed's telling keywords,
    alone and within its leading genre (mapped across), and kept only when their details tie
    them to the seed. With nothing telling to go on there are no cross-type cards."""
    tmdb_id = await resolve_tmdb_id(seed_id, tmdb_service)
    if not tmdb_id:
        return []
    if seed_type == "movie":
        details = await tmdb_service.get_movie_details(tmdb_id)
    else:
        details = await tmdb_service.get_tv_details(tmdb_id)
    seed = Seed.from_details(details)

    other = OTHER_TYPE[seed_type]
    other_mtype = content_type_to_mtype(other)
    genre_map = MOVIE_TO_SERIES_GENRES if seed_type == "movie" else SERIES_TO_MOVIE_GENRES
    genres = list(dict.fromkeys(g for genre in seed.genres for g in genre_map.get(genre, [])))
    telling = [str(k) for k in seed.telling[:CROSS_KEYWORDS]]
    if not telling:
        return []

    excluded = RecommendationFiltering.get_excluded_genre_ids(user_settings, other)
    params = apply_discover_filters({"without_genres": "|".join(map(str, excluded))} if excluded else {}, user_settings)
    sort_by = RecommendationFiltering.get_sort_by_preference(user_settings)

    queries = [{"with_keywords": "|".join(telling)}]
    if len(telling) >= 2:
        queries.append({"with_keywords": ",".join(telling[:2])})
    if genres:
        queries += [{"with_keywords": k, "with_genres": str(genres[0])} for k in telling[:3]]
    results = await asyncio.gather(
        *(tmdb_service.get_discover(other, sort_by=sort_by, page=1, **params, **q) for q in queries),
        return_exceptions=True,
    )

    hits: dict[int, int] = {}
    found: dict[int, dict[str, Any]] = {}
    for result in results:
        if isinstance(result, BaseException):
            logger.debug(f"Cross-type discover failed for {seed_id}: {type(result).__name__}")
            continue
        for item in result.get("results", []):
            if item.get("id"):
                found.setdefault(item["id"], item)
                hits[item["id"]] = hits.get(item["id"], 0) + 1

    ranked = sorted(found.values(), key=lambda i: -hits[i["id"]])
    watched_other = await watched_tmdb_ids(library, other, user_settings) if settings.WATCHED_TMDB_IDS else set()
    ranked = filter_by_genres(filter_items_by_settings(ranked, user_settings), watched_other | claimed, excluded)
    if settings.RELEVANCE_RANKING:
        floor = rating_floor(seed_rating)
        # The title must share one of the two leading genres, or a war film gets a vampire drama.
        lead = set(genres[:2])
        ranked = [
            i
            for i in ranked
            if clears_floor(i, floor)
            and not has_off_topic(i.get("genre_ids") or (), genres)
            and (not i.get("genre_ids") or lead & set(i["genre_ids"]))
            and language_ok(i, seed.language)
        ]
        ranked.sort(key=lambda i: (-hits[i["id"]], -quality(i, other)))
    shortlist = ranked[: count * 3]
    matched = by_match(shortlist, await details_for(tmdb_service, shortlist, other_mtype), seed, other_mtype, genres)
    # Over-fetch for what the watched filter takes out; details are cached, so this costs the images only.
    enriched = await RecommendationMetadata.fetch_batch(tmdb_service, matched[: count * 2], other, user_settings)
    return filter_watched_by_imdb(enriched, library.all_imdb_ids() | watched_imdb)[:count]
