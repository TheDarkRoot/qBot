from __future__ import annotations

import re
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from api.qbittorrent import QBittorrentError
from core.automation import fetch_public_trackers, read_live_memory_stats
from core.config import ConfigError, DEFAULT_CONFIG, _deep_merge, update_config_values
from core.formatters import (
    fmt_hours,
    fmt_num,
    fmt_pct_sign,
    format_duration,
    format_limit,
    safe_category,
    truncate,
)
from core.rss_match import collect_article_titles, preview_rule
from monitor.entware_ops import (
    check_opkg_updates,
    control_entware_service,
    get_smart_test_snapshot,
    list_entware_services,
    run_opkg_upgrade,
    standby_disk,
    start_smart_short_test,
)
from handlers.router_parts.base import RouterContext
from telegram.client import escape_html

_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_WEEKDAY_KEYS = ("wd_mon", "wd_tue", "wd_wed", "wd_thu", "wd_fri", "wd_sat", "wd_sun")


def _fmt_elapsed(seconds: int) -> str:
    return format_duration(seconds, 2, empty="")


def _fmt_limit_kb(kb: int, unlim: str) -> str:
    val = max(0, int(kb or 0))
    if val == 0:
        return unlim
    return format_limit(val * 1024, unlim)


def _parse_speed_to_kb(raw: str) -> int:
    """Accept MB/s (e.g. '3.5' or '3.5m') or KB/s (e.g. '512k'), 0 = unlimited."""
    s = raw.strip().lower().replace(",", ".")
    if s in ("0", "0k", "0m", "unlimited", "off"):
        return 0
    if s.endswith("k") or s.endswith("kb"):
        num = float(re.sub(r"[^0-9.]", "", s))
        if num < 0:
            raise ValueError("Must be >= 0")
        return int(round(num))
    if s.endswith("m") or s.endswith("mb"):
        num = float(re.sub(r"[^0-9.]", "", s))
        if num < 0:
            raise ValueError("Must be >= 0")
        return int(round(num * 1024))
    num = float(s)
    if num < 0:
        raise ValueError("Must be >= 0")
    # 100 ve uzeri tam sayilar KB/s, kucuk degerler MB/s olarak yorumlanir
    return int(round(num)) if num >= 100 else int(round(num * 1024))


