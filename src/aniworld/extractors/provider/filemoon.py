"""Filemoon extractor for the Byse video platform (filemoon.to and rotating mirrors).

Since late 2026 filemoon.to runs the "Byse" SPA: /d/ pages are a Vite app without
iframes, and video sources come from a JSON API protected by a proof-of-work
captcha plus a device-attestation channel. The playback response is additionally
AES-256-GCM encrypted (key delivered in the response itself, split into parts).

This module reimplements that flow end to end:

1. GET  https://<filemoon-host>/api/videos/<code>/details
       -> embed_frame_url (embed host) + direct_base_url (answer-server host);
       resolving hosts dynamically survives the platform's domain rotations.
2. POST https://<embed-host>/api/videos/<code>/embed/captcha   -> PoW challenge
3. Solve the PoW: custom ChaCha-like 32-bit hash over "<nonce>:<counter>",
   solution = decimal counter whose digest has >= difficulty leading zero bits
   (ported from the site's pow-*.js chunk; verified against the JS original).
4. POST .../embed/captcha/verify {pow_token, solution}          -> captcha token
5. POST https://<answer-host>/api/videos/access/challenge + /attest
       -> device-attestation token (ECDSA P-256 keypair, browser-fingerprint
       payload; the server accepts a clean non-automated fingerprint).
6. POST https://<answer-host>/api/videos/<code>/playback
   (Content-Type: text/plain, envelope {"headers": {...}, "body": {...}})
       -> encrypted playback config.
7. Decrypt (AES-256-GCM; key = concat of key_parts selected by "version":
   parts [n, 31-n]) and return the highest-quality HLS source URL.

Image captchas ("picture": true) cannot be solved; those raise ValueError.
"""

import base64
import json
import logging
import time
import uuid
from typing import Optional
from urllib.parse import urlparse

try:
    from curl_cffi import requests as cffi_requests
except ImportError:  # pragma: no cover - dependency guard (keeps package import safe)
    cffi_requests = None

try:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # pragma: no cover - dependency guard
    hashes = None
    ec = None
    AESGCM = None

from ...config import RANDOM_USER_AGENT, DEFAULT_REQUEST_TIMEOUT

# ---------------------------------------------------------------------------
# Byse platform constants
# ---------------------------------------------------------------------------

FILEMOON_FALLBACK_HOST = "filemoon.to"
# Persona sent for the device attestation (clean desktop Chrome on Windows).
_ATTEST_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
_POW_SOLVE_BUDGET_S = 240  # server token lives 1800 s; keep well below UI budgets
_LEGACY_THUMBS_HOST = "https://videothumbs.me"


class FilemoonExtractionError(ValueError):
    """Raised when the Byse flow cannot produce a source URL."""


# ---------------------------------------------------------------------------
# PoW solver (port of the site's pow-*.js chunk)
# ---------------------------------------------------------------------------

_M32 = 0xFFFFFFFF


def _rotl32(x: int, n: int) -> int:
    x &= _M32
    return ((x << n) | (x >> (32 - n))) & _M32


def _byse_hash(data: bytes) -> list:
    """Custom Byse hash: returns 8 uint32 words (256-bit digest).

    Byte-for-byte port of ``Oo()`` from the Byse pow chunk, unsigned 32-bit
    arithmetic (all operations are bit-identical mod 2^32).
    """
    r, n, o, s = 1779033703, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A
    e = len(data)

    # phase 1: absorb message bytes, then 8 padding rounds
    for a in range(e):
        r = (r + data[a]) & _M32
        r = _rotl32(r, 7)
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 16)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 12)
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 8)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 7)
    for _ in range(8):
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 16)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 12)
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 8)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 7)

    # phase 2: 512 mixing rounds, snapshot state into de[]
    de = [0] * 512
    for a in range(512):
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 16)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 12)
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 8)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 7)
        de[a] = (r ^ o) & _M32

    # phase 3: Ro=2 in-place rounds over de (note: r ^= g before each round)
    for _ in range(2):
        for l in range(512):
            dl = de[l]
            g = (dl + de[dl & 511]) & _M32
            g = _rotl32(g, 13)
            g ^= (de[(l + 1) & 511] * -1640531535) & _M32
            g &= _M32
            de[l] = g
            r = (r ^ g) & _M32
            r = (r + n) & _M32
            s ^= r; s = _rotl32(s, 16)
            o = (o + s) & _M32
            n ^= o; n = _rotl32(n, 12)
            r = (r + n) & _M32
            s ^= r; s = _rotl32(s, 8)
            o = (o + s) & _M32
            n ^= o; n = _rotl32(n, 7)

    # phase 4: final 8 output words
    words = []
    for a in range(8):
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 16)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 12)
        r = (r + n) & _M32
        s ^= r; s = _rotl32(s, 8)
        o = (o + s) & _M32
        n ^= o; n = _rotl32(n, 7)
        l = r
        g = a * 64
        for p in range(64):
            m = de[g + p]
            l = (l + m) & _M32
            l = _rotl32(l, 5)
            l ^= (m * -2048144777) & _M32
            l &= _M32
        words.append((l ^ o) & _M32)
    return words


