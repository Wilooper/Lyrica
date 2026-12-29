"""Single declarative registry for all Lyrica v2 providers.

Adding a provider = one file in ``src/providers/<name>.py`` + one entry here
+ saved fixtures. Zero edits to ``manager/`` or ``manager/http.py``.
"""

from __future__ import annotations

from src.providers.apple_music import AppleMusicProvider
from src.providers.better_lyrics import BetterLyricsProvider
from src.providers.contract import Provider
from src.providers.genie import GenieProvider
from src.providers.genius import GeniusProvider
from src.providers.kugou import KugouProvider
from src.providers.kuwo import KuwoProvider
from src.providers.lrc_red import LrcRedProvider
from src.providers.lrclib import LRCLIBProvider
from src.providers.lrcmux import LrcmuxProvider
from src.providers.lyricsovh import LyricsOvhProvider
from src.providers.melon import MelonProvider
from src.providers.petitlyrics import PetitLyricsProvider
from src.providers.qqmusic import QQMusicProvider
from src.providers.unison import UnisonProvider
from src.providers.vibe import VibeProvider
from src.providers.ytmusic import YTMusicProvider

ALL_PROVIDERS: tuple[Provider, ...] = (
    GeniusProvider(),
    LRCLIBProvider(),
    LrcmuxProvider(),
    AppleMusicProvider(),
    KugouProvider(),
    MelonProvider(),
    BetterLyricsProvider(),
    LrcRedProvider(),
    YTMusicProvider(),
    QQMusicProvider(),
    KuwoProvider(),
    PetitLyricsProvider(),
    VibeProvider(),
    LyricsOvhProvider(),
    GenieProvider(),
    UnisonProvider(),
)

PROVIDERS_BY_NAME: dict[str, Provider] = {p.name: p for p in ALL_PROVIDERS}
PROVIDERS_BY_ID: dict[int, Provider] = {p.sequence_id: p for p in ALL_PROVIDERS}
