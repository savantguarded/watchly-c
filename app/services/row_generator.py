"""
Dynamic Row Generator Service.

Generates 3 personalized catalog rows from a user's taste profile:
- Row 1 (Core): Strongest preferences
- Row 2 (Blend): Mixed preferences with variety
- Row 3 (Rising Star): Emerging/exploratory interests
"""

import asyncio
import random
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.settings import LLMConfig
from app.models.profile import TasteProfile
from app.services.llm import llm_service
from app.services.tmdb.countries import COUNTRY_ADJECTIVES
from app.services.tmdb.genre import movie_genres, series_genres
from app.services.tmdb.service import TMDBService, get_tmdb_service
from app.watchly_c.draws import draw_date
from app.watchly_c.theme_rotation import GENRE_POOL, KEYWORD_POOL, day_slice
from app.watchly_c.theme_titles import (
    KEYWORD_LINES,
    genre_clusters,
    keyword_clusters,
    keyword_family,
    title_for,
)

GOLD_END = 3
# How far down the profile the explore row reaches, past the rotating pool's 2 * KEYWORD_POOL.
EXPLORE_REACH = 150
# Extra rows built so a row dropped for its cluster has a stand-in.
CLUSTER_SPARES = 3
SILVER_START = 3
SILVER_END = 10

ROLE_ANCHOR = "a"
ROLE_FLAVOR = "f"
ROLE_FALLBACK = "b"

AXIS_GENRE = "g"
AXIS_KEYWORD = "k"
AXIS_COUNTRY = "ct"
AXIS_RUNTIME = "r"
AXIS_CREATOR = "cr"


class RowDefinition(BaseModel):
    """A dynamic catalog row with an ID (encodes TMDB params) and a display title."""

    title: str
    id: str


class LLMRowTheme(BaseModel):
    """Schema for LLM structured output — a single themed catalog row."""

    title: str = Field(description="Creative, short title for the collection (2-5 words)")
    genres: list[int] = Field(description="List of valid TMDB genre IDs")
    keywords: list[str] = Field(default_factory=list, description="Specific TMDB keyword names")
    country: str | None = Field(default=None, description="ISO 3166-1 country code or null")


# --- ID building (format must match theme_based.py parser) ---


def build_row_id(axes: list[tuple[str, str, Any]]) -> str:
    """Build row ID from axes. Each axis is (role, axis_type, value).

    Example output: watchly.theme.a:g28.f:k1234.b:rshort
    """
    parts = ["watchly.theme"]
    sorted_axes = sorted(axes, key=lambda x: (x[0], x[1], str(x[2])))
    for role, axis_type, value in sorted_axes:
        if isinstance(value, (list, tuple)):
            value = "-".join(str(v) for v in value)
        parts.append(f"{role}:{axis_type}{value}")
    return ".".join(parts)


# --- Display helpers ---


def _genre_name(genre_id: int, content_type: str) -> str:
    genre_map = movie_genres if content_type == "movie" else series_genres
    return genre_map.get(genre_id, "Movies" if content_type == "movie" else "Series")


def _country_adjective(code: str) -> str | None:
    adjs = COUNTRY_ADJECTIVES.get(code, [])
    return random.choice(adjs) if adjs else None


def _keyword_display(name: str) -> str:
    return name.strip().replace("-", " ").replace("_", " ").title()


def _runtime_modifier(bucket: str) -> str | None:
    return {"short": "Short & Sweet", "long": "Epic"}.get(bucket)


def _pick(items: list, start: int, end: int, exclude: set | None = None) -> Any | None:
    """Pick a random item from items[start:end], excluding IDs in `exclude`."""
    pool = items[start:end]
    if exclude:
        pool = [x for x in pool if x[0] not in exclude]
    return random.choice(pool) if pool else None


