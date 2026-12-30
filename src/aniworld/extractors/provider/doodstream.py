"""Doodstream extractor (dood.li and white-label mirrors like myvidplay/playmogo).

The Doodstream family of embed pages hides the MP4 source behind a pass_md5
gate: the /e/<id> page contains a ``$.get('/pass_md5/<...>')`` call whose
response is the CDN base URL. The final source URL is
``<base><random10>?token=***&expiry=<timestamp>`` (the JS player uses
milliseconds, the CDN also accepts seconds).

Since the mirror rotation (myvidplay.com 301 -> playmogo.com, 2026) the hosts
sit behind Cloudflare and answer plain ``requests`` clients with 403; a
Chrome-impersonating TLS client (curl_cffi) gets through. The base host is
derived from the embed URL itself, so any current or future mirror works
without code changes. If the gate answers "RELOAD", the embed page is
refetched once and the gate retried.
"""

import logging
import random
import re
import time
from typing import Optional
from urllib.parse import urlparse, urljoin

try:
    from curl_cffi import requests as cffi_requests
except ImportError:  # pragma: no cover - dependency guard (keeps package import safe)
    cffi_requests = None

from ...config import RANDOM_USER_AGENT, DEFAULT_REQUEST_TIMEOUT

# Constants
RANDOM_STRING_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
PASS_MD5_PATTERN = r"\$\.(?:get|post)\('([^']*\/pass_md5\/[^']*)'"
TOKEN_PATTERN = r"token=([a-zA-Z0-9]+)&expiry="


def _new_session():
    """Chrome-impersonating session (Cloudflare blocks plain HTTP clients)."""
    if cffi_requests is None:
        raise ValueError(
            "curl_cffi package missing; Doodstream mirrors block non-impersonated clients"
        )
    session = cffi_requests.Session(impersonate="chrome")
    session.headers.update({"User-Agent": RANDOM_USER_AGENT})
    return session


def _make_request(session, url: str, referer: Optional[str] = None):
    """Make HTTP request with error handling."""
    headers = {"Referer": referer} if referer else {}
    try:
        response = session.get(url, headers=headers, timeout=DEFAULT_REQUEST_TIMEOUT)
        response.raise_for_status()
        return response
    except Exception as err:
        logging.error(f"Request failed for {url}: {err}")
        raise


def _extract_data(pattern: str, content: str) -> Optional[str]:
    """Extract data using regex pattern."""
    match = re.search(pattern, content)
    return match.group(1) if match else None


def _generate_random_string(length: int = 10) -> str:
    """Generate random alphanumeric string."""
    return "".join(random.choice(RANDOM_STRING_CHARS) for _ in range(length))


def _embed_origin(embed_url: str) -> str:
    """Origin of the embed page (works for dood.li and any mirror host)."""
    parsed = urlparse(embed_url)
    if not parsed.scheme or not parsed.netloc:
        return "https://dood.li"
    return f"{parsed.scheme}://{parsed.netloc}"


def _extract_pass_md5_url(content: str, embed_url: str) -> str:
    """Extract pass_md5 URL from page content (resolved against the embed host)."""
    pass_md5_url = _extract_data(PASS_MD5_PATTERN, content)
    if not pass_md5_url:
        # DoodStream mirrors sometimes serve a variant of the embed page with
        # no pass_md5 gate at all: the player polls ``/dood?op=enc_status``
        # which answers "Video encoding in queue". That means the file is not
        # available server-side yet (upload still processing / removed) — a
        # data state, NOT an extractor failure. Signal it with a distinctive
        # message so callers (the health check) can tell "file not ready"
        # apart from a genuinely broken gate.
        if "enc_status" in content or "encoding in queue" in content:
            raise ValueError(
                f"Doodstream file not ready: encoding in queue "
                f"(no pass_md5 gate) for {embed_url}"
            )
        raise ValueError(f"pass_md5 URL not found in {embed_url}")

    if not pass_md5_url.startswith("http"):
        pass_md5_url = urljoin(_embed_origin(embed_url) + "/", pass_md5_url.lstrip("/"))

    logging.debug(f"Extracted pass_md5 URL: {pass_md5_url}")
    return pass_md5_url


