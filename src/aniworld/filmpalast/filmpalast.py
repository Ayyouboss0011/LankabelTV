"""Filmpalast client (filmpalast.to).

German movies AND series portal ("Das Original", ~5 Mio. visits/month).
Content pages live under ``/stream/<slug>``; series episodes are separate
pages whose slug ends in ``-s<season>e<episode>``. Every item page lists
its embed servers inline:

    <li class="hostBg"><p class="hostName">Firestream HD</p></li>
    <li class="streamPlayBtn"><a data-player-url="https://firestream.to/e/..."
        or href="https://voe.sx/...">Play</a></li>

Working providers (verified 2026-12-30):
* Firestream (firestream.to -> firefreestream.space): 720p h264 transcode,
  German dub Whisper-confirmed. Resolve URL needs a headless browser
  (see extractors/provider/firestream.py).
* VOE (voe.sx): 720p h264, audio track even labelled "Deutsch" in the HLS
  format list. Existing voe.py extractor applies.

Dead/broken servers are skipped on purpose:
* VIDARA (vidaraa.cc): embeds answer 404.
* VIXEO (vixeo.io -> vixstream.app): player JS crashes ("ue is not a
  function") even in a real Chromium.

Catalogue endpoints:
* /movies/new (Neuesten), /movies/top (Hits), /movies/votes, /movies/imdb
* /serien (latest series episodes)
* /search/title/<token> (single-token search; multi-word queries return 0)

Scene release names on item pages (``release_text``) carry real metadata,
e.g. ``Die.Odyssee.2026.German.DL.1080p.BluRay.x264-DETAiLS``.
"""

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urlparse

import requests
from bs4 import BeautifulSoup

from .. import config

DEFAULT_REQUEST_TIMEOUT = 30

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# Embed host -> internal provider name. VIDARA (vidaraa.cc) and VIXEO
# (vixeo.io/vixstream.app) are intentionally absent: dead/broken.
PROVIDER_HOST_MAP = {
    "firestream.to": "Firestream",
    "firefreestream.space": "Firestream",
    "voe.sx": "VOE",
    "goofy-banana.com": "VOE",
}

