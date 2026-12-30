from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class PlayerDefinition:
    key: str
    label: str
    family: str
    uhd: bool = False


PLAYERS: Tuple[PlayerDefinition, ...] = (
    PlayerDefinition("vidqueen", "VidQueen", "brand", True),
    PlayerDefinition("vidgold", "VidGold", "brand", True),
    PlayerDefinition("vidmario", "VidMario", "brand", True),
    PlayerDefinition("vidrift", "VidRift", "embed"),
    PlayerDefinition("vidora", "Vidora", "embed"),
    PlayerDefinition("vidlink", "VidLink", "embed"),
    PlayerDefinition("vidup", "VidUp", "embed"),
    PlayerDefinition("cinezo", "Cinezo", "embed"),
    PlayerDefinition("vidcine", "VidCine", "embed"),
    PlayerDefinition("vidbolt", "VidBolt", "embed"),
    PlayerDefinition("vsembed", "VsEmbed", "embed"),
)

PLAYER_BY_KEY = {p.key: p for p in PLAYERS}
PLAYER_LABELS = [p.label for p in PLAYERS]
UI_PROVIDER_LABELS = ["Auto"] + PLAYER_LABELS

_BRAND_HOSTS = {
    "vidqueen": "player.vidqueen.st",
    "vidgold": "player.vidgold.net",
    "vidmario": "player.vidmario.net",
}


def build_embed_url(
    player: PlayerDefinition,
    media_type: str,
    tmdb_id: int,
    season: int = 1,
    episode: int = 1,
) -> str:
    kind = "tv" if media_type in ("tv", "series") else "movie"
    tmdb_id = int(tmdb_id)
    season = int(season or 1)
    episode = int(episode or 1)
    suffix = f"/{season}/{episode}" if kind == "tv" else ""

    if player.key in _BRAND_HOSTS:
        return (
            f"https://{_BRAND_HOSTS[player.key]}/embed/{kind}/{tmdb_id}{suffix}"
            "?autoplay=true&q=2160"
        )
    if player.key == "vidrift":
        return (
            f"https://embed.vidrift.net/embed/{kind}/{tmdb_id}{suffix}"
            "?brandColor=ffffff&hide=next,episodes&provider=polaris"
        )
    if player.key == "vidora":
        return f"https://vidora.ac/{kind}/{tmdb_id}{suffix}?autoplay=true"
    if player.key == "vidlink":
        return f"https://vidlink.pro/{kind}/{tmdb_id}{suffix}?autoplay=true"
    if player.key == "vidup":
        return f"https://vidup.to/{kind}/{tmdb_id}{suffix}?autoPlay=true"
    if player.key == "cinezo":
        return f"https://player.cinezo.live/embed/{kind}/{tmdb_id}{suffix}"
    if player.key == "vidcine":
        return (
            f"https://player.vidcine.net/embed/{kind}/{tmdb_id}{suffix}"
            "?autoplay=true&color=ffffff"
        )
    if player.key == "vidbolt":
        return (
            f"https://vidbolt.pro/{kind}/{tmdb_id}{suffix}"
            "?autoPlay=true&theme=ffffff"
        )
    if player.key == "vsembed":
        return f"https://vsembed.ru/embed/{kind}/{tmdb_id}{suffix}"
    raise ValueError(f"Unknown SweetFox player: {player.key}")


def normalize_provider(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    needle = "".join(ch for ch in str(value).lower() if ch.isalnum())
    if needle in ("", "auto", "best", "all"):
        return None
    for player in PLAYERS:
        if needle in (
            player.key,
            "".join(ch for ch in player.label.lower() if ch.isalnum()),
        ):
            return player.key
    return None


def ordered_players(
    preferred: Optional[str] = None, allowed: Optional[List[str]] = None
) -> List[PlayerDefinition]:
    preferred_key = normalize_provider(preferred)
    allowed_keys = None
    if allowed:
        allowed_keys = {
            key for key in (normalize_provider(item) for item in allowed) if key
        }
        if not allowed_keys:
            allowed_keys = None

    players = [
        p for p in PLAYERS if allowed_keys is None or p.key in allowed_keys
    ]
    if preferred_key:
        players.sort(key=lambda p: 0 if p.key == preferred_key else 1)
    return players
