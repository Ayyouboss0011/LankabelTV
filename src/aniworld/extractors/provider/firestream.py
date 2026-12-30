"""Firestream extractor (firestream.to / firefreestream.space).

The player requests a signed playback URL via
``POST /api/videos/<embed-id>/resolve`` with a client-generated blob that
is produced by obfuscated WebCrypto code. Reproducing the blob outside a
real browser is impractical, so this extractor drives headless Chromium
(Playwright, already part of the Docker image for the SweetFox resolver),
lets the page's own JavaScript perform the resolve call and captures the
response:

    {"playbackFormat": "hls",
     "signedVideoUrl": "/playback/<token>/hd/video.m3u8", ...}

Verified 2026-12-30 ("Die Odyssee" 2026, via Filmpalast):
* playback m3u8 = single 720p h264 variant (~3 Mbit/s) + AAC,
  German dub confirmed via Whisper transcription,
* yt-dlp downloads it fine with the embed URL as Referer, no cookies.

The signed playback URL is cached for 10 minutes (failures 45 s). Browsers
are serialised through a lock so only one Chromium runs at a time.
"""

import logging
import threading
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from ... import config

DEFAULT_TIMEOUT_S = 45
_CACHE_TTL_S = 600.0
_FAIL_TTL_S = 45.0

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_BROWSER_LOCK = threading.Lock()
_RESOLVE_CACHE: Dict[str, Tuple[float, Optional[str]]] = {}

# Response keys that may carry the playback URL, in preference order
_PLAYBACK_KEYS = (
    "signedVideoUrl",
    "signedVideoMp4Url",
    "signedVideoSdUrl",
    "signedVideoSdMp4Url",
)


def _browser_args() -> List[str]:
    return [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-blink-features=AutomationControlled",
        "--autoplay-policy=no-user-gesture-required",
        "--mute-audio",
        "--disable-notifications",
        "--disable-popup-blocking",
    ]


def _playwright_available() -> bool:
    try:
        import playwright  # noqa: F401

        return True
    except ImportError:
        return False


def _register_provider_headers(embed_url: str, playback_url: str) -> None:
    """Register the headers yt-dlp needs for this movie.

    The playback CDN accepted requests without cookies in testing; the
    embed URL as Referer mirrors what the page player sends. Both the
    original (firestream.to) and the final (firefreestream.space) embed
    URL are registered; the last one wins in the header dict.
    """
    referers = []
    try:
        origin = "{0.scheme}://{0.netloc}".format(urlparse(playback_url))
        embed_path = urlparse(embed_url).path or "/e/"
        referers.append(f"{origin}{embed_path}")
    except Exception:
        pass
    referers.append(embed_url)

    wanted = [f"User-Agent: {_USER_AGENT}"]
    wanted += [f'Referer: "{r}"' for r in reversed(referers)]
    for store in (config.PROVIDER_HEADERS_D, config.PROVIDER_HEADERS_W):
        headers = store.setdefault("Firestream", [])
        for header in wanted:
            if header not in headers:
                headers.append(header)


def _resolve_with_browser(embed_url: str) -> str:
    """Open the embed in headless Chromium, capture the resolve response."""
    if not _playwright_available():
        raise RuntimeError(
            "Playwright is not installed. Install it with 'pip install playwright' "
            "and 'playwright install chromium'."
        )
    from playwright.sync_api import sync_playwright

    captured: List[Tuple[str, int, Optional[dict]]] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=_browser_args())
        try:
            context = browser.new_context(
                user_agent=_USER_AGENT,
                viewport={"width": 1280, "height": 800},
                locale="de-DE",
            )
            context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            page = context.new_page()

            def on_new_page(new_page):
                if new_page is page:
                    return
                try:
                    new_page.close()
                except Exception:
                    pass

            context.on("page", on_new_page)

            def on_response(resp):
                url = resp.url
                # Capture the resolve call (the URL suffix may carry more
                # than just /resolve on some variants)
                if "/api/videos/" in url and "resolve" in url:
                    try:
                        captured.append((url, resp.status, resp.json()))
                    except Exception:
                        captured.append((url, resp.status, None))

            page.on("response", on_response)

            page.goto(embed_url, wait_until="domcontentloaded", timeout=60000)

            # The resolve call fires on page load (player prefetch). If it
            # did not, nudge the player and keep waiting.
            deadline = time.time() + DEFAULT_TIMEOUT_S
            nudged = False
            while time.time() < deadline and not captured:
                page.wait_for_timeout(500)
                if not nudged and time.time() > deadline - DEFAULT_TIMEOUT_S + 8:
                    nudged = True
                    try:
                        for sel in (
                            ".plyr__play-large",
                            ".plyr__controls__button",
                            "[data-plyr='play']",
                        ):
                            for el in page.query_selector_all(sel)[:3]:
                                el.click(timeout=1500)
                    except Exception:
                        pass
        finally:
            try:
                browser.close()
            except Exception:
                pass

    for url, status, data in captured:
        if status != 200 or not data:
            continue
        for key in _PLAYBACK_KEYS:
            value = data.get(key)
            if value:
                if value.startswith("/"):
                    value = urljoin(url, value)
                logging.info("Firestream resolve -> %s", value[:130])
                return value

    raise ValueError(
        f"No Firestream resolve response captured for {embed_url} "
        f"(captured: {len(captured)})"
    )


def get_direct_link_from_firestream(embeded_firestream_link: str) -> str:
    """Direct HLS/MP4 link for a Firestream embed (firestream.to/e/...)."""
    now = time.time()
    cached = _RESOLVE_CACHE.get(embeded_firestream_link)
    if cached:
        ts, link = cached
        ttl = _CACHE_TTL_S if link else _FAIL_TTL_S
        if now - ts < ttl:
            if link:
                return link
            raise ValueError("Cached Firestream resolve failure (retry in <1 min)")

    with _BROWSER_LOCK:
        link = None
        last_err: Optional[Exception] = None
        # Firestream sometimes shows an ad interstitial first that keeps the
        # player (and its resolve call) from initializing; retry once.
        for attempt in range(2):
            try:
                link = _resolve_with_browser(embeded_firestream_link)
                break
            except Exception as err:  # noqa: BLE001
                last_err = err
                if attempt == 0:
                    time.sleep(2)
        if not link:
            _RESOLVE_CACHE[embeded_firestream_link] = (time.time(), None)
            raise last_err  # type: ignore[misc]

    _RESOLVE_CACHE[embeded_firestream_link] = (time.time(), link)
    _register_provider_headers(embeded_firestream_link, link)
    return link