def _leading_zero_bits(words: list) -> int:
    total = 0
    for w in words:
        if w == 0:
            total += 32
            continue
        return total + (32 - w.bit_length())
    return total


def _solve_pow(nonce: str, difficulty: int) -> str:
    """Brute-force the decimal counter whose digest has enough leading zero bits."""
    prefix = nonce.encode() + b":"
    counter = 0
    deadline = time.monotonic() + _POW_SOLVE_BUDGET_S
    while True:
        for _ in range(32):
            b = str(counter)
            if _leading_zero_bits(_byse_hash(prefix + b.encode())) >= difficulty:
                return b
            counter += 1
        if time.monotonic() > deadline:
            raise FilemoonExtractionError(
                f"PoW solve exceeded {_POW_SOLVE_BUDGET_S}s budget (difficulty {difficulty})"
            )


# ---------------------------------------------------------------------------
# Device attestation (ECDSA P-256, mirrors the site's WebCrypto flow)
# ---------------------------------------------------------------------------


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _der_to_p1363(der: bytes, coord_len: int = 32) -> bytes:
    """DER ECDSA signature -> P1363 (r||s), the format WebCrypto emits."""
    idx = 2
    if der[1] & 0x80:
        idx = 2 + (der[1] & 0x7F)
    if der[idx] != 0x02:
        raise FilemoonExtractionError("Unexpected DER signature format")
    rlen = der[idx + 1]
    r = int.from_bytes(der[idx + 2:idx + 2 + rlen], "big")
    idx += 2 + rlen
    if der[idx] != 0x02:
        raise FilemoonExtractionError("Unexpected DER signature format")
    slen = der[idx + 1]
    s = int.from_bytes(der[idx + 2:idx + 2 + slen], "big")
    return r.to_bytes(coord_len, "big") + s.to_bytes(coord_len, "big")


def _hex_id(n_bytes: int = 16) -> str:
    return uuid.uuid4().hex[: n_bytes * 2]


def _attest_client() -> dict:
    """Browser-fingerprint payload (clean desktop Chrome persona)."""
    brands = [
        {"brand": "Google Chrome", "version": "131.0.6778.85"},
        {"brand": "Chromium", "version": "131.0.6778.85"},
        {"brand": "Not_A Brand", "version": "24"},
    ]
    return {
        "user_agent": _ATTEST_USER_AGENT,
        "architecture": "x86",
        "bitness": "64",
        "platform": "Windows",
        "platform_version": "15.0.0",
        "model": "",
        "ua_full_version": "131.0.6778.85",
        "full_version_list": brands,
        "brand_full_versions": brands,
        "pixel_ratio": 1,
        "screen_width": 1920,
        "screen_height": 1080,
        "color_depth": 24,
        "languages": ["de-DE", "de", "en"],
        "timezone": "Europe/Berlin",
        "hardware_concurrency": 8,
        "device_memory": 8,
        "touch_points": 0,
        "webgl_vendor": "Google Inc. (Intel)",
        "webgl_renderer": "ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "canvas_hash": _hex_id(),
        "audio_hash": _hex_id(),
        "webgl_params_hash": _hex_id(),
        "fonts_hash": _hex_id(),
        "codecs_hash": _hex_id(),
        "pointer_type": "fine",
        "extra": {
            "vendor": "Google Inc.",
            "appVersion": _ATTEST_USER_AGENT.replace("Mozilla/", ""),
        },
        "environment": {
            "wd": "missing", "gl": 0, "pt": 0, "pf": "Win32",
            "ow": 1920, "oh": 1080, "av": True, "sc": True,
        },
    }


