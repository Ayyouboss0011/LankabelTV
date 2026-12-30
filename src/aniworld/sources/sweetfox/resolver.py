import atexit
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests

from ... import config
from ..base import MediaRef
from .players import (
    PlayerDefinition,
    build_embed_url,
    normalize_provider,
    ordered_players,
)

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_RESOLVE_CACHE_TTL = 600.0
_RESOLVE_FAILURE_TTL = 45.0
_MAX_COMPARE_1080 = 1

_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_CACHE_LOCK = threading.Lock()
_RESOLVE_CACHE: Dict[Tuple[str, str], Tuple[float, Optional["ResolvedStream"]]] = {}
_BROWSER_LOCK = threading.Lock()
_XVFB_PROC = None
_XVFB_DISPLAY = None


@dataclass
class MediaVariant:
    url: str
    bandwidth: int = 0
    width: int = 0
    height: int = 0
    codecs: str = ""
    frame_rate: float = 0.0
    video_range: str = ""

    @property
    def hdr(self) -> bool:
        value = (self.video_range or "").strip().upper()
        return bool(value and value != "SDR")

    @property
    def hevc(self) -> bool:
        value = (self.codecs or "").lower()
        return any(codec in value for codec in ("hvc1", "hev1", "h265", "hevc"))

    def score(self) -> Tuple[int, int, int, int, int]:
        return (
            int(self.height or 0),
            int(self.width or 0),
            1 if self.hdr else 0,
            int(self.bandwidth or 0),
            1 if self.hevc else 0,
        )


@dataclass
class ResolvedStream:
    provider: str
    provider_key: str
    url: str
    headers: Dict[str, str]
    media_type: str = "hls"
    width: int = 0
    height: int = 0
    bandwidth: int = 0
    codecs: str = ""
    frame_rate: float = 0.0
    video_range: str = ""
    is_master: bool = False
    variant_url: Optional[str] = None
    page_url: str = ""

    @property
    def hdr(self) -> bool:
        value = (self.video_range or "").strip().upper()
        if value and value != "SDR":
            return True
        return any(tag in (self.codecs or "").lower() for tag in ("dvh", "dvhe", "dva"))

    @property
    def hevc(self) -> bool:
        value = (self.codecs or "").lower()
        return any(codec in value for codec in ("hvc1", "hev1", "h265", "hevc"))

    @property
    def quality_label(self) -> str:
        width = int(self.width or 0)
        height = int(self.height or 0)
        if width >= 3800 or height >= 2160:
            return "2160p"
        if width >= 2500 or height >= 1440:
            return "1440p"
        if width >= 1900 or height >= 1080:
            return "1080p"
        if width >= 1260 or height >= 720:
            return "720p"
        if width >= 840 or height >= 480:
            return "480p"
        if height:
            return f"{height}p"
        return "best"

    @property
    def quality_text(self) -> str:
        parts = [self.quality_label]
        if self.hdr:
            parts.append("HDR")
        if self.hevc:
            parts.append("HEVC")
        if self.bandwidth:
            parts.append(f"{self.bandwidth / 1_000_000:.1f} Mbps")
        return " ".join(parts)

    def score(self) -> Tuple[int, int, int, int, int]:
        return (
            int(self.height or 0),
            int(self.width or 0),
            1 if self.hdr else 0,
            int(self.bandwidth or 0),
            1 if self.is_master else 0,
        )


def _parse_attributes(value: str) -> Dict[str, str]:
    attrs: Dict[str, str] = {}
    for match in _ATTR_RE.finditer(value or ""):
        raw = match.group(2).strip()
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            raw = raw[1:-1]
        attrs[match.group(1).upper()] = raw
    return attrs


def parse_master_playlist(text: str, base_url: str) -> List[MediaVariant]:
    variants: List[MediaVariant] = []
    if "#EXT-X-STREAM-INF" not in (text or ""):
        return variants
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        attrs = _parse_attributes(line.split(":", 1)[1])
        uri = None
        for next_line in lines[idx + 1 :]:
            candidate = next_line.strip()
            if not candidate or candidate.startswith("#"):
                continue
            uri = candidate
            break
        if not uri:
            continue
        width = height = 0
        resolution = attrs.get("RESOLUTION", "")
        res_match = re.match(r"(\d+)\s*x\s*(\d+)", resolution)
        if res_match:
            width = int(res_match.group(1))
            height = int(res_match.group(2))
        try:
            bandwidth = int(
                attrs.get("BANDWIDTH") or attrs.get("AVERAGE-BANDWIDTH") or 0
            )
        except ValueError:
            bandwidth = 0
        try:
            frame_rate = float(attrs.get("FRAME-RATE") or 0)
        except ValueError:
            frame_rate = 0.0
        variants.append(
            MediaVariant(
                url=urljoin(base_url, uri),
                bandwidth=bandwidth,
                width=width,
                height=height,
                codecs=attrs.get("CODECS", ""),
                frame_rate=frame_rate,
                video_range=attrs.get("VIDEO-RANGE", ""),
            )
        )
    return variants


