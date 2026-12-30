"""StreamCloud.ws client + DeVideoSRC source API.

StreamCloud (streamcloud.ws) is a German movie portal: the whole catalogue is
German-dubbed ("...-stream-deutsch" slugs). It does not host videos itself.
Every movie page links to devideosrc.co ("Embed API Deutschland") with the
title's IMDb id and a signed token. POSTing that token to
``/api/embed-links`` returns the ranked list of embed hosts that carry the
movie: dropload.io (dr0pstream.com), supervideo.tv (superplayer.ws),
voe.sx, doodstream.com and mixdrop.ag.

The embed hosts are resolved by the normal provider extractors:

* voe.sx / doodstream.com -> existing extractors (voe.py, doodstream.py)
* dropload.io / supervideo.tv -> dropload.py (JWPlayer packer decoding)
* mixdrop.ag -> currently skipped (reCAPTCHA gate, no extractor yet)

Quality notes (verified 2026-12-30, "Die Odyssee" 2026):
* Dropload / Supervideo: 1080p h264 (~2.2 Mbit/s), German dub confirmed
  via Whisper transcription of a mid-film sample.
* VOE: 720p h264 (~1.4 Mbit/s), German dub confirmed.
* StreamCloud labels can occasionally be wrong (user reports of English
  audio with German subtitles), so a per-title audio check stays possible
  via the STT service.
"""

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urlparse

import requests
from bs4 import BeautifulSoup

DEFAULT_REQUEST_TIMEOUT = 30

# Primary + fallback bases (StreamCloud rotates domains occasionally)
STREAMCLOUD_BASE_URLS = ["https://streamcloud.ws", "https://streamcloud.date"]

DEVIDEO_SRC_BASE_URL = "https://devideosrc.co"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# Embed host -> internal provider name
PROVIDER_HOST_MAP = {
    "dr0pstream.com": "Dropload",
    "superplayer.ws": "Supervideo",
    "voe.sx": "VOE",
    "goofy-banana.com": "VOE",
    "doodstream.com": "Doodstream",
}

# DeVideoSRC source name -> internal provider name
SOURCE_PROVIDER_MAP = {
    "dropload.io": "Dropload",
    "supervideo.tv": "Supervideo",
    "voe.sx": "VOE",
    "doodstream.com": "Doodstream",
    # mixdrop.ag intentionally missing: reCAPTCHA gate, no extractor yet
}

# Preferred order for download fallbacks (1080p hosts first)
PROVIDER_PRIORITY = ("Dropload", "Supervideo", "VOE", "Doodstream")


def provider_from_url(url: str) -> Optional[str]:
    """Resolve a StreamCloud/DeVideoSRC embed URL to a provider name."""
    host = (urlparse(url).netloc or "").lower()
    for key, name in PROVIDER_HOST_MAP.items():
        if key in host:
            return name
    return None


def is_streamcloud_url(url: str) -> bool:
    """True for the internal ``streamcloud:`` prefix and streamcloud hosts."""
    url = str(url or "")
    if url.startswith("streamcloud:"):
        return True
    host = (urlparse(url).netloc or "").lower()
    return "streamcloud" in host