def _build_core_row(
    genres: list[tuple[int, float]],
    keywords: list[tuple[int, float]],
    runtimes: list[tuple[str, float]],
    keyword_names: dict[int, str],
    content_type: str,
    used_genres: set[int],
    used_keywords: set[int],
    reach: int = 0,
) -> tuple[list[tuple[str, str, Any]], str] | None:
    axes: list[tuple[str, str, Any]] = []
    title_parts: list[str] = []

    g = _pick(genres, 0, GOLD_END + reach, used_genres)
    if not g:
        return None
    axes.append((ROLE_ANCHOR, AXIS_GENRE, g[0]))
    title_parts.append(_genre_name(g[0], content_type))
    used_genres.add(g[0])

    # A second keyword shares the first one's (role, axis) pair, and the row id keeps only the
    # last of them while the title is written from the first. Wide rows use one.
    for _ in range(1 if settings.WIDE_THEME_ROWS else random.randint(1, 2)):
        k = _pick(keywords, 0, GOLD_END + reach, used_keywords)
        if k and k[0] in keyword_names:
            axes.append((ROLE_FLAVOR, AXIS_KEYWORD, k[0]))
            title_parts.append(_keyword_display(keyword_names[k[0]]))
            used_keywords.add(k[0])

    if runtimes:
        rt = random.choice(runtimes[:2])
        axes.append((ROLE_FALLBACK, AXIS_RUNTIME, rt[0]))
        mod = _runtime_modifier(rt[0])
        if mod:
            title_parts.insert(0, mod)

    return (axes, " ".join(title_parts))


def _build_blend_row(
    genres: list[tuple[int, float]],
    countries: list[tuple[str, float]],
    content_type: str,
    used_genres: set[int],
    reach: int = 0,
) -> tuple[list[tuple[str, str, Any]], str] | None:
    axes: list[tuple[str, str, Any]] = []
    title_parts: list[str] = []

    g = _pick(genres, 0, GOLD_END + reach, used_genres)
    if not g:
        return None
    axes.append((ROLE_ANCHOR, AXIS_GENRE, g[0]))
    title_parts.append(_genre_name(g[0], content_type))
    used_genres.add(g[0])

    use_country = random.choice([True, False])
    if use_country and countries:
        c = _pick(countries, 0, SILVER_END + reach)
        if c:
            axes.append((ROLE_FLAVOR, AXIS_COUNTRY, c[0]))
            adj = _country_adjective(c[0])
            if adj:
                title_parts.insert(0, adj)
    else:
        other = [gx for gx in genres if gx[0] != g[0]]
        sg = _pick(other, 0, SILVER_END + reach) if other else None
        if sg:
            axes.append((ROLE_FLAVOR, AXIS_GENRE, sg[0]))
            title_parts.append(_genre_name(sg[0], content_type))

    return (axes, " ".join(title_parts))


def _build_rising_row(
    genres: list[tuple[int, float]],
    keywords: list[tuple[int, float]],
    countries: list[tuple[str, float]],
    keyword_names: dict[int, str],
    content_type: str,
    used_genres: set[int],
    used_keywords: set[int],
    reach: int = 0,
    start: int = SILVER_START,
) -> tuple[list[tuple[str, str, Any]], str] | None:
    axes: list[tuple[str, str, Any]] = []
    title_parts: list[str] = []

    k = _pick(keywords, start, SILVER_END + reach, used_keywords)
    if not k or k[0] not in keyword_names:
        return None
    axes.append((ROLE_ANCHOR, AXIS_KEYWORD, k[0]))
    title_parts.append(_keyword_display(keyword_names[k[0]]))
    used_keywords.add(k[0])

    g = _pick(genres, start, SILVER_END + reach, used_genres)
    if g:
        axes.append((ROLE_FLAVOR, AXIS_GENRE, g[0]))
        title_parts.append(_genre_name(g[0], content_type))

    if countries:
        c = _pick(countries, 0, SILVER_END + reach)
        if c:
            axes.append((ROLE_FALLBACK, AXIS_COUNTRY, c[0]))

    return (axes, " ".join(title_parts))


def build_fallback_rows(
    genres: list[tuple[int, float]],
    keywords: list[tuple[int, float]],
    countries: list[tuple[str, float]],
    runtimes: list[tuple[str, float]],
    keyword_names: dict[int, str],
    content_type: str,
    count: int = 3,
    avoid_genres: set[int] | None = None,
    avoid_keywords: set[int] | None = None,
    whole_slice: bool = False,
) -> list[tuple[list[tuple[str, str, Any]], str]]:
    """Build up to `count` rows as (axes, fallback_title) tuples, three to a round.
    Each later round reaches further down the profile's genres and keywords. With
    `whole_slice` the lists are already the day's share, so the rising row takes from
    the top of them too instead of from below the top three."""
    rows: list[tuple[list[tuple[str, str, Any]], str]] = []
    seen: set[str] = set()
    titles: set[str] = set()
    used_genres = set(avoid_genres or ())
    used_keywords = set(avoid_keywords or ())

    for reach in range(0, count, 3):
        round_rows = (
            _build_core_row(genres, keywords, runtimes, keyword_names, content_type, used_genres, used_keywords, reach),
            _build_blend_row(genres, countries, content_type, used_genres, reach),
            _build_rising_row(
                genres,
                keywords,
                countries,
                keyword_names,
                content_type,
                used_genres,
                used_keywords,
                reach,
                0 if whole_slice else SILVER_START,
            ),
        )
        for row in round_rows:
            if not row:
                continue
            title = title_for(row[0], keyword_names)
            if build_row_id(row[0]) not in seen and title not in titles:
                seen.add(build_row_id(row[0]))
                titles.add(title)
                rows.append((row[0], title))

    return rows[:count]


