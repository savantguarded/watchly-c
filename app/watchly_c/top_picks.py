from typing import Any

from app.models.profile import TasteProfile
from app.services.profile.scorer import ProfileScorer
from app.services.tmdb.service import TMDBService
from app.watchly_c.fit import keyword_ids
from app.watchly_c.relevance import clears_floor, details_for, quality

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
GEM_SHORTLIST = 40
GEM_MAX_VOTES = {"movie": 3000, "tv": 800}
GEM_FLOOR = 7.0
GEM_EVERY = 3
FOREIGN_EVERY = 7


def is_gem(item: dict[str, Any], mtype: str) -> bool:
    return (item.get("vote_count") or 0) <= GEM_MAX_VOTES[mtype] and clears_floor(item, GEM_FLOOR, MIN_VOTES)


def arrange(
    scored: list[tuple[float, dict]], profile: TasteProfile, mtype: str
) -> list[tuple[float, dict]]:
    """Best first, except that every third place goes to the best gem left and a
    foreign-language title waits until the row has room for one."""
    strong_genres = {genre for genre, _ in profile.get_top_genres(limit=5)}
    english, foreign = [], []
    for pair in scored:
        item = pair[1]
        if (item.get("original_language") or "en") == "en":
            english.append(pair)
        elif strong_genres & set(item.get("genre_ids") or ()):
            foreign.append(pair)

    out: list[tuple[float, dict]] = []
    foreign_used = 0
    while english:
        place = len(out) + 1
        pool = english
        if foreign and foreign_used < place // FOREIGN_EVERY and foreign[0][0] >= english[0][0]:
            pool = foreign
            foreign_used += 1
        elif foreign and place % FOREIGN_EVERY == 0:
            pool = foreign
            foreign_used += 1
        pick = 0
        if pool is english and place % GEM_EVERY == 0:
            pick = next((n for n, (_, item) in enumerate(pool) if is_gem(item, mtype)), 0)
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
            "genre_ids": [g["id"] for g in details[item["id"]].get("genres") or ()] or item.get("genre_ids") or [],
            "keyword_ids": list(keyword_ids(details[item["id"]])),
            "credits": details[item["id"]].get("credits") or {},
            "production_countries": details[item["id"]].get("production_countries") or [],
        }
        for item in shortlist
        if item["id"] in details
    ]
    return arrange(rank(full, profile, scorer, mtype), profile, mtype)
