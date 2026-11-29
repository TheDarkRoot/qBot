from __future__ import annotations

import logging
import math
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from api.qbittorrent import QBittorrentAuthError, QBittorrentError
from core.config import ConfigError, DEFAULT_CONFIG, _deep_merge, update_config_values
from core.formatters import format_size, format_speed, truncate
from core.search_engines import ENGINE_CATALOG, ENGINE_LABELS, VALID_ENGINES, search_torrents
from monitor.backup_ops import (
    build_full_bot_backup,
    parse_backup_document,
    restore_full_bot_backup,
    restore_torrents_from_backup,
)
from monitor.network_info import get_public_ip
from telegram.client import TelegramError, escape_html

_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_WEEKDAY_KEYS = ("wd_mon", "wd_tue", "wd_wed", "wd_thu", "wd_fri", "wd_sat", "wd_sun")
_SEARCH_PER_PAGE = 5
_PEERS_PER_PAGE = 6
_MAX_PINNED_SHORTCUTS = 4

# Ana menuye sabitlenebilecek kisayol katalogu: (kod, emoji, locale_key, callback_data)
PINNABLE_SHORTCUTS: Tuple[Tuple[str, str, str, str], ...] = (
    ("search", "🔎", "menu_btn_search", "sr:m"),
    ("speed", "⚡", "btn_speed", "sp:m"),
    ("schedule", "⏰", "menu_btn_schedule", "sc:rf"),
    ("rss", "📡", "menu_btn_rss", "rs:fd"),
    ("categories", "🏷", "menu_btn_categories", "ct:m"),
    ("services", "🧩", "menu_btn_services", "sv:ls"),
    ("opkg", "📦", "menu_btn_opkg", "op:ck"),
    ("oom", "🛡", "menu_btn_oom", "om:m"),
    ("digest", "📈", "menu_btn_digest", "dg:m"),
    ("backup", "💾", "menu_btn_backup", "bk:m"),
    ("profiles", "🖥", "menu_btn_profiles", "pf:m"),
    ("logs", "📜", "menu_btn_logs", "lg:qbot"),
)
PINNABLE_MAP: Dict[str, Tuple[str, str, str]] = {
    code: (emoji, lkey, cb) for code, emoji, lkey, cb in PINNABLE_SHORTCUTS
}