def describe_axes(
    axes: list[tuple[str, str, Any]], keyword_names: dict[int, str], content_type: str, title: str
) -> str:
    """The filters behind a row, in the form the title prompt expects, with the written
    title as the working one to improve on or keep."""
    genre_map = movie_genres if content_type == "movie" else series_genres
    parts = []
    for _, kind, value in axes:
        if kind == "g":
            parts.append(f"Genre: {genre_map.get(value, value)}")
        elif kind == "k" and value in keyword_names:
            parts.append(f"Keyword: {keyword_names[value]}")
        elif kind == "ct":
            parts.append(f"Country: {value}")
    return f"{', '.join(parts)}. Working title: {title}"


def _claims(axes: list[tuple[str, str, Any]], keyword_names: dict[int, str]) -> set[str]:
    """The keyword families and clusters a row would put on screen."""
    claims: set[str] = set()
    for _, kind, value in axes:
        if kind == AXIS_KEYWORD and value in keyword_names:
            claims.add(keyword_family(keyword_names[value]))
            claims |= keyword_clusters(keyword_names[value])
        elif kind == AXIS_GENRE:
            claims |= genre_clusters(value)
    return claims


class RowGeneratorService:
    """Generates dynamic, personalized row definitions from a taste profile."""

    def __init__(self, tmdb_service: TMDBService | None = None):
        self.tmdb_service = tmdb_service or get_tmdb_service()

    async def generate_rows(
        self,
        profile: TasteProfile,
        content_type: str = "movie",
        llm_config: LLMConfig | None = None,
        count: int = 3,
        avoid_genres: set[int] | None = None,
        avoid_keywords: set[int] | None = None,
        avoid_families: set[str] | None = None,
        explore: bool = False,
    ) -> list[RowDefinition]:
        """Generate up to `count` personalized catalog rows, none anchored on the genres
        or keywords in `avoid` (what the other type's rows already use).

        `avoid_families` holds the keyword themes and clusters already on screen today
        (see `keyword_family` and `cluster_marker`): nothing from them becomes a row, and
        what these rows take is added to it, so the next caller skips them too.

        With `explore`, the last row goes to a keyword from further down the profile, so
        the quieter interests get a turn beside the ones that dominate it.
        """
        rotate = settings.ROTATE_THEME_ROWS
        taken = avoid_families if avoid_families is not None else set()
        genres = profile.get_top_genres(limit=max(GENRE_POOL if rotate else 5, count + 2))
        genres = [(g, score) for g, score in genres if not genre_clusters(g) & taken]
        explore = explore and rotate and count > 1
        # Most profile keywords have no title line, so the rotating pool starts well down the list.
        reach = EXPLORE_REACH if explore else 2 * KEYWORD_POOL if rotate else max(10, 3 * count)
        ranked = profile.get_top_keywords(limit=reach)
        countries = profile.get_top_countries(limit=2)
        runtimes = sorted(profile.runtime_bucket_scores.items(), key=lambda x: x[1], reverse=True)

        keyword_names = await self._resolve_keyword_names([kid for kid, _ in ranked])
        # Keywords without a title line make bad rows, so only the ones with one are used.
        keyword_names = {kid: name for kid, name in keyword_names.items() if name.lower() in KEYWORD_LINES}
        # One keyword per theme, and none from a theme or cluster another row has today:
        # "superhero" and "superpower" are the same row under two names.
        seen_families: set[str] = set()
        keywords: list[tuple[int, float]] = []
        deep: list[tuple[int, float]] = []
        for rank, (kid, score) in enumerate(ranked):
            if kid not in keyword_names:
                continue
            family = keyword_family(keyword_names[kid])
            if family in taken or family in seen_families or keyword_clusters(keyword_names[kid]) & taken:
                continue
            seen_families.add(family)
            in_main = rank < 2 * KEYWORD_POOL and len(keywords) < KEYWORD_POOL
            (keywords if in_main else deep).append((kid, score))

        wanted = count - 1 if explore and deep else count
        # Spares, so a row dropped for joining a cluster already on screen has a replacement.
        build_count = wanted + CLUSTER_SPARES
        if rotate:
            # Per three rows: a genre for each, a second genre for the blend, a keyword for the core and the rising row.
            genres = day_slice(genres, build_count + 1 + build_count // 3, draw_date())
            keywords = day_slice(keywords, -(-2 * build_count // 3), draw_date())

        # The structured path asks for exactly three rows and knows nothing of the other type's
        # rows, so with row counts and no-repeat rows the model only writes titles.
        if llm_config and not settings.WIDE_THEME_ROWS:
            try:
                llm_rows = await self._generate_with_llm(
                    profile, genres, keywords, keyword_names, content_type, llm_config
                )
                if llm_rows and len(llm_rows) >= count:
                    logger.info(f"Generated {len(llm_rows)} LLM-driven rows for {content_type}")
                    return llm_rows[:count]
            except Exception as e:
                logger.warning(f"LLM row generation failed, using fallback: {e}")

        rows: list[tuple[list[tuple[str, str, Any]], str]] = []
        # A second pass, with the day's clusters taken out of the pool, refills the rows the
        # first pass lost to them: on a crime-heavy profile most spares are crime too.
        for _ in range(2):
            used = [(kind, v) for axes, _ in rows for _, kind, v in axes]
            for axes, title in build_fallback_rows(
                genres,
                keywords,
                countries,
                runtimes,
                keyword_names,
                content_type,
                build_count,
                set(avoid_genres or ()) | {v for kind, v in used if kind == AXIS_GENRE},
                set(avoid_keywords or ()) | {v for kind, v in used if kind == AXIS_KEYWORD},
                whole_slice=rotate,
            ):
                if len(rows) == wanted:
                    break
                claims = _claims(axes, keyword_names)
                if claims & {c for c in taken if c.startswith("cluster:")} or title in {t for _, t in rows}:
                    continue
                taken.update(claims)
                rows.append((axes, title))
            if len(rows) == wanted:
                break
            genres = [(g, score) for g, score in genres if not genre_clusters(g) & taken]
            keywords = [
                (k, score)
                for k, score in keywords
                if not _claims([(ROLE_ANCHOR, AXIS_KEYWORD, k)], keyword_names) & taken
            ]

        if explore:
            # A different deep keyword leads each day; ones already on screen are passed over.
            start = draw_date().toordinal() % len(deep) if deep else 0
            for kid, _ in deep[start:] + deep[:start]:
                claims = _claims([(ROLE_ANCHOR, AXIS_KEYWORD, kid)], keyword_names)
                if not claims & taken:
                    axes = [(ROLE_ANCHOR, AXIS_KEYWORD, kid)]
                    taken.update(claims)
                    rows.append((axes, title_for(axes, keyword_names)))
                    break

        prompts = (
            [describe_axes(axes, keyword_names, content_type, title) for axes, title in rows]
            if settings.WIDE_THEME_ROWS
            else None
        )
        titled = await self._generate_titles(rows, llm_config, prompts)
        logger.info(f"Generated {len(titled)} rows (fallback) for {content_type}")
        return titled

    # --- Title polish via the user's LLM ---

    async def _generate_titles(
        self,
        rows: list[tuple[list[tuple[str, str, Any]], str]],
        llm_config: LLMConfig | None,
        prompts: list[str] | None = None,
    ) -> list[RowDefinition]:
        if not rows:
            return []

        if not llm_config:
            return [RowDefinition(title=fallback, id=build_row_id(axes)) for axes, fallback in rows]

        prompts = prompts or [fallback for _, fallback in rows]
        results = await asyncio.gather(
            *[llm_service.generate_title(p, llm_config) for p in prompts],
            return_exceptions=True,
        )

        final = []
        for i, (axes, fallback) in enumerate(rows):
            result = results[i]
            title = result.strip() if isinstance(result, str) else ""
            final.append(RowDefinition(title=title or fallback, id=build_row_id(axes)))
        return final

    # --- LLM-based generation ---

    async def _generate_with_llm(
        self,
        profile: TasteProfile,
        genres: list[tuple[int, float]],
        keywords: list[tuple[int, float]],
        keyword_names: dict[int, str],
        content_type: str,
        llm_config: LLMConfig,
    ) -> list[RowDefinition] | None:
        genre_map = movie_genres if content_type == "movie" else series_genres
        valid_genres = ", ".join(f"{name} (ID: {gid})" for gid, name in genre_map.items())

        # Build profile context from actual data
        top_genre_names = [genre_map.get(gid, f"ID:{gid}") for gid, _ in genres[:5]]
        profile_keywords = [name for kid, _ in keywords[:12] if (name := keyword_names.get(kid))]
        top_countries = profile.get_top_countries(limit=2)
        country_list = [c for c, _ in top_countries] if top_countries else []

        profile_context = f"Top genres: {', '.join(top_genre_names)}."
        if profile_keywords:
            profile_context += f" Themes they enjoy: {', '.join(profile_keywords)}."
        if country_list:
            profile_context += f" Preferred countries: {', '.join(country_list)}."

        keyword_hint = "You can suggest themes from the user's preferences or new ones for discovery."

        prompt = (
            "Based on the user's taste profile below, generate exactly 3 streaming "
            f"collections for {content_type}. "
            "Use genres (required), keywords, and country when relevant.\n\n"
            f"User Profile:\n{profile_context}\n\n"
            "Generate 3 rows:\n"
            "1. THE CORE — strongest match to their taste\n"
            "2. MIXED PREFERENCES — blend with variety\n"
            "3. RISING STAR — discovery, adjacent to their taste\n\n"
            f"Genres: use ONLY these TMDB Genre IDs: {valid_genres}\n"
            f"Keywords: {keyword_hint}\n"
            "Country: ISO 3166-1 code or null.\n"
            "Each row: title (2-5 words), genres (list of IDs), "
            "keywords (list of strings), country (string or null).\n"
            "Output a JSON array of 3 objects."
        )

        data = await llm_service.generate_structured(
            prompt=prompt,
            output_type=list[LLMRowTheme],
            system_instruction=(
                "You are a creative film curator. Design 3 catalog rows from the user's interest summary. "
                "Row 1: strong match. Row 2: blend + variety. Row 3: discovery. "
                "Use genres, keywords, and country."
            ),
            config=llm_config,
        )

        if not data or not isinstance(data, list):
            return None

        profile_kw_map = {name.lower(): kid for kid, name in keyword_names.items()}
        final = []

        for item in data:
            if isinstance(item, dict):
                title, genre_ids, kw_names, country = (
                    item.get("title", "Recommended"),
                    item.get("genres", []),
                    item.get("keywords", []),
                    item.get("country"),
                )
            else:
                title, genre_ids, kw_names, country = item.title, item.genres, item.keywords, item.country

            axes: list[tuple[str, str, Any]] = []
            for gid in genre_ids:
                if int(gid) in genre_map:
                    axes.append((ROLE_ANCHOR, AXIS_GENRE, int(gid)))

            for kw_name in kw_names:
                kid = await self._resolve_keyword_to_id(kw_name, profile_kw_map)
                if kid is not None:
                    axes.append((ROLE_FLAVOR, AXIS_KEYWORD, kid))

            if country:
                axes.append((ROLE_FLAVOR, AXIS_COUNTRY, country))

            if axes:
                final.append(RowDefinition(title=title, id=build_row_id(axes)))

        return final if final else None

    # --- Helpers ---

    async def _resolve_keyword_names(self, keyword_ids: list[int]) -> dict[int, str]:
        results = await asyncio.gather(
            *[self._get_keyword_name(kid) for kid in keyword_ids],
            return_exceptions=True,
        )
        return {kid: name for kid, name in zip(keyword_ids, results) if isinstance(name, str) and name}

    async def _get_keyword_name(self, keyword_id: int) -> str | None:
        try:
            data = await self.tmdb_service.get_keyword_details(keyword_id)
            return data.get("name")
        except Exception:
            return None

    async def _resolve_keyword_to_id(self, kw_name: str, profile_kw_map: dict[str, int]) -> int | None:
        kw_lower = str(kw_name).strip().lower()
        if not kw_lower:
            return None
        if kw_lower in profile_kw_map:
            return profile_kw_map[kw_lower]
        try:
            data = await self.tmdb_service.search_keywords(kw_lower)
            results = data.get("results") or []
            if results:
                first = results[0]
                kid = first.get("id") if isinstance(first, dict) else getattr(first, "id", None)
                if kid is not None:
                    return int(kid)
        except Exception:
            pass
        return None
