import json
import html
import time
import webbrowser
from urllib.parse import quote
import logging
import re
from typing import List, Dict, Optional, Union, Any, Tuple
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor

from bs4 import BeautifulSoup

import curses
import requests

from .ascii_art import display_ascii_art
from .config import DEFAULT_REQUEST_TIMEOUT, ANIWORLD_TO, S_TO


# Constants for better maintainability
KONAMI_CODE = ["UP", "UP", "DOWN", "DOWN", "LEFT", "RIGHT", "LEFT", "RIGHT", "b", "a"]
EASTER_EGG_URL = "https://www.youtube.com/watch?v=PDJLvF1dUek"

# Forbidden search patterns (case-insensitive)
FORBIDDEN_SEARCHES = ["boku no piko", "boku no pico", "pico boku", "piko boku"]

# Key mapping for menu navigation
KEY_MAP = {
    curses.KEY_UP: "UP",
    curses.KEY_DOWN: "DOWN",
    curses.KEY_LEFT: "LEFT",
    curses.KEY_RIGHT: "RIGHT",
    ord("b"): "b",
    ord("a"): "a",
}


def _validate_keyword(keyword: str) -> str:
    """
    Validate and sanitize the search keyword.

    Args:
        keyword: Raw keyword input

    Returns:
        str: Cleaned keyword

    Raises:
        ValueError: If keyword is forbidden or invalid
    """
    if not keyword or not keyword.strip():
        raise ValueError("Search keyword cannot be empty")

    cleaned_keyword = keyword.strip().lower()

    # Check against forbidden search patterns
    for forbidden in FORBIDDEN_SEARCHES:
        if forbidden in cleaned_keyword:
            raise ValueError("Really? This is not on AniWorld...")

    return keyword.strip()  # Return original case but trimmed


def _get_user_input() -> str:
    """Get search keyword from user input."""
    logging.debug("Prompting user for search.")
    keyword = input("Search for a series: ").strip()
    return _validate_keyword(keyword)


