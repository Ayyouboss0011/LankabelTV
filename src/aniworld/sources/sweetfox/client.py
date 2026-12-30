import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs

import requests

from ... import config, tmdb
from ..base import MediaRef, normalize_media_type
from .players import PLAYERS, UI_PROVIDER_LABELS

_UHD_TTL = 3600.0
_UHD_CACHE_LOCK = threading.Lock()
_UHD_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}


def _empty_uhd() -> Dict[str, Any]:
    return {
        "movies": set(),
        "tv": {},
        "ns_movies": set(),
        "ns_tv": {},
        "tv_titles": set(),
    }


def _parse_uhd_episode_map(items: Any) -> Tuple[Dict[int, Dict[int, set]], set]:
    by_title: Dict[int, Dict[int, set]] = {}
    titles: set = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        try:
            title_id = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        titles.add(title_id)
        seasons: Dict[int, set] = {}
        for season_key, episodes in (item.get("eps") or {}).items():
            try:
                season_num = int(season_key)
            except (TypeError, ValueError):
                continue
            season_eps = set()
            for episode in episodes or []:
                try:
                    season_eps.add(int(episode))
                except (TypeError, ValueError):
                    continue
            if season_eps:
                seasons[season_num] = season_eps
        by_title[title_id] = seasons
    return by_title, titles


def _parse_uhd(raw: Dict[str, Any]) -> Dict[str, Any]:
    data = _empty_uhd()
    for movie_id in raw.get("movies") or []:
        try:
            data["movies"].add(int(movie_id))
        except (TypeError, ValueError):
            continue
    data["tv"], data["tv_titles"] = _parse_uhd_episode_map(raw.get("tv"))

    ns = raw.get("ns") or {}
    for movie_id in ns.get("movies") or []:
        try:
            data["ns_movies"].add(int(movie_id))
        except (TypeError, ValueError):
            continue
    ns_tv, ns_titles = _parse_uhd_episode_map(ns.get("tv"))
    data["ns_tv"] = ns_tv
    data["ns_titles"] = ns_titles
    return data


def is_sweetfox_url(value: Any) -> bool:
    text = str(value or "").strip()
    if text.startswith("sweetfox:"):
        return True
    lowered = text.lower()
    return "sweetfox.st" in lowered and (
        "/title/" in lowered or "#watch/" in lowered
    )


def make_series_url(media_type: str, tmdb_id: int) -> str:
    if normalize_media_type(media_type) == "movie":
        return f"sweetfox:movie:{int(tmdb_id)}"
    return f"sweetfox:tv:{int(tmdb_id)}"


def make_sweetfox_url(
    media_type: str, tmdb_id: int, season: Optional[int] = None, episode: Optional[int] = None
) -> str:
    if normalize_media_type(media_type) == "movie":
        return f"sweetfox:movie:{int(tmdb_id)}"
    return f"sweetfox:tv:{int(tmdb_id)}:{int(season or 1)}:{int(episode or 1)}"


def parse_sweetfox_url(value: Any) -> Optional[MediaRef]:
    text = str(value or "").strip()
    parts = text.split(":")
    if parts and parts[0].lower() == "sweetfox":
        if len(parts) >= 3 and parts[1].lower() == "movie" and parts[2].isdigit():
            return MediaRef("movie", int(parts[2]), 0, 1)
        if (
            len(parts) >= 3
            and parts[1].lower() in ("tv", "series")
            and parts[2].isdigit()
        ):
            season = int(parts[3]) if len(parts) >= 5 and parts[3].isdigit() else 1
            episode = int(parts[4]) if len(parts) >= 5 and parts[4].isdigit() else 1
            return MediaRef("tv", int(parts[2]), season, episode)
        return None

    raw = text
    if "sweetfox.st" in raw.lower():
        watch = re.search(
            r"#watch/(movie|tv)/(\d+)(?:\?([^#]*))?", raw, re.IGNORECASE
        )
        if watch:
            kind = watch.group(1).lower()
            tmdb_id = int(watch.group(2))
            params = parse_qs(watch.group(3) or "")
            if kind == "movie":
                return MediaRef("movie", tmdb_id, 0, 1)
            season = int((params.get("s") or ["1"])[0])
            episode = int((params.get("e") or ["1"])[0])
            return MediaRef("tv", tmdb_id, season, episode)
        title = re.search(
            r"/title/(movie|tv)/(\d+)", raw, re.IGNORECASE
        )
        if title:
            kind = title.group(1).lower()
            tmdb_id = int(title.group(2))
            return MediaRef(kind, tmdb_id, 0 if kind == "movie" else 1, 1)
    return None


