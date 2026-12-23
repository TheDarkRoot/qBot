"""Shared constants and helper functions of the BotRouter parts."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

_FILTERS: dict[str, tuple[str | None, str]] = {
    "all": (None, "filter_all"),
    "dl": ("downloading", "filter_dl"),
    "up": ("seeding", "filter_up"),
    "cp": ("completed", "filter_cp"),
    "ps": ("paused", "filter_ps"),
    "er": ("errored", "filter_er"),
    "my": (None, "filter_my"),      # the torrents the viewer added through the bot
}

_SORT_MODES: dict[str, tuple[str, bool, str]] = {
    "ad": ("added_on", True, "sort_added"),
    "sp": ("dlspeed", True, "sort_speed"),
    "sz": ("size", True, "sort_size"),
    "pr": ("progress", True, "sort_progress"),
    "rt": ("ratio", True, "sort_ratio"),
    "sd": ("seeding_time", True, "sort_seed_time"),
}

_FILES_PER_PAGE = 6

# Install directory (where main.py lives): handlers/router_parts/common.py -> ../../
_BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _format_timestamp(ts: Any) -> str:
    try:
        val = int(ts or 0)
        return datetime.fromtimestamp(val).strftime("%d.%m.%Y %H:%M") if val > 0 else "—"
    except (ValueError, OSError, OverflowError):
        return "—"
