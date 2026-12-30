import logging
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yt_dlp

from ...action.common import sanitize_filename
from .resolver import ResolvedStream

_LANGUAGE_NAMES = {
    "en": "English",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "pt": "Portuguese",
    "ru": "Russian",
    "zh": "Chinese",
    "tr": "Turkish",
    "pl": "Polish",
    "hi": "Hindi",
    "ta": "Tamil",
    "te": "Telugu",
    "nl": "Dutch",
    "sv": "Swedish",
    "no": "Norwegian",
    "da": "Danish",
    "fi": "Finnish",
    "cs": "Czech",
    "hu": "Hungarian",
    "ro": "Romanian",
    "el": "Greek",
    "ar": "Arabic",
    "he": "Hebrew",
    "uk": "Ukrainian",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "ms": "Malay",
}


class _QuietLogger:
    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        logging.debug("yt-dlp: %s", msg)


def build_output_path(
    output_dir: str,
    title: str,
    season: int = 0,
    episode: int = 1,
    stream: Optional[ResolvedStream] = None,
) -> Path:
    safe_title = sanitize_filename(title or "Movie").strip() or "Movie"
    quality = stream.quality_label if stream else "best"
    if stream and stream.hdr:
        quality = f"{quality} HDR"
    if season and int(season) > 0:
        filename = (
            f"{safe_title} - S{int(season):02d}E{int(episode):03d} - "
            f"(Original) [{quality}].mkv"
        )
    else:
        filename = (
            f"{safe_title} - Movie {int(episode or 1):03d} - "
            f"(Original) [{quality}].mkv"
        )
    return Path(output_dir) / safe_title / filename


def _probe_streams(path: Path) -> Dict[str, Any]:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=index,codec_name,codec_type,width,height,channels:"
                "format=duration,size",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode != 0:
            return {}
        import json

        return json.loads(result.stdout or "{}")
    except Exception:
        return {}


def _is_audio_format(fmt: Dict[str, Any]) -> bool:
    format_id = str(fmt.get("format_id") or "").lower()
    if format_id.startswith(("audio-", "aud-", "audio_", "aud_")):
        return True
    note = str(fmt.get("format_note") or "").lower()
    resolution = str(fmt.get("resolution") or "").lower()
    if "audio only" in resolution or "audio only" in note:
        return True
    if fmt.get("vcodec") == "none" and not fmt.get("height") and not fmt.get("width"):
        return True
    return False


def _is_video_format(fmt: Dict[str, Any]) -> bool:
    return bool(fmt.get("height") or fmt.get("width"))


def _video_score(fmt: Dict[str, Any]) -> Tuple[int, int, float, float]:
    try:
        height = int(fmt.get("height") or 0)
    except (TypeError, ValueError):
        height = 0
    try:
        width = int(fmt.get("width") or 0)
    except (TypeError, ValueError):
        width = 0
    try:
        tbr = float(fmt.get("tbr") or 0)
    except (TypeError, ValueError):
        tbr = 0.0
    try:
        fps = float(fmt.get("fps") or 0)
    except (TypeError, ValueError):
        fps = 0.0
    return (height, width, tbr, fps)


def _format_label(fmt: Dict[str, Any]) -> str:
    return " ".join(
        str(fmt.get(key) or "")
        for key in ("format_id", "format_note", "format")
    ).lower()


def _pick_audio_format(
    audio_formats: List[Dict[str, Any]], original_language: Optional[str]
) -> Optional[Dict[str, Any]]:
    if not audio_formats:
        return None
    language = (original_language or "").strip().lower()
    language_name = _LANGUAGE_NAMES.get(language, "")
    if language_name:
        for fmt in audio_formats:
            if language_name.lower() in _format_label(fmt):
                return fmt
    for fallback in ("English",):
        for fmt in audio_formats:
            if fallback.lower() in _format_label(fmt):
                return fmt
    return audio_formats[0]


def _percent_of(d: Dict[str, Any]) -> float:
    percent = 0.0
    percent_str = str(d.get("_percent_str", "") or "")
    try:
        percent = float(percent_str.replace("%", "").strip())
    except (TypeError, ValueError):
        downloaded = d.get("downloaded_bytes") or 0
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        if total:
            percent = (float(downloaded) / float(total)) * 100.0
    return min(100.0, max(0.0, percent))


def _scaled_progress(
    callback: Optional[Callable],
    start: float,
    span: float,
    stage_label: Optional[str] = None,
) -> Callable:
    def hook(d):
        status = d.get("status")
        if status == "downloading":
            percent = start + (_percent_of(d) / 100.0) * span
            payload = dict(d)
            payload["_percent_str"] = f"{percent:.1f}%"
            if stage_label:
                payload["_stage_label"] = stage_label
            callback(payload)
        elif status == "finished":
            payload = {
                "status": "downloading",
                "_percent_str": f"{start + span:.1f}%",
                "_speed_str": "N/A",
                "_eta_str": "00:00",
                "_stage_label": (
                    f"{stage_label}-finalizing" if stage_label else "finalizing"
                ),
            }
            callback(payload)

    return hook


