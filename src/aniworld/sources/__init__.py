from .base import MediaRef, normalize_media_type
from .browser_sources import (
    BROWSER_SOURCES,
    BROWSER_SOURCE_LABELS,
    get_browser_source_details,
    get_browser_source_episodes,
    is_browser_source_url,
    parse_browser_source_url,
    resolve_browser_source,
    search_browser_source,
)
from .registry import (
    EXTERNAL_SOURCE_LABELS,
    is_external_source_url,
    parse_external_url,
    source_label,
)
from .sweetfox.client import (
    SweetFoxClient,
    is_sweetfox_url,
    make_series_url,
    make_sweetfox_url,
    parse_sweetfox_url,
)
from .sweetfox.download import build_output_path, download_resolved_stream
from .sweetfox.players import (
    PLAYER_LABELS,
    PLAYERS,
    UI_PROVIDER_LABELS,
    build_embed_url,
    normalize_provider,
    ordered_players,
)
from .sweetfox.resolver import (
    ResolvedStream,
    parse_master_playlist,
    resolve_best,
    resolve_provider,
)

__all__ = [
    "MediaRef",
    "normalize_media_type",
    "BROWSER_SOURCES",
    "BROWSER_SOURCE_LABELS",
    "get_browser_source_details",
    "get_browser_source_episodes",
    "is_browser_source_url",
    "parse_browser_source_url",
    "resolve_browser_source",
    "search_browser_source",
    "EXTERNAL_SOURCE_LABELS",
    "is_external_source_url",
    "parse_external_url",
    "source_label",
    "SweetFoxClient",
    "is_sweetfox_url",
    "make_series_url",
    "make_sweetfox_url",
    "parse_sweetfox_url",
    "PLAYER_LABELS",
    "PLAYERS",
    "UI_PROVIDER_LABELS",
    "build_embed_url",
    "normalize_provider",
    "ordered_players",
    "ResolvedStream",
    "parse_master_playlist",
    "resolve_best",
    "resolve_provider",
    "build_output_path",
    "download_resolved_stream",
]
