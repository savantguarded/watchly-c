RECOMMENDATIONS_CATALOG_NAME: str = "Top Picks For You"
DEFAULT_CATALOG_LIMIT: int = 20

MAX_CATALOG_ITEMS: int = 100

DEFAULT_CONCURRENCY_LIMIT: int = 30

DEFAULT_MINIMUM_RATING_FOR_THEME_BASED_MOVIE: float = 7.2
DEFAULT_MINIMUM_RATING_FOR_THEME_BASED_TV: float = 6.8


# Bumped whenever the scoring maths changes, so cached profiles built by older
# code get dropped on read instead of being served with stale numbers until TTL.
# Lives here rather than in profile/constants.py because user_cache reads it, and
# importing anything under app.services.profile pulls in ProfileService via that
# package's __init__ — a cycle.
# v2: Trakt/Simkl items are scored by ScoringService instead of a flat 50.0.
# v3: the sampler sorts by score, so a capped sample is the strongest items
#     rather than an arbitrary slice of the library, and its quota split favours
#     rated titles over watchlist entries.
# v4: Stremio profiles sample up to 200 items instead of 30.
PROFILE_SCORING_VERSION: int = 5

# cache keys
LIBRARY_ITEMS_KEY: str = "watchly:library_items:{token}"
NUVIO_REFRESH_LOCK_KEY: str = "watchly:nuvio_refresh:{token}"
PROFILE_KEY: str = "watchly:profile:{token}:{content_type}"
WATCHED_SETS_KEY: str = "watchly:watched_sets:{token}:{content_type}"
CATALOG_KEY: str = "watchly:catalog:{token}:{type}:{id}"
# Versioned because the manifest embeds the addon version: a deploy orphans the old
# entries rather than serving a stale version string until the TTL runs out.
MANIFEST_KEY: str = "watchly:manifest:{version}:{token}"
# Watchly C: the item-row seeds picked per day, so a day's pick is stable and
# recent seeds aren't repeated.
# v2: picks logged before seed rows were checked are dropped, so the day re-picks.
SEED_LOG_KEY: str = "watchly:c:seeds:v2:{token}"
# Watchly C: one daily refresh run per day, however often the cron fires. Held briefly
# while a run is in flight and for the rest of the day only once it finished cleanly.
TOP_PICKS_LOG_KEY: str = "watchly:c:rotation:{token}:{catalog_id}"
DAILY_REFRESH_RUN_KEY: str = "watchly:c:daily_refresh:run:{day}"
# Watchly C: the titles one row is showing, so rows built after it can leave them out.
CLAIMS_KEY: str = "watchly:c:claims:{token}:{content_type}:{catalog_id}"
# Watchly C: which seasonal/contextual rows a token was given today, and when each last ran.
CONTEXT_LOG_KEY: str = "watchly:c:context:{token}"
# Watchly C: how many dashboard Refreshes a token has made, each moving its daily draws on a day.
DRAW_SHIFT_KEY: str = "watchly:c:draw_shift:{token}"
# Watchly C: hash of "type:tmdb id" -> draw date, for every title a "Because you" row showed.
BYW_SHOWN_KEY: str = "watchly:c:byw_shown:{token}"
# Watchly C: whether it rains today, shared by every account. v2: the rain threshold rose,
# so answers kept under the old one are not reused.
WEATHER_KEY: str = "watchly:c:rain:v2:{day}"
# Watchly C: IMDb id -> "movie:<tmdb id>" / "tv:<tmdb id>", shared by every account.
IMDB_TO_TMDB_KEY: str = "watchly:c:imdb_tmdb"

# The manifest is rebuilt on save and by the catalog updater, so this is only a
# backstop against an invalidation being missed.
MANIFEST_CACHE_TTL_SECONDS: int = 86400

# Bounded TTL for per-user caches (library items, profile, watched sets,
# library hash, last-build timestamp). Refreshed on every read so an active
# user's data effectively never expires, but a stale install gets cleaned up
# by Redis instead of growing forever. The user's main token key is NOT
# subject to this — that follows TOKEN_TTL_SECONDS.
USER_CACHE_TTL_SECONDS: int = 60 * 60 * 24 * 90  # 90 days


DISCOVER_ONLY_EXTRA: list[dict] = [{"name": "genre", "isRequired": True, "options": ["All"], "optionsLimit": 1}]


# Single source of truth for the "Discovery" preference. Every threshold is a
# TMDB /discover filter (vote_count/vote_average), so each mode is pushed into the
# query AND re-checked post-fetch with no contradiction. "Reach" is expressed via
# vote_count — a stable, queryable proxy — instead of TMDB's volatile, unfilterable
# popularity score: high floor = mainstream/widely-seen, low ceiling = hidden gem.
DISCOVERY_SETTINGS: dict = {
    "mainstream": {
        "vote_average.gte": 6.2,
        "vote_count.gte": 1500,
    },
    "balanced": {
        "vote_average.gte": 6.7,
        "vote_count.gte": 250,
    },
    "gems": {
        "vote_average.gte": 7.2,
        "vote_count.gte": 150,
        "vote_count.lte": 4000,
    },
    "all": {
        "vote_average.gte": 5.0,
        "vote_count.gte": 50,
    },
}
