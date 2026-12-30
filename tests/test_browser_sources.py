import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from aniworld.sources.base import MediaRef
from aniworld.sources.browser_sources import (
    BROWSER_SOURCES,
    get_browser_source_episodes,
    make_browser_source_series_url,
    make_browser_source_url,
    parse_browser_source_url,
    search_browser_source,
)
from aniworld.sources.registry import is_external_source_url, parse_external_url
from aniworld.sources.sweetfox.resolver import ResolvedStream


class BrowserSourceUnitTests(unittest.TestCase):
    def test_pseudo_urls(self):
        self.assertEqual(
            parse_browser_source_url("cinejoy:movie:603692"),
            ("cinejoy", MediaRef("movie", 603692, 0, 1)),
        )
        self.assertEqual(
            parse_browser_source_url("cinelite:tv:1396:2:3"),
            ("cinelite", MediaRef("tv", 1396, 2, 3)),
        )
        self.assertEqual(
            parse_browser_source_url("cinejoy:tv:1396"),
            ("cinejoy", MediaRef("tv", 1396, 1, 1)),
        )
        self.assertIsNone(parse_browser_source_url("unknown:movie:1"))
        self.assertEqual(
            make_browser_source_url("cinejoy", "movie", 603692),
            "cinejoy:movie:603692",
        )
        self.assertEqual(
            make_browser_source_series_url("cinelite", "tv", 1396),
            "cinelite:tv:1396",
        )
        self.assertTrue(is_external_source_url("cinejoy:movie:1"))
        self.assertTrue(is_external_source_url("sweetfox:movie:1"))
        self.assertEqual(parse_external_url("cinelite:movie:1")[0], "cinelite")

    def test_watch_urls(self):
        ref_movie = MediaRef("movie", 603692, 0, 1)
        ref_tv = MediaRef("tv", 1396, 2, 3)
        self.assertEqual(
            BROWSER_SOURCES["cinejoy"].watch_url(ref_movie),
            "https://cinejoy.pk/watch/movie/603692",
        )
        self.assertEqual(
            BROWSER_SOURCES["cinejoy"].watch_url(ref_tv),
            "https://cinejoy.pk/watch/tv/1396/2/3",
        )
        self.assertEqual(
            BROWSER_SOURCES["cinelite"].watch_url(ref_movie),
            "https://embed.cinelite.st/603692",
        )
        self.assertEqual(
            BROWSER_SOURCES["cinelite"].watch_url(ref_tv),
            "https://embed.cinelite.st/1396/2/3",
        )

    def test_quality_label_uses_video_class(self):
        def stream(width, height):
            return ResolvedStream(
                provider="x",
                provider_key="x",
                url="https://x/master.m3u8",
                headers={},
                width=width,
                height=height,
            )

        self.assertEqual(stream(3840, 2160).quality_label, "2160p")
        self.assertEqual(stream(1920, 1080).quality_label, "1080p")
        self.assertEqual(stream(1920, 832).quality_label, "1080p")
        self.assertEqual(stream(1280, 720).quality_label, "720p")
        self.assertEqual(stream(0, 0).quality_label, "best")
        self.assertTrue(stream(3840, 2160).hevc is False)

    def test_episodes_from_tmdb_metadata(self):
        details = {
            "title": "Test Show",
            "seasons": [{"season_number": 1}, {"season_number": 2}],
            "original_language": "en",
        }
        season_payloads = {
            1: {
                "episodes": [
                    {"episode_number": 1, "name": "One"},
                    {"episode_number": 2, "name": "Two"},
                ]
            },
            2: {"episodes": [{"episode_number": 1, "name": "Return"}]},
        }
        with mock.patch(
            "aniworld.sources.browser_sources.get_browser_source_details",
            return_value=details,
        ), mock.patch(
            "aniworld.sources.browser_sources.tmdb.get_season_detail",
            side_effect=lambda _id, season: season_payloads.get(season),
        ):
            episodes, slug = get_browser_source_episodes(
                "cinejoy", "tv", 1396, fallback_title="Fallback"
            )
        self.assertEqual(slug, "cinejoy-1396")
        self.assertEqual(len(episodes[1]), 2)
        self.assertEqual(episodes[1][0]["url"], "cinejoy:tv:1396:1:1")
        self.assertEqual(episodes[2][0]["title"], "Return")
        self.assertEqual(episodes[1][0]["providers"], ["Auto"])
        self.assertEqual(episodes[1][0]["quality_hints"], {"Auto": "best"})

    def test_movie_episodes(self):
        with mock.patch(
            "aniworld.sources.browser_sources.get_browser_source_details",
            return_value={"title": "Movie", "original_language": "en"},
        ):
            episodes, slug = get_browser_source_episodes(
                "cinelite", "movie", 550
            )
        self.assertEqual(slug, "cinelite-550")
        self.assertEqual(episodes[0][0]["url"], "cinelite:movie:550")
        self.assertEqual(episodes[0][0]["providers"], ["Auto"])

    def test_search_without_tmdb_returns_empty(self):
        with mock.patch(
            "aniworld.sources.browser_sources.tmdb.is_configured",
            return_value=False,
        ):
            self.assertEqual(search_browser_source("cinejoy", "matrix"), [])


if __name__ == "__main__":
    unittest.main()
