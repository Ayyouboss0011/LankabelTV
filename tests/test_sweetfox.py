import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from aniworld.sources.base import MediaRef
from aniworld.sources.sweetfox import resolver as sf_resolver
from aniworld.sources.sweetfox.client import (
    SweetFoxClient,
    is_sweetfox_url,
    make_series_url,
    parse_sweetfox_url,
)
from aniworld.sources.sweetfox.download import (
    _cleanup_prefix,
    _is_audio_format,
    _is_video_format,
    _pick_audio_format,
    _scaled_progress,
    build_output_path,
)
from aniworld.sources.sweetfox.players import (
    PLAYER_BY_KEY,
    PLAYERS,
    build_embed_url,
    ordered_players,
)
from aniworld.sources.sweetfox.resolver import (
    ResolvedStream,
    _extract_media_from_json,
    _manifest_to_stream,
    parse_master_playlist,
)


class SweetFoxUnitTests(unittest.TestCase):
    def test_pseudo_urls(self):
        movie = parse_sweetfox_url("sweetfox:movie:603692")
        self.assertEqual(movie, MediaRef("movie", 603692, 0, 1))
        episode = parse_sweetfox_url("sweetfox:tv:1396:2:3")
        self.assertEqual(episode, MediaRef("tv", 1396, 2, 3))
        series = parse_sweetfox_url("sweetfox:tv:1396")
        self.assertEqual(series, MediaRef("tv", 1396, 1, 1))
        watch = parse_sweetfox_url("https://sweetfox.st/#watch/tv/1396?s=2&e=4")
        self.assertEqual(watch, MediaRef("tv", 1396, 2, 4))
        self.assertTrue(is_sweetfox_url("sweetfox:movie:550"))
        self.assertEqual(make_series_url("tv", 1396), "sweetfox:tv:1396")
        self.assertEqual(make_series_url("movie", 550), "sweetfox:movie:550")

    def test_embed_urls(self):
        movie = build_embed_url(PLAYER_BY_KEY["vidqueen"], "movie", 550)
        self.assertEqual(
            movie,
            "https://player.vidqueen.st/embed/movie/550?autoplay=true&q=2160",
        )
        episode = build_embed_url(PLAYER_BY_KEY["vidrift"], "tv", 1396, 2, 3)
        self.assertIn("https://embed.vidrift.net/embed/tv/1396/2/3?", episode)
        self.assertIn("provider=polaris", episode)
        self.assertEqual(
            [p.key for p in ordered_players("VidRift")][0], "vidrift"
        )
        self.assertEqual(len(ordered_players()), len(PLAYERS))

    def test_master_playlist_quality_selection(self):
        playlist = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=1280x536,CODECS="avc1.640028,mp4a.40.2"