@lru_cache(maxsize=128)
def _cached_search_request(search_url: str, headers_json: str = "{}") -> str:
    """
    Cached HTTP request for search results.

    Args:
        search_url: The URL to fetch data from
        headers_json: JSON string of headers (for caching)

    Returns:
        str: Raw response text
    """
    headers = json.loads(headers_json)
    response = requests.get(search_url, headers=headers, timeout=DEFAULT_REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.text.strip()


def fetch_anime_list(url: str, headers: Optional[Dict] = None) -> Union[List[Dict], Dict]:
    """
    Fetch and parse anime list from search API.

    Args:
        url: The search API URL
        headers: Optional HTTP headers

    Returns:
        Union[List[Dict], Dict]: List of anime dictionaries or dict for s.to

    Raises:
        ValueError: If unable to fetch or parse anime data
    """
    try:
        headers_json = json.dumps(headers or {})
        clean_text = _cached_search_request(url, headers_json=headers_json)

        # First attempt: direct JSON parsing
        try:
            decoded_data = json.loads(html.unescape(clean_text))
            return decoded_data
        except json.JSONDecodeError:
            # Second attempt: clean problematic characters
            cleaned_text = _clean_json_text(clean_text)
            try:
                decoded_data = json.loads(cleaned_text)
                return decoded_data
            except json.JSONDecodeError as err:
                logging.error("Failed to parse JSON after cleaning: %s", err)
                raise ValueError("Could not parse anime search results") from err

    except requests.RequestException as err:
        logging.error("Failed to fetch anime list: %s", err)
        raise ValueError("Could not fetch anime data from server") from err


def search_anime(
    keyword: Optional[str] = None, only_return: bool = False, site: str = "aniworld.to"
) -> Union[str, List[Dict]]:
    """
    Search for anime series on AniWorld or s.to.

    Args:
        keyword: Search term (if None, prompts user)
        only_return: If True, returns raw anime list instead of processing
        site: The site to search on ("aniworld.to" or "s.to")

    Returns:
        Union[str, List[Dict]]: Either selected anime link or list of anime

    Raises:
        ValueError: If no anime found or invalid input
    """
    if not only_return:
        print(display_ascii_art())

    if not keyword:
        keyword = _get_user_input()
    else:
        keyword = _validate_keyword(keyword)

    headers = {}
    # AniWorld and s.to both use the /api/search/suggest endpoint now
    # (the old /ajax/seriesSearch endpoint was removed by the site)
    base = S_TO if site == "s.to" else ANIWORLD_TO
    search_url = f"{base}/api/search/suggest?term={quote(keyword)}"
    headers["X-Requested-With"] = "XMLHttpRequest"

    anime_list = fetch_anime_list(search_url, headers=headers)

    # AniWorld returns {"counts": ..., "shows": [...], "episodes": [...], ...}
    if site != "s.to" and isinstance(anime_list, dict):
        shows = anime_list.get("shows", [])
        anime_list = []
        for show in shows:
            link = (show.get("url") or "").lstrip("/")
            # Normalize "/anime/SLUG" to a bare slug (backward compatible)
            for prefix in ("anime/stream/", "anime/", "stream/"):
                if link.startswith(prefix):
                    link = link[len(prefix):]
                    break
            # Cover images: /media/images/channel/desktop/{poster}
            poster = show.get("poster") or ""
            cover = f"{ANIWORLD_TO}/media/images/channel/desktop/{poster}" if poster else ""
            anime_list.append({
                "name": show.get("name"),
                "link": link,
                "productionYear": show.get("year") or "",
                "cover": cover,
            })

    # For s.to, the response is {"shows": [...], "people": [], "genres": []}
    if site == "s.to" and isinstance(anime_list, dict):
        shows = anime_list.get("shows", [])
        # Map s.to format to our standard format
        anime_list = []
        for show in shows:
            # s.to uses "url" instead of "link" and it's often absolute or missing base
            link = show.get("url", "")
            if link.startswith("/"):
                link = link.lstrip("/")
            
            anime_list.append({
                "name": show.get("name"),
                "link": link,
                "productionYear": "" # s.to suggest API doesn't provide year
            })
        
        # Fetch covers for s.to results in parallel if we are returning the list
        if only_return and anime_list:
            def fetch_sto_cover(anime):
                try:
                    full_url = f"{S_TO}/{anime['link']}"
                    resp = requests.get(full_url, timeout=DEFAULT_REQUEST_TIMEOUT)
                    if resp.status_code == 200:
                        soup = BeautifulSoup(resp.text, "html.parser")
                        # Based on provided HTML: find picture -> img[data-src]
                        # The user pointed out col-lg-2 for desktop cover
                        img = soup.select_one(".col-lg-2 picture img")
                        if img:
                            cover = img.get("data-src") or img.get("src")
                            if cover and cover.startswith("/"):
                                cover = S_TO + cover
                            anime["cover"] = cover
                except Exception as e:
                    logging.debug(f"Failed to fetch cover for {anime['name']}: {e}")
                return anime

            with ThreadPoolExecutor(max_workers=5) as executor:
                anime_list = list(executor.map(fetch_sto_cover, anime_list))

    if only_return:
        return anime_list

    if len(anime_list) == 1:
        return anime_list[0].get("link", None)

    if not anime_list:
        raise ValueError("Could not get valid anime")

    return curses.wrapper(show_menu, anime_list)


def _clean_json_text(text: str) -> str:
    """
    Clean problematic characters from JSON text.

    Args:
        text: Raw JSON text

    Returns:
        str: Cleaned JSON text
    """
    # Remove BOM and problematic characters
    clean_text = text.encode("utf-8").decode("utf-8-sig")
    # Remove control characters that can break JSON parsing
    clean_text = re.sub(r"[\x00-\x1F\x7F-\x9F]", "", clean_text)
    return clean_text




def _extract_poster_items(scope) -> List[Dict[str, str]]:
    """
    Extract name/cover/link from ``a.v2-poster`` cards (new homepage layout).

    Args:
        scope: BeautifulSoup element containing the poster cards

    Returns:
        List of dictionaries with 'name', 'cover' and 'link' keys
    """
    items = []
    seen = set()
    if not scope:
        return items

    for poster in scope.find_all("a", class_="v2-poster"):
        try:
            name = None
            title_span = poster.find("span", class_="v2-poster__title")
            if title_span:
                name = title_span.get("title") or title_span.get_text(strip=True)
            if not name:
                continue
            # Remove leading rank number ("1. Name") injected by visually-hidden spans
            name = re.sub(r"^\d+\.\s*", "", name).strip()

            cover = ""
            img = poster.find("img")
            if img:
                cover = img.get("src") or img.get("data-src") or ""
                if cover.startswith("/"):
                    cover = ANIWORLD_TO + cover

            link = (poster.get("href") or "").lstrip("/")
            for prefix in ("anime/stream/", "anime/", "stream/"):
                if link.startswith(prefix):
                    link = link[len(prefix):]
                    break

            if name and link not in seen:
                seen.add(link)
                items.append({"name": name, "cover": cover, "link": link})
        except Exception:
            continue

    return items


def _fetch_popular_and_new_anime_legacy() -> Dict[str, List[Dict[str, str]]]:
    """
    Fallback for the old AniWorld homepage layout
    ("Beliebt bei AniWorld" / "Neue Animes" carousels).
    """
    try:
        response = requests.get(ANIWORLD_TO, timeout=DEFAULT_REQUEST_TIMEOUT)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        result = {"popular": [], "new": []}

        # Extract popular anime section
        popular_section = soup.find(
            "h2", string=lambda text: text and "beliebt" in text.lower()
        )
        if popular_section:
            popular_carousel = popular_section.find_parent().find_next_sibling(
                "div", class_="previews"
            )
            if popular_carousel:
                result["popular"] = extract_anime_from_carousel(popular_carousel)

        # Extract new anime section
        new_section = soup.find(
            "h2",
            string=lambda text: text
            and "neue" in text.lower()
            and "anime" in text.lower(),
        )
        if new_section:
            new_carousel = new_section.find_parent().find_next_sibling(
                "div", class_="previews"
            )
            if new_carousel:
                result["new"] = extract_anime_from_carousel(new_carousel)

        return result

    except requests.RequestException as err:
        logging.error("Failed to fetch AniWorld homepage: %s", err)
        raise ValueError("Could not fetch homepage data") from err


def fetch_popular_and_new_anime() -> Dict[str, List[Dict[str, str]]]:
    """
    Fetch popular and new anime from the AniWorld homepage.

    Extracts titles and cover URLs from the "Angesagt" (trending) and
    "Neu auf AniWorld" (new) sections of the new v2 homepage layout.
    Falls back to the legacy carousel layout if the sections are missing.

    Returns:
        Dictionary with 'popular' and 'new' keys containing lists of anime data
    """
    try:
        response = requests.get(ANIWORLD_TO, timeout=DEFAULT_REQUEST_TIMEOUT)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        result = {"popular": [], "new": []}

        # New v2 homepage layout: <section aria-labelledby="v2-trending-title">
        # / <section aria-labelledby="v2-new-title">, each containing
        # ul.v2-shelf__track > li > a.v2-poster cards.
        trending_section = soup.find(
            "section", attrs={"aria-labelledby": "v2-trending-title"}
        )
        new_section = soup.find(
            "section", attrs={"aria-labelledby": "v2-new-title"}
        )

        if trending_section:
            # Trending has tabs (Aktuell/Heute/Woche/Monat): use the active pane
            active_pane = trending_section.find(
                "div", class_="tab-pane fade show active"
            ) or trending_section.find("div", class_="tab-pane")
            result["popular"] = _extract_poster_items(active_pane or trending_section)

        if new_section:
            result["new"] = _extract_poster_items(new_section)

        if result["popular"] or result["new"]:
            return result

        # Legacy layout fallback
        return _fetch_popular_and_new_anime_legacy()

    except requests.RequestException as err:
        logging.error("Failed to fetch AniWorld homepage: %s", err)
        raise ValueError("Could not fetch homepage data") from err


# Cache for s.to new episodes (the source page is cached ~5 min site-side)
_STO_NEW_EPISODES_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
_STO_COVER_CACHE: Dict[str, Tuple[str, float]] = {}
_STO_NEW_EPISODES_TTL = 300
_STO_COVER_TTL = 1800


def _fetch_sto_cover(series_url: str) -> str:
    """
    Fetch the poster cover URL for an s.to series page (cached for 30 min).

    Args:
        series_url: Full URL of the s.to series page

    Returns:
        Absolute cover URL or empty string
    """
    now = time.time()
    cached = _STO_COVER_CACHE.get(series_url)
    if cached and now - cached[1] < _STO_COVER_TTL:
        return cached[0]

    cover = ""
    try:
        response = requests.get(series_url, timeout=DEFAULT_REQUEST_TIMEOUT)
        response.raise_for_status()
        # Posters live on /media/images/channel/desktop/{slug} (backdrops use /backdrop/)
        match = re.search(r"/media/images/channel/desktop/([^\"?\s]+)", response.text)
        if match:
            cover = f"{S_TO}/media/images/channel/desktop/{match.group(1)}"
    except requests.RequestException as err:
        logging.debug("Failed to fetch s.to cover for %s: %s", series_url, err)

    _STO_COVER_CACHE[series_url] = (cover, now)
    return cover


def fetch_sto_new_episodes(limit: int = 16) -> List[Dict]:
    """
    Parse recently added episodes from serienstream.to/neue-episoden.

    Returns a list of dicts with keys: name, series_url, episode_url,
    season, episode, date, languages, cover. At most one (the newest)
    episode per series, in page order (newest first).

    Args:
        limit: Maximum number of items to return

    Returns:
        List of new-episode dicts (possibly empty on failure)
    """
    now = time.time()
    cached = _STO_NEW_EPISODES_CACHE
    if cached["items"] and now - cached["ts"] < _STO_NEW_EPISODES_TTL:
        return cached["items"][:limit]

    try:
        response = requests.get(
            f"{S_TO}/neue-episoden",
            timeout=DEFAULT_REQUEST_TIMEOUT,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")

        table = soup.find("table", class_="new-episodes-table") or soup
        items: List[Dict] = []
        seen_series = set()

        for row in table.find_all("tr"):
            link = row.find("a", href=True)
            if not link:
                continue
            match = re.search(
                r"/serie/([^/]+)/(?:staffel-(\d+)/)?episode-(\d+)", link["href"]
            )
            if not match:
                continue
            slug = match.group(1)
            if slug in seen_series:
                continue  # keep only the newest episode per series
            seen_series.add(slug)

            cells = row.find_all("td")
            date = cells[0].get_text(strip=True) if cells else ""
            languages = sorted(
                {
                    svg.get("title")
                    for svg in row.find_all("svg", class_="watch-language")
                    if svg.get("title")
                }
            )

            items.append(
                {
                    "name": link.get_text(strip=True),
                    "series_url": f"{S_TO}/serie/{slug}",
                    "episode_url": f"{S_TO}{link['href']}",
                    "season": int(match.group(2) or 0),
                    "episode": int(match.group(3)),
                    "date": date,
                    "languages": languages,
                    "cover": "",
                }
            )
            if len(items) >= limit:
                break

        # Fetch covers in parallel (series pages are cached for 30 min)
        if items:
            with ThreadPoolExecutor(max_workers=8) as executor:
                covers = list(
                    executor.map(_fetch_sto_cover, [it["series_url"] for it in items])
                )
            for item, cover in zip(items, covers):
                item["cover"] = cover

        cached["ts"] = now
        cached["items"] = items
        return items[:limit]

    except requests.RequestException as err:
        logging.error("Failed to fetch s.to new episodes: %s", err)
        # Serve stale cache on failure instead of nothing
        return cached["items"][:limit]


# Cache for MegaKino's recent additions shelf (10 min TTL)
_MEGAKINO_MOVIES_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
_MEGAKINO_MOVIES_TTL = 600


def fetch_megakino_new_movies(limit: int = 12) -> List[Dict]:
    """
    Fetch recently added MOVIES from MegaKino's homepage shelf
    ("Zuletzt hinzugefügt"), filtered to media_type == "movie".

    Uses the MegaKinoClient (handles the JS token challenge and domain
    rotations). Cached for 10 minutes; serves the stale cache on failure.

    Args:
        limit: Maximum number of movies to return

    Returns:
        List of movie dicts (name/year/url/cover/description/media_type/genres)
    """
    now = time.time()
    cache = _MEGAKINO_MOVIES_CACHE
    if cache["items"] and now - cache["ts"] < _MEGAKINO_MOVIES_TTL:
        return cache["items"][:limit]

    try:
        from .megakino.megakino import MegakinoClient

        client = MegakinoClient()
        results = client.get_recent()
        movies = [r for r in results if r.get("media_type") == "movie"][:limit]

        cache["ts"] = now
        cache["items"] = movies
        return movies

    except Exception as err:
        logging.error("Failed to fetch MegaKino new movies: %s", err)
        # Serve stale cache on failure instead of nothing
        return cache["items"][:limit]


# Cache for StreamCloud's new-movies shelf (10 min TTL)
_STREAMCLOUD_MOVIES_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
_STREAMCLOUD_MOVIES_TTL = 600


def fetch_streamcloud_new_movies(limit: int = 12) -> List[Dict]:
    """
    Fetch the newest German-dubbed MOVIES from StreamCloud
    (``/discover?sort=neu``).

    Uses the StreamCloudClient (German-only catalogue, videos served via
    the devideosrc.co embed API). Cached for 10 minutes; serves the stale
    cache on failure.

    Args:
        limit: Maximum number of movies to return

    Returns:
        List of movie dicts (name/year/url/cover/description/media_type/genres/rating)
    """
    now = time.time()
    cache = _STREAMCLOUD_MOVIES_CACHE
    if cache["items"] and now - cache["ts"] < _STREAMCLOUD_MOVIES_TTL:
        return cache["items"][:limit]

    try:
        from .streamcloud.streamcloud import StreamCloudClient

        client = StreamCloudClient()
        movies = [
            r for r in client.get_recent(limit=30)
            if r.get("media_type") == "movie"
        ][:limit]

        cache["ts"] = now
        cache["items"] = movies
        return movies

    except Exception as err:
        logging.error("Failed to fetch StreamCloud new movies: %s", err)
        # Serve stale cache on failure instead of nothing
        return cache["items"][:limit]


# Cache for Filmpalast's new-movies shelf (10 min TTL)
_FILMPALAST_MOVIES_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
_FILMPALAST_MOVIES_TTL = 600


def fetch_filmpalast_new_movies(limit: int = 12) -> List[Dict]:
    """
    Fetch the newest German movies from Filmpalast (``/movies/new``).

    Uses the FilmpalastClient. Cached for 10 minutes; serves the stale
    cache on failure.

    Args:
        limit: Maximum number of movies to return

    Returns:
        List of movie dicts (name/year/url/cover/description/media_type/genres/rating)
    """
    now = time.time()
    cache = _FILMPALAST_MOVIES_CACHE
    if cache["items"] and now - cache["ts"] < _FILMPALAST_MOVIES_TTL:
        return cache["items"][:limit]

    try:
        from .filmpalast.filmpalast import FilmpalastClient

        client = FilmpalastClient()
        movies = [
            r for r in client.get_new_movies(limit=30)
            if r.get("media_type") == "movie"
        ][:limit]

        cache["ts"] = now
        cache["items"] = movies
        return movies

    except Exception as err:
        logging.error("Failed to fetch Filmpalast new movies: %s", err)
        # Serve stale cache on failure instead of nothing
        return cache["items"][:limit]


def extract_anime_from_carousel(carousel_div):
    """
    Extract anime data from a carousel div section.

    Args:
        carousel_div: BeautifulSoup element containing the carousel

    Returns:
        List of dictionaries with 'name' and 'cover' keys
    """
    anime_list = []

    # Find all cover list items
    cover_items = carousel_div.find_all("div", class_="coverListItem")

    for item in cover_items:
        try:
            # Extract name from h3 tag or title attribute
            name = None
            h3_tag = item.find("h3")
            if h3_tag:
                name = h3_tag.get_text(strip=True)
                # Remove any trailing dots or special characters
                name = name.split(" •")[0].strip()

            # Fallback to title attribute from link
            if not name:
                link = item.find("a")
                if link and link.get("title"):
                    title_text = link.get("title")
                    # Extract name before "alle Folgen ansehen" or similar text
                    name = (
                        title_text.split(" alle Folgen")[0]
                        .split(" jetzt online")[0]
                        .strip()
                    )

            # Extract cover URL from img tag
            cover = None
            img_tag = item.find("img")
            if img_tag:
                # Try data-src first (lazy loading), then src
                cover = img_tag.get("data-src") or img_tag.get("src")
                # Make absolute URL if relative
                if cover and cover.startswith("/"):
                    cover = ANIWORLD_TO + cover

            if name and cover:
                anime_list.append({"name": name, "cover": cover})

        except Exception:
            # Skip this item if extraction fails
            continue

    return anime_list


def _handle_konami_code(entered_keys: List[str], key_input: str) -> List[str]:
    """
    Handle Konami code detection and Easter egg activation.

    Args:
        entered_keys: List of previously entered keys
        key_input: Current key input

    Returns:
        List[str]: Updated list of entered keys
    """
    entered_keys.append(key_input)

    # Keep only the last N keys where N is the length of Konami code
    if len(entered_keys) > len(KONAMI_CODE):
        entered_keys.pop(0)

    # Check if Konami code was entered
    if entered_keys == KONAMI_CODE:
        try:
            webbrowser.open(EASTER_EGG_URL)
        except Exception as err:
            logging.debug("Failed to open Easter egg URL: %s", err)
        entered_keys.clear()

    return entered_keys


def _render_menu(stdscr: curses.window, options: List[Dict], current_row: int) -> None:
    """
    Render the anime selection menu.

    Args:
        stdscr: Curses window object
        options: List of anime options
        current_row: Currently selected row index
    """
    stdscr.clear()

    max_y, max_x = stdscr.getmaxyx()

    for idx, anime in enumerate(options):
        if idx >= max_y - 1:  # Prevent drawing beyond screen
            break

        name = anime.get("name", "No Name")
        year = anime.get("productionYear", "Unknown Year")
        display_text = f"{name} {year}"

        # Truncate text if it's too long for the screen
        if len(display_text) >= max_x:
            display_text = display_text[: max_x - 4] + "..."

        highlight = curses.A_REVERSE if idx == current_row else 0

        try:
            stdscr.attron(highlight)
            stdscr.addstr(idx, 0, display_text)
            stdscr.attroff(highlight)
        except curses.error:
            # Handle cases where we can't draw to the screen
            pass

    stdscr.refresh()


def show_menu(stdscr: curses.window, options: List[Dict]) -> Optional[str]:
    """
    Display interactive menu for anime selection.

    Args:
        stdscr: Curses window object
        options: List of anime dictionaries

    Returns:
        Optional[str]: Selected anime link or None if cancelled
    """
    if not options:
        return None

    current_row = 0
    entered_keys = []

    try:
        while True:
            _render_menu(stdscr, options, current_row)
            key = stdscr.getch()

            # Handle Konami code detection
            if key in KEY_MAP:
                entered_keys = _handle_konami_code(entered_keys, KEY_MAP[key])
            else:
                entered_keys.clear()

            # Handle navigation
            if key == curses.KEY_DOWN:
                current_row = (current_row + 1) % len(options)
            elif key == curses.KEY_UP:
                current_row = (current_row - 1 + len(options)) % len(options)
            elif key == ord("\n"):
                return options[current_row].get("link", "No Link")
            elif key == ord("q") or key == 27:  # 'q' or ESC
                break

    except curses.error as err:
        logging.error("Curses error in menu: %s", err)
    except KeyboardInterrupt:
        pass

    return None


if __name__ == "__main__":
    print(search_anime())
