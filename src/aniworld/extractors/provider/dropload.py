"""Dropload / Supervideo extractor (dr0pstream.com / superplayer.ws).

Both embed platforms run the same JWPlayer stack. The signed master.m3u8 URL
is hidden inside a Dean-Edwards-packed script (``eval(function(p,a,c,k,e,d)
...))``); decoding the packer reveals the player config with the CDN link
(``r1.dropcdn.io`` for Dropload, ``srv3.supercdn.ws`` for Supervideo).

CDN WAF quirk (verified 2026-12-30): the CDN answers 403 to ANY non-empty
``Accept-Language`` header, while an empty or missing one passes. yt-dlp
sends ``en-us,en;q=0.5`` by default, so the download flow must register an
EMPTY Accept-Language together with the exact embed URL as Referer. Without
those headers even a correct signed URL fails.

Verified output: single 1080p h264 variant (~2.2 Mbit/s) + AAC audio,
German dub confirmed via Whisper transcription.
"""

import logging
import re
from typing import List, Optional

import requests

from ... import config

DEFAULT_REQUEST_TIMEOUT = 30

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

_PACKER_MARK = "eval(function(p,a,c,k,e,d)"


def _new_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    return session


def _parse_js_string(src: str, i: int):
    """Parse a single-quoted JS string starting at ``src[i] == "'"``."""
    i += 1
    out: List[str] = []
    while i < len(src):
        c = src[i]
        if c == "\\":
            out.append(src[i + 1])
            i += 2
            continue
        if c == "'":
            return "".join(out), i + 1
        out.append(c)
        i += 1
    raise ValueError("unterminated JS string")


def _unpack_payload(payload: str, radix: int, ktable: List[str]) -> str:
    """Reverse the Dean-Edwards packer token substitution."""
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    c = len(ktable)
    while c:
        c -= 1
        if ktable[c]:
            n = c
            token = ""
            if n == 0:
                token = "0"
            while n:
                token = digits[n % radix] + token
                n //= radix
            payload = re.sub(
                r"\b" + re.escape(token) + r"\b",
                lambda m, value=ktable[c]: value,
                payload,
            )
    return payload


def _decode_packer(html: str) -> Optional[str]:
    """Decode the packed player script, or None when absent/changed."""
    start = html.find(_PACKER_MARK)
    if start < 0:
        return None
    stmt = html[start + len("eval("):]
    end = stmt.rfind(")")
    if end < 0:
        return None
    stmt = stmt[: end + 1]

    # Function body ends at the matching closing brace
    fb = stmt.find("{")
    if fb < 0:
        return None
    depth = 0
    i = fb
    while i < len(stmt):
        if stmt[i] == "{":
            depth += 1
        elif stmt[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    argsrc = stmt[i + 1:]

    args: List[str] = []
    i = 1  # skip opening paren
    while i < len(argsrc):
        c = argsrc[i]
        if c in ", \t\n\r":
            i += 1
            continue
        if c == ")":
            break
        if c == "'":
            value, i = _parse_js_string(argsrc, i)
            args.append(value)
        else:
            j = i
            while j < len(argsrc) and argsrc[j] not in ",)":
                j += 1
            args.append(argsrc[i:j].strip())
            i = j

    if len(args) < 4:
        return None
    try:
        radix = int(args[1])
        ktable = args[3].split("|")
    except (ValueError, IndexError):
        return None
    return _unpack_payload(args[0], radix, ktable)


def _register_provider_headers(provider: str, embed_url: str) -> None:
    """Register the headers the CDN WAF demands for this embed.

    * Referer must be the EXACT embed page URL (domain root is rejected).
    * Accept-Language must be EMPTY (any value -> 403).
    """
    wanted = [
        f"User-Agent: {_USER_AGENT}",
        f"Referer: {embed_url}",
        "Accept-Language: ",
    ]
    for store in (config.PROVIDER_HEADERS_D, config.PROVIDER_HEADERS_W):
        headers = store.setdefault(provider, [])
        for header in wanted:
            if header not in headers:
                headers.append(header)


def _extract_embed(embed_url: str, provider: str) -> str:
    session = _new_session()
    response = session.get(embed_url, timeout=DEFAULT_REQUEST_TIMEOUT)
    response.raise_for_status()

    decoded = _decode_packer(response.text)
    if not decoded:
        raise ValueError(
            f"No player packer found on {embed_url} (site layout changed?)"
        )

    match = re.search(r'(https?://[^"\']+master\.m3u8[^"\']*)', decoded)
    if not match:
        raise ValueError(
            f"No master.m3u8 in decoded player config of {embed_url}"
        )
    master_url = match.group(1)

    _register_provider_headers(provider, embed_url)
    logging.info(
        "Resolved %s embed -> %s", provider, master_url[:110]
    )
    return master_url


def get_direct_link_from_dropload(embeded_dropload_link: str) -> str:
    """Direct HLS link for a dr0pstream.com (dropload.io) embed."""
    return _extract_embed(embeded_dropload_link, "Dropload")


def get_direct_link_from_supervideo(embeded_supervideo_link: str) -> str:
    """Direct HLS link for a superplayer.ws (supervideo.tv) embed."""
    return _extract_embed(embeded_supervideo_link, "Supervideo")
