# LankabelTV

[![Release](https://img.shields.io/github/v/release/Ayyouboss0011/LankabelTV)](https://github.com/Ayyouboss0011/LankabelTV/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](pyproject.toml)

LankabelTV downloads and streams anime from aniworld.to. Series and movies come from serienstream.to (s.to) and MegaKino. It ships with a web interface, a command-line client and an interactive menu. Tracked series stay up to date automatically: the system checks for new episodes every hour and queues them for download.

![LankabelTV web interface](readme_image.png)

*The library front page: recently added series, anime and movies in switchable shelves. Click any card for the details modal.*

## Features

- Web interface for search, download management and settings, with optional user accounts and login.
- Combined search across aniworld.to, serienstream.to and MegaKino.
- Title details modal: click any card for backdrop, overview, cast, genres, rating, trailer and images, powered by TMDB (optional, configured via `TMDB_API_TOKEN` or `TMDB_API_KEY`).
- Automatic tracking: tracked series are checked every hour, new episodes are queued for download.
- Download queue with progress display, pause, cancel and retry.
- Direct-link extraction for twelve video providers, with a generic yt-dlp fallback for unknown hosts.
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

Requires Python 3.9 or newer. `ffmpeg` must be installed on the system, plus `mpv` for streaming.

```bash
pip install --upgrade "git+https://github.com/Ayyouboss0011/LankabelTV.git@main#egg=aniworld"
aniworld
```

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

- A front page with recently added series, anime and movies, switchable via the Series, Anime and Movies tabs.
- Combined search across all three catalogues.
- Click a title card to open the details modal with images, cast and trailer (TMDB metadata), then continue with "Choose episodes" to download.
- A download manager with real-time progress and queue control.
- Trackers: add a series as "Track for new episodes" and the system checks hourly. Language and provider for automatic downloads are configurable.
- Settings for language and provider preferences.

![LankabelTV title details modal](readme_details_modal.png)

*The title details modal: backdrop, poster, rating, genres, synopsis, cast, trailer and images, fed by TMDB. "Choose episodes" opens the download dialog.*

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

LankabelTV ships extractors for VOE, GXPlayer, Vidmoly, Filemoon, Vidoza, Streamtape, VidKing, SpeedFiles, LoadX, Doodstream, Strmup and Luluvdo. HDFilme is handled directly through yt-dlp. Which providers an episode offers is decided by the source site. For hosts without a dedicated extractor, the generic yt-dlp fallback applies, also when a dedicated extractor fails.

## Development and tests

The core lives in `src/aniworld/`: `models.py` (episodes and providers), `search.py` (site search), `web/` (Flask interface), `extractors/provider/` (provider extractors), plus `megakino/`, `aniskip/` and `anime4k/`.

Maintainers have two check scripts that run against the live sites and exit with code 0 when everything is healthy:

```bash
# Regression tests for the site parsers (aniworld.to, serienstream.to, MegaKino)
python test_aniworld_v5_fix.py

# Provider health check: module structure plus live extraction
python provider_health_check.py
```

The provider health check discovers current episode URLs dynamically, so no hardcoded test links go stale. With `--history FILE` it appends one JSON line per run for trend analysis.

## Project

LankabelTV is based on [AniWorld-Downloader](https://github.com/phoenixthrush/AniWorld-Downloader) by phoenixthrush. The web interface, tracking and the s.to and MegaKino integration come from this fork.

Report bugs and ideas as [issues](https://github.com/Ayyouboss0011/LankabelTV/issues).

## License and notice

MIT license, see [LICENSE](LICENSE).

LankabelTV is a scraper for publicly accessible content and hosts no files. Users are responsible for complying with the copyright laws of their country.