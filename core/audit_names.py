"""Readable names for the log of critical actions: which part of the bot an entry is about."""

from __future__ import annotations

import re
from typing import Any

_AREAS: tuple[tuple[str, str], ...] = (
    (r"file-|trash|fm:", "menu_btn_files"), (r"sh:", "btn_terminal"), (r"pc[-:]", "btn_computer"),
    (r"us:|person|people|unauthorized", "settings_btn_users"), (r"pf:|server-|profile", "menu_btn_profiles"),
    (r"backup|restore|bk:|autobackup|ab:", "menu_btn_backup"), (r"update|up:|channel", "menu_btn_update"),
    (r"opkg|op:|qs:", "menu_btn_opkg"), (r"service|sv:", "menu_btn_services"),
    (r"pin|password|one-password|fingerprint|cf:|qbt-|watchdog|wd:", "settings_btn_security"), (r"swappiness|om:", "settings_btn_oom"),
    (r"traffic|wan|tf:", "btn_traffic"), (r"dk:|disk-", "btn_disk_guard"),
    (r"speed|smart|standby|alerts|memory", "menu_btn_sysinfo"), (r"rss|rs:", "menu_btn_rss"),
    (r"cg:|category", "menu_btn_categories"), (r"indexer|engines", "menu_btn_search"), (r"timezone", "settings_btn_timezone"),
    (r"log-file", "menu_btn_logs"), (r"batch|torrent|delete|ask|rq|ac:|add|download|sf:|dc:", "menu_btn_list"),
)


def audit_area(tr: Any, action: str) -> str:
    """The name of the part, in the reader's language."""
    code = str(action).removeprefix("app:")
    if re.match(r"web|mini|telegram|account", code):
        return "WebUI" if not code.startswith("mini") else "Mini App"
    key = next((k for pattern, k in _AREAS if re.match(pattern, code)), "menu_btn_settings")
    return str(tr.t(key))
