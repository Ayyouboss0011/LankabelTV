# LankabelTV

[![Release](https://img.shields.io/github/v/release/Ayyouboss0011/LankabelTV)](https://github.com/Ayyouboss0011/LankabelTV/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](pyproject.toml)

LankabelTV downloads and streams anime from aniworld.to. Series and movies come from serienstream.to (s.to), MegaKino, SweetFox, CineLite, Cinejoy, StreamCloud and Filmpalast. It ships with a web interface, a command-line client and an interactive menu. Tracked series stay up to date automatically: the system checks for new episodes every hour and queues them for download.

![LankabelTV web interface](readme_image.png)

*The library front page: recently added series, anime and movies in switchable shelves. Click any card for the details modal.*

## Features

- Web interface for search, download management and settings, with optional user accounts and login.
- Unified search: one query searches every registered source in parallel (aniworld.to, serienstream.to, MegaKino, StreamCloud, Filmpalast, SweetFox, CineLite, Cinejoy) — no source picking up front. Results arrive with source filter chips (with counts) plus series/movie filters, and new sources are added by a single registry entry in `src/aniworld/sources/search_registry.py` without any frontend change.
- Movie and series downloads from SweetFox, CineLite and Cinejoy in the best available quality. The resolvers use real browser sessions where needed (Turnstile) and pick the highest video track plus a matching audio track.
- Cinejoy resolves direct HLS streams up to 4K/HDR when available; CineLite resolves its HLS sources through the Turnstile-protected embed player.
- SweetFox quality transparency: provider badges show the expected quality class, and a per-episode "Check quality" action resolves the actual stream (resolution, dimensions, bitrate, HDR/HEVC) before downloading.
- Title details modal: click any card for backdrop, overview, cast, genres, rating, trailer and images, powered by TMDB (optional for details, required for SweetFox search; configured via `TMDB_API_TOKEN` or `TMDB_API_KEY`).
- Automatic tracking: tracked series are checked every hour, new episodes are queued for download.
- Download queue with progress display, pause, cancel and retry.
- Direct-link extraction for thirteen video providers, with a generic yt-dlp fallback for unknown hosts.
- Hostname resolution through Cloudflare DNS (1.1.1.1) with caching.
- Aniskip integration: intros and outros are skipped during streaming.
- Syncplay support for watching in sync with others.
- Anime4K upscaling for local playback.
- Docker deployment, optionally routed through a VPN via Gluetun.

## Installation

### Docker

Requires Docker with the Compose plugin.

```bash
git clone https://github.com/Ayyouboss0011/LankabelTV.git
cd LankabelTV
cp .env.example .env
```

Set `SERIES_DOWNLOAD_DIR` and `MOVIE_DOWNLOAD_DIR` in `.env` to host paths. `WEB_PORT` changes the web interface port, the default is 3005. Then start:

```bash
docker compose up -d --build
```

The web interface is then available at http://localhost:3005.

To route all traffic through a VPN (Gluetun), use the second compose file. Fill in the VPN section of `.env`, then:

```bash
docker compose -f docker-compose.vpn.yml up -d --build
```

### Python

Requires Python 3.9 or newer. `ffmpeg` must be installed on the system, plus `mpv` for streaming. For SweetFox, CineLite and Cinejoy, also install the Playwright Chromium browser:

```bash
pip install --upgrade "git+https://github.com/Ayyouboss0011/LankabelTV.git@main#egg=aniworld"
python -m playwright install chromium
aniworld
```

On Linux without a desktop session, install `xvfb` so the headed browser fallback used by the SweetFox brand players and CineLite can start automatically. Without `xvfb`, CineLite is unavailable and SweetFox falls back to headless players (up to 1080p).

Without arguments, the interactive menu starts.

## Web interface

```bash
aniworld --web-ui
```

Without further options the interface runs on port 5000 and binds to localhost only. Useful additions:

| Option | Effect |
| --- | --- |
| `--web-port PORT` | Set the port (default 5000) |
| `--enable-web-auth` | Enable user management and login |
| `--web-expose` | Bind to 0.0.0.0 instead of localhost |
| `--no-browser` | Do not open a browser automatically |

The interface includes:

- A front page with recently added series, anime, movies and German-dubbed movies, switchable via the Series, Anime, Movies, German and Filmpalast tabs.
- Unified search: one query searches every registered source in parallel (aniworld.to, serienstream.to, MegaKino, StreamCloud, Filmpalast, SweetFox, CineLite, Cinejoy). No source has to be picked up front; after the search, source filter chips with result counts narrow the list down, next to the series/movie filter.
- German sources at a glance: every catalogue declares its languages in the registry (German dub/sub for AniWorld, S.to, MegaKino, StreamCloud and Filmpalast; original audio for SweetFox, CineLite and Cinejoy). German results carry a DE flag badge, source chips are marked, and a language filter (All languages / German / Original) narrows the results.
- Extensible sources: a new catalogue is added with a single entry in `src/aniworld/sources/search_registry.py` — the API and the filter chips pick it up automatically, no frontend change needed.
- Click a title card to open the details modal with images, cast and trailer (TMDB metadata), then continue with "Choose episodes" to download.
- A download manager with real-time progress and queue control.
- Trackers: add a series as "Track for new episodes" and the system checks hourly. Language and provider for automatic downloads are configurable.
- Settings for language and provider preferences.

![LankabelTV unified search](readme_unified_search.png)

*The unified search: one query hits all catalogues in parallel. The "Sources" chip row (with per-source result counts) filters the combined results — replacing the old per-source radio selection.*

![LankabelTV German source markers](readme_de_markers.png)

*German sources at a glance: every catalogue declares its languages in the registry. German results (AniWorld, S.to, MegaKino, StreamCloud, Filmpalast) carry a DE flag badge on the card and on the source chip, and the language filter (All languages / German / Original) narrows the results to German audio or subtitles.*

![LankabelTV title details modal](readme_details_modal.png)

*The title details modal: backdrop, poster, rating, genres, synopsis, cast, trailer and images, fed by TMDB. "Choose episodes" opens the download dialog.*

![LankabelTV German movie tab](readme_german_tab.png)

*The "German" tab: the newest German-dubbed movies from StreamCloud. The videos are resolved through the devideosrc.co embed API and downloaded via Dropload or Supervideo (1080p) with VOE (720p) as fallback.*

![LankabelTV Filmpalast tab](readme_filmpalast_tab.png)

*The "Filmpalast" tab: the newest German movies and series from Filmpalast. Each item page lists its embed servers inline; the Firestream player is resolved with a headless Chromium session that captures the signed playback URL, VOE (720p) serves as fallback.*

## Command line

The most important commands:

| Task | Command |
| --- | --- |
| Download an episode | `aniworld -e "URL" -o ./downloads` |
| Stream an episode (mpv) | `aniworld -e "URL" -a Watch -k` |
| Watch with Syncplay | `aniworld -e "URL" -a Syncplay -sH SERVER -sR ROOM` |
| Several episodes from a file | `aniworld -f episodes.txt -a Download` |
| Process a provider link directly | `aniworld -pl "https://voe.sx/e/…" -D` |
| Random anime by genre | `aniworld -r Drama` |
| Update mpv, yt-dlp and syncplay | `aniworld -U all` |

`-a` accepts Watch, Download and Syncplay. `-D` prints only the direct stream link, `-C` only the execution command. Full option list: `aniworld --help`.

## Tracking

1. Start a download in the web interface and enable "Track for new episodes".
2. The system checks hourly whether the series has new episodes.
3. New episodes are queued with the configured language and the chosen provider.
4. Active trackers are visible in the "Trackers" view and can be deleted; manual scans are possible there too.

## Providers

LankabelTV ships extractors for VOE, GXPlayer, Vidmoly, Filemoon, Vidoza, Streamtape, VidKing, SpeedFiles, LoadX, Doodstream, Strmup, Luluvdo, Firestream and Supervideo. HDFilme is handled directly through yt-dlp. Which providers an episode offers is decided by the source site. For hosts without a dedicated extractor, the generic yt-dlp fallback applies, also when a dedicated extractor fails.

SweetFox is integrated through `src/aniworld/sources/sweetfox/`; CineLite and Cinejoy live in `src/aniworld/sources/browser_sources.py`. Its catalogue is keyed by TMDB IDs; search and metadata therefore need TMDB credentials. The browser resolver tries the brand players (VidQueen, VidGold, VidMario) for titles/episodes listed in SweetFox's 4K manifest, then the best fallback embeds (VidRift, Vidora, VidLink, VidUp, Cinezo, VidCine, VidBolt, VsEmbed). The highest real video resolution and bitrate wins, not an advertised label. Video and audio are downloaded separately when needed and remuxed to MKV without re-encoding. Providers that switch to DRM are not supported.

## Development and tests

The core lives in `src/aniworld/`: `models.py` (episodes and providers), `search.py` (site search), `web/` (Flask interface), `extractors/provider/` (provider extractors), `sources/sweetfox/` (SweetFox client, browser resolver and downloader), `sources/browser_sources.py` (CineLite/Cinejoy), plus `megakino/`, `aniskip/` and `anime4k/`.

Maintainers have two check scripts that run against the live sites and exit with code 0 when everything is healthy:

```bash
# Regression tests for the site parsers (aniworld.to, serienstream.to, MegaKino)
python test_aniworld_v5_fix.py

# Provider health check: module structure plus live extraction
python provider_health_check.py

# SweetFox unit tests (offline) and live checks (TMDB + Playwright required)
python -m unittest discover -s tests -p "test_*.py" -v
python tests/test_sweetfox_live.py
python tests/test_browser_sources_live.py
```

The provider health check discovers current episode URLs dynamically, so no hardcoded test links go stale. With `--history FILE` it appends one JSON line per run for trend analysis. Set `SWEETFOX_LIVE_DOWNLOAD=1` or `BROWSER_SOURCES_LIVE_DOWNLOAD=1` to also download and verify a short sample clip.

## Project

LankabelTV is based on [AniWorld-Downloader](https://github.com/phoenixthrush/AniWorld-Downloader) by phoenixthrush. The web interface, tracking and the s.to, MegaKino, SweetFox, CineLite and Cinejoy integrations come from this fork.

Report bugs and ideas as [issues](https://github.com/Ayyouboss0011/LankabelTV/issues).

## License and notice

MIT license, see [LICENSE](LICENSE).

LankabelTV is a scraper for publicly accessible content and hosts no files. Users are responsible for complying with the copyright laws of their country.