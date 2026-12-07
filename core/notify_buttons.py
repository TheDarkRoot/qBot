"""Bildirim altina ilgili menu dugmeleri (v2.14.0).

Dugmeler "nw:" onekiyle gonderilir: yonlendirici bunlari bildirimi DEGISTIRMEDEN
yeni bir mesajda acar (bildirim sohbet gecmisinde kalir).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

NavItem = Tuple[str, str, str]  # (emoji, locale_anahtari, callback_data)

# Sik kullanilan hedefler
STATUS: NavItem = ("🏠", "btn_menu", "mn:home")  # durum paneli ana menude
LIST_ALL: NavItem = ("📋", "menu_btn_list", "ls:all:0")
LIST_DL: NavItem = ("⬇️", "filter_dl", "ls:dl:0")
LIST_ERR: NavItem = ("⚠️", "filter_er", "ls:er:0")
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


def nav_rows(tr: Any, items: Iterable[NavItem], per_row: int = 2) -> List[List[Dict[str, str]]]:
    rows: List[List[Dict[str, str]]] = []
    row: List[Dict[str, str]] = []
    for emoji, key, cb in items:
        data = f"nw:{cb}"
        if len(data.encode("utf-8")) > 64:  # Telegram callback_data siniri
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
    markup: Optional[Dict[str, Any]] = None,
    per_row: int = 2,
) -> Dict[str, Any]:
    """Var olan klavyenin altina menu dugmelerini ekle."""
    base = list((markup or {}).get("inline_keyboard") or [])
    return {"inline_keyboard": base + nav_rows(tr, items, per_row)}
