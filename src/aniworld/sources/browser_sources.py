import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import config, tmdb
from .base import MediaRef, normalize_media_type
from .sweetfox.players import PlayerDefinition
from .sweetfox.resolver import (
    ResolvedStream,
    _BROWSER_LOCK,
    _USER_AGENT,
    _base_headers,
    _browser_args,
    _cookies_for,
    _ensure_display,
    _fetch_text,
    _is_hls_url,
    _is_mp4_url,
    _manifest_to_stream,
    _quality_from_dimensions,
    _video_info,
)

_RESOLVE_CACHE_TTL = 60.0
_RESOLVE_FAILURE_TTL = 30.0
_CACHE_LOCK = threading.Lock()
_RESOLVE_CACHE: Dict[Tuple[str, str], Tuple[float, Optional[ResolvedStream]]] = {}
_DETAIL_CACHE: Dict[str, Optional[Dict[str, Any]]] = {}
_SEASON_CACHE: Dict[str, Dict[int, List[Dict[str, Any]]]] = {}


@dataclass(frozen=True)
class BrowserSourceDefinition:
    key: str
    label: str
    base_url: str
    headed: bool
    timeout: int
    watch_url: Callable[[MediaRef], str]
    profile_subdir: Optional[str] = None


def _cinejoy_watch_url(ref: MediaRef) -> str:
    if ref.is_movie:
        return f"https://cinejoy.pk/watch/movie/{ref.tmdb_id}"
    return f"https://cinejoy.pk/watch/tv/{ref.tmdb_id}/{ref.season}/{ref.episode}"


def _cinelite_watch_url(ref: MediaRef) -> str:
    base = "https://embed.cinelite.st"
    if ref.is_movie:
        return f"{base}/{ref.tmdb_id}"
    return f"{base}/{ref.tmdb_id}/{ref.season}/{ref.episode}"


BROWSER_SOURCES: Dict[str, BrowserSourceDefinition] = {
    "cinejoy": BrowserSourceDefinition(
        key="cinejoy",
        label="Cinejoy",
        base_url="https://cinejoy.pk",
        headed=False,
        timeout=25,
        watch_url=_cinejoy_watch_url,
    ),
    "cinelite": BrowserSourceDefinition(
        key="cinelite",
        label="CineLite",
        base_url="https://embed.cinelite.st",
        headed=True,
        timeout=70,
        watch_url=_cinelite_watch_url,
        profile_subdir="cinelite-browser",
    ),
}

BROWSER_SOURCE_LABELS = {key: src.label for key, src in BROWSER_SOURCES.items()}


def make_browser_source_url(
    source_key: str,
    media_type: str,
    tmdb_id: int,
    season: Optional[int] = None,
    episode: Optional[int] = None,
) -> str:
    if normalize_media_type(media_type) == "movie":
        return f"{source_key}:movie:{int(tmdb_id)}"
    return (
        f"{source_key}:tv:{int(tmdb_id)}:{int(season or 1)}:"
        f"{int(episode or 1)}"
    )


def make_browser_source_series_url(
    source_key: str, media_type: str, tmdb_id: int
) -> str:
    if normalize_media_type(media_type) == "movie":
        return f"{source_key}:movie:{int(tmdb_id)}"
    return f"{source_key}:tv:{int(tmdb_id)}"


def parse_browser_source_url(value: Any) -> Optional[Tuple[str, MediaRef]]:
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) < 3 or parts[0] not in BROWSER_SOURCES:
        return None
    source_key = parts[0]
    kind = parts[1].lower()
    if kind == "movie" and parts[2].isdigit():
        return source_key, MediaRef("movie", int(parts[2]), 0, 1)
    if kind in ("tv", "series") and parts[2].isdigit():
        season = int(parts[3]) if len(parts) >= 5 and parts[3].isdigit() else 1
        episode = int(parts[4]) if len(parts) >= 5 and parts[4].isdigit() else 1
        return source_key, MediaRef("tv", int(parts[2]), season, episode)
    return None


def is_browser_source_url(value: Any) -> bool:
    return parse_browser_source_url(value) is not None


