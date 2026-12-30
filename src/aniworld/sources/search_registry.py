"""Unified search-source registry for the LankabelTV web interface.

Every catalogue the search can query lives here as a ``SearchSource``
entry. Adding a new provider is a one-line registry addition: the
``/api/search`` endpoint and the web UI pick it up automatically
(no frontend changes, no manual source selection on the start page).

Each source search function receives the raw keyword and returns a list
of normalised result dicts with at least:

- ``name``  – display name
- ``link``  – slug, absolute URL or pseudo-URL (``sweetfox:movie:123``)
- ``site``  – registry key of the source
- ``base_url`` / ``stream_path`` – used to build full URLs for slug links
- optional: ``cover``, ``productionYear``/``year``, ``media_type``,
  ``description``, ``rating``, ``tmdb_id``, ``is_uhd``

All imports of the individual clients happen lazily inside the search
functions so importing this module stays cheap and side-effect free.
"""

import logging
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import config

logger = logging.getLogger(__name__)

# Values of the API ``site`` parameter that mean "search everything".
UNIFIED_SITE_VALUES = {"both", "all", ""}

# Legacy aliases from the old single-source radio buttons.
SOURCE_ALIASES = {"movies": "megakino"}

# Wall-clock budget for one unified search. Individual source requests
# keep their own (shorter) HTTP timeouts; this only bounds the merge.
UNIFIED_SEARCH_TIMEOUT = 20.0

# Maximum number of results the unified search returns in total. Sources
# are interleaved round-robin so the cap never wipes out a whole catalogue.
UNIFIED_SEARCH_MAX_RESULTS = 80


@dataclass(frozen=True)
class SearchSource:
    """One searchable catalogue."""

    key: str  # stable API identifier, also used as result ``site``
    label: str  # human name shown in the UI
    kind: str  # "site" | "catalog" | "browser" (informational)
    search: Callable[[str], List[Dict[str, Any]]]
    limit: int = 20  # max results kept from this source per search
    # Audio/subtitle languages the catalogue offers, e.g. ("de", "en") for
    # German dub/sub plus English, or ("original",) for foreign-language
    # catalogues without German. Drives the DE badge and language filter.
    languages: Tuple[str, ...] = ("original",)

    @property
    def is_german(self) -> bool:
        """True when the catalogue offers German audio or subtitles."""
        return "de" in self.languages


# ----------------------------------------------------------------------
# Source search functions (normalise their client output)
# ----------------------------------------------------------------------

def _as_result_list(value: Any) -> List[Dict[str, Any]]:
    """Coerce ``search_anime`` output (Union[str, List]) to a result list."""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _search_aniworld(keyword: str) -> List[Dict[str, Any]]:
    from ..search import search_anime

    results = _as_result_list(
        search_anime(keyword=keyword, only_return=True, site="aniworld.to")
    )
    for anime in results:
        anime["site"] = "aniworld.to"
        anime["base_url"] = config.ANIWORLD_TO
        anime["stream_path"] = "anime/stream"
    return results


def _search_sto(keyword: str) -> List[Dict[str, Any]]:
    from ..search import search_anime

    results = _as_result_list(
        search_anime(keyword=keyword, only_return=True, site="s.to")
    )
    for anime in results:
        anime["site"] = "s.to"
        anime["base_url"] = config.S_TO
        slug = anime.get("link", "")
        # s.to suggest results may already carry the "serie/" path.
        anime["stream_path"] = "" if slug.startswith("serie/") else "serie/stream"
    return results


def _search_megakino(keyword: str) -> List[Dict[str, Any]]:
    from ..megakino.megakino import MegakinoClient

    client = MegakinoClient()
    results = client.search(keyword)
    for result in results:
        result["site"] = "megakino"
        result["base_url"] = client.base_url
        result["stream_path"] = ""
        result["link"] = result.get("url", "")
    return results


def _search_streamcloud(keyword: str) -> List[Dict[str, Any]]:
    from ..streamcloud.streamcloud import StreamCloudClient

    client = StreamCloudClient()
    results = client.search(keyword)
    for result in results:
        result["site"] = "streamcloud"
        result["base_url"] = ""
        result["stream_path"] = ""
        result["link"] = result.get("url", "")
    return results


def _search_filmpalast(keyword: str) -> List[Dict[str, Any]]:
    from ..filmpalast.filmpalast import FilmpalastClient

    client = FilmpalastClient()
    results = client.search(keyword)
    for result in results:
        result["site"] = "filmpalast"
        result["base_url"] = ""
        result["stream_path"] = ""
        result["link"] = result.get("url", "")
    return results


def _search_sweetfox(keyword: str) -> List[Dict[str, Any]]:
    from .sweetfox.client import SweetFoxClient

    return SweetFoxClient().search(keyword)


def _make_browser_search(source_key: str):
    """Build a search function for a TMDB-keyed browser source."""
    from .browser_sources import search_browser_source

    def _search(keyword: str) -> List[Dict[str, Any]]:
        return search_browser_source(source_key, keyword, limit=20)

    return _search


# ----------------------------------------------------------------------
# Registry — add new providers here, one entry each
# ----------------------------------------------------------------------