class V26Panels:
    """Modular UI & callback controller for qBot v2.6.0 features."""

    def __init__(self, router: Any) -> None:
        self._r = router
        self._logger = logging.getLogger("qbot.v26")
        self._search_cache: Dict[str, Dict[str, Any]] = {}
        self._peers_cache: Dict[int, List[Dict[str, Any]]] = {}
        self._cats_cache: Dict[int, List[str]] = {}
        self._pending_backups: Dict[str, Dict[str, Any]] = {}

    def _tr(self, key: str, **kwargs: Any) -> str:
        return self._r._tr.t(key, **kwargs)

    def _cfg_section(self, name: str) -> Dict[str, Any]:
        base = dict(DEFAULT_CONFIG.get(name, {}))
        live = (self._r._cfg or {}).get(name)
        if isinstance(live, dict):
            base = _deep_merge(base, live)
        return base

    def _save_cfg(self, updates: Dict[Tuple[str, str], Any]) -> None:
        if self._r._config_path is not None:
            update_config_values(self._r._config_path, updates)
        if isinstance(self._r._cfg, dict):
            for (sec, field), val in updates.items():
                self._r._cfg.setdefault(sec, {})[field] = val

    def _set_pending(
        self,
        chat_id: int,
        user_id: int,
        field: str,
        msg_id: int,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._r._lock:
            self._r._pending_inputs[chat_id] = {
                "user_id": user_id,
                "field": field,
                "msg_id": msg_id,
                "meta": meta or {},
                "created_at": time.monotonic(),
            }

    def get_pinned_shortcuts(self) -> List[str]:
        raw = self._cfg_section("menu").get("pinned")
        if not isinstance(raw, list):
            return []
        return [str(x) for x in raw if str(x) in PINNABLE_MAP][:_MAX_PINNED_SHORTCUTS]

    # =========================================================================
    # 1. COKLU MOTORLU TORRENT ARAMA (/search)
    # =========================================================================

    def _get_enabled_engines(self) -> List[str]:
        raw = self._cfg_section("search").get("engines")
        if isinstance(raw, list):
            valid = [str(e) for e in raw if str(e) in VALID_ENGINES]
            if valid:
                return valid
        return list(VALID_ENGINES)

    def render_search_home(self) -> Tuple[str, Dict[str, Any]]:
        enabled = self._get_enabled_engines()
        labels = ", ".join(ENGINE_LABELS.get(e, e) for e in enabled)
        text = self._tr("sr_panel_msg", engines=escape_html(labels), count=len(enabled))
        rows = [
            [{"text": f"🔎 {self._tr('btn_sr_new')}", "callback_data": "sr:go"}],
            [{"text": f"⚙️ {self._tr('btn_sr_engines')} ({len(enabled)}/{len(VALID_ENGINES)})", "callback_data": "sr:eg"}],
            [{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:c:dl"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    def _render_search_engines(self) -> Tuple[str, Dict[str, Any]]:
        enabled = set(self._get_enabled_engines())
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for idx, (code, label) in enumerate(ENGINE_CATALOG):
            on = code in enabled
            row.append({"text": f"{'✅' if on else '⬜'} {label}", "callback_data": f"sr:et:{idx}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "sr:m"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}])
        return self._tr("sr_engines_title"), {"inline_keyboard": rows}

    def run_search_bg(self, chat_id: int, msg_id: Optional[int], query: str) -> None:
        cleaned = query.strip()
        if not cleaned:
            return
        engines = self._get_enabled_engines()
        max_res = max(10, min(50, int(self._cfg_section("search").get("max_results", 25) or 25)))
        wait_txt = self._tr("sr_searching", query=escape_html(cleaned), count=len(engines))
        if msg_id is not None:
            msg_id = self._r._update_msg(chat_id, msg_id, wait_txt)
        else:
            msg_id = self._r._send_panel(chat_id, wait_txt)

        res = search_torrents(cleaned, engines=engines, qbt=self._r._qbt, max_results=max_res)
        items = res["results"]
        if not items:
            mk = {
                "inline_keyboard": [
                    [{"text": f"🔎 {self._tr('btn_sr_new')}", "callback_data": "sr:go"}, {"text": f"⚙️ {self._tr('btn_sr_engines')}", "callback_data": "sr:eg"}],
                    [{"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}],
                ]
            }
            self._r._update_msg(chat_id, msg_id, self._tr("sr_no_results", query=escape_html(cleaned)), reply_markup=mk)
            return

        sid = uuid.uuid4().hex[:6]
        with self._r._lock:
            if len(self._search_cache) >= 8:
                oldest = min(self._search_cache, key=lambda k: self._search_cache[k]["created_at"])
                del self._search_cache[oldest]
            self._search_cache[sid] = {
                "query": cleaned,
                "results": items,
                "elapsed": res["elapsed_sec"],
                "created_at": time.monotonic(),
            }
        text, mk = self._render_search_results(sid, 0)
        self._r._update_msg(chat_id, msg_id, text, reply_markup=mk)

    def _render_search_results(self, sid: str, page: int) -> Tuple[str, Dict[str, Any]]:
        with self._r._lock:
            entry = self._search_cache.get(sid)
        if not entry:
            return self._tr("sr_expired"), {"inline_keyboard": [[{"text": f"🔎 {self._tr('btn_sr_new')}", "callback_data": "sr:go"}]]}
        items = entry["results"]
        total = len(items)
        tp = max(1, math.ceil(total / _SEARCH_PER_PAGE))
        page = max(0, min(page, tp - 1))
        st = page * _SEARCH_PER_PAGE

        lines = [
            self._tr(
                "sr_results_header",
                query=escape_html(entry["query"]),
                total=total,
                elapsed=entry["elapsed"],
                page=page + 1,
                pages=tp,
            ),
            "",
        ]
        rows: List[List[Dict[str, str]]] = []
        for idx, it in enumerate(items[st : st + _SEARCH_PER_PAGE], start=st):
            sz = format_size(it["size"]) if it["size"] > 0 else "—"
            src = escape_html(it["source"])
            lines.append(
                f"<b>{idx + 1}.</b> {escape_html(truncate(it['title'], 52))}\n"
                f"   📦 {sz} | 🌱 <b>{it['seeders']}</b> • 🔻 {it['leechers']} | <i>{src}</i>"
            )
            rows.append([{"text": f"➕ {idx + 1}. {truncate(it['title'], 24)} ({sz} • S:{it['seeders']})", "callback_data": f"sr:ad:{sid}:{idx}"}])

        nav: List[Dict[str, str]] = []
        if page > 0:
            nav.append({"text": f"⬅️ {self._tr('btn_prev')}", "callback_data": f"sr:pg:{sid}:{page - 1}"})
        nav.append({"text": f"🔎 {self._tr('btn_sr_new')}", "callback_data": "sr:go"})
        if page + 1 < tp:
            nav.append({"text": f"{self._tr('btn_next')} ➡️", "callback_data": f"sr:pg:{sid}:{page + 1}"})
        rows.append(nav)
        rows.append([{"text": f"⚙️ {self._tr('btn_sr_engines')}", "callback_data": "sr:eg"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    # =========================================================================
    # 2. KATEGORI YONETICISI (/categories)
    # =========================================================================

    def render_categories_panel(self, chat_id: int) -> Tuple[str, Dict[str, Any]]:
        cats = self._r._qbt.get_categories()
        names = sorted(cats.keys())[:16]
        with self._r._lock:
            self._cats_cache[chat_id] = names

        rows: List[List[Dict[str, str]]] = [
            [{"text": f"➕ {self._tr('btn_ct_add')}", "callback_data": "ct:add"}]
        ]
        if not names:
            text = self._tr("ct_empty")
        else:
            lines = [self._tr("ct_panel_msg", count=len(cats)), ""]
            for idx, cname in enumerate(names):
                info = cats.get(cname) or {}
                sp = str(info.get("savePath") or "").strip() or "qBittorrent default"
                lines.append(f"• <b>{idx + 1}. {escape_html(cname)}</b>\n  📁 <code>{escape_html(truncate(sp, 44))}</code>")
                rows.append(
                    [
                        {"text": f"✏️ {idx + 1}. {truncate(cname, 18)}", "callback_data": f"ct:ed:{idx}"},
                        {"text": f"🗑 {self._tr('btn_delete')}", "callback_data": f"ct:dl:{idx}"},
                    ]
                )
            text = "\n".join(lines)
        rows.append(
            [
                {"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:c:dl"},
                {"text": f"🔄 {self._tr('btn_refresh')}", "callback_data": "ct:m"},
                {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"},
            ]
        )
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # 3. PEER LISTESI, IP ENGELLEME VE TORRENT YENIDEN ADLANDIRMA
    # =========================================================================

    def _render_peers(
        self, chat_id: int, torrent: Dict[str, Any], sh: str, flt: str, page: int, ppage: int
    ) -> Tuple[str, Dict[str, Any]]:
        fh = str(torrent["hash"])
        raw = self._r._qbt.get_torrent_peers(fh)
        peers_map = raw.get("peers") if isinstance(raw, dict) else {}
        plist: List[Dict[str, Any]] = []
        if isinstance(peers_map, dict):
            for addr, pinfo in peers_map.items():
                if not isinstance(pinfo, dict):
                    continue
                ip = str(pinfo.get("ip") or addr.rsplit(":", 1)[0])
                port = int(pinfo.get("port", 0) or 0)
                plist.append(
                    {
                        "addr": f"{ip}:{port}" if port else addr,
                        "client": str(pinfo.get("client") or "Unknown"),
                        "progress": float(pinfo.get("progress", 0.0) or 0.0),
                        "dl": int(pinfo.get("dl_speed", 0) or 0),
                        "ul": int(pinfo.get("up_speed", 0) or 0),
                        "country": str(pinfo.get("country_code") or "").upper(),
                    }
                )
        plist.sort(key=lambda x: (x["dl"] + x["ul"], x["progress"]), reverse=True)
        with self._r._lock:
            self._peers_cache[chat_id] = plist

        tname = escape_html(truncate(str(torrent.get("name", "Unknown")), 44))
        if not plist:
            mk = {
                "inline_keyboard": [
                    [{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": f"dt:{sh}:{flt}:{page}"}, {"text": f"🔄 {self._tr('btn_refresh')}", "callback_data": f"pr:ls:{sh}:{flt}:{page}:0"}]
                ]
            }
            return self._tr("pr_empty", name=tname), mk

        tp = max(1, math.ceil(len(plist) / _PEERS_PER_PAGE))
        ppage = max(0, min(ppage, tp - 1))
        st = ppage * _PEERS_PER_PAGE
        lines = [self._tr("pr_header", name=tname, count=len(plist), page=ppage + 1, pages=tp), ""]
        rows: List[List[Dict[str, str]]] = []
        for idx, p in enumerate(plist[st : st + _PEERS_PER_PAGE], start=st):
            cc = f"[{p['country']}] " if p["country"] else ""
            lines.append(
                f"<b>{idx + 1}.</b> {cc}<code>{escape_html(p['addr'])}</code> ({p['progress'] * 100.0:.0f}%)\n"
                f"   💻 {escape_html(truncate(p['client'], 26))} | ⬇️ {format_speed(p['dl'])} ⬆️ {format_speed(p['ul'])}"
            )
            rows.append([{"text": f"🚫 Ban {idx + 1}. {truncate(p['addr'], 22)}", "callback_data": f"pr:bn:{sh}:{flt}:{page}:{ppage}:{idx}"}])

        nav: List[Dict[str, str]] = []
        if ppage > 0:
            nav.append({"text": f"⬅️ {self._tr('btn_prev')}", "callback_data": f"pr:ls:{sh}:{flt}:{page}:{ppage - 1}"})
        nav.append({"text": f"⬅️ {self._tr('btn_back')}", "callback_data": f"dt:{sh}:{flt}:{page}"})
        if ppage + 1 < tp:
            nav.append({"text": f"{self._tr('btn_next')} ➡️", "callback_data": f"pr:ls:{sh}:{flt}:{page}:{ppage + 1}"})
        rows.append(nav)
        rows.append([{"text": f"🔄 {self._tr('btn_refresh')}", "callback_data": f"pr:ls:{sh}:{flt}:{page}:{ppage}"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    # =========================================================================
    # 4. YEDEKLEME & GERI YUKLEME (/import & Tam Bot Yedegi)
    # =========================================================================

    def render_backup_panel(self) -> Tuple[str, Dict[str, Any]]:
        text = self._tr("bk_panel_msg")
        rows = [
            [{"text": f"📋 {self._tr('btn_bk_torrents')}", "callback_data": "bk:ex"}],
            [{"text": f"🛡️ {self._tr('btn_bk_full')}", "callback_data": "bk:fb"}],
            [{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:c:mnt"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    def _send_full_backup_bg(self, chat_id: int) -> None:
        cfg_path = self._r._config_path or Path("config.json")
        st_path = cfg_path.parent / "state.json"
        fn, content = build_full_bot_backup(cfg_path, st_path, app_version=self._r._app_version)
        res = self._r._tg.send_document(
            chat_id=chat_id,
            filename=fn,
            content=content,
            caption=self._tr("bk_full_caption", size=format_size(len(content))),
        )
        if isinstance(res, dict) and res.get("message_id"):
            self._r._track_msg(chat_id, res["message_id"])

    def handle_json_backup_document(
        self, chat_id: int, user_id: int, filename: str, content: bytes
    ) -> None:
        parsed = parse_backup_document(content)
        if parsed["kind"] == "invalid":
            self._r._send_msg(chat_id, self._tr("bk_invalid", error=escape_html(parsed["error"])))
            return

        bid = uuid.uuid4().hex[:6]
        with self._r._lock:
            if len(self._pending_backups) >= 5:
                oldest = min(self._pending_backups, key=lambda k: self._pending_backups[k]["created_at"])
                del self._pending_backups[oldest]
            self._pending_backups[bid] = {
                "user_id": user_id,
                "filename": filename,
                "parsed": parsed,
                "created_at": time.monotonic(),
            }

        if parsed["kind"] == "torrents_export":
            text = self._tr(
                "bk_torrents_preview",
                filename=escape_html(filename),
                count=parsed["count"],
                date=escape_html(parsed["exported_at"]),
            )
            mk = {
                "inline_keyboard": [
                    [{"text": f"🚀 {self._tr('btn_bk_imp_start')}", "callback_data": f"bk:it:{bid}:0"}],
                    [{"text": f"⏸ {self._tr('btn_bk_imp_paused')}", "callback_data": f"bk:it:{bid}:1"}],
                    [{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": f"bk:cx:{bid}"}],
                ]
            }
            self._r._send_msg(chat_id, text, reply_markup=mk)
        else:
            text = self._tr(
                "bk_full_preview",
                filename=escape_html(filename),
                version=escape_html(parsed["app_version"]),
                date=escape_html(parsed["exported_at"]),
            )
            mk = {
                "inline_keyboard": [
                    [{"text": f"⚠️ {self._tr('btn_bk_restore_full')}", "callback_data": f"bk:ib:{bid}"}],
                    [{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": f"bk:cx:{bid}"}],
                ]
            }
            self._r._send_msg(chat_id, text, reply_markup=mk)

    def _run_torrents_import_bg(
        self, chat_id: int, msg_id: int, bid: str, start_paused: bool
    ) -> None:
        with self._r._lock:
            entry = self._pending_backups.pop(bid, None)
        if not entry:
            return
        self._r._update_msg(chat_id, msg_id, self._tr("bk_imp_running"))
        res = restore_torrents_from_backup(
            self._r._qbt,
            entry["parsed"],
            default_save_path=self._r._default_save_path,
            start_paused=start_paused,
        )
        text = self._tr(
            "bk_imp_done",
            total=res["total"],
            added=res["added"],
            skipped=res["skipped"],
            failed=res["failed"],
        )
        if res["errors"]:
            text += "\n\n<code>" + escape_html("\n".join(res["errors"])) + "</code>"
        mk = {"inline_keyboard": [[{"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:new"}]]}
        self._r._update_msg(chat_id, msg_id, text, reply_markup=mk)

    # =========================================================================
    # 5. SESSIZ SAATLER (QUIET HOURS — VARSAYILAN KAPALI)
    # =========================================================================

    def render_quiet_panel(self) -> Tuple[str, Dict[str, Any]]:
        auto = self._r._automation
        cfg = auto.get_quiet_config() if auto is not None else self._cfg_section("quiet_hours")
        is_now = auto.is_quiet_now() if auto is not None else False
        text = self._tr(
            "qh_panel_msg",
            state=self._tr("on_label" if cfg["enabled"] else "off_label"),
            start=cfg["start"],
            end=cfg["end"],
            now_status=self._tr("qh_now_active" if is_now else "qh_now_inactive"),
        )
        rows = [
            [{"text": f"{'🌙' if cfg['enabled'] else '🔔'} {self._tr('btn_qh_toggle')}: {self._tr('on_label' if cfg['enabled'] else 'off_label')}", "callback_data": "qh:tg"}],
            [
                {"text": f"🕒 {self._tr('btn_qh_start')}: {cfg['start']}", "callback_data": "qh:st"},
                {"text": f"🌅 {self._tr('btn_qh_end')}: {cfg['end']}", "callback_data": "qh:en"},
            ],
            [{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:c:mnt"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # 6. AKILLI SEED & OLU TORRENT KURALLARI (VARSAYILAN KAPALI)
    # =========================================================================

    def render_smart_rules_panel(self) -> Tuple[str, Dict[str, Any]]:
        nf = self._r._notifier
        cfg = nf.get_smart_rules_config() if nf is not None else self._cfg_section("smart_rules")
        off_lbl = self._tr("off_label")
        ratio_disp = f"{cfg['ratio_limit']:.2f}" if float(cfg["ratio_limit"] or 0.0) > 0 else off_lbl
        stall_disp = f"{cfg['stalled_days']}d" if int(cfg["stalled_days"] or 0) > 0 else off_lbl
        act_disp = self._tr("rl_act_pause" if cfg["action"] == "pause" else "rl_act_notify")

        text = self._tr(
            "rl_panel_msg",
            state=self._tr("on_label" if cfg["enabled"] else "off_label"),
            ratio=ratio_disp,
            stalled=stall_disp,
            action=act_disp,
        )
        rows = [
            [
                {"text": f"{'✅' if cfg['enabled'] else '⬜'} {self._tr('btn_rl_toggle')}", "callback_data": "rl:tg"},
                {"text": f"⚙️ {self._tr('btn_rl_action')}: {act_disp}", "callback_data": "rl:ac"},
            ],
            [
                {"text": f"📊 {self._tr('btn_rl_ratio')}: {ratio_disp}", "callback_data": "rl:rt"},
                {"text": f"⏳ {self._tr('btn_rl_stalled')}: {stall_disp}", "callback_data": "rl:sd"},
            ],
            [{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:c:dl"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # 7. OTOMATIK ZAMANLI GOREVLER (opkg / SMART / WAN IP — VARSAYILAN KAPALI)
    # =========================================================================

    def render_auto_tasks_panel(self) -> Tuple[str, Dict[str, Any]]:
        auto = self._r._automation
        cfg = auto.get_auto_tasks_config() if auto is not None else self._cfg_section("auto_tasks")
        on_l, off_l = self._tr("on_label"), self._tr("off_label")
        ofreq = self._tr("digest_freq_daily" if cfg["opkg_frequency"] == "daily" else "digest_freq_weekly")
        oday = self._tr(_WEEKDAY_KEYS[int(cfg["opkg_weekday"]) % 7])
        last_ip = str(self._r._state.get("last_wan_ip") or "—") if self._r._state else "—"

        text = self._tr(
            "at_panel_msg",
            opkg_state=on_l if cfg["opkg_enabled"] else off_l,
            opkg_sched=f"{ofreq} ({oday[:3]} {cfg['opkg_time']})" if cfg["opkg_frequency"] == "weekly" else f"{ofreq} ({cfg['opkg_time']})",
            smart_state=on_l if cfg["smart_enabled"] else off_l,
            smart_sched=f"#{cfg['smart_day_of_month']} • {cfg['smart_time']}",
            wan_state=on_l if cfg["wan_ip_enabled"] else off_l,
            wan_int=f"{cfg['wan_ip_interval_min']}m",
            wan_ip=escape_html(last_ip),
        )
        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"{'✅' if cfg['opkg_enabled'] else '⬜'} {self._tr('btn_at_opkg')}", "callback_data": "at:ot"},
                {"text": f"🔁 {ofreq}", "callback_data": "at:of"},
                {"text": f"🕒 {cfg['opkg_time']}", "callback_data": "at:om"},
            ],
        ]
        if cfg["opkg_frequency"] == "weekly":
            cur_wd = int(cfg["opkg_weekday"]) % 7
            rows.append(
                [{"text": f"{'•' if i == cur_wd else ''}{self._tr(_WEEKDAY_KEYS[i])[:3]}", "callback_data": f"at:ow:{i}"} for i in range(4)]
                + [{"text": f"{'•' if i == cur_wd else ''}{self._tr(_WEEKDAY_KEYS[i])[:3]}", "callback_data": f"at:ow:{i}"} for i in range(4, 7)]
            )
        rows.extend(
            [
                [
                    {"text": f"{'✅' if cfg['smart_enabled'] else '⬜'} {self._tr('btn_at_smart')}", "callback_data": "at:st"},
                    {"text": f"📅 #{cfg['smart_day_of_month']}", "callback_data": "at:sd"},
                    {"text": f"🕒 {cfg['smart_time']}", "callback_data": "at:sm"},
                ],
                [
                    {"text": f"{'✅' if cfg['wan_ip_enabled'] else '⬜'} {self._tr('btn_at_wan')}", "callback_data": "at:wt"},
                    {"text": f"⏱ {cfg['wan_ip_interval_min']}m", "callback_data": "at:wi"},
                    {"text": f"🌐 {self._tr('btn_at_wan_now')}", "callback_data": "at:wn"},
                ],
                [{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:c:sys"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}],
            ]
        )
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # 8. COKLU SUNUCU PROFILLERI (/profiles)
    # =========================================================================

    def _get_profiles(self) -> Tuple[str, List[Dict[str, Any]]]:
        sc = self._cfg_section("servers")
        active = str(sc.get("active") or "default").strip()
        raw_list = sc.get("profiles")
        profiles: List[Dict[str, Any]] = [p for p in raw_list if isinstance(p, dict) and p.get("name") and p.get("url")] if isinstance(raw_list, list) else []
        if not profiles:
            info = self._r._qbt.get_connection_info()
            profiles = [
                {
                    "name": "default",
                    "url": info["url"],
                    "username": info["username"],
                    "password": str((self._r._cfg.get("qbittorrent") or {}).get("password", "")),
                    "save_path": self._r._default_save_path,
                    "verify_ssl": bool(info.get("verify_ssl", False)),
                }
            ]
        return active, profiles

    def render_profiles_panel(self) -> Tuple[str, Dict[str, Any]]:
        active, profiles = self._get_profiles()
        info = self._r._qbt.get_connection_info()
        lines = [self._tr("pf_panel_msg", active=escape_html(active), url=escape_html(info["url"])), ""]
        rows: List[List[Dict[str, str]]] = []
        for idx, p in enumerate(profiles[:10]):
            is_cur = p["name"] == active and p["url"].rstrip("/") == info["url"].rstrip("/")
            ic = "🟢" if is_cur else "⚪"
            lines.append(f"{ic} <b>{idx + 1}. {escape_html(p['name'])}</b> — <code>{escape_html(p['url'])}</code>")
            btn_row = [{"text": f"{ic} {truncate(p['name'], 18)}", "callback_data": f"pf:sw:{idx}"}]
            if len(profiles) > 1 and not is_cur:
                btn_row.append({"text": f"🗑 {self._tr('btn_delete')}", "callback_data": f"pf:dl:{idx}"})
            rows.append(btn_row)
        rows.append([{"text": f"➕ {self._tr('btn_pf_add')}", "callback_data": "pf:add"}])
        rows.append([{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:c:sec"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    # =========================================================================
    # 9. OZELLESTIRILEBILIR /menu KISAYOLLARI
    # =========================================================================

    def render_menu_pins_panel(self) -> Tuple[str, Dict[str, Any]]:
        pinned = self.get_pinned_shortcuts()
        pset = set(pinned)
        text = self._tr("mp_panel_msg", count=len(pinned), max_count=_MAX_PINNED_SHORTCUTS)
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for code, emoji, lkey, _cb in PINNABLE_SHORTCUTS:
            on = code in pset
            row.append({"text": f"{'✅' if on else '⬜'} {emoji} {self._tr(lkey)}", "callback_data": f"mp:tg:{code}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"♻️ {self._tr('btn_mp_reset')}", "callback_data": "mp:rs"}])
        rows.append([{"text": f"⬅️ {self._tr('btn_back')}", "callback_data": "cf:m"}, {"text": f"🏠 {self._tr('btn_menu')}", "callback_data": "mn:home"}])
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # 10. CALLBACK & METIN GIRDISI YONLENDIRICI
    # =========================================================================

    def handle_callback(
        self,
        kind: str,
        cb_id: str,
        chat_id: int,
        msg_id: int,
        user_id: int,
        parts: List[str],
        is_admin: bool,
    ) -> bool:
        if kind not in ("sr", "ct", "pr", "bk", "qh", "rl", "at", "pf", "mp"):
            return False
        if not is_admin:
            self._r._tg.answer_callback_query(cb_id, text=self._tr("admin_only"), show_alert=True)
            return True

        # ---- ARAMA ----
        if kind == "sr" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                t, mk = self.render_search_home()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "go":
                self._set_pending(chat_id, user_id, "v26:sr_query", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": "sr:m"}]]}
                self._r._update_msg(chat_id, msg_id, self._tr("sr_prompt_query"), reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "eg":
                t, mk = self._render_search_engines()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "et" and len(parts) >= 3 and parts[2].isdigit():
                idx = int(parts[2])
                if 0 <= idx < len(ENGINE_CATALOG):
                    code = ENGINE_CATALOG[idx][0]
                    cur = list(self._get_enabled_engines())
                    if code in cur:
                        if len(cur) > 1:
                            cur.remove(code)
                    else:
                        cur.append(code)
                    self._save_cfg({("search", "engines"): cur})
                t, mk = self._render_search_engines()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
            elif sub == "pg" and len(parts) >= 4:
                t, mk = self._render_search_results(parts[2], int(parts[3]) if parts[3].isdigit() else 0)
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "ad" and len(parts) >= 4 and parts[3].isdigit():
                sid, idx = parts[2], int(parts[3])
                with self._r._lock:
                    entry = self._search_cache.get(sid)
                if not entry or not (0 <= idx < len(entry["results"])):
                    self._r._tg.answer_callback_query(cb_id, text=self._tr("sr_expired"), show_alert=True)
                    return True
                chosen = entry["results"][idx]
                self._r._tg.answer_callback_query(cb_id)
                self._r._open_preadd_for_links(chat_id, user_id, [chosen["magnet"]])
            return True

        # ---- KATEGORILER ----
        if kind == "ct" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                t, mk = self.render_categories_panel(chat_id)
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "add":
                self._set_pending(chat_id, user_id, "v26:ct_add", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": "ct:m"}]]}
                self._r._update_msg(chat_id, msg_id, self._tr("ct_prompt_add"), reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub in ("ed", "dl") and len(parts) >= 3 and parts[2].isdigit():
                idx = int(parts[2])
                with self._r._lock:
                    names = list(self._cats_cache.get(chat_id, []))
                if not (0 <= idx < len(names)):
                    self._r._tg.answer_callback_query(cb_id)
                    return True
                cname = names[idx]
                if sub == "dl":
                    self._r._qbt.remove_categories([cname])
                    t, mk = self.render_categories_panel(chat_id)
                    self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                    self._r._tg.answer_callback_query(cb_id, text=self._tr("ct_deleted", name=cname))
                else:
                    self._set_pending(chat_id, user_id, "v26:ct_edit", msg_id, {"name": cname})
                    mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": "ct:m"}]]}
                    self._r._update_msg(chat_id, msg_id, self._tr("ct_prompt_edit", name=escape_html(cname)), reply_markup=mk)
                    self._r._tg.answer_callback_query(cb_id)
            return True

        # ---- PEER LISTESI, IP BAN & YENIDEN ADLANDIRMA ----
        if kind == "pr" and len(parts) >= 5:
            sub, sh, flt = parts[1], parts[2], parts[3]
            page = int(parts[4]) if parts[4].isdigit() else 0
            torrent = self._r._find_by_short_hash(sh)
            if not torrent:
                self._r._tg.answer_callback_query(cb_id, text=self._tr("torrent_not_found"), show_alert=True)
                return True
            if sub == "ls":
                ppage = int(parts[5]) if len(parts) >= 6 and parts[5].isdigit() else 0
                t, mk = self._render_peers(chat_id, torrent, sh, flt, page, ppage)
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "bn" and len(parts) >= 7:
                ppage = int(parts[5]) if parts[5].isdigit() else 0
                pidx = int(parts[6]) if parts[6].isdigit() else -1
                with self._r._lock:
                    plist = list(self._peers_cache.get(chat_id, []))
                if 0 <= pidx < len(plist):
                    addr = plist[pidx]["addr"]
                    self._r._qbt.ban_peers([addr])
                    time.sleep(0.3)
                    t, mk = self._render_peers(chat_id, torrent, sh, flt, page, ppage)
                    self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                    self._r._tg.answer_callback_query(cb_id, text=self._tr("pr_banned", peer=addr))
                else:
                    self._r._tg.answer_callback_query(cb_id)
            elif sub == "rn":
                self._set_pending(chat_id, user_id, "v26:rn", msg_id, {"sh": sh, "flt": flt, "page": page})
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": f"tm:m:{sh}:{flt}:{page}"}]]}
                self._r._update_msg(chat_id, msg_id, self._tr("rn_prompt", current=escape_html(str(torrent.get("name", "")))), reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            return True

        # ---- YEDEKLEME & GERI YUKLEME ----
        if kind == "bk" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                t, mk = self.render_backup_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "ex":
                self._r._tg.answer_callback_query(cb_id, text=self._tr("export_preparing"))
                self._r._run_bg(self._r._send_export_backup, chat_id)
            elif sub == "fb":
                self._r._tg.answer_callback_query(cb_id, text=self._tr("export_preparing"))
                self._r._run_bg(self._send_full_backup_bg, chat_id)
            elif sub == "cx" and len(parts) >= 3:
                with self._r._lock:
                    self._pending_backups.pop(parts[2], None)
                self._r._update_msg(chat_id, msg_id, self._tr("bk_cancelled"))
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "it" and len(parts) >= 4:
                bid, paused = parts[2], (parts[3] == "1")
                with self._r._lock:
                    exists = bid in self._pending_backups
                if not exists:
                    self._r._tg.answer_callback_query(cb_id, text=self._tr("bk_expired"), show_alert=True)
                    return True
                self._r._tg.answer_callback_query(cb_id, text=self._tr("bk_imp_running"))
                self._r._run_bg(self._run_torrents_import_bg, chat_id, msg_id, bid, paused)
            elif sub == "ib" and len(parts) >= 3:
                bid = parts[2]
                with self._r._lock:
                    entry = self._pending_backups.pop(bid, None)
                if not entry:
                    self._r._tg.answer_callback_query(cb_id, text=self._tr("bk_expired"), show_alert=True)
                    return True
                cfg_p = self._r._config_path or Path("config.json")
                res = restore_full_bot_backup(entry["parsed"], cfg_p, cfg_p.parent / "state.json")
                if res["ok"]:
                    self._r._update_msg(chat_id, msg_id, self._tr("bk_full_done"))
                    self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
                else:
                    self._r._tg.answer_callback_query(cb_id, text=res["error"][:180], show_alert=True)
            return True

        # ---- SESSIZ SAATLER ----
        if kind == "qh" and len(parts) >= 2:
            sub = parts[1]
            auto = self._r._automation
            if sub == "m":
                t, mk = self.render_quiet_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "tg":
                cur = auto.get_quiet_config() if auto is not None else self._cfg_section("quiet_hours")
                nv = not bool(cur["enabled"])
                if auto is not None:
                    auto.update_quiet_config(enabled=nv)
                self._save_cfg({("quiet_hours", "enabled"): nv})
                t, mk = self.render_quiet_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
            elif sub in ("st", "en"):
                field = "start" if sub == "st" else "end"
                self._set_pending(chat_id, user_id, f"v26:qh:{field}", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": "qh:m"}]]}
                self._r._update_msg(chat_id, msg_id, self._tr("qh_prompt_time", field=field), reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            return True

        # ---- AKILLI SEED / OLU TORRENT KURALLARI ----
        if kind == "rl" and len(parts) >= 2:
            sub = parts[1]
            nf = self._r._notifier
            cur = nf.get_smart_rules_config() if nf is not None else self._cfg_section("smart_rules")
            if sub == "m":
                t, mk = self.render_smart_rules_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "tg":
                nv = not bool(cur["enabled"])
                if nf is not None:
                    nf.update_smart_rules_config(enabled=nv)
                self._save_cfg({("smart_rules", "enabled"): nv})
                t, mk = self.render_smart_rules_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
            elif sub == "ac":
                na = "pause" if cur["action"] == "notify" else "notify"
                if nf is not None:
                    nf.update_smart_rules_config(action=na)
                self._save_cfg({("smart_rules", "action"): na})
                t, mk = self.render_smart_rules_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
            elif sub in ("rt", "sd"):
                f = "ratio_limit" if sub == "rt" else "stalled_days"
                pk = "rl_prompt_ratio" if sub == "rt" else "rl_prompt_stalled"
                self._set_pending(chat_id, user_id, f"v26:rl:{f}", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": "rl:m"}]]}
                self._r._update_msg(chat_id, msg_id, self._tr(pk), reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            return True

        # ---- OTOMATIK GOREVLER ----
        if kind == "at" and len(parts) >= 2:
            sub = parts[1]
            auto = self._r._automation
            cur = auto.get_auto_tasks_config() if auto is not None else self._cfg_section("auto_tasks")
            if sub == "m":
                t, mk = self.render_auto_tasks_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub in ("ot", "st", "wt"):
                fmap = {"ot": "opkg_enabled", "st": "smart_enabled", "wt": "wan_ip_enabled"}
                f = fmap[sub]
                nv = not bool(cur[f])
                if auto is not None:
                    auto.update_auto_tasks_config(**{f: nv})
                self._save_cfg({("auto_tasks", f): nv})
                t, mk = self.render_auto_tasks_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
            elif sub == "of":
                nf = "daily" if cur["opkg_frequency"] == "weekly" else "weekly"
                if auto is not None:
                    auto.update_auto_tasks_config(opkg_frequency=nf)
                self._save_cfg({("auto_tasks", "opkg_frequency"): nf})
                t, mk = self.render_auto_tasks_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
            elif sub == "ow" and len(parts) >= 3 and parts[2].isdigit():
                wd = int(parts[2]) % 7
                if auto is not None:
                    auto.update_auto_tasks_config(opkg_weekday=wd)
                self._save_cfg({("auto_tasks", "opkg_weekday"): wd})
                t, mk = self.render_auto_tasks_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("settings_saved"))
            elif sub in ("om", "sm", "sd", "wi"):
                fmap = {"om": ("opkg_time", "at_prompt_time"), "sm": ("smart_time", "at_prompt_time"), "sd": ("smart_day_of_month", "at_prompt_day"), "wi": ("wan_ip_interval_min", "at_prompt_int")}
                f, pk = fmap[sub]
                self._set_pending(chat_id, user_id, f"v26:at:{f}", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": "at:m"}]]}
                self._r._update_msg(chat_id, msg_id, self._tr(pk), reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "wn":
                ip, prov = get_public_ip(timeout=6)
                if ip:
                    if self._r._state is not None:
                        self._r._state.set("last_wan_ip", ip)
                    toast = self._tr("at_wan_now_ok", ip=ip)
                else:
                    toast = self._tr("at_wan_now_fail", error=prov)
                t, mk = self.render_auto_tasks_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=toast[:180], show_alert=not bool(ip))
            return True

        # ---- COKLU SUNUCU PROFILLERI ----
        if kind == "pf" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                t, mk = self.render_profiles_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "add":
                self._set_pending(chat_id, user_id, "v26:pf_add", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr('btn_cancel')}", "callback_data": "pf:m"}]]}
                self._r._update_msg(chat_id, msg_id, self._tr("pf_prompt_add"), reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub in ("sw", "dl") and len(parts) >= 3 and parts[2].isdigit():
                idx = int(parts[2])
                active, profiles = self._get_profiles()
                if not (0 <= idx < len(profiles)):
                    self._r._tg.answer_callback_query(cb_id)
                    return True
                target = profiles[idx]
                if sub == "dl":
                    if len(profiles) > 1 and target["name"] != active:
                        profiles.pop(idx)
                        self._save_cfg({("servers", "profiles"): profiles})
                    t, mk = self.render_profiles_panel()
                    self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                    self._r._tg.answer_callback_query(cb_id, text=self._tr("pf_deleted", name=target["name"]))
                else:
                    try:
                        ver = self._r._qbt.test_and_update_credentials(
                            base_url=target["url"],
                            username=target.get("username", "admin"),
                            password=target.get("password", ""),
                            verify_ssl=bool(target.get("verify_ssl", False)),
                        )
                        sp = str(target.get("save_path") or "").strip()
                        self._r._default_save_path = sp
                        if self._r._automation is not None:
                            self._r._automation.set_default_save_path(sp)
                        self._save_cfg(
                            {
                                ("servers", "active"): target["name"],
                                ("servers", "profiles"): profiles,
                                ("qbittorrent", "url"): target["url"],
                                ("qbittorrent", "username"): target.get("username", "admin"),
                                ("qbittorrent", "password"): target.get("password", ""),
                                ("qbittorrent", "default_save_path"): sp,
                            }
                        )
                        t, mk = self.render_profiles_panel()
                        self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                        self._r._tg.answer_callback_query(cb_id, text=self._tr("pf_switched", name=target["name"], ver=ver))
                    except (QBittorrentAuthError, QBittorrentError, ConfigError) as exc:
                        self._r._tg.answer_callback_query(cb_id, text=self._tr("pf_switch_fail", error=str(exc)[:140]), show_alert=True)
            return True

        # ---- MENU KISAYOLLARI ----
        if kind == "mp" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                t, mk = self.render_menu_pins_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id)
            elif sub == "rs":
                self._save_cfg({("menu", "pinned"): []})
                t, mk = self.render_menu_pins_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("mp_updated"))
            elif sub == "tg" and len(parts) >= 3:
                code = parts[2]
                cur = list(self.get_pinned_shortcuts())
                if code in cur:
                    cur.remove(code)
                elif code in PINNABLE_MAP:
                    if len(cur) >= _MAX_PINNED_SHORTCUTS:
                        self._r._tg.answer_callback_query(cb_id, text=self._tr("mp_max_warn", max_count=_MAX_PINNED_SHORTCUTS), show_alert=True)
                        return True
                    cur.append(code)
                self._save_cfg({("menu", "pinned"): cur})
                t, mk = self.render_menu_pins_panel()
                self._r._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._r._tg.answer_callback_query(cb_id, text=self._tr("mp_updated"))
            return True

        return False

    def consume_input(
        self,
        chat_id: int,
        field: str,
        panel_msg_id: int,
        val: str,
        meta: Dict[str, Any],
    ) -> bool:
        if not field.startswith("v26:"):
            return False
        cancelled = val.lower() in ("/cancel", "/iptal")
        try:
            if field == "v26:sr_query":
                if cancelled:
                    t, mk = self.render_search_home()
                    self._r._update_msg(chat_id, panel_msg_id, t, reply_markup=mk)
                else:
                    self._r._run_bg(self.run_search_bg, chat_id, panel_msg_id, val)
                return True

            if field == "v26:ct_add":
                banner = ""
                if not cancelled:
                    pts = [p.strip() for p in val.split("|", 1)]
                    cname = pts[0]
                    spath = pts[1] if len(pts) > 1 else ""
                    if not cname:
                        raise ValueError("Category name required")
                    self._r._qbt.create_category(cname, spath)
                    banner = self._tr("ct_added", name=escape_html(cname)) + "\n\n"
                t, mk = self.render_categories_panel(chat_id)
                self._r._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
                return True

            if field == "v26:ct_edit":
                banner = ""
                if not cancelled:
                    cname = str(meta.get("name") or "")
                    spath = "" if val in ("-", "none", "default") else val
                    self._r._qbt.edit_category(cname, spath)
                    banner = self._tr("ct_edited", name=escape_html(cname)) + "\n\n"
                t, mk = self.render_categories_panel(chat_id)
                self._r._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
                return True

            if field == "v26:rn":
                sh, flt, page = meta["sh"], meta["flt"], int(meta["page"])
                torrent = self._r._find_by_short_hash(sh)
                if not torrent:
                    return True
                banner = ""
                if not cancelled:
                    self._r._qbt.rename_torrent(str(torrent["hash"]), val)
                    time.sleep(0.3)
                    torrent = self._r._find_by_short_hash(sh) or torrent
                    banner = self._tr("rn_done") + "\n\n"
                t, mk = self._r._v25.render_torrent_manage(torrent, sh, flt, page)
                self._r._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
                return True

            if field.startswith("v26:qh:"):
                subf = field.split(":", 2)[2]
                banner = ""
                if not cancelled:
                    m = _HHMM_RE.match(val)
                    if not m:
                        raise ValueError("Format: HH:MM (e.g. 00:00)")
                    hhmm = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                    if self._r._automation is not None:
                        self._r._automation.update_quiet_config(**{subf: hhmm})
                    self._save_cfg({("quiet_hours", subf): hhmm})
                    banner = self._tr("settings_saved") + "\n\n"
                t, mk = self.render_quiet_panel()
                self._r._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
                return True

            if field.startswith("v26:rl:"):
                subf = field.split(":", 2)[2]
                banner = ""
                if not cancelled:
                    if subf == "ratio_limit":
                        num: Any = max(0.0, round(float(val.replace(",", ".")), 2))
                    else:
                        num = max(0, int(val))
                    if self._r._notifier is not None:
                        self._r._notifier.update_smart_rules_config(**{subf: num})
                    self._save_cfg({("smart_rules", subf): num})
                    banner = self._tr("settings_saved") + "\n\n"
                t, mk = self.render_smart_rules_panel()
                self._r._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
                return True

            if field.startswith("v26:at:"):
                subf = field.split(":", 2)[2]
                banner = ""
                if not cancelled:
                    if subf in ("opkg_time", "smart_time"):
                        m = _HHMM_RE.match(val)
                        if not m:
                            raise ValueError("Format: HH:MM (e.g. 04:00)")
                        parsed: Any = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                    elif subf == "smart_day_of_month":
                        d = int(val)
                        if not (1 <= d <= 28):
                            raise ValueError("1 - 28")
                        parsed = d
                    else:
                        iv = int(val)
                        if not (5 <= iv <= 1440):
                            raise ValueError("5 - 1440")
                        parsed = iv
                    if self._r._automation is not None:
                        self._r._automation.update_auto_tasks_config(**{subf: parsed})
                    self._save_cfg({("auto_tasks", subf): parsed})
                    banner = self._tr("settings_saved") + "\n\n"
                t, mk = self.render_auto_tasks_panel()
                self._r._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
                return True

            if field == "v26:pf_add":
                banner = ""
                if not cancelled:
                    pts = [p.strip() for p in val.split("|")]
                    if len(pts) < 4 or not pts[0] or not pts[1].startswith(("http://", "https://")):
                        raise ValueError("Format: Name | http://ip:port | user | pass [| save_path]")
                    pname, purl, puser, ppass = pts[0], pts[1].rstrip("/"), pts[2], pts[3]
                    psave = pts[4] if len(pts) >= 5 else ""
                    if ppass and ppass not in self._r._secrets:
                        self._r._secrets.append(ppass)
                    _act, profiles = self._get_profiles()
                    profiles = [p for p in profiles if p["name"] != pname]
                    profiles.append(
                        {
                            "name": pname,
                            "url": purl,
                            "username": puser,
                            "password": ppass,
                            "save_path": psave,
                            "verify_ssl": False,
                        }
                    )
                    self._save_cfg({("servers", "profiles"): profiles})
                    banner = self._tr("pf_added", name=escape_html(pname)) + "\n\n"
                t, mk = self.render_profiles_panel()
                self._r._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
                return True

        except (QBittorrentError, ConfigError, ValueError) as exc:
            self._r._send_msg(chat_id, self._tr("settings_save_fail", error=escape_html(str(exc)[:180])))
        return True