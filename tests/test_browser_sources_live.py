#!/usr/bin/env python3
"""Live checks for the Cinejoy and CineLite browser sources.

Run with:
    python3 tests/test_browser_sources_live.py

Requires TMDB credentials (or .env loaded), Playwright Chromium, and an X
server for CineLite (Xvfb is started automatically when available). Set
BROWSER_SOURCES_LIVE_DOWNLOAD=1 to download a 10s sample per source.
"""

import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from aniworld import tmdb  # noqa: E402
from aniworld.sources.base import MediaRef  # noqa: E402
from aniworld.sources.browser_sources import (  # noqa: E402
    resolve_browser_source,
    search_browser_source,
)
from aniworld.sources.sweetfox.download import download_resolved_stream  # noqa: E402

results = []


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    results.append((name, bool(condition)))
    print(f"[{status}] {name}{' - ' + detail if detail else ''}")


def test_source(key, query, title):
    rows = search_browser_source(key, query, limit=5)
    check(f"{title}: search returns results", bool(rows), f"{len(rows)} results")
    if not rows:
        return
    movie = next((r for r in rows if r.get("media_type") == "movie"), rows[0])
    url = movie["url"]
    check(f"{title}: pseudo URL", url.startswith(f"{key}:"), url)
    ref = MediaRef("movie", movie["tmdb_id"], 0, 1)
    started = time.time()
    stream = resolve_browser_source(key, ref)
    check(f"{title}: resolves stream", bool(stream), f"{time.time() - started:.1f}s")
    if not stream:
        return
    check(
        f"{title}: HD or better",
        bool(stream.height >= 720 or stream.width >= 1280),
        stream.quality_text,
    )
    print(f"       provider={stream.provider} quality={stream.quality_text}")
    if os.getenv("BROWSER_SOURCES_LIVE_DOWNLOAD") == "1":
        with tempfile.TemporaryDirectory() as tmp:
            started = time.time()
            output = download_resolved_stream(
                stream,
                movie["name"],
                season=0,
                episode=1,
                output_dir=tmp,
                original_language="en",
                download_ranges=lambda info, ydl: [
                    {"start_time": 0, "end_time": 10}
                ],
            )
            check(f"{title}: sample download", bool(output and output.exists()))
            if output and output.exists():
                probe = subprocess.run(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_entries",
                        "stream=codec_type,width,height:format=duration,size",
                        "-of",
                        "default=nw=1",
                        str(output),
                    ],
                    capture_output=True,
                    text=True,
                )
                text = probe.stdout.strip().replace("\n", " ")
                check(f"{title}: video + audio", "codec_type=video" in text and "codec_type=audio" in text, text[:140])
                print(f"       size={output.stat().st_size} elapsed={time.time() - started:.1f}s")


if __name__ == "__main__":
    started = time.time()
    check("TMDB configured", tmdb.is_configured())
    if tmdb.is_configured():
        test_source("cinejoy", "Matrix", "Cinejoy")
        test_source("cinelite", "Matrix", "CineLite")
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print("=" * 60)
    print(f"Browser source live checks: {passed}/{total} passed in {time.time() - started:.1f}s")
    sys.exit(0 if passed == total else 1)