class SweetFoxClient:
    def __init__(self, base_url: Optional[str] = None):
        self.base_url = (base_url or config.SWEETFOX_BASE_URL).rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
            }
        )
        self._details_cache: Dict[str, Optional[Dict[str, Any]]] = {}
        self._seasons_cache: Dict[str, Dict[int, List[Dict[str, Any]]]] = {}
        self._uhd_data: Optional[Dict[str, Any]] = None

    def is_available(self) -> bool:
        return tmdb.is_configured()

    def _fetch_uhd(self) -> Dict[str, Any]:
        now = time.time()
        with _UHD_CACHE_LOCK:
            data = _UHD_CACHE.get("data")
            if data and now - float(_UHD_CACHE.get("ts") or 0) < _UHD_TTL:
                return data
        try:
            response = self.session.get(
                f"{self.base_url}/data/uhd.json",
                timeout=config.SWEETFOX_REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            parsed = _parse_uhd(response.json())
            with _UHD_CACHE_LOCK:
                _UHD_CACHE["ts"] = now
                _UHD_CACHE["data"] = parsed
            return parsed
        except Exception as err:
            logging.warning("SweetFox: failed to load 4K manifest: %s", err)
            with _UHD_CACHE_LOCK:
                if _UHD_CACHE.get("data"):
                    return _UHD_CACHE["data"]
            return _empty_uhd()

    @property
    def uhd_data(self) -> Dict[str, Any]:
        if self._uhd_data is None:
            self._uhd_data = self._fetch_uhd()
        return self._uhd_data

    def is_uhd(
        self,
        media_type: str,
        tmdb_id: int,
        season: Optional[int] = None,
        episode: Optional[int] = None,
    ) -> bool:
        data = self.uhd_data
        try:
            tmdb_id = int(tmdb_id)
        except (TypeError, ValueError):
            return False
        if normalize_media_type(media_type) == "movie":
            return tmdb_id in data["movies"] or tmdb_id in data["ns_movies"]
        if season is None:
            return tmdb_id in data["tv_titles"] or tmdb_id in data.get("ns_titles", set())
        try:
            season_num = int(season)
            episode_num = int(episode or 0)
        except (TypeError, ValueError):
            return False
        return bool(
            episode_num in data["tv"].get(tmdb_id, {}).get(season_num, set())
            or episode_num in data["ns_tv"].get(tmdb_id, {}).get(season_num, set())
        )

    def quality_hints(
        self,
        media_type: str,
        tmdb_id: int,
        season: Optional[int] = None,
        episode: Optional[int] = None,
    ) -> Dict[str, str]:
        uhd = self.is_uhd(media_type, tmdb_id, season, episode)
        brand_hint = "4K/HEVC" if uhd else "1080p"
        hints = {"Auto": "best"}
        for player in PLAYERS:
            if player.family == "brand":
                hints[player.label] = brand_hint
            elif player.key == "vidrift":
                hints[player.label] = "1080p"
            elif player.key == "vidora":
                hints[player.label] = "HD"
            elif player.key == "vidlink":
                hints[player.label] = "720p"
            else:
                hints[player.label] = "varies"
        return hints

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return []
        if not tmdb.is_configured():
            logging.warning("SweetFox search skipped: TMDB is not configured")
            return []
        rows = tmdb.search_multi(query, limit=max(limit * 2, 20))
        results: List[Dict[str, Any]] = []
        seen = set()
        for row in rows:
            tmdb_type = row.get("media_type")
            if tmdb_type not in ("movie", "tv"):
                continue
            tmdb_id = row.get("id")
            if tmdb_id is None:
                continue
            try:
                tmdb_id = int(tmdb_id)
            except (TypeError, ValueError):
                continue
            key = (tmdb_type, tmdb_id)
            if key in seen:
                continue
            seen.add(key)
            title = row.get("title") or row.get("name") or ""
            if not title:
                continue
            date = row.get("release_date") or row.get("first_air_date") or ""
            year = date[:4] if date else ""
            poster_path = row.get("poster_path") or ""
            cover = (
                f"{config.TMDB_IMAGE_BASE}/w500{poster_path}"
                if poster_path
                else ""
            )
            media_type = "movie" if tmdb_type == "movie" else "series"
            uhd = self.is_uhd(tmdb_type, tmdb_id)
            pseudo = make_series_url(tmdb_type, tmdb_id)
            results.append(
                {
                    "name": title,
                    "title": title,
                    "year": year,
                    "productionYear": year,
                    "link": pseudo,
                    "url": pseudo,
                    "site": "sweetfox",
                    "base_url": "",
                    "stream_path": "",
                    "cover": cover,
                    "description": row.get("overview") or "",
                    "media_type": media_type,
                    "rating": row.get("vote_average"),
                    "release_date": date,
                    "tmdb_id": tmdb_id,
                    "is_uhd": uhd,
                    "flag": "4K" if uhd else "",
                }
            )
            if len(results) >= limit:
                break
        return results

    def get_details(self, media_type: str, tmdb_id: int) -> Optional[Dict[str, Any]]:
        kind = "tv" if normalize_media_type(media_type) == "tv" else "movie"
        key = f"{kind}:{int(tmdb_id)}"
        if key in self._details_cache:
            return self._details_cache[key]
        raw = tmdb.get_media_detail(kind, int(tmdb_id))
        if not raw:
            self._details_cache[key] = None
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
            "backdrop": f"{config.TMDB_IMAGE_BASE}/w1280{backdrop_path}" if backdrop_path else "",
            "rating": raw.get("vote_average"),
            "media_type": kind,
            "tmdb_id": int(tmdb_id),
            "seasons": raw.get("seasons") or [],
            "is_uhd": self.is_uhd(kind, int(tmdb_id)),
            "original_language": raw.get("original_language") or "",
        }
        self._details_cache[key] = details
        return details

    def get_title(self, ref: MediaRef) -> str:
        details = self.get_details(ref.media_type, ref.tmdb_id)
        if details and details.get("title"):
            return details["title"]
        return f"SweetFox {ref.tmdb_id}"

    def _season_episodes(
        self, tmdb_id: int, season_number: int
    ) -> List[Dict[str, Any]]:
        raw = tmdb.get_season_detail(tmdb_id, season_number)
        if not raw:
            return []
        episodes = []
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
                    "url": make_sweetfox_url("tv", tmdb_id, season_number, ep_num),
                    "languages": ["Original"],
                    "language_codes": ["original"],
                    "providers": list(UI_PROVIDER_LABELS),
                    "quality_hints": self.quality_hints(
                        "tv", tmdb_id, season_number, ep_num
                    ),
                    "is_uhd": self.is_uhd("tv", tmdb_id, season_number, ep_num),
                }
            )
        episodes.sort(key=lambda e: e["episode"])
        return episodes

    def get_episodes(
        self, media_type: str, tmdb_id: int, fallback_title: Optional[str] = None
    ) -> Tuple[Dict[int, List[Dict[str, Any]]], str]:
        ref = MediaRef(
            "tv" if normalize_media_type(media_type) == "tv" else "movie",
            int(tmdb_id),
            0 if normalize_media_type(media_type) != "tv" else 1,
            1,
        )
        details = self.get_details(ref.media_type, ref.tmdb_id)
        title = (details or {}).get("title") or fallback_title or f"SweetFox {ref.tmdb_id}"
        slug = f"sweetfox-{ref.tmdb_id}"

        if ref.is_movie:
            return (
                {
                    0: [
                        {
                            "season": 0,
                            "episode": 1,
                            "title": title,
                            "url": ref.pseudo_url,
                            "languages": ["Original"],
                            "language_codes": ["original"],
                            "providers": list(UI_PROVIDER_LABELS),
                            "quality_hints": self.quality_hints(
                                "movie", ref.tmdb_id
                            ),
                            "is_uhd": self.is_uhd("movie", ref.tmdb_id),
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

        cache_key = f"{ref.tmdb_id}"
        if cache_key not in self._seasons_cache:
            with ThreadPoolExecutor(max_workers=min(6, len(season_numbers))) as pool:
                fetched = list(
                    pool.map(
                        lambda s: (s, self._season_episodes(ref.tmdb_id, s)),
                        season_numbers,
                    )
                )
            self._seasons_cache[cache_key] = {s: eps for s, eps in fetched}
        episodes_by_season = {
            s: eps for s, eps in self._seasons_cache[cache_key].items() if eps
        }
        if not episodes_by_season:
            episodes_by_season = {1: []}
        return episodes_by_season, slug


__all__ = [
    "SweetFoxClient",
    "is_sweetfox_url",
    "parse_sweetfox_url",
    "make_sweetfox_url",
    "make_series_url",
]