def _emit_stage(
    callback: Optional[Callable], percent: float, stage_label: str
) -> None:
    if not callback:
        return
    callback(
        {
            "status": "downloading",
            "_percent_str": f"{percent:.1f}%",
            "_speed_str": "N/A",
            "_eta_str": "00:00",
            "_stage_label": stage_label,
        }
    )


def _find_downloaded(prefix: str, directory: Path) -> Optional[Path]:
    matches = []
    for path in directory.iterdir():
        if not path.is_file() or not path.name.startswith(prefix):
            continue
        name = path.name.lower()
        if ".part" in name or name.endswith(".ytdl") or ".temp." in name:
            continue
        matches.append(path)
    if not matches:
        return None
    return max(matches, key=lambda p: p.stat().st_mtime)


def _cleanup_prefix(directory: Path, prefix: str) -> None:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.is_file() and entry.name.startswith(prefix):
            try:
                entry.unlink()
            except OSError:
                pass


def _download_format(
    url: str,
    headers: Dict[str, str],
    format_id: Optional[str],
    outtmpl: str,
    progress_hook: Optional[Callable] = None,
    download_ranges: Optional[Callable] = None,
) -> Optional[Path]:
    options: Dict[str, Any] = {
        "nocheckcertificate": True,
        "fragment_retries": float("inf"),
        "concurrent_fragment_downloads": 8,
        "outtmpl": outtmpl,
        "quiet": True,
        "no_warnings": True,
        "logger": _QuietLogger(),
        "retries": 10,
        "extractor_retries": 3,
        "socket_timeout": 60,
        "noplaylist": True,
        "continuedl": True,
        "http_headers": dict(headers or {}),
    }
    if format_id:
        options["format"] = format_id
    if progress_hook:
        options["progress_hooks"] = [progress_hook]
    if download_ranges:
        options["download_ranges"] = download_ranges
        options["force_keyframes_at_cuts"] = True

    template = Path(outtmpl)
    directory = template.parent
    for attempt in range(3):
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])
        except yt_dlp.DownloadError as err:
            logging.debug(
                "yt-dlp download warning/error (attempt %d): %s",
                attempt + 1,
                err,
            )
        if "%" in template.name:
            prefix = template.name.split("%(", 1)[0]
            downloaded = _find_downloaded(prefix, directory)
        else:
            downloaded = template if template.exists() else None
        if downloaded and downloaded.exists() and downloaded.stat().st_size > 0:
            return downloaded
        if attempt < 2:
            time.sleep(2)
    return None


def _remux_single(input_path: Path, output_path: Path) -> bool:
    if input_path.suffix.lower() == output_path.suffix.lower():
        try:
            if input_path != output_path:
                os.replace(input_path, output_path)
            return True
        except OSError:
            return False
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(input_path),
        "-map",
        "0",
        "-c",
        "copy",
        "-f",
        "matroska",
        str(output_path),
    ]
    result = subprocess.run(cmd, timeout=3600)
    if result.returncode != 0:
        return False
    try:
        input_path.unlink()
    except OSError:
        pass
    return True


def _merge_video_audio(
    video_path: Path, audio_path: Path, output_path: Path
) -> bool:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c",
        "copy",
        "-f",
        "matroska",
        str(output_path),
    ]
    result = subprocess.run(cmd, timeout=3600)
    if result.returncode != 0:
        return False
    for temp in (video_path, audio_path):
        try:
            temp.unlink()
        except OSError:
            pass
    return True


