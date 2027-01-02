"""Related menu buttons under notifications (v2.14.0).

The buttons are sent with the "nw:" prefix: the router opens them in a new message WITHOUT
changing the notification (it stays in the chat history).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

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
_app = {"url": "", "web": ""}
_web_people: list[Callable[[], Iterable[int]]] = []


def set_app_url(url: str) -> None:
    """The https address of the Mini App; empty while it is off (then no button is shown)."""
    _app["url"] = url


def set_web_url(url: str) -> None:
    """The WebUI's address for buttons, empty without one. Telegram only takes an address with a dot in its name."""
    host = urlsplit(url).hostname or ""
    _app["web"] = url.rstrip("/") if url.startswith(("http://", "https://")) and "." in host else ""


def set_web_people(who: Callable[[], Iterable[int]]) -> None:
    """Whose chats get the WebUI's button: it asks for an account, so not everybody's."""
    _web_people[:] = [who]


# Buttons that delete or stop something for good are red, those that say yes or go ahead green (Bot API 9.4). Everything
# else keeps the look of the app: too much colour would say nothing. An app that does not know it shows a plain button.
_RED = re.compile(r"(ac:dl|nf:dl|cg:dl|dc:[kf]|ct:dl|pf:dl|rs:rd|cg:rm|fm:del|fm:pu|pc:del|rq:no|dk:cd|fw:yd):|"
                  r"(wn:clok|tf:rsok|up:rbok|sh:k|sh:dis|cf:pin:rm|pc:rmask|fm:emp|ix:cl|hk:cl|md:cl|nt:cl)$")
_GREEN = re.compile(r"(rq:ok|fw:y|rs:ok|bk:it):|pa:[^:]+:ok$|(fw:ya|su:go:q|sh:en|up:go|op:up)$")


def painted(markup: dict[str, Any] | None) -> dict[str, Any] | None:
    """The same keyboard with colours."""
    if not markup or not isinstance(markup.get("inline_keyboard"), list):
        return markup

    def paint(button: dict[str, Any]) -> dict[str, Any]:
        data = str(button.get("callback_data") or "")
        style = "" if "style" in button else "danger" if _RED.match(data) else "success" if _GREEN.match(data) else ""
        return {**button, "style": style} if style else button
    return {**markup, "inline_keyboard": [[paint(b) for b in row] for row in markup["inline_keyboard"]]}


def for_chat(chat_id: int, markup: dict[str, Any] | None) -> dict[str, Any] | None:
    """The keyboard without the buttons that are of no use in this chat."""
    if not markup or not isinstance(markup.get("inline_keyboard"), list):
        return markup
    group = str(chat_id).startswith("-")   # Telegram refuses a whole message with a Mini App button outside private chats
    web = f"{_app['web']}/#" if _app["web"] and not (_web_people and chat_id in _web_people[0]()) else ""

    def drop(button: dict[str, Any]) -> bool:
        return (group and "web_app" in button) or bool(web and str(button.get("url") or "").startswith(web))
    if not any(drop(b) for row in markup["inline_keyboard"] for b in row):
        return painted(markup)
    rows = [kept for row in markup["inline_keyboard"] if (kept := [b for b in row if not drop(b)])]
    return painted({**markup, "inline_keyboard": rows}) if rows else None


def app_url() -> str:
    """Where the Mini App is; empty while it is off."""
    return str(_app["url"] or "")


def app_rows(tr: Any, page: str) -> list[list[dict[str, Any]]]:
    """One row with buttons that open this page in the Mini App and in the WebUI, whichever is there. Telegram
    takes the Mini App's in private chats only; TelegramClient leaves it out elsewhere."""
    if not page:
        return []
    row: list[dict[str, Any]] = []
    if _app["url"]:
        row.append({"text": f"📱 {tr.t('btn_open_app')}", "web_app": {"url": f"{_app['url']}?p={page}"}})
    if _app["web"]:
        row.append({"text": "🌐 WebUI" if row else f"🌐 {tr.t('btn_open_webui')}", "url": f"{_app['web']}/#{page}"})
    return [row] if row else []


_made = threading.local()


def page_of(markup: dict[str, Any] | None) -> str:
    """The page an alert is about, for the WebUI's bell: the torrent it was built for or its first menu button."""
    page, mark = getattr(_made, "last", ("", 0))
    if page and mark == id(markup):
        return str(page)
    for row in (markup or {}).get("inline_keyboard") or []:
        for button in row:
            target = str(button.get("callback_data") or "")
            if target.startswith("nw:") and target[3:] in _PAGES:
                return _PAGES[target[3:]]
    return ""


def with_app(tr: Any, page: str, markup: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The keyboard with the Mini App button on top; unchanged while the Mini App is off."""
    rows = app_rows(tr, page)
    out = {"inline_keyboard": rows + list((markup or {}).get("inline_keyboard") or [])} if rows else markup
    _made.last = (page, id(out))
    return out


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
