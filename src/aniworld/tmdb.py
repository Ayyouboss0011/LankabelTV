"""
TMDB metadata lookup for the web UI title details modal.

Fetches rich metadata (backdrops, overview, cast, trailer, ratings, genres,
season/episode counts, age rating) from The Movie Database for a given title,
with an in-memory cache to avoid redundant API calls.

Authentication: prefers the v4 read access token (Bearer header), falls back
to the v3 API key (query parameter). Configure via TMDB_API_TOKEN /
TMDB_API_KEY environment variables.
"""

import logging
import re
import threading
import time
import unicodedata

import requests

from . import config

TMDB_BASE_URL = "https://api.themoviedb.org/3"
REQUEST_TIMEOUT_S = 8

_CACHE_TTL_S = 12 * 3600
_CACHE_MAX_ENTRIES = 256

_cache = {}
_cache_lock = threading.Lock()

_YEAR_TAIL_RE = re.compile(r"[\s\-–—(:]*(?:19|20)\d{2}[\s)\]]*$")
_TYPE_SUFFIX_RE = re.compile(
    r"[\s\-–—(:]*(?:serie|series|film|movie|anime|staffel)(?:\s*\d+)?[\s)\]]*$",
    re.IGNORECASE,
)


def clean_title(title):
    """Strip trailing years and type suffixes from a display title."""
    cleaned = (title or "").strip()
    if not cleaned:
        return ""
    cleaned = _YEAR_TAIL_RE.sub("", cleaned)
    cleaned = _TYPE_SUFFIX_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—:([")
    return cleaned or (title or "").strip()


def _normalize(text):
    """Lowercase, strip accents and punctuation for fuzzy comparison."""
    value = unicodedata.normalize("NFKD", text or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return value.strip()


def _tmdb_get(path, params=None):
    """GET a TMDB endpoint using token or key auth. Returns parsed JSON or None."""
    if not config.TMDB_API_TOKEN and not config.TMDB_API_KEY:
        logging.warning("TMDB is not configured (TMDB_API_TOKEN/TMDB_API_KEY missing)")
        return None

    params = dict(params or {})
    headers = {}
    if config.TMDB_API_TOKEN:
        headers["Authorization"] = f"Bearer {config.TMDB_API_TOKEN}"
    else:
        params["api_key"] = config.TMDB_API_KEY

    url = f"{TMDB_BASE_URL}{path}"
    try:
        response = requests.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT_S)
        if response.status_code != 200:
            logging.warning(f"TMDB request failed ({response.status_code}): {path}")
            return None
        return response.json()
    except requests.RequestException as err:
        logging.warning(f"TMDB request error for {path}: {err}")
        return None


def is_configured():
    """Return True when TMDB credentials are available."""
    return bool(config.TMDB_API_TOKEN or config.TMDB_API_KEY)


def search_multi(query, limit=20):
    """Run a TMDB multi search and return raw result rows."""
    data = _tmdb_get(
        "/search/multi",
        {
            "query": query,
            "language": config.TMDB_LANGUAGE,
            "include_adult": "false",
        },
    )
    if not data:
        return []
    return (data.get("results") or [])[:limit]


def get_media_detail(media_type, tmdb_id, append_to_response="external_ids"):
    """Fetch TMDB details for a movie or TV title."""
    kind = "tv" if media_type in ("tv", "series") else "movie"
    params = {"language": config.TMDB_LANGUAGE}
    if append_to_response:
        params["append_to_response"] = append_to_response
    return _tmdb_get(f"/{kind}/{tmdb_id}", params)


def get_season_detail(tv_id, season_number):
    """Fetch TMDB season details including episodes."""
    return _tmdb_get(
        f"/tv/{tv_id}/season/{season_number}",
        {"language": config.TMDB_LANGUAGE},
    )


def _image(path, size):
    if not path:
        return None
    return f"{config.TMDB_IMAGE_BASE}/{size}{path}"


def _extract_year(detail):
    date = detail.get("first_air_date") or detail.get("release_date") or ""
    return date[:4] if date else None


def _extract_certification(detail):
    """Age rating, preferring the German certificate, then US/GB."""
    media_type = detail.get("media_type") or ("tv" if "number_of_seasons" in detail else "movie")

    if media_type == "tv":
        ratings = (detail.get("content_ratings") or {}).get("results") or []
        for country in ("DE", "US", "GB"):
            for entry in ratings:
                if entry.get("iso_3166_1") == country and entry.get("rating"):
                    return entry["rating"]
        return None

    release_dates = (detail.get("release_dates") or {}).get("results") or []
    for country in ("DE", "US", "GB"):
        for entry in release_dates:
            if entry.get("iso_3166_1") != country:
                continue
            for rd in entry.get("release_dates") or []:
                cert = (rd.get("certification") or "").strip()
                if cert:
                    return cert
    return None


def _extract_trailer(detail, videos=None):
    """Prefer a German, then English/neutral YouTube trailer, then teaser/clip."""
    results = (videos if videos is not None else (detail.get("videos") or {}).get("results")) or []
    youtube = [v for v in results if v.get("site") == "YouTube" and v.get("key")]
    if not youtube:
        return None

    def lang_rank(video):
        lang = (video.get("iso_639_1") or "").lower()
        if lang == "de":
            return 0
        if lang in ("en", ""):
            return 1
        return 2

    youtube.sort(key=lambda v: (lang_rank(v), 0 if v.get("type") == "Trailer" else 1))
    for wanted in ("Trailer", "Teaser", "Clip", "Featurette"):
        for video in youtube:
            if video.get("type") == wanted:
                return {"key": video["key"], "type": video.get("type"), "name": video.get("name")}
    return None


def _extract_crew(detail):
    """Creators (TV) or director/writers (movie) as label/value pairs."""
    people = []
    media_type = detail.get("media_type") or ("tv" if "created_by" in detail else "movie")

    if media_type == "tv":
        for person in detail.get("created_by") or []:
            if person.get("name"):
                people.append({"role": "Creator", "name": person["name"]})
    else:
        for person in detail.get("credits", {}).get("crew") or []:
            job = person.get("job")
            if job == "Director" and person.get("name"):
                people.append({"role": "Director", "name": person["name"]})
            elif job in ("Writer", "Screenplay") and person.get("name"):
                people.append({"role": "Writer", "name": person["name"]})
        # dedupe by name, keep first role
        seen = set()
        unique = []
        for person in people:
            if person["name"] not in seen:
                seen.add(person["name"])
                unique.append(person)
        people = unique[:4]
    return people


def _build_info(detail):
    """Shape a TMDB detail payload for the frontend."""
    media_type = detail.get("media_type") or ("tv" if "name" in detail else "movie")
    cast = []
    for person in (detail.get("credits") or {}).get("cast") or []:
        if not person.get("name"):
            continue
        cast.append(
            {
                "name": person["name"],
                "character": person.get("character") or "",
                "photo": _image(person.get("profile_path"), "w185"),
            }
        )
        if len(cast) >= 12:
            break

    galleries = []
    for image in (detail.get("images") or {}).get("backdrops") or []:
        url = _image(image.get("file_path"), "w500")
        if url:
            galleries.append(url)
        if len(galleries) >= 6:
            break

    info = {
        "tmdb_id": detail.get("id"),
        "media_type": media_type,
        "title": detail.get("name") or detail.get("title") or "",
        "original_title": detail.get("original_name") or detail.get("original_title") or "",
        "overview": detail.get("overview") or "",
        "tagline": detail.get("tagline") or "",
        "backdrop": _image(detail.get("backdrop_path"), "w1280"),
        "poster": _image(detail.get("poster_path"), "w342"),
        "rating": round(detail.get("vote_average") or 0, 1) if detail.get("vote_average") else None,
        "vote_count": detail.get("vote_count"),
        "year": _extract_year(detail),
        "genres": [g.get("name") for g in detail.get("genres") or [] if g.get("name")],
        "status": detail.get("status"),
        "runtime": detail.get("runtime") or (detail.get("episode_run_time") or [None])[0],
        "number_of_seasons": detail.get("number_of_seasons"),
        "number_of_episodes": detail.get("number_of_episodes"),
        "certification": _extract_certification(detail),
        "original_language": detail.get("original_language"),
        "networks": [n.get("name") for n in detail.get("networks") or [] if n.get("name")][:2],
        "companies": [c.get("name") for c in detail.get("production_companies") or [] if c.get("name")][:2],
        "cast": cast,
        "crew": _extract_crew(detail),
        "trailer": _extract_trailer(detail),
        "gallery": galleries,
        "imdb_id": (detail.get("external_ids") or {}).get("imdb_id"),
        "tmdb_url": f"https://www.themoviedb.org/{media_type}/{detail.get('id')}",
        "next_air_date": (detail.get("next_episode_to_air") or {}).get("air_date"),
    }
    return info


def _score_candidate(candidate, clean_query, year, media_hint):
    """Heuristic score: exact/substring name match, year match, popularity."""
    name = _normalize(candidate.get("name") or candidate.get("title") or "")
    original = _normalize(candidate.get("original_name") or candidate.get("original_title") or "")
    query = _normalize(clean_query)

    score = 0.0
    if not query:
        return score
    if name == query or original == query:
        score += 100
    elif query in name or name in query or query in original or original in query:
        score += 40

    if year:
        candidate_year = (candidate.get("release_date") or candidate.get("first_air_date") or "")[:4]
        if candidate_year and str(candidate_year) == str(year):
            score += 30

    score += min(candidate.get("popularity") or 0, 500) / 100.0
    score += min(candidate.get("vote_count") or 0, 5000) / 2000.0
    return score


def _find_best_match(clean_query, year, media_hint):
    data = _tmdb_get(
        "/search/multi",
        {"query": clean_query, "language": config.TMDB_LANGUAGE, "include_adult": "false"},
    )
    if not data:
        return None

    candidates = [r for r in data.get("results") or [] if r.get("media_type") in ("movie", "tv")]
    if not candidates:
        return None

    if media_hint in ("movie", "tv"):
        typed = [c for c in candidates if c.get("media_type") == media_hint]
        if typed:
            candidates = typed

    # TMDB search results are already relevance-ranked; the heuristic score
    # only re-orders when a candidate matches name/year significantly better.
    best = max(candidates, key=lambda c: _score_candidate(c, clean_query, year, media_hint))

    # Quality gate: TMDB's fuzzy search can surface completely unrelated
    # titles for obscure queries. Require at least a name overlap (substring
    # match = 40 points); year/popularity alone can never reach 40.
    if _score_candidate(best, clean_query, year, media_hint) < 40:
        logging.info(f"TMDB: best match for '{clean_query}' too weak, skipping")
        return None

    return best


def _cache_get(key):
    with _cache_lock:
        entry = _cache.get(key)
        if not entry:
            return None
        timestamp, value = entry
        if time.time() - timestamp > _CACHE_TTL_S:
            _cache.pop(key, None)
            return None
        return value


def _cache_set(key, value):
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX_ENTRIES:
            oldest = min(_cache, key=lambda k: _cache[k][0])
            _cache.pop(oldest, None)
        _cache[key] = (time.time(), value)


def get_title_info(title, year=None, media_type=None):
    """
    Look up rich metadata for a title on TMDB.

    Args:
        title: Display title (trailing years/suffixes are stripped automatically).
        year: Optional 4-digit year hint to disambiguate remakes.
        media_type: Optional hint, "movie" or "tv"/"series".

    Returns:
        dict with metadata, or None when TMDB is unavailable or has no match.
    """
    clean = clean_title(title)
    if not clean:
        return None

    media_hint = None
    if media_type == "movie":
        media_hint = "movie"
    elif media_type in ("tv", "series"):
        media_hint = "tv"

    cache_key = (clean.lower(), str(year or ""), media_hint or "")
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    best = _find_best_match(clean, year, media_hint)
    if not best:
        logging.info(f"TMDB: no match for '{clean}'")
        return None

    detail = _tmdb_get(
        f"/{best['media_type']}/{best['id']}",
        {
            "language": config.TMDB_LANGUAGE,
            "append_to_response": "credits,external_ids,release_dates,content_ratings",
        },
    )
    if not detail:
        return None
    detail["media_type"] = best["media_type"]

    # Images and videos are language-filtered by append_to_response, which
    # hides most backdrops/trailers for non-English titles. Fetch them
    # unfiltered so the gallery and trailer always have content.
    images = _tmdb_get(f"/{best['media_type']}/{best['id']}/images")
    if images:
        detail["images"] = images
    videos = _tmdb_get(f"/{best['media_type']}/{best['id']}/videos")
    if videos:
        detail["videos"] = videos

    info = _build_info(detail)
    _cache_set(cache_key, info)
    return info