def download_resolved_stream(
    stream: ResolvedStream,
    title: str,
    season: int,
    episode: int,
    output_dir: str,
    web_progress_callback: Optional[Callable] = None,
    original_language: Optional[str] = None,
    download_ranges: Optional[Callable] = None,
) -> Optional[Path]:
    output_path = build_output_path(
        output_dir,
        title,
        season=int(season or 0),
        episode=int(episode or 1),
        stream=stream,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = output_path.parent
    stem = output_path.stem
    temp_prefix = f".{stem}.{int(os.getpid())}"
    logging.info(
        "SweetFox: resolving formats for %s via %s (%s)",
        title,
        stream.provider,
        stream.quality_text,
    )

    def fail(message: str) -> None:
        logging.error(message)
        _cleanup_prefix(temp_dir, temp_prefix)

    info: Dict[str, Any] = {}
    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            with yt_dlp.YoutubeDL(
                {
                    "quiet": True,
                    "no_warnings": True,
                    "skip_download": True,
                    "noplaylist": True,
                    "retries": 5,
                    "extractor_retries": 3,
                    "socket_timeout": 60,
                    "http_headers": dict(stream.headers or {}),
                }
            ) as ydl:
                info = ydl.extract_info(stream.url, download=False) or {}
            if info:
                break
        except Exception as err:
            last_err = err
            logging.warning(
                "SweetFox: format inspection attempt %d failed: %s",
                attempt + 1,
                err,
            )
        if attempt < 2:
            time.sleep(2)
    if not info:
        fail(f"SweetFox: format inspection failed: {last_err}")
        return None

    formats = info.get("formats") or []
    video_formats = [f for f in formats if _is_video_format(f)]
    audio_formats = [f for f in formats if _is_audio_format(f)]
    best_video = max(video_formats, key=_video_score) if video_formats else None
    best_audio = _pick_audio_format(audio_formats, original_language)

    try:
        if best_video and best_audio:
            video_id = best_video.get("format_id")
            audio_id = best_audio.get("format_id")
            logging.info(
                "SweetFox: downloading video track %s and audio track %s",
                video_id,
                audio_id,
            )
            track_state = {"video": 0.0, "audio": 0.0}
            state_lock = threading.Lock()

            def track_hook(kind):
                def hook(d):
                    if d.get("status") == "downloading":
                        track_percent = _percent_of(d)
                    elif d.get("status") == "finished":
                        track_percent = 100.0
                    else:
                        return
                    if not web_progress_callback:
                        return
                    with state_lock:
                        track_state[kind] = track_percent
                        total = (
                            track_state["video"] / 100.0 * 92.0
                            + track_state["audio"] / 100.0 * 7.0
                        )
                    payload = dict(d)
                    payload["status"] = "downloading"
                    payload["_percent_str"] = f"{total:.1f}%"
                    payload["_stage_label"] = "tracks"
                    web_progress_callback(payload)

                return hook

            video_hook = track_hook("video") if web_progress_callback else None
            audio_hook = track_hook("audio") if web_progress_callback else None
            video_template = str(temp_dir / f"{temp_prefix}.video.%(ext)s")
            audio_template = str(temp_dir / f"{temp_prefix}.audio.%(ext)s")
            _emit_stage(web_progress_callback, 0.0, "tracks")
            with ThreadPoolExecutor(max_workers=2) as pool:
                video_future = pool.submit(
                    _download_format,
                    stream.url,
                    stream.headers,
                    str(video_id) if video_id is not None else None,
                    video_template,
                    video_hook,
                    download_ranges,
                )
                audio_future = pool.submit(
                    _download_format,
                    stream.url,
                    stream.headers,
                    str(audio_id) if audio_id is not None else None,
                    audio_template,
                    audio_hook,
                    download_ranges,
                )
                video_path = None
                audio_path = None
                first_error = None
                for kind, future in (
                    ("video", video_future),
                    ("audio", audio_future),
                ):
                    try:
                        result_path = future.result()
                    except BaseException as err:
                        if first_error is None:
                            first_error = err
                        result_path = None
                    if kind == "video":
                        video_path = result_path
                    else:
                        audio_path = result_path
                if first_error is not None:
                    raise first_error
            if not video_path:
                fail("SweetFox: video track download failed")
                return None
            if not audio_path:
                fail("SweetFox: audio track download failed")
                return None
            _emit_stage(web_progress_callback, 99.0, "merge")
            if not _merge_video_audio(video_path, audio_path, output_path):
                fail("SweetFox: ffmpeg merge failed")
                return None
        else:
            format_id = None
            if best_video:
                format_id = best_video.get("format_id")
            raw_template = str(temp_dir / f"{temp_prefix}.raw.%(ext)s")
            raw_path = _download_format(
                stream.url,
                stream.headers,
                str(format_id) if format_id is not None else None,
                raw_template,
                web_progress_callback,
                download_ranges,
            )
            if not raw_path:
                fail("SweetFox: media download failed")
                return None
            if not _remux_single(raw_path, output_path):
                fail("SweetFox: remux failed")
                return None

        probe = _probe_streams(output_path)
        streams = probe.get("streams") or []
        video_stream = next(
            (s for s in streams if s.get("codec_type") == "video"), {}
        )
        audio_stream = next(
            (s for s in streams if s.get("codec_type") == "audio"), {}
        )
        if video_stream:
            logging.info(
                "SweetFox: downloaded %s (%sx%s %s%s)",
                output_path,
                video_stream.get("width"),
                video_stream.get("height"),
                video_stream.get("codec_name"),
                " + audio" if audio_stream else " (no audio)",
            )
        return output_path
    except KeyboardInterrupt:
        _cleanup_prefix(temp_dir, temp_prefix)
        raise
    except Exception as err:
        fail(f"SweetFox: download error: {err}")
        return None


__all__ = [
    "build_output_path",
    "download_resolved_stream",
]