class DeVideoSrcClient:
    """Client for the devideosrc.co embed-link API.

    The signed token is embedded in the ``/movie/<imdb-id>`` page and is
    fetched fresh per movie (it carries a short expiry).
    """

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})

    def get_movie_sources(self, imdb_id: str) -> List[Dict[str, Any]]:
        """Return ranked, provider-mapped embed sources for an IMDb id."""
        if not imdb_id:
            return []
        page_url = f"{DEVIDEO_SRC_BASE_URL}/movie/{imdb_id}"
        try:
            page = self.session.get(page_url, timeout=DEFAULT_REQUEST_TIMEOUT)
            page.raise_for_status()
        except requests.RequestException as err:
            logging.warning("DeVideoSRC: page fetch failed for %s: %s", imdb_id, err)
            return []

        match = re.search(r'token:\s*"([^"]+)"', page.text) or re.search(
            r'"token"\s*:\s*"([^"]+)"', page.text
        )
        if not match:
            logging.warning("DeVideoSRC: no token found on %s", page_url)
            return []
        token = match.group(1)

        try:
            resp = self.session.post(
                f"{DEVIDEO_SRC_BASE_URL}/api/embed-links",
                json={"type": "movie", "id": imdb_id, "token": token},
                headers={
                    "Origin": DEVIDEO_SRC_BASE_URL,
                    "Referer": page_url,
                },
                timeout=DEFAULT_REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as err:
            logging.warning("DeVideoSRC: embed-links call failed for %s: %s", imdb_id, err)
            return []

        if not data.get("ok"):
            return []

        sources: List[Dict[str, Any]] = []
        seen: set = set()
        ranked = sorted(
            data.get("sources") or [], key=lambda s: s.get("rank") or 99
        )
        for src in ranked:
            provider = SOURCE_PROVIDER_MAP.get((src.get("name") or "").strip().lower())
            url = (src.get("url") or "").strip()
            if not provider or not url or provider in seen:
                continue
            seen.add(provider)
            sources.append(
                {
                    "provider": provider,
                    "url": url,
                    "rank": src.get("rank"),
                    "source": src.get("name"),
                }
                )
        return sources


class StreamCloudClient:
    """Small client around streamcloud.ws (German movie portal)."""

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            }
        )
        self.base_url = STREAMCLOUD_BASE_URLS[0]

    # ------------------------------------------------------------------
    # Plumbing
    # ------------------------------------------------------------------
    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", DEFAULT_REQUEST_TIMEOUT)
        last_error: Optional[Exception] = None
        bases = [self.base_url] + [
            b for b in STREAMCLOUD_BASE_URLS if b != self.base_url
        ]
        for base in bases:
            url = path if path.startswith("http") else base + path
            try:
                response = self.session.request(method, url, **kwargs)
                response.raise_for_status()
            except requests.RequestException as err:
                last_error = err
                continue
            self.base_url = base
            return response
        raise last_error or requests.RequestException(
            "StreamCloud: all base URLs failed"
        )

    def _absolute(self, url: str) -> str:
        if url.startswith("http"):
            return url
        if url.startswith("/"):
            return self.base_url + url
        return f"{self.base_url}/{url}"

    # ------------------------------------------------------------------
    # Catalogue parsing
    # ------------------------------------------------------------------
    def _parse_cards(self, html: str) -> List[Dict[str, Any]]:
        """Parse ``a.cv`` movie cards (discover/search results)."""
        soup = BeautifulSoup(html, "html.parser")
        results: List[Dict[str, Any]] = []
        seen: set = set()
        for anchor in soup.select("a.cv"):
            href = (anchor.get("href") or "").strip()
            if not href or "/filme/" not in href:
                continue
            url = self._absolute(href)
            if url in seen:
                continue
            seen.add(url)

            title_tag = anchor.select_one(".cv-t")
            name = title_tag.get_text(strip=True) if title_tag else ""
            if not name:
                name = (anchor.get("title") or "").strip()
            if not name:
                continue

            meta_tag = anchor.select_one(".cv-m")
            meta_text = meta_tag.get_text(" ", strip=True) if meta_tag else ""
            year_match = re.search(r"(?:19|20)\d{2}", meta_text)
            rating_match = re.search(r"(\d+[.,]\d)", meta_text)

            img = anchor.select_one(".cv-art img")
            cover = ""
            if img:
                cover = (img.get("src") or img.get("data-src") or "").strip()

            results.append(
                {
                    "name": name,
                    "year": year_match.group(0) if year_match else "",
                    "url": url,
                    "cover": cover,
                    "description": "",
                    "media_type": "movie",
                    "genres": [],
                    "rating": (
                        rating_match.group(1).replace(",", ".") if rating_match else None
                    ),
                }
            )
        return results

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Search StreamCloud (German movies)."""
        query = (query or "").strip()
        if not query:
            return []
        response = self._request("GET", f"/suche?q={quote_plus(query)}")
        return self._parse_cards(response.text)[:limit]

    def get_recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Newest German movies (``/discover?sort=neu``)."""
        response = self._request("GET", "/discover?sort=neu")
        return self._parse_cards(response.text)[:limit]

    def get_popular(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Most popular German movies (``/discover?sort=beliebt``)."""
        response = self._request("GET", "/discover?sort=beliebt")
        return self._parse_cards(response.text)[:limit]

    def get_movie(self, url: str) -> Optional[Dict[str, Any]]:
        """Fetch movie metadata + DeVideoSRC streams for a movie page."""
        if not url:
            return None
        if url.startswith("streamcloud:"):
            url = url.split(":", 2)[2].split("::")[0]
        response = self._request("GET", self._absolute(url))
        soup = BeautifulSoup(response.text, "html.parser")

        title = ""
        h1 = soup.find("h1")
        if h1:
            title = h1.get_text(" ", strip=True)
        title_tag = soup.find("title")
        title_text = title_tag.get_text(strip=True) if title_tag else ""
        if not title and title_text:
            title = title_text.split("(")[0].strip()

        year = ""
        year_match = re.search(r"\((?:19|20)\d{2}\)", title_text)
        if year_match:
            year = year_match.group(0).strip("()")

        poster = ""
        og_image = soup.find("meta", property="og:image")
        if og_image:
            poster = (og_image.get("content") or "").strip()
        if not poster:
            poster_img = soup.select_one("img.sc-poster")
            if poster_img:
                poster = (poster_img.get("src") or "").strip()

        description = ""
        og_desc = soup.find("meta", property="og:description")
        if og_desc:
            description = (og_desc.get("content") or "").strip()

        rating = None
        # Star rating appears as "★ 8,3" or "8,3 /10", possibly with HTML in between
        plain_text = re.sub(r"<[^>]+>", " ", response.text)
        rating_match = re.search(r"★\s*(\d+[.,]\d)", plain_text) or re.search(
            r"(\d[.,]\d)\s*/\s*10", plain_text
        )
        if rating_match:
            rating = rating_match.group(1).replace(",", ".")

        imdb_id = None
        imdb_match = re.search(r"\btt\d{7,}\b", response.text)
        if imdb_match:
            imdb_id = imdb_match.group(0)

        streams: List[Dict[str, Any]] = []
        if imdb_id:
            try:
                streams = DeVideoSrcClient().get_movie_sources(imdb_id)
            except Exception as err:  # noqa: BLE001 - never break metadata
                logging.warning(
                    "StreamCloud: DeVideoSRC lookup failed for %s: %s", imdb_id, err
                )

        return {
            "title": title,
            "year": year,
            "url": str(response.url or self._absolute(url)),
            "cover": poster,
            "description": description,
            "rating": rating,
            "imdb": imdb_id,
            "media_type": "movie",
            "streams": streams,
        }

    def get_streams(self, url: str) -> List[Dict[str, Any]]:
        """Stream candidates for a movie page (ordered by DeVideoSRC rank)."""
        details = self.get_movie(url)
        if not details:
            return []
        return details.get("streams", [])