def search_browser_source(
    source_key: str, query: str, limit: int = 20
) -> List[Dict[str, Any]]:
    source = BROWSER_SOURCES.get(source_key)
    if not source:
        return []
    query = (query or "").strip()
    if not query or not tmdb.is_configured():
        return []
    rows = tmdb.search_multi(query, limit=max(limit * 2, 20))
    results: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        tmdb_type = row.get("media_type")
        if tmdb_type not in ("movie", "tv"):
            continue
        try:
            tmdb_id = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        if (tmdb_type, tmdb_id) in seen:
            continue
        seen.add((tmdb_type, tmdb_id))
        title = row.get("title") or row.get("name") or ""
        if not title:
            continue
        date = row.get("release_date") or row.get("first_air_date") or ""
        year = date[:4] if date else ""
        poster_path = row.get("poster_path") or ""
        cover = (
            f"{config.TMDB_IMAGE_BASE}/w500{poster_path}" if poster_path else ""
        )
        media_type = "movie" if tmdb_type == "movie" else "series"
        pseudo = make_browser_source_series_url(source_key, tmdb_type, tmdb_id)
        results.append(
            {
                "name": title,
                "title": title,
                "year": year,
                "productionYear": year,
                "link": pseudo,
                "url": pseudo,
                "site": source_key,
                "base_url": "",
                "stream_path": "",
                "cover": cover,
                "description": row.get("overview") or "",
                "media_type": media_type,
                "rating": row.get("vote_average"),
                "release_date": date,
                "tmdb_id": tmdb_id,
                "is_uhd": False,
                "flag": "",
            }
        )
        if len(results) >= limit:
            break
    return results


def get_browser_source_details(
    source_key: str, media_type: str, tmdb_id: int
) -> Optional[Dict[str, Any]]:
    if source_key not in BROWSER_SOURCES:
        return None
    kind = "tv" if normalize_media_type(media_type) == "tv" else "movie"
    key = f"{kind}:{int(tmdb_id)}"
    if key in _DETAIL_CACHE:
        return _DETAIL_CACHE[key]
    raw = tmdb.get_media_detail(kind, int(tmdb_id))
    if not raw:
        _DETAIL_CACHE[key] = None
        return None
    title = raw.get("title") or raw.get("name") or f"TMDB {tmdb_id}"
    date = raw.get("release_date") or raw.get("first_air_date") or ""
    poster_path = raw.get("poster_path") or ""
    backdrop_path = raw.get("backdrop_path") or ""
    details = {
        "title": title,
        "name": title,
        "year": date[:4] if date else "",
        "release_date": date,
        "overview": raw.get("overview") or "",
        "cover": f"{config.TMDB_IMAGE_BASE}/w500{poster_path}" if poster_path else "",
        "backdrop": (
            f"{config.TMDB_IMAGE_BASE}/w1280{backdrop_path}"
            if backdrop_path
            else ""
        ),
        "rating": raw.get("vote_average"),
        "media_type": kind,
        "tmdb_id": int(tmdb_id),
        "seasons": raw.get("seasons") or [],
        "original_language": raw.get("original_language") or "",
        "is_uhd": False,
    }
    _DETAIL_CACHE[key] = details
    return details


def _browser_providers_and_hints() -> Tuple[List[str], Dict[str, str]]:
    return ["Auto"], {"Auto": "best"}


def _season_episodes(
    source_key: str, tmdb_id: int, season_number: int
) -> List[Dict[str, Any]]:
    raw = tmdb.get_season_detail(tmdb_id, season_number)
    if not raw:
        return []
    providers, hints = _browser_providers_and_hints()
    episodes: List[Dict[str, Any]] = []
    for episode in raw.get("episodes") or []:
        ep_num = episode.get("episode_number")
        if ep_num is None:
            continue
        try:
            ep_num = int(ep_num)
        except (TypeError, ValueError):
            continue
        episodes.append(
            {
                "season": int(season_number),
                "episode": ep_num,
                "title": episode.get("name") or f"Episode {ep_num}",
                "url": make_browser_source_url(
                    source_key, "tv", tmdb_id, season_number, ep_num
                ),
                "languages": ["Original"],
                "language_codes": ["original"],
                "providers": list(providers),
                "quality_hints": dict(hints),
                "is_uhd": False,
            }
        )
    episodes.sort(key=lambda e: e["episode"])
    return episodes