def _device_attestation(session, answer_host: str, referer: str) -> dict:
    """Run challenge+attest against the answer server; return the fingerprint dict."""
    base = f"https://{answer_host}"
    hdrs = _json_headers(referer, base)
    r = session.post(f"{base}/api/videos/access/challenge", headers=hdrs, data="{}",
                     timeout=DEFAULT_REQUEST_TIMEOUT)
    r.raise_for_status()
    ch = r.json()

    if ec is None or hashes is None:
        raise FilemoonExtractionError("cryptography package missing; cannot attest")
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_numbers()
    nums = priv.private_numbers()
    bj = lambda v: _b64url(v.to_bytes(32, "big"))  # noqa: E731
    pubjwk = {"kty": "EC", "crv": "P-256", "x": bj(pub.x), "y": bj(pub.y), "ext": True}
    der_sig = priv.sign(ch["nonce"].encode(), ec.ECDSA(hashes.SHA256()))
    signature = _b64url(_der_to_p1363(der_sig))

    viewer_id, device_id = str(uuid.uuid4()), str(uuid.uuid4())
    body = {
        "purpose": "watch",
        "viewer_id": viewer_id,
        "device_id": device_id,
        "challenge_id": ch["challenge_id"],
        "nonce": ch["nonce"],
        "signature": signature,
        "public_key": pubjwk,
        "client": _attest_client(),
        "storage": {"indexed_db": f"{viewer_id}:{device_id}",
                    "cache_storage": f"{viewer_id}:{device_id}"},
        "attributes": {"entropy": "high"},
    }
    r = session.post(f"{base}/api/videos/access/attest", headers=hdrs,
                     data=json.dumps(body), timeout=DEFAULT_REQUEST_TIMEOUT)
    if r.status_code >= 400:
        logging.error(f"Filemoon attest failed {r.status_code}: {r.text[:300]}")
    r.raise_for_status()
    a = r.json()
    return {
        "token": a["token"],
        "viewer_id": a.get("viewer_id") or viewer_id,
        "device_id": a.get("device_id") or device_id,
        "confidence": a.get("confidence"),
    }


# ---------------------------------------------------------------------------
# Playback payload decryption
# ---------------------------------------------------------------------------


def _decrypt_playback(obj: dict) -> dict:
    """AES-256-GCM decryption of the playback config (key ships with the payload)."""
    if AESGCM is None:
        raise FilemoonExtractionError("cryptography package missing; cannot decrypt playback")
    parts = obj.get("key_parts") or []
    version = obj.get("version")
    # version table: "n" -> use parts [n, 31-n] (1-based); else all parts in order
    if isinstance(version, str) and version.strip().isdigit():
        n = int(version.strip())
        if 1 <= n <= 20:
            i, a_idx = n, 31 - n
            if 1 <= i <= len(parts) and 1 <= a_idx <= len(parts):
                sel = [parts[i - 1], parts[a_idx - 1]]
                if all(isinstance(p, str) and p for p in sel):
                    parts = sel
    key = b"".join(_b64url_decode(p) for p in parts if p)
    iv = _b64url_decode(obj["iv"])
    payload = _b64url_decode(obj["payload"])
    plain = AESGCM(key).decrypt(iv, payload, None)
    return json.loads(plain)


def _pick_best_source(cfg: dict) -> Optional[str]:
    sources = cfg.get("sources") or []
    if not sources:
        return None
    def _height(src):
        try:
            return int(src.get("height") or 0)
        except (TypeError, ValueError):
            return 0
    best = max(sources, key=_height)
    return best.get("url")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _new_session():
    if cffi_requests is None:
        raise FilemoonExtractionError(
            "curl_cffi package missing; the Byse API blocks non-impersonated TLS clients"
        )
    session = cffi_requests.Session(impersonate="chrome")
    session.headers.update({"User-Agent": _ATTEST_USER_AGENT})
    return session