def _is_hls_url(url: str, content_type: str = "") -> bool:
    lowered = (content_type or "").lower()
    if "mpegurl" in lowered:
        return True
    return urlparse(url).path.lower().endswith(".m3u8")


def _is_mp4_url(url: str, content_type: str = "") -> bool:
    lowered = (content_type or "").lower()
    if "text/html" in lowered:
        return False
    if "video/mp4" in lowered:
        return True
    return urlparse(url).path.lower().endswith(".mp4")


def _is_candidate_api(url: str, response: Any) -> bool:
    lowered = (url or "").lower()
    if "/api/source/" in lowered:
        return True
    if "/api/b/" in lowered:
        return True
    if "q.vidgold.vip" in lowered and ("/movie" in lowered or "/tv" in lowered):
        return True
    if "mode=json" in lowered and ("/movie" in lowered or "/tv" in lowered):
        return True
    try:
        content_type = (response.headers.get("content-type") or "").lower()
    except Exception:
        content_type = ""
    if "application/json" in content_type and (
        "/api/" in lowered or "mode=json" in lowered
    ):
        return True
    return False


def _extract_media_from_json(obj: Any) -> Tuple[List[str], List[str]]:
    media_urls: List[str] = []
    inline_manifests: List[str] = []

    def add_url(value: Any) -> None:
        if not isinstance(value, str):
            return
        text = value.strip()
        if not text:
            return
        if text.startswith("#EXTM3U"):
            if text not in inline_manifests:
                inline_manifests.append(text)
            return
        lowered = text.lower()
        if lowered.startswith(("http://", "https://", "/")):
            if any(
                marker in lowered
                for marker in (".m3u8", ".mp4", "/api?d=", "master.m3u8")
            ):
                if text not in media_urls:
                    media_urls.append(text)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("source", "stream", "streams", "qualities", "sources", "links"):
                if key in node and isinstance(node[key], (dict, list)):
                    walk(node[key])
            for key in ("manifest", "url", "playlist", "file", "src"):
                if key in node:
                    value = node[key]
                    if isinstance(value, str):
                        add_url(value)
                    elif isinstance(value, dict):
                        for inner in ("url", "playlist", "file", "src"):
                            if isinstance(value.get(inner), str):
                                add_url(value[inner])
            skip = {
                "source",
                "stream",
                "streams",
                "qualities",
                "sources",
                "links",
                "manifest",
                "url",
                "playlist",
                "file",
                "src",
                "subtitles",
                "tracks",
                "audioTracks",
                "headers",
                "meta",
                "image",
                "poster",
                "backdrop",
                "thumbnail",
            }
            for key, value in node.items():
                if key in skip:
                    continue
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(obj)
    return media_urls, inline_manifests


def _quality_from_dimensions(width: Any, height: Any) -> Tuple[int, int]:
    try:
        return int(width or 0), int(height or 0)
    except (TypeError, ValueError):
        return 0, 0