video/720p/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=1920x804,CODECS="hvc1.1.6.L120.90,mp4a.40.2",VIDEO-RANGE=PQ
video/1080p/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=50000000,RESOLUTION=3840x1608,CODECS="hvc1.2.4.L153.B0,mp4a.40.2",VIDEO-RANGE=PQ
video/2160p/index.m3u8
"""
        variants = parse_master_playlist(
            playlist, "https://cdn.example/master.m3u8"
        )
        best = max(variants, key=lambda v: v.score())
        self.assertEqual(best.height, 1608)
        self.assertEqual(best.width, 3840)
        self.assertTrue(best.hdr)
        self.assertTrue(best.hevc)
        self.assertEqual(best.url, "https://cdn.example/video/2160p/index.m3u8")

    def test_manifest_to_stream_rejects_opaque_data_variants(self):
        playlist = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=900000000,RESOLUTION=3840x2160,CODECS="hvc1.2.4.L153.B0,mp4a.40.2"
data:application/vnd.apple.mpegurl,%23EXTM3U
"""
        stream = _manifest_to_stream(
            "https://q.vidgold.vip/tv?id=1&mode=json&sources=s1",
            playlist,
            {"Referer": "https://player.vidcine.net/"},
            PLAYER_BY_KEY["vidcine"],
            "https://player.vidcine.net/embed/tv/1/1/1",
            {},
        )
        self.assertIsNone(stream)

    def test_extract_media_from_api_payloads(self):
        vidrift_payload = {
            "provider": "polaris",
            "streams": [
                {"url": "https://api.example/v/master.m3u8", "type": "hls"}
            ],
            "subtitles": [{"url": "https://subs.example/sub.vtt"}],
        }
        urls, inline = _extract_media_from_json(vidrift_payload)
        self.assertEqual(urls, ["https://api.example/v/master.m3u8"])
        self.assertEqual(inline, [])
        brand_payload = {
            "source": {
                "url": "https://q.example/api?d=abc",
                "manifest": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8",
                "qualities": [{"url": "https://cdn.example/1080.m3u8"}],
            },
            "subtitles": [{"url": "https://subs.example/sub.vtt"}],
        }
        urls, inline = _extract_media_from_json(brand_payload)
        self.assertIn("https://cdn.example/1080.m3u8", urls)
        self.assertTrue(any(m.startswith("#EXTM3U") for m in inline))

    def test_audio_format_selection(self):
        formats = [
            {"format_id": "1128", "height": 1080, "width": 1920},
            {"format_id": "audio-French", "format_note": "French", "vcodec": "none"},
            {"format_id": "audio-German", "format_note": "German", "vcodec": "none"},
            {"format_id": "audio-English", "format_note": "English", "vcodec": "none"},
        ]
        audio = [f for f in formats if _is_audio_format(f)]
        video = [f for f in formats if _is_video_format(f)]
        self.assertEqual(len(audio), 3)
        self.assertEqual(len(video), 1)
        self.assertEqual(
            _pick_audio_format(audio, "de")["format_id"], "audio-German"
        )
        self.assertEqual(
            _pick_audio_format(audio, "en")["format_id"], "audio-English"
        )
        self.assertEqual(
            _pick_audio_format(audio, "zz")["format_id"], "audio-English"
        )

    def test_quality_hints(self):
        client = SweetFoxClient()
        with mock.patch.object(SweetFoxClient, "is_uhd", return_value=True):
            hints = client.quality_hints("movie", 603692)
        self.assertEqual(hints["Auto"], "best")
        self.assertEqual(hints["VidQueen"], "4K/HEVC")
        self.assertEqual(hints["VidRift"], "1080p")
        self.assertEqual(hints["VidLink"], "720p")
        self.assertEqual(hints["VidUp"], "varies")
        with mock.patch.object(SweetFoxClient, "is_uhd", return_value=False):
            hints = client.quality_hints("movie", 550)
        self.assertEqual(hints["VidQueen"], "1080p")
        self.assertEqual(hints["VidMario"], "1080p")

    def test_output_path(self):
        stream = ResolvedStream(
            provider="VidRift",
            provider_key="vidrift",
            url="https://example/master.m3u8",
            headers={},
            height=1080,
            width=1920,
        )
        movie = build_output_path("/downloads", "John Wick: Kapitel 4", stream=stream)
        self.assertEqual(
            movie,
            Path("/downloads/John Wick Kapitel 4/John Wick Kapitel 4 - Movie 001 - (Original) [1080p].mkv"),
        )
        episode = build_output_path(
            "/downloads", "Breaking Bad", season=2, episode=3, stream=stream
        )
        self.assertEqual(
            episode.name,
            "Breaking Bad - S02E003 - (Original) [1080p].mkv",
        )

    def test_scaled_progress(self):
        seen = []
        hook = _scaled_progress(seen.append, 50.0, 40.0, "video")
        hook({"status": "downloading", "_percent_str": " 25.0%"})
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["_percent_str"], "60.0%")
        self.assertEqual(seen[0]["_stage_label"], "video")
        hook({"status": "finished"})
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1]["_percent_str"], "90.0%")
        self.assertEqual(seen[1]["_stage_label"], "video-finalizing")

    def test_cleanup_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (
                ".movie.123.video.mp4.part",
                ".movie.123.video.mp4.ytdl",
                ".movie.123.video.mp4.part-Frag7.part",
                "keep.txt",
            ):
                (root / name).write_text("x")
            _cleanup_prefix(root, ".movie.123.")
            self.assertFalse((root / ".movie.123.video.mp4.part").exists())
            self.assertFalse((root / ".movie.123.video.mp4.ytdl").exists())
            self.assertTrue((root / "keep.txt").exists())

    def test_resolve_best_prefers_uhd_brand_and_skips_other_brands(self):
        calls = []

        def fake_resolve(ref, player):
            calls.append(player.key)
            if player.key == "vidqueen":
                return ResolvedStream(
                    "VidQueen", "vidqueen", "https://x/master.m3u8", {},
                    height=2160, width=3840, bandwidth=50000000,
                )
            if player.key == "vidrift":
                return ResolvedStream(
                    "VidRift", "vidrift", "https://y/master.m3u8", {},
                    height=1080, width=1920,
                )
            return None

        with mock.patch.object(
            sf_resolver, "resolve_provider", side_effect=fake_resolve
        ), mock.patch(
            "aniworld.sources.sweetfox.client.SweetFoxClient.is_uhd",
            return_value=True,
        ):
            stream = sf_resolver.resolve_best(MediaRef("movie", 603692, 0, 1))
        self.assertEqual(stream.provider, "VidQueen")
        self.assertEqual(calls, ["vidqueen"])

    def test_resolve_best_falls_back_and_stops_at_1080(self):
        calls = []

        def fake_resolve(ref, player):
            calls.append(player.key)
            if player.key == "vidrift":
                return ResolvedStream(
                    "VidRift", "vidrift", "https://y/master.m3u8", {},
                    height=1080, width=1920,
                )
            return None

        with mock.patch.object(
            sf_resolver, "resolve_provider", side_effect=fake_resolve
        ), mock.patch(
            "aniworld.sources.sweetfox.client.SweetFoxClient.is_uhd",
            return_value=True,
        ):
            stream = sf_resolver.resolve_best(MediaRef("tv", 1396, 2, 2))
        self.assertEqual(stream.provider, "VidRift")
        self.assertEqual(calls, ["vidqueen", "vidrift"])

    def test_resolve_best_skips_brand_for_non_uhd(self):
        calls = []

        def fake_resolve(ref, player):
            calls.append(player.key)
            if player.key == "vidrift":
                return ResolvedStream(
                    "VidRift", "vidrift", "https://y/master.m3u8", {},
                    height=1080, width=1920,
                )
            return None

        with mock.patch.object(
            sf_resolver, "resolve_provider", side_effect=fake_resolve
        ), mock.patch(
            "aniworld.sources.sweetfox.client.SweetFoxClient.is_uhd",
            return_value=False,
        ):
            stream = sf_resolver.resolve_best(MediaRef("movie", 550, 0, 1))
        self.assertEqual(stream.provider, "VidRift")
        self.assertEqual(calls, ["vidrift"])

    def test_preferred_provider_is_tried_first(self):
        calls = []

        def fake_resolve(ref, player):
            calls.append(player.key)
            if player.key == "vidora":
                return ResolvedStream(
                    "Vidora", "vidora", "https://z/master.m3u8", {},
                    height=1080, width=1920,
                )
            return None

        with mock.patch.object(
            sf_resolver, "resolve_provider", side_effect=fake_resolve
        ), mock.patch(
            "aniworld.sources.sweetfox.client.SweetFoxClient.is_uhd",
            return_value=False,
        ):
            stream = sf_resolver.resolve_best(
                MediaRef("movie", 550, 0, 1), preferred_provider="Vidora"
            )
        self.assertEqual(stream.provider, "Vidora")
        self.assertEqual(calls, ["vidora"])


if __name__ == "__main__":
    unittest.main()