SEARCH_SOURCES: List[SearchSource] = [
    # German dub + German sub + English sub (aniworld language codes 1/2/3).
    SearchSource("aniworld.to", "AniWorld", "site", _search_aniworld, limit=15,
                 languages=("de", "en")),
    # German dub + English dub + German sub.
    SearchSource("s.to", "S.to", "site", _search_sto, limit=15,
                 languages=("de", "en")),
    # German movies and series portal.
    SearchSource("megakino", "MegaKino", "catalog", _search_megakino, limit=20,
                 languages=("de",)),
    # German-only catalogue (German-dubbed movies).
    SearchSource("streamcloud", "StreamCloud", "catalog", _search_streamcloud, limit=15,
                 languages=("de",)),
    # German movies + series site.
    SearchSource("filmpalast", "Filmpalast", "catalog", _search_filmpalast, limit=15,
                 languages=("de",)),
    # TMDB-keyed catalogues: original audio, no German guarantee.
    SearchSource("sweetfox", "SweetFox", "catalog", _search_sweetfox, limit=15),
    SearchSource("cinejoy", "Cinejoy", "browser", _make_browser_search("cinejoy"), limit=8),
    SearchSource("cinelite", "CineLite", "browser", _make_browser_search("cinelite"), limit=8),
]

SEARCH_SOURCE_BY_KEY: Dict[str, SearchSource] = {
    source.key: source for source in SEARCH_SOURCES
}


def get_source(key: str) -> Optional[SearchSource]:
    """Look up a source by key (aliases resolved), else ``None``."""
    key = SOURCE_ALIASES.get(key, key)
    return SEARCH_SOURCE_BY_KEY.get(key)


def resolve_site(site: Optional[str]) -> Tuple[str, Optional[SearchSource]]:
    """Map an API ``site`` parameter to ``("unified", None)`` or ``("single", source)``.

    Unknown values fall back to the aniworld.to single-source search,
    matching the historical default of the endpoint.
    """
    site = (site or "both").strip()
    if site in UNIFIED_SITE_VALUES:
        return "unified", None
    site = SOURCE_ALIASES.get(site, site)
    source = SEARCH_SOURCE_BY_KEY.get(site)
    if source is None:
        logger.debug("Unknown search site %r, falling back to aniworld.to", site)
        source = SEARCH_SOURCE_BY_KEY["aniworld.to"]
    return "single", source


def search_source(source: SearchSource, keyword: str) -> List[Dict[str, Any]]:
    """Run one source, swallowing (and logging) its errors."""
    try:
        results = source.search(keyword) or []
    except Exception as err:  # noqa: BLE001 - one source must never break the search
        logger.warning("Search source %s failed for %r: %s", source.key, keyword, err)
        return []
    if source.limit:
        results = results[: source.limit]
    return results


def search_all(
    keyword: str,
    sources: Optional[List[SearchSource]] = None,
    timeout: float = UNIFIED_SEARCH_TIMEOUT,
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Search all (or selected) sources in parallel and merge the results.

    Returns ``(merged_results, errors)`` where ``errors`` maps a source
    key to a short failure reason (``"timeout"`` or the exception text).
    Sources that do not answer within ``timeout`` seconds are skipped so
    one slow catalogue can never block the whole search. Results are
    merged in registry order and deduplicated by ``link``.
    """
    sources = list(sources if sources is not None else SEARCH_SOURCES)
    results_by_key: Dict[str, List[Dict[str, Any]]] = {}
    errors: Dict[str, str] = {}

    pool = ThreadPoolExecutor(
        max_workers=max(1, len(sources)), thread_name_prefix="unified-search"
    )
    try:
        futures = {
            pool.submit(search_source, source, keyword): source for source in sources
        }
        done, not_done = wait(futures, timeout=timeout)
        for future in done:
            source = futures[future]
            try:
                results_by_key[source.key] = future.result()
            except Exception as err:  # pragma: no cover - search_source catches
                logger.warning(
                    "Search source %s raised unexpectedly: %s", source.key, err
                )
                errors[source.key] = str(err)
                results_by_key[source.key] = []
        for future in not_done:
            source = futures[future]
            errors[source.key] = "timeout"
            results_by_key[source.key] = []
            logger.warning(
                "Search source %s timed out after %.0fs for %r",
                source.key,
                timeout,
                keyword,
            )
    finally:
        # Do not wait for stragglers: hung HTTP threads may outlive the
        # request, but the response must not.
        pool.shutdown(wait=False, cancel_futures=True)

    merged: List[Dict[str, Any]] = []
    seen: set = set()
    # Round-robin across sources so a global result cap can never starve
    # one catalogue in favour of another (metasearch-style mixing).
    per_source: List[List[Dict[str, Any]]] = []
    for source in sources:
        items: List[Dict[str, Any]] = []
        for item in results_by_key.get(source.key, []):
            link = item.get("link") or ""
            if not link or link in seen:
                continue
            seen.add(link)
            items.append(item)
        per_source.append(items)
    while len(merged) < UNIFIED_SEARCH_MAX_RESULTS:
        added = False
        for items in per_source:
            if items:
                merged.append(items.pop(0))
                added = True
                if len(merged) >= UNIFIED_SEARCH_MAX_RESULTS:
                    break
        if not added:
            break
    return merged, errors


def source_labels() -> Dict[str, str]:
    """Key -> label map for every registered source (for the UI)."""
    return {source.key: source.label for source in SEARCH_SOURCES}


__all__ = [
    "SEARCH_SOURCES",
    "SEARCH_SOURCE_BY_KEY",
    "SearchSource",
    "UNIFIED_SITE_VALUES",
    "UNIFIED_SEARCH_TIMEOUT",
    "get_source",
    "resolve_site",
    "search_source",
    "search_all",
    "source_labels",
]