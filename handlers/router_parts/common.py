"""BotRouter parcalarinin ortak sabitleri ve yardimci fonksiyonlari."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

_FILTERS: Dict[str, Tuple[Optional[str], str]] = {
    "all": (None, "filter_all"),
    "dl": ("downloading", "filter_dl"),
    "up": ("seeding", "filter_up"),
    "cp": ("completed", "filter_cp"),
    "ps": ("paused", "filter_ps"),
    "er": ("errored", "filter_er"),
}

_SORT_MODES: Dict[str, Tuple[str, bool, str]] = {
    "ad": ("added_on", True, "sort_added"),
    "sp": ("dlspeed", True, "sort_speed"),
    "sz": ("size", True, "sort_size"),
    "pr": ("progress", True, "sort_progress"),
    "rt": ("ratio", True, "sort_ratio"),
    "sd": ("seeding_time", True, "sort_seed_time"),
}

_FILES_PER_PAGE = 6

# Kurulum dizini (main.py'nin bulundugu yer): handlers/router_parts/common.py -> ../../
_BASE_DIR = Path(__file__).resolve().parent.parent.parent

def _format_timestamp(ts: Any) -> str:
    try:
        val = int(ts or 0)
        return datetime.fromtimestamp(val).strftime("%d.%m.%Y %H:%M") if val > 0 else "—"
    except (ValueError, OSError, OverflowError):
        return "—"
