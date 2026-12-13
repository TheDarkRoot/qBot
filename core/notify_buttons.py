"""Related menu buttons under notifications (v2.14.0).

The buttons are sent with the "nw:" prefix: the router opens them in a new message WITHOUT
changing the notification (it stays in the chat history).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

NavItem = tuple[str, str, str]  # (emoji, locale_key, callback_data)

# Frequently used targets
STATUS: NavItem = ("🏠", "btn_menu", "mn:home")  # the status panel is on the main menu
LIST_ALL: NavItem = ("📋", "menu_btn_list", "ls:all:0")
LIST_DL: NavItem = ("⬇️", "filter_dl", "ls:dl:0")
LIST_ERR: NavItem = ("⚠️", "filter_er", "ls:er:0")
LIST_SEED: NavItem = ("🌱", "filter_up", "ls:up:0")
LIST_PAUSED: NavItem = ("⏸", "filter_ps", "ls:ps:0")
SYSINFO: NavItem = ("🖥", "menu_btn_sysinfo", "sy:sum")
DISKS: NavItem = ("💾", "menu_btn_sysinfo", "sy:dsk")
CLEANUP: NavItem = ("🧹", "menu_btn_cleanup", "cl:sc")
LOGS_QBT: NavItem = ("📜", "menu_btn_logs", "lg:qbt")
SERVICES: NavItem = ("🧩", "menu_btn_services", "sv:ls")
OPKG: NavItem = ("📦", "menu_btn_opkg", "op:ck")
OOM: NavItem = ("🛡", "settings_btn_oom", "om:m")
SCHEDULE: NavItem = ("⏰", "menu_btn_schedule", "sc:rf")
SPEED: NavItem = ("⚡", "btn_speed", "sp:m")
UPDATE: NavItem = ("⬆️", "menu_btn_update", "up:ck")
DISK_GUARD: NavItem = ("💽", "btn_disk_guard", "dk:m")
OUTAGES: NavItem = ("🌐", "btn_wan_monitor", "wn:m")
TRAFFIC: NavItem = ("📶", "btn_traffic", "tf:m")
RECOVER: NavItem = ("🩺", "btn_recover", "rc:m")


def nav_rows(tr: Any, items: Iterable[NavItem], per_row: int = 2) -> list[list[dict[str, str]]]:
    rows: list[list[dict[str, str]]] = []
    row: list[dict[str, str]] = []
    for emoji, key, cb in items:
        data = f"nw:{cb}"
        if len(data.encode("utf-8")) > 64:  # Telegram's callback_data limit
            continue
        row.append({"text": f"{emoji} {tr.t(key)}", "callback_data": data})
        if len(row) >= per_row:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return rows


def with_nav(
    tr: Any,
    items: Iterable[NavItem],
    markup: dict[str, Any] | None = None,
    per_row: int = 2,
) -> dict[str, Any]:
    """Append the menu buttons below an existing keyboard."""
    base = list((markup or {}).get("inline_keyboard") or [])
    return {"inline_keyboard": base + nav_rows(tr, items, per_row)}
