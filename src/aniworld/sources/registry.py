from typing import Optional, Tuple

from .base import MediaRef
from .browser_sources import (
    BROWSER_SOURCES,
    make_browser_source_series_url,
    make_browser_source_url,
    parse_browser_source_url,
)
from .sweetfox.client import is_sweetfox_url, parse_sweetfox_url

EXTERNAL_SOURCE_LABELS = {"sweetfox": "SweetFox"}
EXTERNAL_SOURCE_LABELS.update(
    {key: source.label for key, source in BROWSER_SOURCES.items()}
)


def parse_external_url(value) -> Optional[Tuple[str, MediaRef]]:
    ref = parse_sweetfox_url(value)
    if ref:
        return "sweetfox", ref
    return parse_browser_source_url(value)


def is_external_source_url(value) -> bool:
    return parse_external_url(value) is not None


def source_label(source_key: str) -> str:
    return EXTERNAL_SOURCE_LABELS.get(source_key, source_key)


__all__ = [
    "EXTERNAL_SOURCE_LABELS",
    "parse_external_url",
    "is_external_source_url",
    "source_label",
    "BROWSER_SOURCES",
    "make_browser_source_series_url",
    "make_browser_source_url",
]