# Slugs of series episodes end with -s04e06
_EPISODE_SLUG_RE = re.compile(r"-s(\d{1,2})e(\d{1,3})$", re.IGNORECASE)
_SE_TAG_RE = re.compile(r"S(\d{1,2})\s*E(\d{1,3})", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")

# Release-text tokens that are scene metadata, never part of a title
# (codec lines like H264-WAYNE or EAC3 AMZN, source tags, quality, language).
_JUNK_TOKEN_RE = re.compile(
    r"^(?:"
    r"h26[45](?:-[a-z0-9]+)?|x26[45](?:-[a-z0-9]+)?|hevc|avc|xvid"
    r"|dts(?:-hd)?|aac\d?|eac-?3|atmos|truehd|ddp?5?1|dd\+?"
    r"|web|web-?dl|webrip|hdtv|bluray|bdrip|bd(d?rip)?|dvdrip|remux"
    r"|amzn|nf|hulu|ds4|dsnp|pcok|uhd"
    r"|1080[05]?p|720[05]?p|2160p|576p|480p"
    r"|german|dl|omu|uv|proper|repack|internal|limited|dubbed"
    r")$",
    re.IGNORECASE,
)


def provider_from_url(url: str) -> Optional[str]:
    """Resolve a Filmpalast embed URL to a provider name."""
    host = (urlparse(url).netloc or "").lower()
    for key, name in PROVIDER_HOST_MAP.items():
        if key in host:
            return name
    return None


def is_filmpalast_url(url: str) -> bool:
    """True for the internal ``filmpalast:`` prefix and the site host."""
    url = str(url or "")
    if url.startswith("filmpalast:"):
        return True
    host = (urlparse(url).netloc or "").lower()
    return "filmpalast" in host


class FilmpalastClient:
    """Small client around filmpalast.to (German movies + series)."""

    def __init__(self) -> None:
        self.base_url = config.FILMPALAST_BASE_URL
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
            }
        )

    # ------------------------------------------------------------------
    # Plumbing
    # ------------------------------------------------------------------
    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", DEFAULT_REQUEST_TIMEOUT)
        url = path if path.startswith("http") else self.base_url + path
        response = self.session.request(method, url, **kwargs)
        response.raise_for_status()
        return response

    def _absolute(self, url: str) -> str:
        url = (url or "").strip()
        if url.startswith("http"):
            return url
        if url.startswith("//"):
            return "https:" + url
        if url.startswith("/"):
            return self.base_url + url
        return f"{self.base_url}/{url}"

    # ------------------------------------------------------------------
    # Listing parsing (/movies/new, /movies/top, /serien, search)
    # ------------------------------------------------------------------
    def _parse_listing(self, html: str) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        results: List[Dict[str, Any]] = []
        seen: set = set()

        for article in soup.select("article.liste"):
            link = article.select_one('a[href*="/stream/"]')
            if not link:
                continue
            href = (link.get("href") or "").strip()
            url = self._absolute(href)
            if url in seen:
                continue

            name = (link.get("title") or "").strip()
            if not name:
                name = link.get_text(strip=True)
            if not name:
                continue
            seen.add(url)

            slug = url.rstrip("/").split("/")[-1]
            ep_match = _EPISODE_SLUG_RE.search(slug)
            if ep_match:
                media_type = "episode"
                season = int(ep_match.group(1))
                episode = int(ep_match.group(2))
            else:
                media_type = "movie"
                season = 0
                episode = 0

            cover = ""
            img = article.select_one('img[src*="/files/"]')
            if img:
                cover = self._absolute(img.get("src") or "")

            rating = None
            stars = article.select('img[src*="star_on"]')
            votes_tag = article.select_one("small")
            votes = None
            if votes_tag:
                vote_match = re.search(r"(\d+)", votes_tag.get_text())
                if vote_match:
                    votes = int(vote_match.group(1))
            if stars:
                total = len(stars) + len(article.select('img[src*="star_off"]'))
                if total:
                    rating = round(10.0 * len(stars) / total, 1)

            results.append(
                {
                    "name": name,
                    "year": "",
                    "url": url,
                    "cover": cover,
                    "description": "",
                    "media_type": media_type,
                    "genres": [],
                    "rating": rating,
                    "votes": votes,
                    "season": season,
                    "episode": episode,
                    "slug": slug,
                }
            )
        return results

    # ------------------------------------------------------------------
    # Catalogue feeds
    # ------------------------------------------------------------------
    def get_new_movies(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Newest movies (``/movies/new``, "Neuesten")."""
        response = self._request("GET", "/movies/new")
        items = [r for r in self._parse_listing(response.text) if r["media_type"] == "movie"]
        return items[:limit]

    def get_top_movies(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Top movies (``/movies/top``, "Hits")."""
        response = self._request("GET", "/movies/top")
        items = [r for r in self._parse_listing(response.text) if r["media_type"] == "movie"]
        return items[:limit]

    def get_new_episodes(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Latest series episodes (``/serien``)."""
        response = self._request("GET", "/serien")
        items = [r for r in self._parse_listing(response.text) if r["media_type"] == "episode"]
        return items[:limit]

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Search Filmpalast.

        The site only answers single-token queries (multi-word searches
        return nothing), so we try the full query first and then the
        longest tokens. The search index is also incomplete (e.g.
        "iron man" misses ``iron-man``/``iron-man-2`` even though those
        pages exist), so a canonical-slug guess for the full query runs
        too and a valid hit is prepended.
        """
        query = (query or "").strip()
        if not query:
            return []

        tokens = [t for t in re.split(r"\s+", query) if t]
        candidates: List[str] = []
        if len(tokens) == 1:
            candidates = [query]
        else:
            candidates = [query]
            candidates += sorted(tokens, key=len, reverse=True)[:2]

        results: List[Dict[str, Any]] = []
        seen: set = set()
        for token in candidates:
            try:
                response = self._request("GET", "/search/title/" + quote_plus(token))
            except requests.RequestException as err:
                logging.warning("Filmpalast search failed for '%s': %s", token, err)
                continue
            for item in self._parse_listing(response.text):
                if item["url"] in seen:
                    continue
                seen.add(item["url"])
                results.append(item)
            if results:
                break

        # Slug guess: the canonical /stream/<slug> page for the full query.
        # The site's own ranking is unreliable (Iron Man 2 sat at position
        # 31 of 32 for "iron man 2"), so a valid guess always moves to the
        # front instead of being dedup-skipped.
        guess = self._slug_guess_item(query)
        if guess:
            results = [r for r in results if r.get("url") != guess["url"]]
            results.insert(0, guess)

        return results[:limit]

    @staticmethod
    def _slugify_query(query: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")

    def _slug_guess_item(self, query: str) -> Optional[Dict[str, Any]]:
        """Fetch /stream/<slug(query)> if it exists and plausibly matches."""
        slug = self._slugify_query(query)
        if not slug:
            return None
        try:
            details = self.get_item(f"/stream/{quote_plus(slug)}")
        except requests.RequestException:
            return None  # 404s are clean on this site (no homepage trap)
        if not details:
            return None
        # Sanity: the page title must plausibly contain the query
        norm = lambda s: re.sub(r"[^a-z0-9]+", "", s.lower())  # noqa: E731
        title_n = norm(details.get("title") or "")
        query_n = norm(query)
        tokens = [norm(t) for t in query.split() if len(norm(t)) >= 2]
        plausible = (
            query_n and (query_n in title_n or title_n in query_n)
        ) or (tokens and all(t in title_n for t in tokens))
        if not plausible:
            return None
        return {
            "name": details.get("title") or slug,
            "year": details.get("year") or "",
            "url": details.get("url"),
            "cover": details.get("cover") or "",
            "description": details.get("description") or "",
            "media_type": details.get("media_type") or "movie",
            "genres": [],
            "rating": None,
            "votes": None,
            "season": details.get("season") or 0,
            "episode": details.get("episode") or 0,
            "slug": slug,
        }

    # ------------------------------------------------------------------
    # Item pages
    # ------------------------------------------------------------------
    def get_item(self, url: str) -> Optional[Dict[str, Any]]:
        """Fetch a movie/episode page: metadata + embed servers."""
        if not url:
            return None
        if url.startswith("filmpalast:"):
            url = url.split(":", 2)[2].split("::")[0]
        response = self._request("GET", self._absolute(url))
        html = response.text
        soup = BeautifulSoup(html, "html.parser")

        slug = self._absolute(url).rstrip("/").split("/")[-1]
        ep_match = _EPISODE_SLUG_RE.search(slug)

        title_tag = soup.find("title")
        title_text = title_tag.get_text(strip=True) if title_tag else ""

        # Scene release name carries title/year/quality/group metadata
        release_text = ""
        rt_span = soup.find("span", id="release_text")
        if rt_span:
            release_text = rt_span.get_text(" ", strip=True)
        if not release_text:
            rt_match = re.search(r'id="release_text"[^>]*>([^<]{10,160})', html)
            if rt_match:
                release_text = rt_match.group(1).strip()

        title = ""
        year = ""
        quality = ""
        group = ""
        if release_text:
            # e.g. Die.Odyssee.2026.German.DL.1080p.BluRay.x264-DETAiLS
            # or   Yellowjackets.S04E06.GERMAN.DL.1080P.WEB.H264-WAYNE
            parts = release_text.split(".")
            title_parts: List[str] = []
            for part in parts:
                # Scene titles sometimes carry zero-width chars; strip them
                part = part.replace("\u200b", "").replace("\u200e", "").strip()
                if not part:
                    continue
                if _YEAR_RE.fullmatch(part):
                    year = year or part
                    continue
                if re.fullmatch(r"S\d{1,2}E\d{1,3}", part, re.IGNORECASE):
                    continue
                if not quality and re.fullmatch(r"\d{3,4}[pi]", part, re.IGNORECASE):
                    quality = part
                    continue
                if _JUNK_TOKEN_RE.fullmatch(part):
                    continue
                title_parts.append(part.replace("_", " "))
            if title_parts:
                title = " ".join(title_parts).strip()
            group_match = re.search(r"x26[45]-([A-Za-z0-9]+)", release_text)
            if not group_match:
                group_match = re.search(r"H26[45]-([A-Za-z0-9]+)", release_text)
            if group_match:
                group = group_match.group(1)

        if not title:
            cover_img = soup.select_one('img[alt][src*="/files/"]')
            if cover_img:
                title = re.sub(r"^stream\s+", "", (cover_img.get("alt") or "")).strip()
        if not title and title_text:
            title = re.sub(
                r"\s*(?:Serie\s*)?.*?(?:Stream kostenlos|online in HD|anschauen).*$","",
                title_text,
            ).strip(" -|")
            title = title_text.split("(")[0].strip() if not title else title

        if not year:
            year_match = _YEAR_RE.search(title_text or "")
            if year_match:
                year = year_match.group(0)
        if not year:
            jahr = re.search(r"Jahr:\s*</span>\s*([0-9<])", html)
            if jahr:
                pass
            year_span = soup.find(string=re.compile(r"Jahr:"))
            if year_span:
                parent = year_span.find_parent()
                if parent:
                    y_match = _YEAR_RE.search(parent.get_text())
                    if y_match:
                        year = y_match.group(0)

        cover = ""
        og_image = soup.find("meta", property="og:image")
        if og_image:
            cover = self._absolute(og_image.get("content") or "")
        if not cover:
            img = soup.select_one('img[src*="/files/"]')
            if img:
                cover = self._absolute(img.get("src") or "")

        description = ""
        og_desc = soup.find("meta", property="og:description")
        if og_desc:
            description = (og_desc.get("content") or "").strip()
        if not description:
            meta_desc = soup.find("meta", attrs={"name": "description"})
            if meta_desc:
                description = (meta_desc.get("content") or "").strip()

        # Season/episode from slug or SxxExx tag or release text
        season, episode = 0, 0
        if ep_match:
            season, episode = int(ep_match.group(1)), int(ep_match.group(2))
        else:
            se_match = _SE_TAG_RE.search(title_text or "") or _SE_TAG_RE.search(release_text or "")
            if se_match:
                season, episode = int(se_match.group(1)), int(se_match.group(2))

        media_type = "episode" if (season and episode) else "movie"

        servers = self._parse_servers(html)

        return {
            "title": title or (title_text.split("(")[0].strip() if title_text else slug),
            "year": year,
            "url": str(response.url),
            "cover": cover,
            "description": description,
            "release_text": release_text,
            "quality_hint": quality,
            "group": group,
            "rating": None,
            "imdb": None,
            "media_type": media_type,
            "season": season,
            "episode": episode,
            "slug": slug,
            "servers": servers,
        }

    def _parse_servers(self, html: str) -> List[Dict[str, Any]]:
        """Pair every hostName with its player URL, in page order."""
        host_names = [
            m.group(1).strip()
            for m in re.finditer(r'<p class="hostName">([^<]+)</p>', html)
        ]
        player_urls: List[str] = []
        for m in re.finditer(
            r'data-player-url="([^"]+)"|<a[^>]+href="(https?://(?:firestream|vidaraa|vixeo|voe)[^"]+)"',
            html,
        ):
            url = m.group(1) or m.group(2)
            if url and url not in player_urls:
                player_urls.append(url)

        servers: List[Dict[str, Any]] = []
        seen: set = set()
        for idx, host_label in enumerate(host_names):
            url = player_urls[idx] if idx < len(player_urls) else None
            if not url:
                continue
            provider = provider_from_url(url)
            if not provider or provider in seen:
                continue
            seen.add(provider)
            servers.append(
                {"provider": provider, "url": url, "host_label": host_label}
            )
        return servers

    def get_streams(self, url: str) -> List[Dict[str, Any]]:
        """Embed server candidates for an item page."""
        details = self.get_item(url)
        if not details:
            return []
        return details.get("servers", [])
