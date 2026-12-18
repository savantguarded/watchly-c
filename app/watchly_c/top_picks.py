from datetime import date, timedelta
from typing import Any

from app.models.profile import TasteProfile
from app.services.profile.scorer import ProfileScorer
from app.services.tmdb.service import TMDBService
from app.watchly_c.fit import keyword_ids
from app.watchly_c.relevance import clears_floor, details_for, quality
from app.watchly_c.seeds import today

FLOOR = 6.8
MIN_VOTES = 200
# Taste decides what is considered, quality decides how far it climbs. At 0.4 a title
# the profile loves but the crowd rates 6.9 still loses to a close 8.0.
QUALITY_BASE = 0.4


def rank(items: list[dict[str, Any]], profile: Any, scorer: ProfileScorer, mtype: str) -> list[tuple[float, dict]]:
    """Profile fit scaled by quality, with no credit for being popular. Stock Top Picks
    pulls candidates in popularity order and adds a boost for the most popular ones."""
    scored = [
        (scorer.score_item(item, profile) * (QUALITY_BASE + (1 - QUALITY_BASE) * quality(item, mtype)), item)
        for item in items
        if clears_floor(item, FLOOR, MIN_VOTES)
    ]
    return sorted(scored, key=lambda s: s[0], reverse=True)


# Candidates looked up in full per type. The compact shape carries no keywords or
# credits, so until then a title can only be ranked on genre, era and rating.
SHORTLIST = 80
GEM_SHORTLIST = 60
GEM_MAX_VOTES = {"movie": 3000, "tv": 800}
GEM_FLOOR = 7.2
GEM_EVERY = 2
# A title this new has few votes because it is new, not because it was overlooked.
GEM_MIN_AGE = timedelta(days=365)
FAMOUS_VOTES = {"movie": 15000, "tv": 4000}
FAMOUS_EVERY = 4
FOREIGN_EVERY = 7


def released(item: dict[str, Any]) -> date | None:
    raw = item.get("release_date") or item.get("first_air_date")
    return date.fromisoformat(raw[:10]) if raw else None


def is_gem(item: dict[str, Any], mtype: str) -> bool:
    when = released(item)
    return (
        (item.get("vote_count") or 0) <= GEM_MAX_VOTES[mtype]
        and clears_floor(item, GEM_FLOOR, MIN_VOTES)
        and (when is None or when <= today() - GEM_MIN_AGE)
    )


def is_famous(item: dict[str, Any], mtype: str) -> bool:
    return (item.get("vote_count") or 0) > FAMOUS_VOTES[mtype]


def arrange(scored: list[tuple[float, dict]], profile: TasteProfile, mtype: str) -> list[tuple[float, dict]]:
    """Best first, except that every other place goes to the best gem left, a title
    everyone has heard of gets at most one place in four, and a foreign-language title
    waits until the row has room for one."""
    strong_genres = {genre for genre, _ in profile.get_top_genres(limit=5)}
    english, foreign = [], []
    for pair in scored:
        item = pair[1]
        if (item.get("original_language") or "en") == "en":
            english.append(pair)
        elif strong_genres & set(item.get("genre_ids") or ()):
            foreign.append(pair)

    out: list[tuple[float, dict]] = []
    foreign_used = famous_used = 0
    while english:
        place = len(out) + 1
        pool = english
        if foreign and foreign_used < place // FOREIGN_EVERY and foreign[0][0] >= english[0][0]:
            pool = foreign
            foreign_used += 1
        elif foreign and place % FOREIGN_EVERY == 0:
            pool = foreign
            foreign_used += 1
        pick = None
        if pool is english and place % GEM_EVERY == 0:
            pick = next((n for n, (_, item) in enumerate(pool) if is_gem(item, mtype)), None)
        if pick is None and pool is english and famous_used * FAMOUS_EVERY >= place:
            pick = next((n for n, (_, item) in enumerate(pool) if not is_famous(item, mtype)), None)
        pick = pick or 0
        famous_used += is_famous(pool[pick][1], mtype)
        out.append(pool.pop(pick))
    return out


async def rank_in_full(
    tmdb_service: TMDBService,
    items: list[dict[str, Any]],
    profile: TasteProfile,
    scorer: ProfileScorer,
    mtype: str,
) -> list[tuple[float, dict]]:
    first_pass = [item for _, item in rank(items, profile, scorer, mtype)]
    shortlist = first_pass[:SHORTLIST]
    shortlist += [i for i in first_pass[SHORTLIST:] if is_gem(i, mtype)][:GEM_SHORTLIST]
    details = await details_for(tmdb_service, shortlist, mtype)
    full = [
        {
            **item,
            "original_language": details[item["id"]].get("original_language") or item.get("original_language"),
            # List results can carry a rating from before a title's votes settled.
            "vote_average": details[item["id"]].get("vote_average", item.get("vote_average")),
            "vote_count": details[item["id"]].get("vote_count", item.get("vote_count")),
            "genre_ids": [g["id"] for g in details[item["id"]].get("genres") or ()] or item.get("genre_ids") or [],
            "keyword_ids": list(keyword_ids(details[item["id"]])),
            "credits": details[item["id"]].get("credits") or {},
            "production_countries": details[item["id"]].get("production_countries") or [],
        }
        for item in shortlist
        if item["id"] in details
    ]
    return arrange(rank(full, profile, scorer, mtype), profile, mtype)


# Outside Top Picks, a gem takes every third place: those rows are held to a seed or a
# theme first, and a gem every other place would pull in the loosest of them.
ROW_GEM_EVERY = 3


def with_gems(items: list[dict[str, Any]], mtype: str, every: int = ROW_GEM_EVERY) -> list[dict[str, Any]]:
    """`items` in their order, except that every `every`th place goes to the best gem left
    and a title everyone has heard of gets at most one place in four."""
    pool = list(items)
    out: list[dict[str, Any]] = []
    famous_used = 0
    while pool:
        place = len(out) + 1
        pick = None
        if place % every == 0:
            pick = next((n for n, item in enumerate(pool) if is_gem(item, mtype)), None)
        if pick is None and famous_used * FAMOUS_EVERY >= place:
            pick = next((n for n, item in enumerate(pool) if not is_famous(item, mtype)), None)
        pick = pick or 0
        famous_used += is_famous(pool[pick], mtype)
        out.append(pool.pop(pick))
    return out


def cap_foreign(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`arrange` spaces foreign titles out, but the quality, genre and release filters
    after it drop English ones too, which packs the foreign ones closer together."""
    out: list[dict[str, Any]] = []
    foreign = 0
    for item in items:
        if (item.get("original_language") or "en") != "en":
            if (foreign + 1) * FOREIGN_EVERY > len(out) + 1:
                continue
            foreign += 1
        out.append(item)
    return out