def _ensure_display() -> Optional[str]:
    global _XVFB_PROC, _XVFB_DISPLAY
    display = os.environ.get("DISPLAY")
    if display:
        return display
    if _XVFB_PROC is not None and _XVFB_PROC.poll() is None:
        return _XVFB_DISPLAY
    xvfb = shutil.which("Xvfb")
    if not xvfb:
        return None
    for number in range(98, 110):
        if os.path.exists(f"/tmp/.X11-unix/X{number}"):
            continue
        try:
            proc = subprocess.Popen(
                [
                    xvfb,
                    f":{number}",
                    "-screen",
                    "0",
                    "1366x900x24",
                    "-nolisten",
                    "tcp",
                    "-ac",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            continue
        time.sleep(0.8)
        if proc.poll() is None:
            _XVFB_PROC = proc
            _XVFB_DISPLAY = f":{number}"
            atexit.register(_stop_xvfb)
            return _XVFB_DISPLAY
        try:
            proc.terminate()
        except OSError:
            pass
    return None


def _stop_xvfb() -> None:
    global _XVFB_PROC
    if _XVFB_PROC is not None and _XVFB_PROC.poll() is None:
        try:
            _XVFB_PROC.terminate()
            _XVFB_PROC.wait(timeout=2)
        except Exception:
            try:
                _XVFB_PROC.kill()
            except Exception:
                pass
    _XVFB_PROC = None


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
    except Exception:
        return False


def _base_headers(page_url: str, cookies: Optional[str] = None) -> Dict[str, str]:
    parsed = urlparse(page_url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": page_url,
    }
    if origin:
        headers["Origin"] = origin
    if cookies:
        headers["Cookie"] = cookies
    return headers


def _cookies_for(context: Any, url: str) -> str:
    try:
        cookies = context.cookies(url)
    except Exception:
        return ""
    return "; ".join(
        f"{cookie.get('name')}={cookie.get('value')}"
        for cookie in cookies or []
        if cookie.get("name")
    )


def _fetch_text(
    context: Any,
    url: str,
    headers: Dict[str, str],
) -> Optional[str]:
    try:
        response = context.request.get(
            url,
            headers={
                "Referer": headers.get("Referer", ""),
                "Accept": "*/*",
                "User-Agent": headers.get("User-Agent", _USER_AGENT),
            },
            timeout=15000,
            fail_on_status_code=False,
        )
        if response.ok:
            return response.text()
    except Exception:
        pass
    try:
        response = requests.get(
            url, headers=headers, timeout=15, verify=False
        )
        if response.ok:
            return response.text
    except requests.RequestException:
        return None
    return None


def _video_info(page: Any) -> Dict[str, Any]:
    try:
        info = page.evaluate(
            """() => {
                const v = document.querySelector('video');
                if (!v) return null;
                return {
                    width: v.videoWidth || 0,
                    height: v.videoHeight || 0,
                    src: v.currentSrc || v.src || '',
                    ready: v.readyState || 0,
                };
            }"""
        )
        return info or {}
    except Exception:
        return {}


def _manifest_to_stream(
    manifest_url: str,
    text: str,
    headers: Dict[str, str],
    player: PlayerDefinition,
    page_url: str,
    video_info: Dict[str, Any],
) -> Optional[ResolvedStream]:
    if not text:
        return None
    if "#EXT-X-STREAM-INF" in text:
        variants = [
            variant
            for variant in parse_master_playlist(text, manifest_url)
            if not variant.url.startswith("data:")
        ]
        if not variants:
            return None
        best = max(variants, key=lambda variant: variant.score())
        return ResolvedStream(
            provider=player.label,
            provider_key=player.key,
            url=manifest_url,
            variant_url=best.url,
            headers=headers,
            media_type="hls",
            width=best.width,
            height=best.height,
            bandwidth=best.bandwidth,
            codecs=best.codecs,
            frame_rate=best.frame_rate,
            video_range=best.video_range,
            is_master=True,
            page_url=page_url,
        )
    if text.lstrip().startswith("#EXTM3U"):
        width, height = _quality_from_dimensions(
            video_info.get("width"), video_info.get("height")
        )
        return ResolvedStream(
            provider=player.label,
            provider_key=player.key,
            url=manifest_url,
            headers=headers,
            media_type="hls",
            width=width,
            height=height,
            page_url=page_url,
        )
    return None


def _resolve_in_browser(
    embed_url: str,
    player: PlayerDefinition,
    timeout_s: int,
    headed: bool,
) -> Optional[ResolvedStream]:
    if not _playwright_available():
        raise RuntimeError(
            "Playwright is not installed. Install it with 'pip install playwright' "
            "and 'playwright install chromium'."
        )
    from playwright.sync_api import sync_playwright

    profile_dir = os.environ.get("SWEETFOX_PROFILE_DIR") or os.path.join(
        os.path.expanduser("~"), ".aniworld", "sweetfox-browser"
    )
    if headed:
        display = _ensure_display()
        if not display:
            logging.info("SweetFox: no display available for headed browser")
            return None

    p = sync_playwright().start()
    browser = None
    context = None
    try:
        if headed:
            os.makedirs(profile_dir, exist_ok=True)
            context = p.chromium.launch_persistent_context(
                profile_dir,
                headless=False,
                args=_browser_args(),
                viewport={"width": 1280, "height": 800},
                user_agent=_USER_AGENT,
                locale="de-DE",
                env={**os.environ, "DISPLAY": display},
            )
        else:
            browser = p.chromium.launch(headless=True, args=_browser_args())
            context = browser.new_context(
                user_agent=_USER_AGENT,
                viewport={"width": 1280, "height": 800},
                locale="de-DE",
                extra_http_headers={"Referer": f"{config.SWEETFOX_BASE_URL}/"},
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
        api_payloads: List[Tuple[str, str]] = []
        api_urls: List[str] = []
        seen_manifest = set()
        seen_direct = set()
        seen_api = set()

        def on_response(response: Any) -> None:
            try:
                url = response.url
                if not url or url.startswith("blob:"):
                    return
                if response.status >= 400:
                    return
                if _is_candidate_api(url, response):
                    if url not in seen_api:
                        seen_api.add(url)
                        try:
                            body = response.text()
                        except Exception:
                            body = ""
                        if body and len(body) < 2_000_000:
                            api_payloads.append((url, body))
                        else:
                            api_urls.append(url)
                content_type = (response.headers.get("content-type") or "").lower()
                path = urlparse(url).path.lower()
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

        def on_page(new_page: Any) -> None:
            if new_page is page:
                return
            try:
                new_page.close()
            except Exception:
                pass

        context.on("page", on_page)

        try:
            page.goto(
                embed_url,
                wait_until="domcontentloaded",
                timeout=min(max(timeout_s * 1000, 15000), 45000),
            )
        except Exception as err:
            logging.debug("SweetFox: navigation issue for %s: %s", player.key, err)

        deadline = time.monotonic() + max(8, int(timeout_s))
        click_at = time.monotonic() + 1.8
        clicked = False
        while time.monotonic() < deadline:
            try:
                page.wait_for_timeout(400)
            except Exception:
                break
            if not clicked and time.monotonic() >= click_at:
                try:
                    page.mouse.click(640, 400)
                except Exception:
                    pass
                clicked = True
            if manifest_urls or direct_urls or api_payloads or api_urls:
                try:
                    page.wait_for_timeout(1600)
                except Exception:
                    pass
                break
            info = _video_info(page)
            if info.get("ready", 0) >= 2:
                try:
                    page.wait_for_timeout(900)
                except Exception:
                    pass
                break

        page_url = page.url or embed_url
        video_info = _video_info(page)
        for extra_page in list(context.pages):
            if extra_page is page:
                continue
            extra_info = _video_info(extra_page)
            if extra_info.get("height", 0) > video_info.get("height", 0):
                video_info = extra_info

        candidates: List[ResolvedStream] = []
        api_media: List[Tuple[str, str]] = []
        inline_manifests: List[Tuple[str, str]] = []

        def ingest_api_text(api_url: str, body: str) -> None:
            try:
                payload = json.loads(body)
            except Exception:
                return
            media_urls, inline = _extract_media_from_json(payload)
            for media_url in media_urls:
                api_media.append((api_url, media_url))
            for manifest_text in inline:
                inline_manifests.append((api_url, manifest_text))

        for api_url, body in api_payloads:
            ingest_api_text(api_url, body)
        for api_url in api_urls[:6]:
            headers = _base_headers(page_url, _cookies_for(context, api_url))
            body = _fetch_text(context, api_url, headers)
            if body:
                ingest_api_text(api_url, body)

        seen_api_media = set()
        for api_url, media_url in api_media[:24]:
            full_url = urljoin(api_url, media_url)
            if full_url in seen_api_media:
                continue
            seen_api_media.add(full_url)
            headers = _base_headers(page_url, _cookies_for(context, full_url))
            if _is_hls_url(full_url):
                text = _fetch_text(context, full_url, headers)
                candidate = _manifest_to_stream(
                    full_url,
                    text or "",
                    headers,
                    player,
                    page_url,
                    video_info,
                )
                if candidate:
                    candidates.append(candidate)
            elif _is_mp4_url(full_url):
                width, height = _quality_from_dimensions(
                    video_info.get("width"), video_info.get("height")
                )
                candidates.append(
                    ResolvedStream(
                        provider=player.label,
                        provider_key=player.key,
                        url=full_url,
                        headers=headers,
                        media_type="mp4",
                        width=width,
                        height=height,
                        page_url=page_url,
                    )
                )

        for api_url, manifest_text in inline_manifests[:6]:
            headers = _base_headers(page_url, _cookies_for(context, api_url))
            candidate = _manifest_to_stream(
                api_url,
                manifest_text,
                headers,
                player,
                page_url,
                video_info,
            )
            if candidate:
                candidates.append(candidate)

        for manifest_url in list(manifest_urls)[:12]:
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
            if candidate:
                candidates.append(candidate)

        for direct_url in list(direct_urls)[:6]:
            headers = _base_headers(page_url, _cookies_for(context, direct_url))
            width, height = _quality_from_dimensions(
                video_info.get("width"), video_info.get("height")
            )
            candidates.append(
                ResolvedStream(
                    provider=player.label,
                    provider_key=player.key,
                    url=direct_url,
                    headers=headers,
                    media_type="mp4",
                    width=width,
                    height=height,
                    page_url=page_url,
                )
            )

        video_src = str(video_info.get("src") or "")
        if (
            video_src.startswith("http")
            and not _is_hls_url(video_src)
            and _is_mp4_url(video_src)
        ):
            headers = _base_headers(page_url, _cookies_for(context, video_src))
            width, height = _quality_from_dimensions(
                video_info.get("width"), video_info.get("height")
            )
            candidates.append(
                ResolvedStream(
                    provider=player.label,
                    provider_key=player.key,
                    url=video_src,
                    headers=headers,
                    media_type="mp4",
                    width=width,
                    height=height,
                    page_url=page_url,
                )
            )

        unique: Dict[str, ResolvedStream] = {}
        for candidate in candidates:
            logging.debug(
                "SweetFox candidate %s: %s (%s, master=%s)",
                player.key,
                candidate.url[:160],
                candidate.quality_text,
                candidate.is_master,
            )
            existing = unique.get(candidate.url)
            if existing is None or candidate.score() > existing.score():
                unique[candidate.url] = candidate
        if not unique:
            return None
        best = max(unique.values(), key=lambda item: item.score())
        logging.info(
            "SweetFox: %s resolved via %s (%s, %s)",
            embed_url,
            player.label,
            best.quality_text,
            best.media_type,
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


def resolve_provider(ref: MediaRef, player: PlayerDefinition) -> Optional[ResolvedStream]:
    cache_key = (player.key, ref.cache_key)
    cached, value = _cache_get(cache_key)
    if cached:
        return value

    embed_url = build_embed_url(
        player, ref.media_type, ref.tmdb_id, ref.season, ref.episode
    )
    mode = (config.SWEETFOX_BROWSER_MODE or "auto").lower()
    if mode == "headed":
        attempts = [True]
    elif mode == "headless":
        attempts = [False]
    elif player.family == "brand":
        attempts = [True]
    else:
        attempts = [False, True]

    result: Optional[ResolvedStream] = None
    error: Optional[Exception] = None
    with _BROWSER_LOCK:
        for headed in attempts:
            if headed and not _ensure_display():
                continue
            try:
                result = _resolve_in_browser(
                    embed_url,
                    player,
                    config.SWEETFOX_BROWSER_TIMEOUT,
                    headed,
                )
            except Exception as err:
                error = err
                logging.warning(
                    "SweetFox resolver error for %s (%s): %s",
                    player.key,
                    embed_url,
                    err,
                )
                break
            if result is not None:
                break

    if result is None and error is not None and not _playwright_available():
        raise error
    _cache_set(cache_key, result)
    return result


def resolve_best(
    ref: MediaRef,
    preferred_provider: Optional[str] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> Optional[ResolvedStream]:
    from .client import SweetFoxClient

    preferred_key = normalize_provider(preferred_provider)
    allowed = config.SWEETFOX_PROVIDERS or None
    players = ordered_players(preferred_key, allowed=allowed)
    if not players:
        players = ordered_players(preferred_key)

    try:
        uhd_available = SweetFoxClient().is_uhd(
            ref.media_type, ref.tmdb_id, ref.season, ref.episode
        )
    except Exception:
        uhd_available = False

    successes = 0
    best: Optional[ResolvedStream] = None
    tried_brand = False
    tried_keys = set()

    for player in players:
        if player.key in tried_keys:
            continue
        if player.family == "brand":
            if player.key != preferred_key and (tried_brand or not uhd_available):
                continue
            tried_brand = True
        tried_keys.add(player.key)
        if progress:
            try:
                progress(f"SweetFox: Trying {player.label}...")
            except Exception:
                pass
        try:
            stream = resolve_provider(ref, player)
        except Exception as err:
            logging.warning("SweetFox: provider %s failed: %s", player.label, err)
            stream = None
        if not stream:
            continue

        if preferred_key and player.key == preferred_key:
            return stream

        if best is None or stream.score() > best.score():
            best = stream
        if (stream.height or 0) >= 2160 or (stream.width or 0) >= 3840:
            break
        if (stream.height or 0) >= 1080 or (stream.width or 0) >= 1920:
            successes += 1
            if successes >= _MAX_COMPARE_1080:
                break

    return best


__all__ = [
    "MediaVariant",
    "ResolvedStream",
    "parse_master_playlist",
    "resolve_provider",
    "resolve_best",
]
