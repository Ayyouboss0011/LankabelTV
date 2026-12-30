from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class MediaRef:
    media_type: str
    tmdb_id: int
    season: int = 1
    episode: int = 1

    @property
    def is_movie(self) -> bool:
        return self.media_type == "movie"

    @property
    def pseudo_url(self) -> str:
        if self.is_movie:
            return f"sweetfox:movie:{self.tmdb_id}"
        return f"sweetfox:tv:{self.tmdb_id}:{self.season}:{self.episode}"

    @property
    def series_url(self) -> str:
        if self.is_movie:
            return f"sweetfox:movie:{self.tmdb_id}"
        return f"sweetfox:tv:{self.tmdb_id}"

    @property
    def cache_key(self) -> str:
        if self.is_movie:
            return f"movie:{self.tmdb_id}"
        return f"tv:{self.tmdb_id}:{self.season}:{self.episode}"


def media_type_is_tv(value: str) -> bool:
    return str(value or "").lower() in ("tv", "series", "show")


def normalize_media_type(value: str) -> Optional[str]:
    lowered = str(value or "").lower()
    if lowered in ("movie", "film"):
        return "movie"
    if lowered in ("tv", "series", "show"):
        return "tv"
    return None