def _extract_token(content: str, pass_md5_url: str, embed_url: str) -> str:
    """Extract the play token: last segment of the pass_md5 path, else regex."""
    token = pass_md5_url.rstrip("/").split("/")[-1]
    if token and re.fullmatch(r"[a-zA-Z0-9]+", token):
        logging.debug(f"Extracted token from pass_md5 path: {token}")
        return token

    token = _extract_data(TOKEN_PATTERN, content)
    if not token:
        raise ValueError(f"Token not found in {embed_url}")

    logging.debug(f"Extracted token: {token}")
    return token


def _get_video_base_url(session, pass_md5_url: str, referer: str) -> str:
    """Get video base URL from pass_md5 endpoint."""
    try:
        md5_response = _make_request(session, pass_md5_url, referer=referer)
        video_base_url = md5_response.text.strip()

        if not video_base_url:
            raise ValueError("Empty video base URL received")

        logging.debug(f"Retrieved video base URL: {video_base_url}")
        return video_base_url

    except Exception as err:
        logging.error(f"Failed to get video base URL from {pass_md5_url}: {err}")
        raise


def _build_direct_link(video_base_url: str, token: str) -> str:
    """Build the final direct link."""
    random_string = _generate_random_string(10)
    expiry = int(time.time() * 1000)  # milliseconds, like the JS player's Date.now()

    direct_link = f"{video_base_url}{random_string}?token={token}&expiry={expiry}"
    logging.debug(f"Built direct link: {direct_link}")
    return direct_link


def get_direct_link_from_doodstream(embeded_doodstream_link: str) -> str:
    """
    Extract direct download link from Doodstream embed URL.

    Args:
        embeded_doodstream_link: Doodstream (or mirror) embed URL

    Returns:
        Direct download link

    Raises:
        ValueError: If required data cannot be extracted
    """
    if not embeded_doodstream_link:
        raise ValueError("Embed URL cannot be empty")

    logging.info(f"Extracting direct link from Doodstream: {embeded_doodstream_link}")

    try:
        session = _new_session()
        referer = f"{_embed_origin(embeded_doodstream_link)}/"

        # Get initial page content
        logging.debug("Fetching embed page content...")
        response = _make_request(session, embeded_doodstream_link, referer=referer)

        # Extract pass_md5 URL and token
        pass_md5_url = _extract_pass_md5_url(response.text, embeded_doodstream_link)
        token = _extract_token(response.text, pass_md5_url, embeded_doodstream_link)

        # Get video base URL (retry once if the gate asks for a reload)
        video_base_url = _get_video_base_url(session, pass_md5_url, referer=referer)
        if video_base_url == "RELOAD":
            logging.debug("pass_md5 gate requested RELOAD; refetching embed page once")
            response = _make_request(session, embeded_doodstream_link, referer=referer)
            pass_md5_url = _extract_pass_md5_url(response.text, embeded_doodstream_link)
            token = _extract_token(response.text, pass_md5_url, embeded_doodstream_link)
            video_base_url = _get_video_base_url(session, pass_md5_url, referer=referer)

        # Build final direct link
        direct_link = _build_direct_link(video_base_url, token)

        logging.info("Successfully extracted Doodstream direct link")
        return direct_link

    except Exception as err:
        logging.error(f"Failed to extract direct link from Doodstream: {err}")
        raise


if __name__ == "__main__":
    # Setup basic logging for standalone execution
    logging.basicConfig(level=logging.DEBUG)

    try:
        link = input("Enter Doodstream Link: ").strip()
        if not link:
            print("Error: No link provided")
            exit(1)

        result = get_direct_link_from_doodstream(link)
        print(f"Direct Link: {result}")

    except Exception as err:
        print(f"Error: {err}")
        exit(1)