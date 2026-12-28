# LankabelTV

[![Release](https://img.shields.io/github/v/release/Ayyouboss0011/LankabelTV)](https://github.com/Ayyouboss0011/LankabelTV/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](pyproject.toml)

LankabelTV lädt Anime von aniworld.to herunter und streamt sie. Serien und Filme kommen von serienstream.to (s.to) und MegaKino. Dazu gibt es ein Web-Interface, einen Kommandozeilen-Client und ein interaktives Menü. Ausgelieferte Serien können automatisch aktuell gehalten werden: Das System prüft stündlich auf neue Episoden und reiht sie in die Download-Warteschlange ein.

![LankabelTV Web-Interface](readme_image.png)

## Features

- Web-Interface für Suche, Download-Verwaltung und Einstellungen, optional mit Benutzerkonten und Anmeldung.
- Gleichzeitige Suche über aniworld.to, serienstream.to und MegaKino.
- Automatisches Tracking: getrackte Serien werden stündlich geprüft, neue Episoden landen automatisch in der Warteschlange.
- Download-Warteschlange mit Fortschrittsanzeige, Pause, Abbruch und erneutem Versuch.
- Direkt-Link-Extraktion für zwölf Video-Provider, für unbekannte Hosts gibt es einen generischen Fallback über yt-dlp.
- Hostnamen-Auflösung über Cloudflare DNS (1.1.1.1) mit Cache.
- Aniskip-Integration: Intros und Outros werden beim Streaming übersprungen.
- Syncplay-Unterstützung für synchronisiertes Schauen mit anderen.
- Anime4K-Upscaling für die lokale Wiedergabe.
- Docker-Deployment, optional mit VPN-Umleitung über Gluetun.

## Installation

### Docker

Voraussetzung ist Docker mit Compose-Plugin.

```bash
git clone https://github.com/Ayyouboss0011/LankabelTV.git
cd LankabelTV
cp .env.example .env
```

In der `.env` mindestens `SERIES_DOWNLOAD_DIR` und `MOVIE_DOWNLOAD_DIR` auf Host-Pfade setzen. `WEB_PORT` ändert den Port des Web-Interface, Standard ist 3005. Dann starten:

```bash
docker compose up -d --build
```

Das Web-Interface läuft anschließend auf http://localhost:3005.

Für eine VPN-Umleitung des gesamten Traffics (Gluetun) dient die zweite Compose-Datei. Die VPN-Angaben in der `.env` ausfüllen und dann:

```bash
docker compose -f docker-compose.vpn.yml up -d --build
```

### Python

Benötigt wird Python 3.9 oder neuer. `ffmpeg` muss auf dem System installiert sein, für das Streaming zusätzlich `mpv`.

```bash
pip install --upgrade "git+https://github.com/Ayyouboss0011/LankabelTV.git@main#egg=aniworld"
aniworld
```

Ohne Argumente startet das interaktive Menü.

## Web-Interface

```bash
aniworld --web-ui
```

Ohne weitere Optionen läuft das Interface auf Port 5000 und ist nur auf localhost gebunden. Sinnvolle Ergänzungen:

| Option | Wirkung |
| --- | --- |
| `--web-port PORT` | Port festlegen (Standard 5000) |
| `--enable-web-auth` | Benutzerwaltung und Anmeldung aktivieren |
| `--web-expose` | Auf 0.0.0.0 binden statt auf localhost |
| `--no-browser` | Browser nicht automatisch öffnen |

Das Interface enthält:

- Eine Startseite mit den zuletzt hinzugefükten Serien, Animes und Filmen, umschaltbar über die Reiter Series, Anime und Movies.
- Die kombinierte Suche über alle drei Kataloge.
- Den Download-Manager mit Echtzeit-Fortschritt und Warteschlangen-Steuerung.
- Tracker: Serien als "Track for new episodes" hinzufügen, das System prüft dann stündlich. Sprache und Provider für automatische Downloads lassen sich konfigurieren.
- Einstellungen für Sprach- und Provider-Präferenzen.

## Kommandozeile

Die wichtigsten Befehle:

| Aufgabe | Befehl |
| --- | --- |
| Episode herunterladen | `aniworld -e "URL" -o ./downloads` |
| Episode streamen (mpv) | `aniworld -e "URL" -a Watch -k` |
| Mit Syncplay schauen | `aniworld -e "URL" -a Syncplay -sH SERVER -sR ROOM` |
| Mehrere Episoden aus Datei | `aniworld -f episoden.txt -a Download` |
| Provider-Link direkt verarbeiten | `aniworld -pl "https://voe.sx/e/…" -D` |
| Zufälligen Anime nach Genre | `aniworld -r Drama` |
| mpv, yt-dlp und syncplay aktualisieren | `aniworld -U all` |

`-a` akzeptiert Watch, Download und Syncplay. `-D` gibt nur den Direkt-Stream-Link aus, `-C` nur den Ausführungsbefehl. Vollständige Optionsliste: `aniworld --help`.

## Tracking

1. Download im Web-Interface starten und "Track for new episodes" aktivieren.
2. Das System prüft stündlich, ob die Serie neue Episoden hat.
3. Neue Episoden werden mit der konfigurierten Sprache und dem gewünschten Provider in die Warteschlange eingereiht.
4. Aktive Tracker sind in der Ansicht "Trackers" sichtbar und löschbar, manuelle Scans sind dort ebenfalls möglich.

## Provider

LankabelTV bringt Extraktoren für VOE, GXPlayer, Vidmoly, Filemoon, Vidoza, Streamtape, VidKing, SpeedFiles, LoadX, Doodstream, Strmup und Luluvdo mit. HDFilme wird direkt über yt-dlp abgewickelt. Welche Provider eine Episode anbietet, bestimmt die jeweilige Quelle. Für Hosts ohne eigenen Extraktor greift der generische yt-dlp-Fallback, auch wenn ein eigener Extraktor fehlschlägt.

## Entwicklung und Tests

Der Kern liegt in `src/aniworld/`: `models.py` (Episoden und Provider), `search.py` (Sitesuche), `web/` (Flask-Interface), `extractors/provider/` (Provider-Extraktoren), dazu `megakino/`, `aniskip/` und `anime4k/`.

Für Maintainer gibt es zwei Prüfskripte, die gegen die Live-Sites laufen und mit Exit-Code 0 enden, wenn alles gesund ist:

```bash
# Regressionstest der Site-Parser (aniworld.to, serienstream.to, MegaKino)
python test_aniworld_v5_fix.py

# Provider-Health-Check: Modul-Struktur plus Live-Extraktion
python provider_health_check.py
```

Der Provider-Health-Check ermittelt aktuelle Episoden-URLs dynamisch, es altern also keine hartkodierten Test-Links. Mit `--history DATEI` schreibt er pro Lauf eine JSON-Zeile für Trend-Auswertungen.

## Projekt

LankabelTV basiert auf [AniWorld-Downloader](https://github.com/phoenixthrush/AniWorld-Downloader) von phoenixthrush. Das Web-Interface, das Tracking und die s.to- und MegaKino-Integration stammen aus diesem Fork.

Fehler und Ideen bitte als [Issue](https://github.com/Ayyouboss0011/LankabelTV/issues) melden.

## Lizenz und Hinweis

MIT-Lizenz, siehe [LICENSE](LICENSE).

LankabelTV ist ein Scraper für öffentlich zugängliche Inhalte und hostet keine Dateien. Für die Einhaltung der Urheberrechtsgesetze des jeweiligen Landes sind die Nutzer selbst verantwortlich.