class OpsPanelsMixin(RouterContext):
    """Yonetim panelleri: torrent yonetimi, RSS, servisler, opkg, SMART, OOM, ozet, zamanlayici, izleme, kullanicilar."""

    def _init_ops_state(self) -> None:
        self._services_cache: Dict[int, List[Dict[str, str]]] = {}
        self._opkg_cache: Dict[int, List[Dict[str, str]]] = {}
        self._rss_feeds_cache: Dict[int, List[str]] = {}
        self._rss_rules_cache: Dict[int, List[str]] = {}
        self._rss_pending: Dict[str, Dict[str, Any]] = {}
        self._tm_cats_cache: Dict[int, List[str]] = {}
        self._tm_tags_cache: Dict[int, List[str]] = {}
        self._smart_devs_cache: Dict[int, List[str]] = {}
        self._smart_running: Dict[str, float] = {}

    # ---- Yardimcilar ----

    def _cfg_section(self, name: str) -> Dict[str, Any]:
        base = dict(DEFAULT_CONFIG.get(name, {}))
        live = (self._cfg or {}).get(name)
        if isinstance(live, dict):
            base = _deep_merge(base, live)
        return base

    def _save_cfg(self, updates: Dict[Tuple[str, str], Any]) -> None:
        if self._config_path is not None:
            update_config_values(self._config_path, updates)
        if isinstance(self._cfg, dict):
            for (sec, field), val in updates.items():
                self._cfg.setdefault(sec, {})[field] = val

    def _set_pending(
        self,
        chat_id: int,
        user_id: int,
        field: str,
        msg_id: int,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._pending_inputs[chat_id] = {
                "user_id": user_id,
                "field": field,
                "msg_id": msg_id,
                "meta": meta or {},
                "created_at": time.monotonic(),
            }

    def set_smart_devices_cache(self, chat_id: int, devices: List[str]) -> None:
        with self._lock:
            self._smart_devs_cache[chat_id] = list(devices)

    # =========================================================================
    # 1. TORRENT YONETIM PANELI (Auto-Pause, Konum, Kategori, Etiket, Kuyruk, Tracker)
    # =========================================================================

    def render_torrent_manage(
        self, torrent: Dict[str, Any], short_hash: str, flt: str, page: int
    ) -> Tuple[str, Dict[str, Any]]:
        full_hash = str(torrent.get("hash", ""))
        name = escape_html(truncate(str(torrent.get("name", "Unknown")), 50))
        cat = safe_category(torrent.get("category"))
        tags_raw = str(torrent.get("tags", "")).strip()
        tags_disp = escape_html(tags_raw) if tags_raw else "—"
        save_path = escape_html(str(torrent.get("save_path", "")))
        prio = int(torrent.get("priority", 0) or 0)
        prio_disp = str(prio) if prio > 0 else "—"

        ap_on = (
            self._notifier.is_auto_pause_enabled(full_hash)
            if self._notifier is not None
            else False
        )
        ap_lbl = self._tr.t("on_label" if ap_on else "off_label")

        text = self._tr.t(
            "tm_panel_msg",
            name=name,
            category=cat,
            tags=tags_disp,
            save_path=save_path,
            priority=prio_disp,
            autopause=ap_lbl,
        )
        rows: List[List[Dict[str, str]]] = [
            [
                {
                    "text": f"{'✅' if ap_on else '⬜'} {self._tr.t('btn_tm_autopause')}: {ap_lbl}",
                    "callback_data": f"tm:ap:{short_hash}:{flt}:{page}",
                }
            ],
            [
                {"text": f"🏷 {self._tr.t('btn_category')}", "callback_data": f"tm:cm:{short_hash}:{flt}:{page}"},
                {"text": f"🔖 {self._tr.t('btn_tm_tags')}", "callback_data": f"tm:tg:{short_hash}:{flt}:{page}"},
            ],
            [
                {"text": f"📂 {self._tr.t('btn_tm_move')}", "callback_data": f"tm:mv:{short_hash}:{flt}:{page}"},
                {"text": f"➕ {self._tr.t('btn_tm_inject_trk')}", "callback_data": f"tm:tk:{short_hash}:{flt}:{page}"},
            ],
            [
                {"text": f"✏️ {self._tr.t('btn_tm_rename')}", "callback_data": f"pr:rn:{short_hash}:{flt}:{page}"},
                {"text": f"👥 {self._tr.t('btn_peers')}", "callback_data": f"pr:ls:{short_hash}:{flt}:{page}:0"},
            ],
            [
                {"text": f"⏫ {self._tr.t('btn_q_top')}", "callback_data": f"tm:qt:{short_hash}:{flt}:{page}"},
                {"text": "🔼", "callback_data": f"tm:qu:{short_hash}:{flt}:{page}"},
                {"text": "🔽", "callback_data": f"tm:qd:{short_hash}:{flt}:{page}"},
                {"text": f"⏬ {self._tr.t('btn_q_bottom')}", "callback_data": f"tm:qb:{short_hash}:{flt}:{page}"},
            ],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"},
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _render_tm_categories(
        self, chat_id: int, torrent: Dict[str, Any], short_hash: str, flt: str, page: int
    ) -> Tuple[str, Dict[str, Any]]:
        cats = sorted(self._qbt.get_categories().keys())[:20]
        cur_cat = str(torrent.get("category", "")).strip()
        with self._lock:
            self._tm_cats_cache[chat_id] = cats

        rows: List[List[Dict[str, str]]] = [
            [
                {
                    "text": f"{'• ' if not cur_cat else ''}{self._tr.t('cat_none')}",
                    "callback_data": f"tm:cs:-1:{short_hash}:{flt}:{page}",
                }
            ]
        ]
        row: List[Dict[str, str]] = []
        for idx, cname in enumerate(cats):
            row.append(
                {
                    "text": f"{'• ' if cur_cat == cname else ''}{truncate(cname, 20)}",
                    "callback_data": f"tm:cs:{idx}:{short_hash}:{flt}:{page}",
                }
            )
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append(
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"}]
        )
        text = self._tr.t(
            "tm_cat_title",
            name=escape_html(truncate(str(torrent.get("name", "")), 46)),
            current=safe_category(cur_cat),
        )
        return text, {"inline_keyboard": rows}

    def _render_tm_tags(
        self, chat_id: int, torrent: Dict[str, Any], short_hash: str, flt: str, page: int
    ) -> Tuple[str, Dict[str, Any]]:
        all_tags = sorted(set(self._qbt.get_tags()))[:18]
        cur_tags = {
            t.strip() for t in str(torrent.get("tags", "")).split(",") if t.strip()
        }
        merged = sorted(set(all_tags) | cur_tags)[:18]
        with self._lock:
            self._tm_tags_cache[chat_id] = merged

        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for idx, tname in enumerate(merged):
            active = tname in cur_tags
            row.append(
                {
                    "text": f"{'✅' if active else '⬜'} {truncate(tname, 18)}",
                    "callback_data": f"tm:tt:{idx}:{short_hash}:{flt}:{page}",
                }
            )
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append(
            [{"text": f"➕ {self._tr.t('btn_tm_add_tag')}", "callback_data": f"tm:ta:{short_hash}:{flt}:{page}"}]
        )
        rows.append(
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"}]
        )
        text = self._tr.t(
            "tm_tags_title",
            name=escape_html(truncate(str(torrent.get("name", "")), 46)),
            tags=escape_html(", ".join(sorted(cur_tags))) if cur_tags else "—",
        )
        return text, {"inline_keyboard": rows}

    def _inject_trackers_bg(
        self, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            return
        full_hash = str(torrent["hash"])
        existing = {
            str(t.get("url", "")).strip()
            for t in self._qbt.get_torrent_trackers(full_hash)
        }
        trk_url = str(self._cfg_section("bot").get("tracker_list_url") or "")
        candidates, used_fb = fetch_public_trackers(trk_url, max_count=25)
        new_urls = [u for u in candidates if u not in existing]
        if new_urls:
            self._qbt.add_trackers(full_hash, new_urls)
            self._qbt.reannounce_torrents(full_hash)
            banner = self._tr.t(
                "tm_trackers_added",
                count=len(new_urls),
                source="fallback" if used_fb else "online",
            )
        else:
            banner = self._tr.t("tm_trackers_none")
        text, markup = self.render_torrent_manage(torrent, short_hash, flt, page)
        self._update_msg(chat_id, msg_id, f"{banner}\n\n{text}", reply_markup=markup)

    def _handle_tm_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: List[str]
    ) -> None:
        sub = parts[1]
        if sub in ("cs", "tt") and len(parts) >= 6:
            idx_raw, sh, flt = parts[2], parts[3], parts[4]
            page = int(parts[5]) if parts[5].isdigit() else 0
            torrent = self._find_by_short_hash(sh)
            if not torrent:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
                return
            fh = str(torrent["hash"])
            if sub == "cs":
                with self._lock:
                    cats = list(self._tm_cats_cache.get(chat_id, []))
                new_cat = "" if idx_raw == "-1" else (
                    cats[int(idx_raw)] if idx_raw.isdigit() and int(idx_raw) < len(cats) else ""
                )
                self._qbt.set_category(fh, new_cat)
                time.sleep(0.25)
                updated = self._find_by_short_hash(sh) or torrent
                text, markup = self.render_torrent_manage(updated, sh, flt, page)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("tm_cat_updated"))
            else:
                with self._lock:
                    tags = list(self._tm_tags_cache.get(chat_id, []))
                if idx_raw.isdigit() and int(idx_raw) < len(tags):
                    tname = tags[int(idx_raw)]
                    cur_tags = {
                        t.strip() for t in str(torrent.get("tags", "")).split(",") if t.strip()
                    }
                    if tname in cur_tags:
                        self._qbt.remove_tags(fh, [tname])
                    else:
                        self._qbt.add_tags(fh, [tname])
                    time.sleep(0.25)
                updated = self._find_by_short_hash(sh) or torrent
                text, markup = self._render_tm_tags(chat_id, updated, sh, flt, page)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("tm_tags_updated"))
            return

        if len(parts) < 5:
            self._tg.answer_callback_query(cb_id)
            return

        sh, flt = parts[2], parts[3]
        page = int(parts[4]) if parts[4].isdigit() else 0
        torrent = self._find_by_short_hash(sh)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        fh = str(torrent["hash"])

        if sub == "m":
            text, markup = self.render_torrent_manage(torrent, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub == "ap":
            if self._notifier is not None:
                ns = self._notifier.toggle_torrent_auto_pause(fh)
                toast = self._tr.t("tm_autopause_on" if ns else "tm_autopause_off")
            else:
                toast = self._tr.t("off_label")
            text, markup = self.render_torrent_manage(torrent, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=toast)
        elif sub == "cm":
            text, markup = self._render_tm_categories(chat_id, torrent, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub == "tg":
            text, markup = self._render_tm_tags(chat_id, torrent, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub == "ta":
            self._set_pending(
                chat_id, user_id, "v25:tm_tag", msg_id,
                {"sh": sh, "flt": flt, "page": page},
            )
            mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"tm:tg:{sh}:{flt}:{page}"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("tm_prompt_tag"), reply_markup=mk)
            self._tg.answer_callback_query(cb_id)
        elif sub == "mv":
            self._set_pending(
                chat_id, user_id, "v25:tm_move", msg_id,
                {"sh": sh, "flt": flt, "page": page},
            )
            mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"tm:m:{sh}:{flt}:{page}"}]]}
            self._update_msg(
                chat_id,
                msg_id,
                self._tr.t("tm_prompt_move", current=escape_html(str(torrent.get("save_path", "")))),
                reply_markup=mk,
            )
            self._tg.answer_callback_query(cb_id)
        elif sub in ("qt", "qu", "qd", "qb"):
            if sub == "qt":
                self._qbt.top_priority(fh)
            elif sub == "qu":
                self._qbt.increase_priority(fh)
            elif sub == "qd":
                self._qbt.decrease_priority(fh)
            else:
                self._qbt.bottom_priority(fh)
            time.sleep(0.25)
            updated = self._find_by_short_hash(sh) or torrent
            text, markup = self.render_torrent_manage(updated, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("tm_queue_updated"))
        elif sub == "tk":
            self._tg.answer_callback_query(cb_id, text=self._tr.t("tm_trackers_fetching"))
            self._run_bg(self._inject_trackers_bg, chat_id, msg_id, sh, flt, page)
        else:
            self._tg.answer_callback_query(cb_id)

    # =========================================================================
    # 2. RSS AKISLARI VE OTOMATIK INDIRME KURALLARI (/rss)
    # =========================================================================

    def render_rss_panel(self, chat_id: int, tab: str = "feeds") -> Tuple[str, Dict[str, Any]]:
        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"{'• ' if tab == 'feeds' else ''}📡 {self._tr.t('rss_tab_feeds')}", "callback_data": "rs:fd"},
                {"text": f"{'• ' if tab == 'rules' else ''}🤖 {self._tr.t('rss_tab_rules')}", "callback_data": "rs:rl"},
            ]
        ]

        if tab == "rules":
            rules = self._qbt.get_rss_rules()
            names = sorted(rules.keys())[:14]
            with self._lock:
                self._rss_rules_cache[chat_id] = names
            if not names:
                text = self._tr.t("rss_rules_empty")
            else:
                lines = [self._tr.t("rss_rules_header", count=len(rules)), ""]
                for idx, rname in enumerate(names):
                    rd = rules.get(rname) or {}
                    en = bool(rd.get("enabled", True))
                    ic = "🟢" if en else "⚪"
                    must = escape_html(str(rd.get("mustContain") or "*"))
                    mnot = str(rd.get("mustNotContain") or "").strip()
                    cat = str(rd.get("assignedCategory") or "").strip()
                    extra = []
                    if mnot:
                        extra.append(f"🚫 <code>{escape_html(mnot)}</code>")
                    if cat:
                        extra.append(f"🏷 <code>{escape_html(cat)}</code>")
                    suffix = f"\n   {' | '.join(extra)}" if extra else ""
                    lines.append(f"{ic} <b>{idx + 1}. {escape_html(truncate(rname, 30))}</b> — <code>{must}</code>{suffix}")
                    rows.append(
                        [
                            {"text": f"{ic} {idx + 1}. {truncate(rname, 16)}", "callback_data": f"rs:rt:{idx}"},
                            {"text": f"👁 {self._tr.t('btn_rss_preview')}", "callback_data": f"rs:pv:{idx}"},
                            {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"rs:rd:{idx}"},
                        ]
                    )
                text = "\n".join(lines)
            rows.append([{"text": f"➕ {self._tr.t('btn_rss_add_rule')}", "callback_data": "rs:ra"}])
        else:
            items = self._qbt.get_rss_items(with_data=False)
            feed_names = sorted(items.keys())[:14]
            with self._lock:
                self._rss_feeds_cache[chat_id] = feed_names
            if not feed_names:
                text = self._tr.t("rss_empty")
            else:
                lines = [self._tr.t("rss_header", count=len(items)), ""]
                for idx, fname in enumerate(feed_names):
                    info = items[fname]
                    if isinstance(info, dict) and "url" in info:
                        lines.append(f"• <b>{idx + 1}. {escape_html(truncate(fname, 34))}</b>\n  <code>{escape_html(truncate(str(info['url']), 46))}</code>")
                    else:
                        lines.append(f"📁 <b>{idx + 1}. {escape_html(truncate(fname, 34))}</b>")
                    rows.append(
                        [{"text": f"🗑 {idx + 1}. {truncate(fname, 26)}", "callback_data": f"rs:fdl:{idx}"}]
                    )
                text = "\n".join(lines)
            rows.append([{"text": f"➕ {self._tr.t('btn_rss_add_feed')}", "callback_data": "rs:fa"}])

        rows.append(
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "hb:tr"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "rs:rl" if tab == "rules" else "rs:fd"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ]
        )
        return text, {"inline_keyboard": rows}

    def _collect_feed_urls(self) -> List[str]:
        urls: List[str] = []

        def _walk(node: Any) -> None:
            if not isinstance(node, dict):
                return
            if "url" in node and isinstance(node["url"], str):
                urls.append(node["url"])
            else:
                for v in node.values():
                    _walk(v)

        _walk(self._qbt.get_rss_items(with_data=False))
        return urls

    def parse_rss_rule_line(self, raw: str) -> Tuple[str, Dict[str, Any]]:
        """'KuralAdi | icermeli [| haric | kategori]' satirini kural tanimina cevir."""
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise ValueError("Format: Name | keyword [| exclude | category]")
        rname = parts[0]
        rule_def = {
            "enabled": True,
            "mustContain": parts[1],
            "mustNotContain": parts[2] if len(parts) >= 3 else "",
            "useRegex": False,
            "affectedFeeds": self._collect_feed_urls(),
            "assignedCategory": parts[3] if len(parts) >= 4 else "",
            "savePath": "",
            "smartFilter": False,
        }
        return rname, rule_def

    def create_rss_rule_from_line(self, raw: str) -> str:
        rname, rule_def = self.parse_rss_rule_line(raw)
        self._qbt.set_rss_rule(rname, rule_def)
        return rname

    def render_rss_rule_preview(
        self, rname: str, rule_def: Dict[str, Any], pending_id: Optional[str] = None
    ) -> Tuple[str, Dict[str, Any]]:
        """Kuralin son RSS basliklarindan hangileriyle eslestigini goster."""
        try:
            titles = collect_article_titles(self._qbt.get_rss_items(with_data=True), limit=300)
        except QBittorrentError:
            titles = []
        matched, total = preview_rule(titles, rule_def)
        lines = [
            self._tr.t(
                "rss_preview_msg",
                name=escape_html(rname),
                must=escape_html(str(rule_def.get("mustContain") or "*")),
                mnot=escape_html(str(rule_def.get("mustNotContain") or "—")),
                category=escape_html(str(rule_def.get("assignedCategory") or "—")),
                matched=len(matched),
                total=total,
            )
        ]
        if total == 0:
            lines.append("")
            lines.append(self._tr.t("rss_preview_no_articles"))
        else:
            for title in matched[:10]:
                lines.append(f"• {escape_html(truncate(title, 70))}")
            if len(matched) > 10:
                lines.append(self._tr.t("rss_preview_more", count=len(matched) - 10))
            if not matched:
                lines.append("")
                lines.append(self._tr.t("rss_preview_none"))
            elif total >= 10 and len(matched) * 2 >= total:
                lines.append("")
                lines.append(self._tr.t("rss_preview_broad", pct=int(round(len(matched) * 100 / total))))
        rows: List[List[Dict[str, str]]] = []
        if pending_id:
            rows.append(
                [
                    {"text": f"✅ {self._tr.t('btn_rss_save')}", "callback_data": f"rs:ok:{pending_id}"},
                    {"text": f"✏️ {self._tr.t('btn_rss_edit')}", "callback_data": "rs:ra"},
                ]
            )
            rows.append([{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "rs:rl"}])
        else:
            rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "rs:rl"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _store_rss_pending(self, user_id: int, rname: str, rule_def: Dict[str, Any]) -> str:
        pid = uuid.uuid4().hex[:6]
        now = time.monotonic()
        with self._lock:
            for key in [k for k, v in self._rss_pending.items() if now - v["created_at"] > 900]:
                self._rss_pending.pop(key, None)
            if len(self._rss_pending) >= 10:
                oldest = min(self._rss_pending, key=lambda k: self._rss_pending[k]["created_at"])
                self._rss_pending.pop(oldest, None)
            self._rss_pending[pid] = {"user_id": user_id, "name": rname, "rule": rule_def, "created_at": now}
        return pid

    def _handle_rss_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: List[str]
    ) -> None:
        sub = parts[1]
        if sub == "fd":
            text, markup = self.render_rss_panel(chat_id, tab="feeds")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub == "rl":
            text, markup = self.render_rss_panel(chat_id, tab="rules")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub == "fa":
            self._set_pending(chat_id, user_id, "v25:rss_feed", msg_id)
            mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "rs:fd"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("rss_prompt_feed"), reply_markup=mk)
            self._tg.answer_callback_query(cb_id)
        elif sub == "ra":
            self._set_pending(chat_id, user_id, "v25:rss_rule", msg_id, {"uid": user_id})
            mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "rs:rl"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("rss_prompt_rule"), reply_markup=mk)
            self._tg.answer_callback_query(cb_id)
        elif sub == "fdl" and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                feeds = list(self._rss_feeds_cache.get(chat_id, []))
            if 0 <= idx < len(feeds):
                self._qbt.remove_rss_item(feeds[idx])
            text, markup = self.render_rss_panel(chat_id, tab="feeds")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("rss_removed", name=feeds[idx] if 0 <= idx < len(feeds) else ""))
        elif sub == "ok" and len(parts) >= 3:
            with self._lock:
                entry = self._rss_pending.pop(parts[2], None)
            if not entry:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("rss_preview_expired"), show_alert=True)
                return
            self._qbt.set_rss_rule(entry["name"], entry["rule"])
            text, markup = self.render_rss_panel(chat_id, tab="rules")
            banner = self._tr.t("rss_rule_added", name=escape_html(entry["name"]))
            self._update_msg(chat_id, msg_id, f"{banner}\n\n{text}", reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub == "pv" and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                names = list(self._rss_rules_cache.get(chat_id, []))
            if not (0 <= idx < len(names)):
                self._tg.answer_callback_query(cb_id)
                return
            rd = self._qbt.get_rss_rules().get(names[idx]) or {}
            text, markup = self.render_rss_rule_preview(names[idx], rd)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub in ("rt", "rd") and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                names = list(self._rss_rules_cache.get(chat_id, []))
            if 0 <= idx < len(names):
                rname = names[idx]
                if sub == "rd":
                    self._qbt.remove_rss_rule(rname)
                    toast = self._tr.t("rss_rule_deleted", name=rname)
                else:
                    rules = self._qbt.get_rss_rules()
                    rd = dict(rules.get(rname) or {})
                    rd["enabled"] = not bool(rd.get("enabled", True))
                    self._qbt.set_rss_rule(rname, rd)
                    toast = self._tr.t("rss_rule_toggled", name=rname)
            else:
                toast = ""
            text, markup = self.render_rss_panel(chat_id, tab="rules")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=toast)
        else:
            self._tg.answer_callback_query(cb_id)

    # =========================================================================
    # 3. ENTWARE SERVIS YONETICISI (/services)
    # =========================================================================

    def render_services_list(self, chat_id: int) -> Tuple[str, Dict[str, Any]]:
        services = list_entware_services()
        with self._lock:
            self._services_cache[chat_id] = services
        if not services:
            return (
                self._tr.t("svc_empty"),
                {"inline_keyboard": [[{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "hb:sy"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]},
            )
        lines = [self._tr.t("svc_header", count=len(services)), ""]
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for idx, svc in enumerate(services):
            ic = "🟢" if svc["status"] == "running" else ("🔴" if svc["status"] == "stopped" else "⚪")
            lines.append(f"{ic} <code>{escape_html(svc['name'])}</code>")
            row.append({"text": f"{ic} {truncate(svc['name'], 18)}", "callback_data": f"sv:vw:{idx}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append(
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "hb:sy"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "sv:ls"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ]
        )
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_service_detail(self, chat_id: int, idx: int) -> Tuple[str, Dict[str, Any]]:
        with self._lock:
            svcs = list(self._services_cache.get(chat_id, []))
        if not (0 <= idx < len(svcs)):
            return self.render_services_list(chat_id)
        svc = svcs[idx]
        ic = "🟢" if svc["status"] == "running" else ("🔴" if svc["status"] == "stopped" else "⚪")
        st_lbl = self._tr.t("svc_running" if svc["status"] == "running" else "svc_stopped")
        text = self._tr.t(
            "svc_detail_msg",
            name=escape_html(svc["name"]),
            status=f"{ic} {st_lbl}",
            detail=escape_html(svc["detail"] or "—"),
        )
        rows = [
            [
                {"text": f"▶️ {self._tr.t('btn_svc_start')}", "callback_data": f"sv:ac:start:{idx}"},
                {"text": f"⏹ {self._tr.t('btn_svc_stop')}", "callback_data": f"sv:ac:stop:{idx}"},
            ],
            [{"text": f"🔄 {self._tr.t('btn_svc_restart')}", "callback_data": f"sv:ac:restart:{idx}"}],
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "sv:ls"}],
        ]
        return text, {"inline_keyboard": rows}

    def send_services_bg(self, chat_id: int, msg_id: Optional[int], cb_id: Optional[str] = None) -> None:
        text, markup = self.render_services_list(chat_id)
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_panel(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))

    def _run_service_action_bg(
        self, cb_id: str, chat_id: int, msg_id: int, action: str, idx: int
    ) -> None:
        with self._lock:
            svcs = list(self._services_cache.get(chat_id, []))
        if not (0 <= idx < len(svcs)):
            self._tg.answer_callback_query(cb_id)
            return
        name = svcs[idx]["name"]
        ok, out = control_entware_service(name, action)
        toast = self._tr.t("svc_action_ok" if ok else "svc_action_fail", name=name, action=action)
        self._tg.answer_callback_query(cb_id, text=toast[:180], show_alert=not ok)
        if name == "S99qbot" and action in ("restart", "stop"):
            self._update_msg(chat_id, msg_id, f"🔄 <code>{escape_html(name)}</code>: {escape_html(out)}")
            return
        time.sleep(1.0)
        text, markup = self.render_services_list(chat_id)
        self._update_msg(chat_id, msg_id, f"{'✅' if ok else '❌'} <code>{escape_html(name)} {action}</code>\n<i>{escape_html(out[:140])}</i>\n\n{text}", reply_markup=markup)

    # =========================================================================
    # 4. ENTWARE OPKG PAKET GUNCELLEME DENETIMI & RAPORLU YUKSELTME (/opkg)
    # =========================================================================

    def send_opkg_check_bg(
        self, chat_id: int, msg_id: Optional[int], cb_id: Optional[str] = None
    ) -> None:
        res = check_opkg_updates()
        self._record_opkg_check(res)  # elle kontrol de ana paneli gunceller
        rows: List[List[Dict[str, str]]] = []
        if not res.get("supported"):
            text = self._tr.t("opkg_unsupported")
        elif not res.get("ok"):
            text = self._tr.t("opkg_check_fail", error=escape_html(str(res.get("error", ""))))
        else:
            pkgs = res.get("packages") or []
            with self._lock:
                self._opkg_cache[chat_id] = pkgs
            if not pkgs:
                text = self._tr.t("opkg_up_to_date", time=res.get("checked_at", "—"))
            else:
                lines = [self._tr.t("opkg_avail_header", count=len(pkgs)), ""]
                for p in pkgs[:25]:
                    lines.append(
                        f"• <b>{escape_html(p['name'])}</b>: <code>{escape_html(p['old'])}</code> → <code>{escape_html(p['new'])}</code>"
                    )
                if len(pkgs) > 25:
                    lines.append(f"<i>… +{len(pkgs) - 25}</i>")
                text = "\n".join(lines)
                rows.append(
                    [{"text": f"⬆️ {self._tr.t('btn_opkg_upgrade', count=len(pkgs))}", "callback_data": "op:up"}]
                )
        rows.append(
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "hb:sy"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "op:ck"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ]
        )
        mk = {"inline_keyboard": rows}
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=mk)
        else:
            self._send_panel(chat_id, text, reply_markup=mk)
        if cb_id is not None:
            self._tg.answer_callback_query(cb_id)

    def _run_opkg_upgrade_bg(self, chat_id: int, msg_id: int) -> None:
        with self._lock:
            expected = list(self._opkg_cache.get(chat_id, []))
        self._update_msg(chat_id, msg_id, self._tr.t("opkg_upgrading"))
        res = run_opkg_upgrade(expected)
        upgraded = res.get("upgraded") or []
        remaining = res.get("remaining") or []
        dur = _fmt_elapsed(int(res.get("duration_sec", 0)))

        lines = [
            self._tr.t(
                "opkg_upgrade_done" if res.get("ok") else "opkg_upgrade_fail",
                count=len(upgraded),
                duration=dur,
            ),
            "",
        ]
        for p in upgraded[:25]:
            lines.append(
                f"✅ <b>{escape_html(p['name'])}</b>: <code>{escape_html(p['old'])}</code> → <code>{escape_html(p['new'])}</code>"
            )
        if len(upgraded) > 25:
            lines.append(f"<i>… +{len(upgraded) - 25}</i>")
        if remaining:
            lines.append("")
            lines.append(self._tr.t("opkg_remaining", count=len(remaining)))
            for p in remaining[:10]:
                lines.append(f"⚠️ <code>{escape_html(p['name'])}</code> ({escape_html(p['old'])})")
        if res.get("error"):
            lines.extend(["", f"<code>{escape_html(str(res['error']))}</code>"])

        mk = {
            "inline_keyboard": [
                [
                    {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "op:ck"},
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:new"},
                ]
            ]
        }
        self._send_msg(chat_id, "\n".join(lines).strip(), reply_markup=mk)

    # =========================================================================
    # 5. S.M.A.R.T. KISA TESTI (DETAYLI RAPOR) & DISK UYUTMA
    # =========================================================================

    def _run_smart_short_test_bg(self, chat_id: int, device: str) -> None:
        with self._lock:
            if device in self._smart_running and (time.monotonic() - self._smart_running[device]) < 900:
                self._send_msg(chat_id, self._tr.t("smart_test_busy", device=escape_html(device)))
                return
            self._smart_running[device] = time.monotonic()

        try:
            start_info = start_smart_short_test(device)
            if not start_info.get("ok"):
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "smart_test_start_fail",
                        device=escape_html(device),
                        error=escape_html(str(start_info.get("error", ""))),
                    ),
                )
                return

            used_sat = bool(start_info.get("used_sat", False))
            started_ts = float(start_info["started_ts"])
            est_min = int(start_info.get("est_minutes", 2))
            pre_snap = get_smart_test_snapshot(device, use_sat=used_sat)
            model = pre_snap.get("model", "Disk") if pre_snap.get("ok") else "Disk"

            self._send_msg(
                chat_id,
                self._tr.t(
                    "smart_test_started",
                    device=escape_html(device),
                    model=escape_html(model),
                    started=start_info["started_str"],
                    est_min=est_min,
                    est_finish=start_info["est_finish_str"],
                ),
            )

            # Testin gercek bitisini izle (en fazla tahmini sure + 3 dk)
            max_wait_sec = est_min * 60 + 180
            deadline = time.monotonic() + max_wait_sec
            initial_wait = min(35, max(15, est_min * 15))
            if self._shutdown_event.wait(initial_wait):
                return

            final_snap = get_smart_test_snapshot(device, use_sat=used_sat)
            while (
                time.monotonic() < deadline
                and not self._shutdown_event.is_set()
                and final_snap.get("ok")
                and final_snap.get("in_progress")
            ):
                if self._shutdown_event.wait(20):
                    return
                final_snap = get_smart_test_snapshot(device, use_sat=used_sat)

            finished_ts = time.time()
            elapsed_str = _fmt_elapsed(int(round(finished_ts - started_ts)))
            finished_str = datetime.fromtimestamp(finished_ts).strftime("%d.%m.%Y %H:%M:%S")

            if not final_snap.get("ok"):
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "smart_test_start_fail",
                        device=escape_html(device),
                        error=escape_html(str(final_snap.get("error", ""))),
                    ),
                )
                return

            hl = final_snap["health"]
            hl_disp = "🟢 PASSED" if hl == "PASSED" else ("🔴 FAILED" if hl == "FAILED" else "⚪ —")
            temp_disp = f"{final_snap['temp_c']}°C" if final_snap.get("temp_c") is not None else "—"
            poh_disp = fmt_hours(final_snap['power_on_hours']) if final_snap.get("power_on_hours") is not None else "—"

            report = self._tr.t(
                "smart_test_report",
                device=escape_html(device),
                model=escape_html(final_snap["model"]),
                serial=escape_html(final_snap["serial"]),
                test_type=escape_html(final_snap["test_type"]),
                status=escape_html(final_snap["test_status"]),
                health=hl_disp,
                started=start_info["started_str"],
                finished=finished_str,
                elapsed=elapsed_str,
                temp=temp_disp,
                poh=poh_disp,
                lifetime=escape_html(str(final_snap["test_lifetime_hours"])),
                lba=escape_html(str(final_snap["test_lba"])),
                reall=final_snap.get("reallocated") if final_snap.get("reallocated") is not None else "—",
                pend=final_snap.get("pending") if final_snap.get("pending") is not None else "—",
                uncorr=final_snap.get("uncorrectable") if final_snap.get("uncorrectable") is not None else "—",
                crc=final_snap.get("crc_errors") if final_snap.get("crc_errors") is not None else "—",
            )
            mk = {"inline_keyboard": [[{"text": f"🩺 {self._tr.t('sysinfo_tab_disks')}", "callback_data": "sy:dsk"}]]}
            self._send_msg(chat_id, report, reply_markup=mk)
        finally:
            with self._lock:
                self._smart_running.pop(device, None)

    def _run_disk_standby_bg(self, cb_id: str, chat_id: int, device: str) -> None:
        ok, msg, tool = standby_disk(device)
        if ok:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("disk_standby_ok", device=device))
            self._send_msg(
                chat_id,
                self._tr.t("disk_standby_msg", device=escape_html(device), tool=escape_html(tool or "smartctl")),
            )
        else:
            self._tg.answer_callback_query(cb_id, text=msg[:180], show_alert=True)

    # =========================================================================
    # 6. RAM & SWAP OOM KORUYUCU PANELI (MB & %)
    # =========================================================================

    def render_oom_panel(self) -> Tuple[str, Dict[str, Any]]:
        auto = self._automation
        cfg = auto.get_oom_config() if auto is not None else self._cfg_section("oom_guardian")
        live = read_live_memory_stats()
        off_lbl = self._tr.t("off_label")
        on_lbl = self._tr.t("on_label")

        def _v(val: int, unit: str) -> str:
            return f"{val}{unit}" if int(val or 0) > 0 else off_lbl

        text = self._tr.t(
            "oom_panel_msg",
            state=on_lbl if cfg["enabled"] else off_lbl,
            autorestart=on_lbl if cfg["auto_restart_qbt"] else off_lbl,
            live_qbt=f"{fmt_num(live['qbt_rss_mb'], 1)} MB",
            live_ram=f"{live['ram_used_mb']:.0f}/{live['ram_total_mb']:.0f} MB ({fmt_pct_sign(live['ram_pct'], 1)})",
            live_swap=f"{live['swap_used_mb']:.0f}/{live['swap_total_mb']:.0f} MB ({fmt_pct_sign(live['swap_pct'], 1)})",
            qbt_mb=_v(cfg["qbt_rss_limit_mb"], " MB"),
            ram_pct=_v(cfg["ram_warn_percent"], "%"),
            ram_mb=_v(cfg["ram_warn_mb"], " MB"),
            swap_pct=_v(cfg["swap_warn_percent"], "%"),
            swap_mb=_v(cfg["swap_warn_mb"], " MB"),
            cooldown=f"{cfg['cooldown_min']} min",
        )
        rows = [
            [
                {"text": f"{'✅' if cfg['enabled'] else '⬜'} {self._tr.t('btn_oom_toggle')}", "callback_data": "om:tg"},
                {"text": f"{'✅' if cfg['auto_restart_qbt'] else '⬜'} {self._tr.t('btn_oom_autorestart')}", "callback_data": "om:ar"},
            ],
            [
                {"text": f"🌀 qBt RSS: {_v(cfg['qbt_rss_limit_mb'], 'M')}", "callback_data": "om:in:qbt_rss_limit_mb"},
                {"text": f"⏱ Cooldown: {cfg['cooldown_min']}m", "callback_data": "om:in:cooldown_min"},
            ],
            [
                {"text": f"🧠 RAM %: {_v(cfg['ram_warn_percent'], '%')}", "callback_data": "om:in:ram_warn_percent"},
                {"text": f"🧠 RAM MB: {_v(cfg['ram_warn_mb'], 'M')}", "callback_data": "om:in:ram_warn_mb"},
            ],
            [
                {"text": f"🔁 Swap %: {_v(cfg['swap_warn_percent'], '%')}", "callback_data": "om:in:swap_warn_percent"},
                {"text": f"🔁 Swap MB: {_v(cfg['swap_warn_mb'], 'M')}", "callback_data": "om:in:swap_warn_mb"},
            ],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:aut"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "om:m"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ],
        ]
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # 7. GUNLUK / HAFTALIK OZET RAPORU (DIGEST)
    # =========================================================================

    def render_digest_panel(self) -> Tuple[str, Dict[str, Any]]:
        auto = self._automation
        cfg = auto.get_digest_config() if auto is not None else self._cfg_section("digest")
        on_lbl = self._tr.t("on_label" if cfg["enabled"] else "off_label")
        freq_lbl = self._tr.t("digest_freq_daily" if cfg["frequency"] == "daily" else "digest_freq_weekly")
        day_lbl = self._tr.t(_WEEKDAY_KEYS[int(cfg.get("weekday", 6)) % 7])

        text = self._tr.t(
            "digest_panel_msg",
            state=on_lbl,
            freq=freq_lbl,
            day=day_lbl if cfg["frequency"] == "weekly" else "—",
            time=cfg["time"],
        )
        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"{'✅' if cfg['enabled'] else '⬜'} {self._tr.t('btn_digest_toggle')}: {on_lbl}", "callback_data": "dg:tg"},
                {"text": f"🔁 {freq_lbl}", "callback_data": "dg:fr"},
            ],
            [
                {"text": f"🕒 {self._tr.t('btn_digest_time')}: {cfg['time']}", "callback_data": "dg:tm"},
                {"text": f"📨 {self._tr.t('btn_digest_now')}", "callback_data": "dg:now"},
            ],
        ]
        if cfg["frequency"] == "weekly":
            cur_wd = int(cfg.get("weekday", 6)) % 7
            rows.append(
                [
                    {"text": f"{'•' if i == cur_wd else ''}{self._tr.t(_WEEKDAY_KEYS[i])[:3]}", "callback_data": f"dg:wd:{i}"}
                    for i in range(4)
                ]
            )
            rows.append(
                [
                    {"text": f"{'•' if i == cur_wd else ''}{self._tr.t(_WEEKDAY_KEYS[i])[:3]}", "callback_data": f"dg:wd:{i}"}
                    for i in range(4, 7)
                ]
            )
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:ntf"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # 8. TAM KAPSAMLI /settings ALT MENULERI (Zamanlayici, Esikler, Kullanicilar)
    # =========================================================================

    def render_scheduler_settings(self) -> Tuple[str, Dict[str, Any]]:
        sc = self._cfg_section("scheduler")
        unlim = self._tr.t("unlimited")
        en = self._scheduler.enabled if self._scheduler is not None else bool(sc["enabled"])
        nf = bool(sc.get("notify_on_switch", False))
        text = self._tr.t(
            "ss_panel_msg",
            state=self._tr.t("on_label" if en else "off_label"),
            notify=self._tr.t("on_label" if nf else "off_label"),
            night_start=sc["night_start"],
            night_end=sc["night_end"],
            night_dl=_fmt_limit_kb(sc["night_dl_limit_kb"], unlim),
            night_ul=_fmt_limit_kb(sc["night_ul_limit_kb"], unlim),
            day_dl=_fmt_limit_kb(sc["day_dl_limit_kb"], unlim),
            day_ul=_fmt_limit_kb(sc["day_ul_limit_kb"], unlim),
        )
        rows = [
            [
                {"text": f"{'✅' if en else '⬜'} {self._tr.t('btn_sched_toggle')}", "callback_data": "ss:tg"},
                {"text": f"{'🔔' if nf else '🔕'} {self._tr.t('btn_ss_notify')}", "callback_data": "ss:nf"},
            ],
            [
                {"text": f"🌙 {self._tr.t('btn_ss_nstart')}: {sc['night_start']}", "callback_data": "ss:in:night_start"},
                {"text": f"🌅 {self._tr.t('btn_ss_nend')}: {sc['night_end']}", "callback_data": "ss:in:night_end"},
            ],
            [
                {"text": f"🌙⬇️ {_fmt_limit_kb(sc['night_dl_limit_kb'], unlim)}", "callback_data": "ss:in:night_dl_limit_kb"},
                {"text": f"🌙⬆️ {_fmt_limit_kb(sc['night_ul_limit_kb'], unlim)}", "callback_data": "ss:in:night_ul_limit_kb"},
            ],
            [
                {"text": f"☀️⬇️ {_fmt_limit_kb(sc['day_dl_limit_kb'], unlim)}", "callback_data": "ss:in:day_dl_limit_kb"},
                {"text": f"☀️⬆️ {_fmt_limit_kb(sc['day_ul_limit_kb'], unlim)}", "callback_data": "ss:in:day_ul_limit_kb"},
            ],
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:dl"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    def render_monitor_settings(self) -> Tuple[str, Dict[str, Any]]:
        mc = self._cfg_section("monitor")
        en = self._watcher.enabled if self._watcher is not None else bool(mc["enabled"])
        text = self._tr.t(
            "ms_panel_msg",
            state=self._tr.t("on_label" if en else "off_label"),
            temp=f"{mc['temp_warn_celsius']}°C",
            disk=f"{mc['disk_warn_percent']}%",
            cooldown=f"{mc['alert_cooldown_min']} min",
        )
        rows = [
            [{"text": f"{'🔔' if en else '🔕'} {self._tr.t('btn_alerts')}: {self._tr.t('on_label' if en else 'off_label')}", "callback_data": "ms:tg"}],
            [
                {"text": f"🌡 {self._tr.t('btn_ms_temp')}: {mc['temp_warn_celsius']}°C", "callback_data": "ms:in:temp_warn_celsius"},
                {"text": f"💾 {self._tr.t('btn_ms_disk')}: {mc['disk_warn_percent']}%", "callback_data": "ms:in:disk_warn_percent"},
            ],
            [{"text": f"⏱ {self._tr.t('btn_ms_cooldown')}: {mc['alert_cooldown_min']}m", "callback_data": "ms:in:alert_cooldown_min"}],
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:aut"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    def render_users_settings(self) -> Tuple[str, Dict[str, Any]]:
        admins = self._auth.list_admins()
        users = self._auth.list_users()
        text = self._tr.t(
            "us_panel_msg",
            admins=", ".join(f"<code>{a}</code>" for a in admins) or "—",
            users=", ".join(f"<code>{u}</code>" for u in users) if users else self._tr.t("us_none"),
        )
        rows: List[List[Dict[str, str]]] = [
            [{"text": f"➕ {self._tr.t('btn_us_add')}", "callback_data": "us:add"}]
        ]
        row: List[Dict[str, str]] = []
        for uid in users[:12]:
            row.append({"text": f"🗑 {uid}", "callback_data": f"us:rm:{uid}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:sec"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return text, {"inline_keyboard": rows}

    def _apply_scheduler_live(self, field: str, val: Any) -> None:
        sched = self._scheduler
        if sched is None:
            return
        if hasattr(sched, "update_config"):
            sched.update_config(**{field: val})
            return
        attr_map = {
            "night_start": ("_night_start", val),
            "night_end": ("_night_end", val),
            "night_dl_limit_kb": ("_night_dl_bytes", int(val) * 1024),
            "night_ul_limit_kb": ("_night_ul_bytes", int(val) * 1024),
            "day_dl_limit_kb": ("_day_dl_bytes", int(val) * 1024),
            "day_ul_limit_kb": ("_day_ul_bytes", int(val) * 1024),
            "notify_on_switch": ("_notify_on_switch", bool(val)),
        }
        if field in attr_map:
            aname, aval = attr_map[field]
            if hasattr(sched, aname):
                setattr(sched, aname, aval)
        if hasattr(sched, "_cfg") and isinstance(sched._cfg, dict):
            sched._cfg[field] = val
        if sched.enabled:
            try:
                sched.apply_now(notify=False)
            except Exception as exc:  # canli uygulama basarisiz olsa da ayar kaydedildi
                self._logger.warning("Scheduler apply after settings change failed: %s", exc)

    def _apply_watcher_live(self, field: str, val: Any) -> None:
        w = self._watcher
        if w is None:
            return
        if hasattr(w, "update_config"):
            w.update_config(**{field: val})
            return
        for cand in (f"_{field}", field):
            if hasattr(w, cand):
                setattr(w, cand, val)
        if field == "temp_warn_celsius" and hasattr(w, "_temp_warn"):
            w._temp_warn = int(val)
        if field == "disk_warn_percent" and hasattr(w, "_disk_warn"):
            w._disk_warn = int(val)
        if field == "alert_cooldown_min" and hasattr(w, "_cooldown_sec"):
            w._cooldown_sec = int(val) * 60
        if hasattr(w, "_cfg") and isinstance(w._cfg, dict):
            w._cfg[field] = val

    # =========================================================================
    # 9. CALLBACK & TEXT INPUT ROUTER
    # =========================================================================

    def _ops_handle_callback(
        self,
        kind: str,
        cb_id: str,
        chat_id: int,
        msg_id: int,
        user_id: int,
        parts: List[str],
        is_admin: bool,
    ) -> bool:
        if kind not in ("tm", "rs", "sv", "op", "sm", "om", "dg", "ss", "ms", "us"):
            return False

        if not is_admin:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
            return True

        if kind == "tm" and len(parts) >= 2:
            self._handle_tm_callback(cb_id, chat_id, msg_id, user_id, parts)
            return True

        if kind == "rs" and len(parts) >= 2:
            self._handle_rss_callback(cb_id, chat_id, msg_id, user_id, parts)
            return True

        if kind == "sv" and len(parts) >= 2:
            sub = parts[1]
            if sub == "ls":
                self._run_bg(self.send_services_bg, chat_id, msg_id, cb_id)
            elif sub == "vw" and len(parts) >= 3 and parts[2].isdigit():
                text, markup = self._render_service_detail(chat_id, int(parts[2]))
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif sub == "ac" and len(parts) >= 4 and parts[3].isdigit():
                self._run_bg(self._run_service_action_bg, cb_id, chat_id, msg_id, parts[2], int(parts[3]))
            else:
                self._tg.answer_callback_query(cb_id)
            return True

        if kind == "op" and len(parts) >= 2:
            if parts[1] == "ck":
                self._run_bg(self.send_opkg_check_bg, chat_id, msg_id, cb_id)
            elif parts[1] == "up":
                self._tg.answer_callback_query(cb_id, text=self._tr.t("opkg_upgrading_toast"))
                self._run_bg(self._run_opkg_upgrade_bg, chat_id, msg_id)
            else:
                self._tg.answer_callback_query(cb_id)
            return True

        if kind == "sm" and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                devs = list(self._smart_devs_cache.get(chat_id, []))
            if not (0 <= idx < len(devs)):
                self._tg.answer_callback_query(cb_id, text=self._tr.t("sysinfo_no_disks"), show_alert=True)
                return True
            dev = devs[idx]
            if parts[1] == "st":
                self._tg.answer_callback_query(cb_id, text=self._tr.t("smart_test_starting", device=dev))
                self._run_bg(self._run_smart_short_test_bg, chat_id, dev)
            elif parts[1] == "sp":
                self._run_bg(self._run_disk_standby_bg, cb_id, chat_id, dev)
            else:
                self._tg.answer_callback_query(cb_id)
            return True

        if kind == "om" and len(parts) >= 2:
            sub = parts[1]
            auto = self._automation
            if sub == "m":
                text, markup = self.render_oom_panel()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif sub in ("tg", "ar"):
                cur = auto.get_oom_config() if auto is not None else self._cfg_section("oom_guardian")
                field = "enabled" if sub == "tg" else "auto_restart_qbt"
                nv = not bool(cur[field])
                if auto is not None:
                    auto.update_oom_config(**{field: nv})
                self._save_cfg({("oom_guardian", field): nv})
                text, markup = self.render_oom_panel()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            elif sub == "in" and len(parts) >= 3:
                field = parts[2]
                self._set_pending(chat_id, user_id, f"v25:om:{field}", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "om:m"}]]}
                self._update_msg(chat_id, msg_id, self._tr.t("oom_prompt_val", field=escape_html(field)), reply_markup=mk)
                self._tg.answer_callback_query(cb_id)
            return True

        if kind == "dg" and len(parts) >= 2:
            sub = parts[1]
            auto = self._automation
            cur = auto.get_digest_config() if auto is not None else self._cfg_section("digest")
            if sub == "m":
                text, markup = self.render_digest_panel()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif sub == "tg":
                nv = not bool(cur["enabled"])
                if auto is not None:
                    auto.update_digest_config(enabled=nv)
                self._save_cfg({("digest", "enabled"): nv})
                text, markup = self.render_digest_panel()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            elif sub == "fr":
                nf = "daily" if cur["frequency"] == "weekly" else "weekly"
                if auto is not None:
                    auto.update_digest_config(frequency=nf)
                self._save_cfg({("digest", "frequency"): nf})
                text, markup = self.render_digest_panel()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            elif sub == "wd" and len(parts) >= 3 and parts[2].isdigit():
                wd = int(parts[2]) % 7
                if auto is not None:
                    auto.update_digest_config(weekday=wd)
                self._save_cfg({("digest", "weekday"): wd})
                text, markup = self.render_digest_panel()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            elif sub == "tm":
                self._set_pending(chat_id, user_id, "v25:dg:time", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "dg:m"}]]}
                self._update_msg(chat_id, msg_id, self._tr.t("digest_prompt_time"), reply_markup=mk)
                self._tg.answer_callback_query(cb_id)
            elif sub == "now":
                if auto is not None:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("digest_sending"))
                    self._run_bg(auto.send_digest_now, chat_id, False)
                else:
                    self._tg.answer_callback_query(cb_id)
            return True

        if kind == "ss" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                text, markup = self.render_scheduler_settings()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif sub == "tg":
                sc = self._cfg_section("scheduler")
                nv = not (self._scheduler.enabled if self._scheduler else bool(sc["enabled"]))
                if self._scheduler is not None:
                    self._scheduler.set_enabled(nv)
                if self._state is not None:
                    self._state.set("scheduler_enabled", nv)
                self._save_cfg({("scheduler", "enabled"): nv})
                text, markup = self.render_scheduler_settings()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            elif sub == "nf":
                nv = not bool(self._cfg_section("scheduler").get("notify_on_switch", False))
                self._save_cfg({("scheduler", "notify_on_switch"): nv})
                self._apply_scheduler_live("notify_on_switch", nv)
                text, markup = self.render_scheduler_settings()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            elif sub == "in" and len(parts) >= 3:
                field = parts[2]
                self._set_pending(chat_id, user_id, f"v25:ss:{field}", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "ss:m"}]]}
                pk = "ss_prompt_time" if field in ("night_start", "night_end") else "ss_prompt_speed"
                self._update_msg(chat_id, msg_id, self._tr.t(pk, field=escape_html(field)), reply_markup=mk)
                self._tg.answer_callback_query(cb_id)
            return True

        if kind == "ms" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                text, markup = self.render_monitor_settings()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif sub == "tg":
                nv = not (self._watcher.enabled if self._watcher else bool(self._cfg_section("monitor")["enabled"]))
                if self._watcher is not None:
                    self._watcher.set_enabled(nv)
                if self._state is not None:
                    self._state.set("alerts_enabled", nv)
                self._save_cfg({("monitor", "enabled"): nv})
                text, markup = self.render_monitor_settings()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            elif sub == "in" and len(parts) >= 3:
                field = parts[2]
                self._set_pending(chat_id, user_id, f"v25:ms:{field}", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "ms:m"}]]}
                self._update_msg(chat_id, msg_id, self._tr.t("ms_prompt_val", field=escape_html(field)), reply_markup=mk)
                self._tg.answer_callback_query(cb_id)
            return True

        if kind == "us" and len(parts) >= 2:
            sub = parts[1]
            if sub == "m":
                text, markup = self.render_users_settings()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif sub == "add":
                self._set_pending(chat_id, user_id, "v25:us:add", msg_id)
                mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "us:m"}]]}
                self._update_msg(chat_id, msg_id, self._tr.t("us_prompt_add"), reply_markup=mk)
                self._tg.answer_callback_query(cb_id)
            elif sub == "rm" and len(parts) >= 3 and parts[2].isdigit():
                uid = int(parts[2])
                if self._auth.remove_user(uid):
                    self._save_cfg({("telegram", "user_ids"): self._auth.list_users()})
                text, markup = self.render_users_settings()
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("us_removed", uid=uid))
            return True

        return False

    def _ops_consume_input(
        self,
        chat_id: int,
        field: str,
        panel_msg_id: int,
        val: str,
        meta: Dict[str, Any],
    ) -> bool:
        if not field.startswith("v25:"):
            return False

        cancelled = val.lower() in ("/cancel", "/iptal")
        try:
            if field == "v25:tm_move":
                sh, flt, page = meta["sh"], meta["flt"], int(meta["page"])
                torrent = self._find_by_short_hash(sh)
                if not torrent:
                    return True
                banner = ""
                if not cancelled:
                    self._qbt.set_location(str(torrent["hash"]), val)
                    time.sleep(0.35)
                    torrent = self._find_by_short_hash(sh) or torrent
                    banner = self._tr.t("tm_moved_ok") + "\n\n"
                text, mk = self.render_torrent_manage(torrent, sh, flt, page)
                self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
                return True

            if field == "v25:tm_tag":
                sh, flt, page = meta["sh"], meta["flt"], int(meta["page"])
                torrent = self._find_by_short_hash(sh)
                if not torrent:
                    return True
                if not cancelled:
                    self._qbt.add_tags(str(torrent["hash"]), val)
                    time.sleep(0.25)
                    torrent = self._find_by_short_hash(sh) or torrent
                text, mk = self._render_tm_tags(chat_id, torrent, sh, flt, page)
                self._update_msg(chat_id, panel_msg_id, text, reply_markup=mk)
                return True

            if field == "v25:rss_feed":
                banner = ""
                if not cancelled:
                    toks = val.split(maxsplit=1)
                    if not toks[0].startswith(("http://", "https://")):
                        raise ValueError(self._tr.t("err_url_scheme"))
                    self._qbt.add_rss_feed(url=toks[0], path=toks[1].strip() if len(toks) > 1 else "")
                    banner = self._tr.t("rss_added", name=escape_html(toks[1].strip() if len(toks) > 1 else toks[0])) + "\n\n"
                text, mk = self.render_rss_panel(chat_id, tab="feeds")
                self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
                return True

            if field == "v25:rss_rule":
                if cancelled:
                    text, mk = self.render_rss_panel(chat_id, tab="rules")
                    self._update_msg(chat_id, panel_msg_id, text, reply_markup=mk)
                    return True
                # Kaydetmeden once onizleme: son basliklardan hangileri eslesiyor?
                rname, rule_def = self.parse_rss_rule_line(val)
                pid = self._store_rss_pending(int(meta.get("uid") or 0), rname, rule_def)
                text, mk = self.render_rss_rule_preview(rname, rule_def, pending_id=pid)
                self._update_msg(chat_id, panel_msg_id, text, reply_markup=mk)
                return True

            if field.startswith("v25:om:"):
                subf = field.split(":", 2)[2]
                banner = ""
                if not cancelled:
                    num = int(val)
                    if num < 0:
                        raise ValueError("Must be >= 0")
                    if subf in ("ram_warn_percent", "swap_warn_percent") and num > 100:
                        raise ValueError("0 - 100")
                    if subf == "cooldown_min" and num < 5:
                        raise ValueError("Min 5")
                    if self._automation is not None:
                        self._automation.update_oom_config(**{subf: num})
                    self._save_cfg({("oom_guardian", subf): num})
                    banner = self._tr.t("settings_saved") + "\n\n"
                text, mk = self.render_oom_panel()
                self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
                return True

            if field == "v25:dg:time":
                banner = ""
                if not cancelled:
                    m = _HHMM_RE.match(val)
                    if not m:
                        raise ValueError("Format: HH:MM (e.g. 21:00)")
                    hhmm = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                    if self._automation is not None:
                        self._automation.update_digest_config(time=hhmm)
                    self._save_cfg({("digest", "time"): hhmm})
                    banner = self._tr.t("settings_saved") + "\n\n"
                text, mk = self.render_digest_panel()
                self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
                return True

            if field.startswith("v25:ss:"):
                subf = field.split(":", 2)[2]
                banner = ""
                if not cancelled:
                    if subf in ("night_start", "night_end"):
                        m = _HHMM_RE.match(val)
                        if not m:
                            raise ValueError("Format: HH:MM (e.g. 01:00)")
                        parsed: Any = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                    else:
                        parsed = _parse_speed_to_kb(val)
                    self._save_cfg({("scheduler", subf): parsed})
                    self._apply_scheduler_live(subf, parsed)
                    banner = self._tr.t("settings_saved") + "\n\n"
                text, mk = self.render_scheduler_settings()
                self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
                return True

            if field.startswith("v25:ms:"):
                subf = field.split(":", 2)[2]
                banner = ""
                if not cancelled:
                    num = int(val)
                    if subf == "disk_warn_percent" and not (10 <= num <= 99):
                        raise ValueError("10 - 99")
                    if subf == "temp_warn_celsius" and not (25 <= num <= 90):
                        raise ValueError("25 - 90")
                    if subf == "alert_cooldown_min" and num < 5:
                        raise ValueError("Min 5")
                    self._save_cfg({("monitor", subf): num})
                    self._apply_watcher_live(subf, num)
                    banner = self._tr.t("settings_saved") + "\n\n"
                text, mk = self.render_monitor_settings()
                self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
                return True

            if field == "v25:us:add":
                banner = ""
                if not cancelled:
                    uid = int(val)
                    if self._auth.add_user(uid):
                        self._save_cfg({("telegram", "user_ids"): self._auth.list_users()})
                        banner = self._tr.t("us_added", uid=uid) + "\n\n"
                    else:
                        banner = self._tr.t("us_exists", uid=uid) + "\n\n"
                text, mk = self.render_users_settings()
                self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
                return True

        except (QBittorrentError, ConfigError, ValueError) as exc:
            err_txt = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
            self._send_msg(chat_id, err_txt)
        return True