def _json_headers(referer: str, origin: str) -> dict:
    return {
        "Accept": "*/*",
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        "Origin": origin,
        "Referer": referer,
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
        "Content-Type": "application/json",
    }


def _extract_code(embeded_filemoon_link: str) -> tuple:
    """Return (video_code, filemoon_host) from a /d/ or /e/ URL."""
    parsed = urlparse(embeded_filemoon_link)
    host = parsed.netloc or FILEMOON_FALLBACK_HOST
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        raise FilemoonExtractionError(f"Cannot extract video code from {embeded_filemoon_link}")
    code = parts[-1]
    if not code:
        raise FilemoonExtractionError(f"Cannot extract video code from {embeded_filemoon_link}")
    return code, host


def _fetch_details(session, code: str, filemoon_host: str) -> dict:
    """Public details endpoint: resolves embed host + answer host (domain rotation)."""
    referer = f"https://{filemoon_host}/d/{code}"
    headers = _json_headers(referer, f"https://{filemoon_host}")
    r = session.get(f"https://{filemoon_host}/api/videos/{code}/details",
                    headers=headers, timeout=DEFAULT_REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.json()


def _origin_of(url: Optional[str], fallback: str) -> str:
    if not url:
        return fallback
    parsed = urlparse(url if "://" in url else f"https://{url}")
    return parsed.netloc or fallback


# ---------------------------------------------------------------------------
# Public extractor API (dispatched by aniworld.models via extractors/__init__)
# ---------------------------------------------------------------------------


def get_direct_link_from_filemoon(embeded_filemoon_link: str) -> str:
    """
    Extract a direct HLS source URL from a Filemoon (Byse) embed URL.

    Args:
        embeded_filemoon_link: Filemoon /d/ or /e/ URL

    Returns:
        Highest-quality HLS (m3u8) source URL (signed, short-lived)

    Raises:
        ValueError / FilemoonExtractionError: If extraction fails
    """
    if not embeded_filemoon_link:
        raise ValueError("Embed URL cannot be empty")

    logging.info(f"Extracting direct link from Filemoon: {embeded_filemoon_link}")
    code, filemoon_host = _extract_code(embeded_filemoon_link)

    session = _new_session()
    details = _fetch_details(session, code, filemoon_host)

    embed_host = _origin_of(details.get("embed_frame_url"), filemoon_host)
    answer_host = _origin_of(details.get("direct_base_url"), embed_host)
    logging.debug(f"Filemoon hosts: embed={embed_host} answer={answer_host}")

    # --- warm up the embed frame page (sets any surface cookies) ---
    embed_referer = details.get("embed_frame_url") or f"https://{embed_host}/_/{code}"
    session.get(embed_referer, timeout=DEFAULT_REQUEST_TIMEOUT)

    embed_headers = _json_headers(embed_referer, f"https://{embed_host}")
    embed_headers["X-Embed-Origin"] = filemoon_host
    embed_headers["X-Embed-Referer"] = f"https://{filemoon_host}/"
    embed_headers["X-Embed-Parent"] = f"https://{filemoon_host}/d/{code}"

    # --- PoW captcha on the embed surface ---
    r = session.post(f"https://{embed_host}/api/videos/{code}/embed/captcha",
                     headers=embed_headers, data="{}", timeout=DEFAULT_REQUEST_TIMEOUT)
    r.raise_for_status()
    challenge = r.json()
    if challenge.get("picture"):
        raise FilemoonExtractionError(
            f"Filemoon {code}: image captcha required (not solvable programmatically)"
        )
    difficulty = int(challenge.get("pow_difficulty") or 0)
    logging.info(f"Filemoon {code}: solving PoW (difficulty {difficulty})")
    started = time.monotonic()
    solution = _solve_pow(challenge["pow_nonce"], difficulty)
    logging.info(f"Filemoon {code}: PoW solved in {time.monotonic() - started:.1f}s")

    r = session.post(f"https://{embed_host}/api/videos/{code}/embed/captcha/verify",
                     headers=embed_headers,
                     data=json.dumps({"pow_token": challenge["pow_token"],
                                      "solution": solution}),
                     timeout=DEFAULT_REQUEST_TIMEOUT)
    r.raise_for_status()
    verified = r.json()
    captcha_token = verified.get("token")
    if not captcha_token:
        raise FilemoonExtractionError(f"Filemoon {code}: captcha verify returned no token")

    # --- device attestation on the embed host (fresh: token lives only ~5 min) ---
    fingerprint = _device_attestation(session, embed_host, embed_referer)

    # --- playback via the answer server (text/plain envelope) ---
    # activate the answer channel first (also sets its session state)
    try:
        session.post(f"https://{answer_host}/api/videos/access/challenge",
                     headers={**embed_headers, "Content-Type": "text/plain"},
                     timeout=DEFAULT_REQUEST_TIMEOUT)
    except Exception as err:  # channel warm-up is best-effort
        logging.debug(f"Filemoon {code}: channel warm-up failed: {err}")

    envelope = {
        "headers": {
            "X-Captcha-Token": captcha_token,
            "X-Embed-Origin": filemoon_host,
            "X-Embed-Referer": f"https://{filemoon_host}/",
            "X-Embed-Parent": f"https://{filemoon_host}/d/{code}",
        },
        "body": {"fingerprint": fingerprint},
    }
    r = session.post(f"https://{answer_host}/api/videos/{code}/playback",
                     headers={**embed_headers, "Content-Type": "text/plain"},
                     data=json.dumps(envelope), timeout=DEFAULT_REQUEST_TIMEOUT)
    r.raise_for_status()
    resp = r.json()
    playback = resp.get("playback")
    if not playback:
        raise FilemoonExtractionError(f"Filemoon {code}: playback response empty: {str(resp)[:200]}")

    cfg = _decrypt_playback(playback)
    link = _pick_best_source(cfg)
    if not link:
        raise FilemoonExtractionError(f"Filemoon {code}: no sources in playback config")

    logging.info(f"Successfully extracted Filemoon direct link ({_pick_quality(cfg)}p)")
    return link


def _pick_quality(cfg: dict) -> str:
    sources = cfg.get("sources") or []
    if not sources:
        return "?"
    best = max(sources, key=lambda s: int(s.get("height") or 0) if str(s.get("height", "")).isdigit() else 0)
    return str(best.get("height") or best.get("label") or "?")


def get_preview_image_link_from_filemoon(embeded_filemoon_link: str) -> str:
    """
    Extract the preview image URL from a Filemoon embed URL.

    Prefers the poster_url from the (public) details API; falls back to the
    legacy videothumbs.me pattern.
    """
    if not embeded_filemoon_link:
        raise ValueError("Embed URL cannot be empty")

    try:
        code, filemoon_host = _extract_code(embeded_filemoon_link)
        session = _new_session()
        details = _fetch_details(session, code, filemoon_host)
        poster = details.get("poster_url")
        if poster:
            return poster
    except Exception as err:
        logging.debug(f"Filemoon details poster lookup failed: {err}")

    # legacy fallback
    import requests
    response = requests.head(
        embeded_filemoon_link,
        headers={"User-Agent": RANDOM_USER_AGENT},
        timeout=DEFAULT_REQUEST_TIMEOUT,
        allow_redirects=True,
    )
    response.raise_for_status()
    video_id = response.url.strip().split("/")[-1]
    if not video_id:
        raise ValueError("No video ID could be extracted from redirect URL.")
    return f"{_LEGACY_THUMBS_HOST}/{video_id}.jpg"


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    try:
        url = input("Enter Filemoon Link: ").strip()
        if not url:
            print("Error: No URL provided")
            exit(1)
        video_result = get_direct_link_from_filemoon(url)
        image_result = get_preview_image_link_from_filemoon(url)
        print(f"Direct Link: {video_result}")
        print(f"Preview Image Link: {image_result}")
    except Exception as err:
        print(f"Error: {err}")
        exit(1)