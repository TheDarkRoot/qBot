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

# The Mini App's page behind a menu button: "page" or "page-detail" (webapp/js/start.js opens it).
_PAGES = {"mn:home": "home", "ls:all:0": "list", "ls:dl:0": "list-down", "ls:er:0": "list-err", "ls:up:0": "list-seed", "ls:ps:0": "list-pause",
          "sy:sum": "sys", "sy:dsk": "disk", "lg:qbt": "logs", "sv:ls": "svc", "op:ck": "opkg", "om:m": "oom", "sc:rf": "lim", "sp:m": "lim",
          "up:ck": "upd", "dk:m": "dguard", "wn:m": "traffic", "tf:m": "traffic", "rc:m": "arec"}
_app = {"url": ""}


def set_app_url(url: str) -> None:
    """The https address of the Mini App; empty while it is off (then no button is shown)."""
    _app["url"] = url


def app_rows(tr: Any, page: str) -> list[list[dict[str, Any]]]:
    """One row with a button that opens this page of the Mini App. Telegram takes it in private chats only;
    TelegramClient leaves it out elsewhere."""
    if not _app["url"] or not page:
        return []
    return [[{"text": f"📱 {tr.t('btn_open_app')}", "web_app": {"url": f"{_app['url']}?p={page}"}}]]


def with_app(tr: Any, page: str, markup: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The keyboard with the Mini App button on top; unchanged while the Mini App is off."""
    rows = app_rows(tr, page)
    return {"inline_keyboard": rows + list((markup or {}).get("inline_keyboard") or [])} if rows else markup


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
    items = list(items)
    base = list((markup or {}).get("inline_keyboard") or [])
    page = next((_PAGES[cb] for _emoji, _key, cb in items if cb in _PAGES), "")
    return {"inline_keyboard": app_rows(tr, page) + base + nav_rows(tr, items, per_row)}
