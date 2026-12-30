#!/usr/bin/env python3
"""Live network checks for the SweetFox source.

Run with:
    python3 tests/test_sweetfox_live.py

Requires TMDB credentials in the environment (or .env) and Chromium for
Playwright. Set SWEETFOX_LIVE_DOWNLOAD=1 to download a short sample clip.
"""

import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from aniworld import tmdb  # noqa: E402
from aniworld.sources.base import MediaRef  # noqa: E402
from aniworld.sources.sweetfox.client import SweetFoxClient  # noqa: E402
from aniworld.sources.sweetfox.download import download_resolved_stream  # noqa: E402
from aniworld.sources.sweetfox.players import PLAYER_BY_KEY  # noqa: E402
from aniworld.sources.sweetfox.resolver import resolve_provider  # noqa: E402

results = []


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    results.append((name, bool(condition)))
    print(f"[{status}] {name}{' - ' + detail if detail else ''}")


def test_search_and_uhd():
    check("TMDB configured", tmdb.is_configured())
    if not tmdb.is_configured():
        return None
    client = SweetFoxClient()
    rows = client.search("matrix", limit=5)
    check("search returns results", bool(rows), f"{len(rows)} results")
    movies = [r for r in rows if r.get("media_type") == "movie"]
    check("search returns a movie", bool(movies))
    uhd = client.uhd_data
    check(
        "4K manifest parsed",
        bool(uhd.get("movies") or uhd.get("tv")),
        f"{len(uhd.get('movies', set()))} movies",
    )
    return movies[0] if movies else None


def test_resolve(movie):
    if not movie:
        return
    ref = MediaRef("movie", movie["tmdb_id"], 0, 1)
    stream = resolve_provider(ref, PLAYER_BY_KEY["vidrift"])
    check("VidRift resolves", bool(stream))
    if stream:
        check(
            "stream has HD resolution",
            bool(stream.height >= 720 or stream.width >= 1280),
            stream.quality_text,
        )
        check("stream URL present", stream.url.startswith("https://"))
        print(f"       provider={stream.provider} quality={stream.quality_text}")
        if os.getenv("SWEETFOX_LIVE_DOWNLOAD") == "1":
            with tempfile.TemporaryDirectory() as tmp:
                start = time.time()
                output = download_resolved_stream(
                    stream,
                    movie["name"],
                    season=0,
                    episode=1,
                    output_dir=tmp,
                    download_ranges=lambda info, ydl: [
                        {"start_time": 0, "end_time": 10}
                    ],
                )
                check("sample download produced a file", bool(output and output.exists()))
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
                    check("ffprobe reports video", "codec_type=video" in text, text[:120])
                    print(
                        f"       sample size={output.stat().st_size} bytes "
                        f"elapsed={time.time() - start:.1f}s"
                    )


if __name__ == "__main__":
    start = time.time()
    movie = test_search_and_uhd()
    test_resolve(movie)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print("=" * 60)
    print(f"SweetFox live checks: {passed}/{total} passed in {time.time() - start:.1f}s")
    sys.exit(0 if passed == total else 1)