def get_browser_source_episodes(
    source_key: str,
    media_type: str,
    tmdb_id: int,
    fallback_title: Optional[str] = None,
) -> Tuple[Dict[int, List[Dict[str, Any]]], str]:
    details = get_browser_source_details(source_key, media_type, tmdb_id)
    title = (details or {}).get("title") or fallback_title or f"TMDB {tmdb_id}"
    slug = f"{source_key}-{int(tmdb_id)}"
    providers, hints = _browser_providers_and_hints()
    if normalize_media_type(media_type) != "tv":
        return (
            {
                0: [
                    {
                        "season": 0,
                        "episode": 1,
                        "title": title,
                        "url": make_browser_source_url(source_key, "movie", tmdb_id),
                        "languages": ["Original"],
                        "language_codes": ["original"],
                        "providers": list(providers),
                        "quality_hints": dict(hints),
                        "is_uhd": False,
                    }
                ]
            },
            slug,
        )
    seasons_raw = (details or {}).get("seasons") or []
    season_numbers = []
    for season in seasons_raw:
        number = season.get("season_number")
        if number is None:
            continue
        try:
            season_numbers.append(int(number))
        except (TypeError, ValueError):
            continue
    if not season_numbers:
        season_numbers = [1]
    season_numbers = sorted(set(season_numbers))
    cache_key = f"{source_key}:{int(tmdb_id)}"
    if cache_key not in _SEASON_CACHE:
        with ThreadPoolExecutor(max_workers=min(6, len(season_numbers))) as pool:
            fetched = list(
                pool.map(
                    lambda s: (
                        s,
                        _season_episodes(source_key, int(tmdb_id), s),
                    ),
                    season_numbers,
                )
            )
        _SEASON_CACHE[cache_key] = {s: eps for s, eps in fetched}
    episodes_by_season = {
        s: eps for s, eps in _SEASON_CACHE[cache_key].items() if eps
    }
    if not episodes_by_season:
        episodes_by_season = {1: []}
    return episodes_by_season, slug


def _profile_dir(source: BrowserSourceDefinition) -> str:
    configured = os.environ.get("BROWSER_SOURCE_PROFILE_DIR")
    if configured:
        root = configured
    elif os.path.isdir("/app/data"):
        root = "/app/data"
    else:
        root = os.path.join(os.path.expanduser("~"), ".aniworld")
    path = os.path.join(root, source.profile_subdir or source.key)
    os.makedirs(path, exist_ok=True)
    return path


def _cache_get(key: Tuple[str, str]) -> Tuple[bool, Optional[ResolvedStream]]:
    with _CACHE_LOCK:
        entry = _RESOLVE_CACHE.get(key)
        if not entry:
            return False, None
        timestamp, value = entry
        ttl = _RESOLVE_CACHE_TTL if value is not None else _RESOLVE_FAILURE_TTL
        if time.time() - timestamp > ttl:
            _RESOLVE_CACHE.pop(key, None)
            return False, None
        return True, value


def _cache_set(key: Tuple[str, str], value: Optional[ResolvedStream]) -> None:
    with _CACHE_LOCK:
        _RESOLVE_CACHE[key] = (time.time(), value)


def _capture_stream(
    source: BrowserSourceDefinition, ref: MediaRef
) -> Optional[ResolvedStream]:
    from playwright.sync_api import sync_playwright

    watch_url = source.watch_url(ref)
    headed = source.headed
    display = None
    if headed:
        display = _ensure_display()
        if not display:
            logging.warning(
                "Browser source %s needs a display (Xvfb) for playback",
                source.label,
            )
            return None

    p = sync_playwright().start()
    browser = None
    context = None
    try:
        if headed:
            context = p.chromium.launch_persistent_context(
                _profile_dir(source),
                headless=False,
                args=_browser_args(),
                viewport={"width": 1400, "height": 900},
                env={**os.environ, "DISPLAY": display},
            )
        else:
            browser = p.chromium.launch(headless=True, args=_browser_args())
            context = browser.new_context(
                user_agent=_USER_AGENT,
                viewport={"width": 1400, "height": 900},
                extra_http_headers={"Referer": f"{source.base_url}/"},
            )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        pages = list(context.pages)
        page = pages[0] if pages else context.new_page()
        for other in pages[1:]:
            try:
                other.close()
            except Exception:
                pass

        manifest_urls: List[str] = []
        direct_urls: List[str] = []
        seen_manifest = set()
        seen_direct = set()

        def on_response(response: Any) -> None:
            try:
                url = response.url
                if not url or url.startswith("blob:") or response.status >= 400:
                    return
                content_type = (response.headers.get("content-type") or "").lower()
                if _is_hls_url(url, content_type):
                    if url not in seen_manifest:
                        seen_manifest.add(url)
                        manifest_urls.append(url)
                elif _is_mp4_url(url, content_type):
                    if url not in seen_direct:
                        seen_direct.add(url)
                        direct_urls.append(url)
            except Exception:
                pass

        context.on("response", on_response)

        try:
            page.goto(
                watch_url,
                wait_until="domcontentloaded",
                timeout=max(source.timeout * 1000, 45000),
            )
        except Exception as err:
            logging.debug(
                "Browser source %s navigation issue: %s", source.label, err
            )

        deadline = time.monotonic() + source.timeout
        while time.monotonic() < deadline:
            try:
                page.wait_for_timeout(500)
            except Exception:
                break
            if manifest_urls or direct_urls:
                try:
                    page.wait_for_timeout(3000)
                except Exception:
                    pass
                break
            info = _video_info(page)
            if info.get("ready", 0) >= 2 and info.get("src"):
                try:
                    page.wait_for_timeout(1000)
                except Exception:
                    pass
                break

        page_url = page.url or watch_url
        video_info = _video_info(page)
        logging.debug(
            "Browser source %s: manifests=%d direct=%d video=%s page=%s",
            source.label,
            len(manifest_urls),
            len(direct_urls),
            video_info,
            page_url,
        )
        player = PlayerDefinition(source.key, source.label, "browser")
        candidates: List[ResolvedStream] = []
        for manifest_url in list(manifest_urls)[:10]:
            headers = _base_headers(page_url, _cookies_for(context, manifest_url))
            text = _fetch_text(context, manifest_url, headers)
            candidate = _manifest_to_stream(
                manifest_url,
                text or "",
                headers,
                player,
                page_url,
                video_info,
            )
            logging.debug(
                "Browser source %s: manifest %s -> candidate=%s",
                source.label,
                manifest_url[:120],
                bool(candidate),
            )
            if candidate:
                candidates.append(candidate)

        for direct_url in list(direct_urls)[:6]:
            headers = _base_headers(page_url, _cookies_for(context, direct_url))
            width, height = _quality_from_dimensions(
                video_info.get("width"), video_info.get("height")
            )
            candidates.append(
                ResolvedStream(
                    provider=source.label,
                    provider_key=source.key,
                    url=direct_url,
                    headers=headers,
                    media_type="mp4",
                    width=width,
                    height=height,
                    page_url=page_url,
                )
            )

        unique: Dict[str, ResolvedStream] = {}
        for candidate in candidates:
            existing = unique.get(candidate.url)
            if existing is None or candidate.score() > existing.score():
                unique[candidate.url] = candidate
        if not unique:
            return None
        best = max(unique.values(), key=lambda item: item.score())
        logging.info(
            "Browser source %s resolved via %s (%s)",
            source.label,
            best.provider,
            best.quality_text,
        )
        return best
    finally:
        try:
            if context is not None:
                context.close()
        except Exception:
            pass
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        try:
            p.stop()
        except Exception:
            pass


def resolve_browser_source(
    source_key: str,
    ref: MediaRef,
    progress: Optional[Callable[[str], None]] = None,
) -> Optional[ResolvedStream]:
    source = BROWSER_SOURCES.get(source_key)
    if not source:
        return None
    cache_key = (source_key, ref.cache_key)
    cached, value = _cache_get(cache_key)
    if cached:
        return value
    if progress:
        try:
            progress(f"{source.label}: Resolving stream...")
        except Exception:
            pass
    result: Optional[ResolvedStream] = None
    with _BROWSER_LOCK:
        try:
            result = _capture_stream(source, ref)
        except Exception as err:
            logging.warning(
                "Browser source %s failed for %s: %s",
                source.label,
                ref.cache_key,
                err,
            )
            result = None
    _cache_set(cache_key, result)
    return result


__all__ = [
    "BROWSER_SOURCES",
    "BROWSER_SOURCE_LABELS",
    "BrowserSourceDefinition",
    "make_browser_source_url",
    "make_browser_source_series_url",
    "parse_browser_source_url",
    "is_browser_source_url",
    "search_browser_source",
    "get_browser_source_details",
    "get_browser_source_episodes",
    "resolve_browser_source",
]
