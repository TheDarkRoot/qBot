"""Torrent views: search, list, sorting, details, live tracking, files, batch actions, speed."""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from api.qbittorrent import QBittorrentError
from core.backends import source_icon, source_label
from core.formatters import (
    fmt_num,
    fmt_pct_sign,
    format_eta,
    format_hours_total,
    format_limit,
    format_size,
    format_speed,
    format_state,
    format_tracker_status,
    is_paused_state,
    safe_category,
    safe_tracker_host,
    truncate,
)
from core.magnet import short_magnet
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import (
    _FILES_PER_PAGE,
    _FILTERS,
    _SORT_MODES,
    _format_timestamp,
)
from telegram.client import TelegramError, escape_html

_SORT_ORDER = ("ad", "sp", "sz", "pr", "rt", "sd")

_GLOBAL_DL_PRESETS_KB = [0, 1024, 2048, 5120, 10240]

_GLOBAL_UL_PRESETS_KB = [0, 256, 512, 1024, 2048]

_TORRENT_PRESETS_KB = [0, 512, 1024, 3072, 5120]

_LIVE_DURATION_SEC = 60

_LIVE_INTERVAL_SEC = 8.0


def _source_tag(source: Any) -> str:
    """A small colored marker shown only when several torrent clients run at once (v2.34.2)."""
    icon = source_icon(source)
    return f" {icon}" if icon else ""


def _is_forced_state(torrent: dict[str, Any]) -> bool:
    return bool(torrent.get("force_start")) or str(torrent.get("state", "")).startswith("forced")


def _prio_icon(prio: int) -> str:
    return "⬜" if prio <= 0 else ("🔥" if prio >= 6 else "✅")


def _colored_torrent_bar(progress: float, state: str, width: int = 8) -> str:
    pct = max(0.0, min(1.0, float(progress or 0.0)))
    filled = int(round(pct * width))
    st = str(state or "")
    if st in ("error", "missingFiles"):
        r = max(1, filled)
        return "🟥" * r + "⬛" * (width - r)
    if pct <= 0.0 and st not in ("downloading", "forcedDL", "metaDL", "checkingDL", "allocating"):
        return "⬛" * width
    if is_paused_state(st) or st in ("stalledDL", "queuedDL", "checkingResumeData"):
        return "🟨" * filled + "⬜" * (width - filled)
    if pct >= 1.0 or st in ("uploading", "forcedUP", "stalledUP", "queuedUP", "checkingUP"):
        return "🟦" * filled + "⬜" * (width - filled)
    return "🟩" * filled + "⬜" * (width - filled)


def _format_hours_duration(seconds: Any) -> str:
    return format_hours_total(seconds)


class TorrentViewMixin(RouterContext):
    """Torrent views: search, list, sorting, details, live tracking, files, batch actions, speed."""


    # =========================================================================
    # QUICK SEARCH (/find) & GITHUB UPDATE (/update + RESTART WITH REPORT)
    # =========================================================================

    def _run_find_command(self, chat_id: int, query: str) -> None:
        cleaned = query.strip()
        if not cleaned:
            self._send_msg(chat_id, self._tr.t("find_usage"))
            return
        needle = cleaned.lower()
        matches = [
            t for t in self._visible(self._qbt.get_torrents())
            if needle in f"{t.get('name', '')} {t.get('category', '')} {t.get('tags', '')}".lower()
        ]
        if not matches:
            self._send_msg(chat_id, self._tr.t("find_empty", query=escape_html(cleaned)))
            return
        sid = uuid.uuid4().hex[:6]
        with self._lock:
            if len(self._find_cache) >= 8:
                oldest = min(self._find_cache, key=lambda k: self._find_cache[k]["created_at"])
                del self._find_cache[oldest]
            self._find_cache[sid] = {
                "query": cleaned,
                "hashes": [str(t.get("hash", "")) for t in matches if t.get("hash")],
                "created_at": time.monotonic(),
            }
        text, markup = self._render_find_results(sid, 0)
        self._send_panel(chat_id, text, reply_markup=markup)

    def _render_find_results(self, sid: str, page: int) -> tuple[str, dict[str, Any]]:
        with self._lock:
            entry = self._find_cache.get(sid)
        if not entry:
            return self._tr.t("find_expired"), {"inline_keyboard": [[self._btn_home()]]}
        torrents = self._qbt.get_torrents(hashes=entry["hashes"]) if entry["hashes"] else []
        total = len(torrents)
        if total == 0:
            return self._tr.t("find_empty", query=escape_html(entry["query"])), {"inline_keyboard": [[self._btn_home()]]}
        total_pages = max(1, math.ceil(total / self._per_page))
        page = max(0, min(page, total_pages - 1))
        start = page * self._per_page
        chunk = torrents[start : start + self._per_page]
        lines = [self._tr.t("find_header", query=escape_html(entry["query"]), total=total, page=page + 1, pages=total_pages), ""]
        rows: list[list[dict[str, str]]] = []
        for idx, t in enumerate(chunk, start=start + 1):
            progress = float(t.get("progress", 0.0))
            pct = progress * 100.0
            st = str(t.get("state", ""))
            lines.append(f"<b>{idx}.</b> {escape_html(truncate(str(t.get('name', 'Unknown')), 48))}")
            lines.append(f"   {format_state(st)} | {_colored_torrent_bar(progress, st, 8)} <b>{fmt_pct_sign(pct, 1)}</b> ({format_size(t.get('size', 0))})")
            lines.append(f"   ⬇️ {format_speed(t.get('dlspeed', 0))}  ⬆️ {format_speed(t.get('upspeed', 0))}\n")
            short_hash = self._remember_hash(str(t.get("hash", "")))
            rows.append([{"text": f"{idx}. {truncate(str(t.get('name', '')), 26)} ({fmt_pct_sign(pct, 1)})", "callback_data": f"dt:{short_hash}:all:0"}])
        nav: list[dict[str, str]] = []
        if page > 0:
            nav.append({"text": "⬅️", "callback_data": f"fn:{sid}:{page - 1}"})
        if page + 1 < total_pages:
            nav.append({"text": "➡️", "callback_data": f"fn:{sid}:{page + 1}"})
        if nav:
            rows.append(nav)
        rows.append([
            self._btn_back("hb:tr"),
            self._btn_home(),
        ])
        return "\n".join(lines).strip(), {"inline_keyboard": rows}

    # =========================================================================
    # SORTING, MAINTENANCE, BATCH ACTIONS, STATUS, LIST, DETAILS, SYSTEM, RSS, SCHEDULER
    # =========================================================================

    def _render_sort_picker(self, chat_id: int, flt: str, page: int) -> tuple[str, dict[str, Any]]:
        cur = self._get_sort(chat_id)
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for code in _SORT_ORDER:
            row.append({"text": f"{'• ' if code == cur else ''}{self._tr.t(_SORT_MODES[code][2])}", "callback_data": f"so:s:{code}:{flt}:{page}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": "↩️", "callback_data": f"ls:{flt}:{page}"}])
        return self._tr.t("sort_title", current=escape_html(self._tr.t(_SORT_MODES[cur][2]))), {"inline_keyboard": rows}

    def _handle_sort_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str], is_admin: bool) -> None:
        if parts[1] == "m" and len(parts) >= 4:
            text, markup = self._render_sort_picker(chat_id, parts[2] if parts[2] in _FILTERS else "all", int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif parts[1] == "s" and len(parts) >= 5:
            code = self._set_sort(chat_id, parts[2])
            text, markup = self._render_list(parts[3] if parts[3] in _FILTERS else "all", 0, is_admin=is_admin, sort_code=code)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t(_SORT_MODES[code][2]))
        else:
            self._ack(cb_id)

    def _render_batch_panel(self, chat_id: int, flt: str, page: int) -> tuple[str, dict[str, Any]]:
        torrents = self._qbt.get_torrents()
        comp = [t for t in torrents if float(t.get("progress", 0.0)) >= 1.0 and not is_paused_state(str(t.get("state", "")))]
        errs = [t for t in torrents if t.get("state") in ("error", "missingFiles")]
        cats = sorted({str(t.get("category", "")).strip() for t in torrents if str(t.get("category", "")).strip()})
        with self._lock:
            self._batch_cats[chat_id] = cats[:8]
        rows: list[list[dict[str, str]]] = [
            [
                {"text": f"⏸ {self._tr.t('btn_pause_all')}", "callback_data": f"ba:pa:{flt}:{page}"},
                {"text": f"▶️ {self._tr.t('btn_resume_all')}", "callback_data": f"ba:rs:{flt}:{page}"},
            ],
            [{"text": f"⏸ {self._tr.t('btn_batch_pause_done')} ({len(comp)})", "callback_data": f"ba:pc:{flt}:{page}"}],
            [{"text": f"🔍 {self._tr.t('btn_batch_recheck_err')} ({len(errs)})", "callback_data": f"ba:re:{flt}:{page}"}],
            [{"text": f"📡 {self._tr.t('btn_batch_reannounce_all')}", "callback_data": f"ba:ra:{flt}:{page}"}],
        ]
        for idx, cn in enumerate(cats[:8]):
            rows.append([{"text": f"⏸ 🏷 {truncate(cn, 14)}", "callback_data": f"ba:cp:{idx}:{flt}:{page}"}, {"text": f"▶️ 🏷 {truncate(cn, 14)}", "callback_data": f"ba:cr:{idx}:{flt}:{page}"}])
        rows.append([{"text": "↩️", "callback_data": f"ls:{flt}:{page}"}, self._btn_home()])
        return self._tr.t("batch_title", total=len(torrents), seeding=len(comp), errored=len(errs)), {"inline_keyboard": rows}

    def _handle_batch_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str]) -> None:
        sub = parts[1]
        if sub == "m" and len(parts) >= 4:
            text, markup = self._render_batch_panel(chat_id, parts[2] if parts[2] in _FILTERS else "all", int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        toast, flt, page, wait = self._tr.t("batch_none_affected"), "all", 0, 0.0
        if sub == "pa" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            self._qbt.pause_torrents("all")
            wait = 0.4
            toast = self._tr.t("action_paused_all")
        elif sub == "rs" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            self._qbt.resume_torrents("all")
            wait = 0.4
            toast = self._tr.t("action_resumed_all")
        elif sub == "pc" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            hs = [str(t["hash"]) for t in self._qbt.get_torrents() if float(t.get("progress", 0.0)) >= 1.0 and not is_paused_state(str(t.get("state", "")))]
            if hs:
                self._qbt.pause_torrents(hs)
                wait = 0.3
                toast = self._tr.t("batch_paused_done", count=len(hs))
        elif sub == "re" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            hs = [str(t["hash"]) for t in self._qbt.get_torrents() if t.get("state") in ("error", "missingFiles")]
            if hs:
                self._qbt.recheck_torrents(hs)
                wait = 0.3
                toast = self._tr.t("batch_rechecked_err", count=len(hs))
        elif sub == "ra" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            self._qbt.reannounce_torrents("all")
            toast = self._tr.t("batch_reannounced_all")
        elif sub in ("cp", "cr") and len(parts) >= 5:
            cidx, flt, page = (int(parts[2]) if parts[2].isdigit() else -1), parts[3], (int(parts[4]) if parts[4].isdigit() else 0)
            with self._lock:
                cats = list(self._batch_cats.get(chat_id, []))
            if 0 <= cidx < len(cats):
                cn = cats[cidx]
                hs = [str(t["hash"]) for t in self._qbt.get_torrents(category=cn)]
                if hs:
                    self._qbt.pause_torrents(hs) if sub == "cp" else self._qbt.resume_torrents(hs)
                    wait = 0.3
                    toast = self._tr.t("batch_cat_paused" if sub == "cp" else "batch_cat_resumed", cat=cn, count=len(hs))
        self._ack(cb_id, toast)  # answered at once; the panel follows once qBittorrent has applied it
        if wait:
            time.sleep(wait)
        text, markup = self._render_batch_panel(chat_id, flt, page)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _preset_label(self, kb: int) -> str:
        return "∞" if kb == 0 else (f"{kb // 1024}M" if kb >= 1024 else f"{kb}K")

    def _speed_sources(self) -> list[str]:
        multi = self._multi()
        return list(multi.sources) if multi is not None else []

    def _render_speed_panel(self, admin: bool = True, scope: str = "*") -> tuple[str, dict[str, Any]]:
        """Global speed limits. Operators come from the torrents hub, admins from Settings → Downloads & Speed.
        With several clients, ``scope`` is "*" (all) or a source name, and the limits act on that scope only."""
        multi = self._multi()
        sources = list(multi.sources) if multi is not None else []
        if scope != "*" and scope not in sources:
            scope = "*"
        if scope == "*" or multi is None:
            trf, t_on = self._qbt.get_transfer_info(), self._qbt.get_speed_limits_mode()
        else:
            trf, t_on = multi.source_transfer_info(scope), multi.source_speed_limits_mode(scope)
        unlim = self._tr.t("unlimited")
        ts = self._tr.t("turtle_on" if t_on else "turtle_off")
        text = self._tr.t("speed_msg", dl=format_speed(trf.get("dl_info_speed", 0)), ul=format_speed(trf.get("up_info_speed", 0)), dl_limit=format_limit(trf.get("dl_rate_limit", 0), unlim), ul_limit=format_limit(trf.get("up_rate_limit", 0), unlim), turtle=ts)
        suffix = "" if scope == "*" else f":{scope}"
        rows = []
        if sources:
            scope_lbl = self._tr.t("speed_scope_all") if scope == "*" else source_label(scope)
            text += "\n" + self._tr.t("speed_scope_line", scope=scope_lbl)
            scope_row = [{"text": (f"{'•' if scope == '*' else ''} {self._tr.t('speed_scope_all')}").strip(), "callback_data": "sp:m"}]
            for s in sources:
                mark = "•" if scope == s else ""
                scope_row.append({"text": f"{mark} {source_icon(s)}".strip(), "callback_data": f"sp:m:{s}"})
            rows.append(scope_row)
        rows += [
            [{"text": f"⬇️ {self._preset_label(kb)}", "callback_data": f"sp:dl:{kb}{suffix}"} for kb in _GLOBAL_DL_PRESETS_KB],
            [{"text": f"⬆️ {self._preset_label(kb)}", "callback_data": f"sp:ul:{kb}{suffix}"} for kb in _GLOBAL_UL_PRESETS_KB],
            [{"text": f"🐢 {self._tr.t('btn_turtle_toggle')}: {ts}", "callback_data": f"sp:tu{suffix}"}],
            [self._btn_back("cf:c:dl" if admin else "hb:tr"), self._btn_refresh(f"sp:m{suffix}"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_speed_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str], admin: bool = True) -> None:
        toast = self._tr.t("callback_refreshed")
        act = parts[1]
        # Optional trailing source scope: sp:m:<src>, sp:dl:<kb>:<src>, sp:ul:<kb>:<src>, sp:tu:<src>.
        if act == "m":
            scope = parts[2] if len(parts) >= 3 else "*"
        elif act in ("dl", "ul"):
            scope = parts[3] if len(parts) >= 4 else "*"
        else:  # tu
            scope = parts[2] if len(parts) >= 3 else "*"
        multi = self._multi()
        scoped = multi is not None and scope != "*"
        if act == "dl" and len(parts) >= 3 and parts[2].isdigit():
            if scoped and multi is not None:
                multi.source_set_download_limit(scope, int(parts[2]) * 1024)
            else:
                self._qbt.set_global_download_limit(int(parts[2]) * 1024)
            toast = self._tr.t("speed_updated")
        elif act == "ul" and len(parts) >= 3 and parts[2].isdigit():
            if scoped and multi is not None:
                multi.source_set_upload_limit(scope, int(parts[2]) * 1024)
            else:
                self._qbt.set_global_upload_limit(int(parts[2]) * 1024)
            toast = self._tr.t("speed_updated")
        elif act == "tu":
            if scoped and multi is not None:
                multi.source_toggle_speed_limits_mode(scope)
                on = multi.source_speed_limits_mode(scope)
            else:
                self._qbt.toggle_speed_limits_mode()
                on = self._qbt.get_speed_limits_mode()
            toast = self._tr.t("turtle_toggled_on" if on else "turtle_toggled_off")
        text, markup = self._render_speed_panel(admin, scope)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _handle_speed_command(self, chat_id: int, arg: str, admin: bool = True) -> None:
        if not arg:
            text, markup = self._render_speed_panel(admin)
            self._send_panel(chat_id, text, reply_markup=markup)
            return
        tokens = arg.split()
        if len(tokens) != 2 or tokens[0].lower() not in ("dl", "ul"):
            self._send_msg(chat_id, self._tr.t("speed_usage"))
            return
        try:
            mb_val = float(tokens[1].replace(",", "."))
            if mb_val < 0:
                raise ValueError
        except ValueError:
            self._send_msg(chat_id, self._tr.t("speed_usage"))
            return
        limit_bytes = int(round(mb_val * 1_048_576))
        if tokens[0].lower() == "dl":
            self._qbt.set_global_download_limit(limit_bytes)
        else:
            self._qbt.set_global_upload_limit(limit_bytes)
        text, markup = self._render_speed_panel(admin)
        self._send_panel(chat_id, text, reply_markup=markup)

    def _send_list(self, chat_id: int, flt: str, page: int, is_admin: bool = True) -> None:
        text, markup = self._render_list(flt, page, is_admin=is_admin, sort_code=self._get_sort(chat_id))
        self._send_panel(chat_id, text, reply_markup=markup)

    def _render_list(self, flt: str, page: int, is_admin: bool = True, sort_code: str = "ad") -> tuple[str, dict[str, Any]]:
        api_filter, title_key = _FILTERS.get(flt, (None, "filter_all"))
        title = self._tr.t(title_key)
        sf, sr, sk = _SORT_MODES.get(sort_code, _SORT_MODES["ad"])
        torrents = self._visible(self._qbt.get_torrents(filter_state=api_filter, sort=sf, reverse=sr), mine=flt == "my")
        total = len(torrents)
        _flt_specs = (
            ("all", "📋"),
            ("dl", "⬇️"),
            ("up", "🌱"),
            ("cp", "✅"),
            ("ps", "⏸"),
            ("er", "❌"),
            ("my", "👤"),
        )
        _flt_btns = [
            {
                "text": f"{'• ' if c == flt else ''}{ic} {self._tr.t(_FILTERS[c][1])}",
                "callback_data": f"ls:{c}:0",
            }
            for c, ic in _flt_specs
        ]
        rows: list[list[dict[str, str]]] = [_flt_btns[:4], _flt_btns[4:]]
        if total == 0:
            rows.append(self._nav_row(back="hb:tr", refresh=f"ls:{flt}:0"))
            return self._tr.t("list_empty", title=title), {"inline_keyboard": rows}
        tp = max(1, math.ceil(total / self._per_page))
        page = max(0, min(page, tp - 1))
        st = page * self._per_page
        chunk = torrents[st : st + self._per_page]
        lines = [self._tr.t("list_header", title=title, shown=len(chunk), total=total, page=page + 1, pages=tp), f"🔀 <i>{escape_html(self._tr.t(sk))}</i>", ""]
        for idx, t in enumerate(chunk, start=st + 1):
            p = float(t.get("progress", 0.0))
            pct, srw = p * 100.0, str(t.get("state", ""))
            src_tag = _source_tag(t.get("source"))
            lines.append(f"<b>{idx}.</b>{src_tag} {escape_html(truncate(str(t.get('name', 'Unknown')), 46))}")
            lines.append(f"   {format_state(srw)} | {_colored_torrent_bar(p, srw, 8)} <b>{fmt_pct_sign(pct, 1)}</b> ({format_size(t.get('size', 0))})")
            sp = f"   ⬇️ {format_speed(t.get('dlspeed', 0))}  ⬆️ {format_speed(t.get('upspeed', 0))}"
            if sort_code == "sd":
                sp += f"  🌱 <b>{_format_hours_duration(t.get('seeding_time', 0))}</b>"
            elif sort_code == "rt":
                sp += f"  📊 <b>{fmt_num(float(t.get('ratio', 0.0)), 2)}</b>"
            lines.append(sp + "\n")
            sh = self._remember_hash(str(t.get("hash", "")))
            rows.append([{"text": f"{idx}. {truncate(str(t.get('name', '')), 26)} ({fmt_pct_sign(pct, 1)})", "callback_data": f"dt:{sh}:{flt}:{page}"}])
        # row 1: Sort · Batch
        ft = [{"text": f"🔀 {self._tr.t('btn_sort')}", "callback_data": f"so:m:{flt}:{page}"}]
        if is_admin:
            ft.append({"text": f"⚙️ {self._tr.t('btn_batch')}", "callback_data": f"ba:m:{flt}:{page}"})
        rows.append(ft)
        # row 2 (G): ↩️ Torrents menu · ⬅️ prev page · 🔄 · ➡️ next page · 🏠. Back never pages.
        rows.append(self._nav_row(
            back="hb:tr",
            prev=f"ls:{flt}:{page - 1}" if page > 0 else None,
            refresh=f"ls:{flt}:{page}",
            next=f"ls:{flt}:{page + 1}" if page + 1 < tp else None,
        ))
        return "\n".join(lines).strip(), {"inline_keyboard": rows}

    def _wait_torrent_state(self, short_hash: str, pred: Callable[[dict[str, Any]], bool], timeout_sec: float = 2.0) -> dict[str, Any] | None:
        dl = time.monotonic() + timeout_sec
        latest = None
        while time.monotonic() < dl:
            time.sleep(0.25)
            latest = self._find_by_short_hash(short_hash)
            if latest is None or pred(latest):
                return latest
        return latest

    def _build_detail_view(self, torrent: dict[str, Any], short_hash: str, flt: str, page: int, is_admin: bool, live_remaining: int | None = None) -> tuple[str, dict[str, Any]]:
        state, progress = str(torrent.get("state", "")), float(torrent.get("progress", 0.0))
        full_hash = str(torrent.get("hash", ""))
        src_tag = _source_tag(torrent.get("source"))
        text = self._tr.t(
            "detail_msg", name=escape_html(str(torrent.get("name", "Unknown"))) + src_tag, state=format_state(state), bar=_colored_torrent_bar(progress, state, 10),
            progress=fmt_num(progress * 100.0, 1), downloaded=format_size(torrent.get("completed", 0)), size=format_size(torrent.get("size", 0)),
            dl=format_speed(torrent.get("dlspeed", 0)), ul=format_speed(torrent.get("upspeed", 0)), eta=format_eta(int(torrent.get("eta", -1))),
            ratio=fmt_num(float(torrent.get('ratio', 0.0)), 2), seeds=f"{torrent.get('num_seeds', 0)}/{torrent.get('num_complete', 0)}",
            peers=f"{torrent.get('num_leechs', 0)}/{torrent.get('num_incomplete', 0)}", category=safe_category(torrent.get("category")), save_path=escape_html(str(torrent.get("save_path", ""))),
        )
        ta, st = int(torrent.get("time_active", 0) or 0), int(torrent.get("seeding_time", 0) or 0)
        sd_str = _format_hours_duration(st)
        if self._seed_target_hours > 0:
            tl = str(int(self._seed_target_hours)) if self._seed_target_hours.is_integer() else fmt_num(self._seed_target_hours, 1)
            ap_tag = " [⏸ Auto]" if (self._notifier is not None and self._notifier.is_auto_pause_enabled(full_hash)) else ""
            sd_disp = f"{'✅ ' if (progress >= 0.9999 and st >= int(round(self._seed_target_hours * 3600))) else ''}{sd_str} / {tl}h{ap_tag}"
        else:
            sd_disp = sd_str
        tl_lines = [
            "", self._tr.t("detail_time_added", val=_format_timestamp(torrent.get("added_on"))),
            self._tr.t("detail_time_completed", val=_format_timestamp(torrent.get("completion_on"))),
            self._tr.t("detail_time_leech", leech=_format_hours_duration(max(0, ta - st)), uploaded=format_size(torrent.get("uploaded", 0))),
            self._tr.t("detail_time_seed", seed=sd_disp),
            self._tr.t("detail_time_last", val=_format_timestamp(torrent.get("last_activity"))),
        ]
        if live_remaining is not None:
            tl_lines.extend(["", self._tr.t("live_tracking_banner", sec=max(1, int(live_remaining)))])
        text += "\n" + "\n".join(tl_lines)
        caps = self._caps_for_torrent(torrent)
        top_row = [{"text": f"📂 {self._tr.t('btn_files')}", "callback_data": f"fl:{short_hash}:{flt}:{page}:0"}, {"text": f"📡 {self._tr.t('btn_trackers')}", "callback_data": f"tr:{short_hash}:{flt}:{page}"}]
        if is_admin and self._cap(caps, "peer_management"):
            top_row.append({"text": f"👥 {self._tr.t('btn_peers')}", "callback_data": f"pr:ls:{short_hash}:{flt}:{page}:0"})
        rows: list[list[dict[str, str]]] = [top_row]
        if is_admin:
            pb = {"text": f"▶️ {self._tr.t('btn_resume')}", "callback_data": f"ac:rs:{short_hash}:{flt}:{page}"} if is_paused_state(state) else {"text": f"⏸ {self._tr.t('btn_pause')}", "callback_data": f"ac:ps:{short_hash}:{flt}:{page}"}
            fb = {"text": f"🔄 {self._tr.t('btn_normal_mode')}", "callback_data": f"ac:nf:{short_hash}:{flt}:{page}"} if _is_forced_state(torrent) else {"text": f"⚡ {self._tr.t('btn_force')}", "callback_data": f"ac:fs:{short_hash}:{flt}:{page}"}
            rows.extend(
                [
                    [pb, fb],
                    # Re-announce straight from the detail (enh N, v2.33.2), next to recheck.
                    [{"text": f"🔍 {self._tr.t('btn_recheck')}", "callback_data": f"ac:rc:{short_hash}:{flt}:{page}"},
                     {"text": f"📡 {self._tr.t('btn_reannounce')}", "callback_data": f"ac:ra:{short_hash}:{flt}:{page}"}],
                    [{"text": f"🎚 {self._tr.t('btn_limit')}", "callback_data": f"tl:{short_hash}:{flt}:{page}"},
                     {"text": f"🧰 {self._tr.t('btn_manage')}", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"}],
                ]
            )
        export_row: list[dict[str, Any]] = [
            {"text": f"🧲 {self._tr.t('btn_magnet')}", "callback_data": f"mx:{short_hash}"},
        ]
        if self._cap(caps, "export_torrent"):
            export_row.append({"text": f"📦 {self._tr.t('btn_torrent_file')}", "callback_data": f"tx:{short_hash}"})
        try:  # one tap copies a short magnet (hash + name) without sending a message
            copy_val = short_magnet(full_hash, str(torrent.get("name") or ""))
            export_row.insert(0, {"text": f"📋 {self._tr.t('btn_copy_magnet')}", "copy_text": {"text": copy_val}})
        except ValueError:
            pass
        rows.append(export_row)
        if is_admin and progress > 0:
            rows.append([self._sf_button(short_hash)])
        lb = {"text": f"⏹ {self._tr.t('btn_live_stop')}", "callback_data": f"lv:off:{short_hash}:{flt}:{page}"} if live_remaining is not None else {"text": f"📡 {self._tr.t('btn_live_start')}", "callback_data": f"lv:on:{short_hash}:{flt}:{page}"}
        rows.append([lb, {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"ac:dl:{short_hash}:{flt}:{page}"}] if is_admin else [lb])
        rows.append([{"text": "↩️", "callback_data": f"ls:{flt}:{page}"}, {"text": "🔄", "callback_data": f"dt:{short_hash}:{flt}:{page}"}])
        return text, {"inline_keyboard": rows}

    def _handle_notify_action_callback(
        self, cb_id: str, chat_id: int, action: str, short_hash: str, is_admin: bool
    ) -> None:
        if action in ("tm", "ps", "rs", "dl") and not is_admin:
            self._deny(cb_id)
            return
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        fh = str(torrent["hash"])
        toast: str | None = None
        if action == "tm":
            text, markup = self.render_torrent_manage(torrent, short_hash, "all", 0)
            self._send_panel(chat_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        if action == "dl":
            mk = {
                "inline_keyboard": [
                    [{"text": f"📄 {self._tr.t('btn_del_keep')}", "callback_data": f"dc:k:{short_hash}:all:0"}],
                    [{"text": f"🔥 {self._tr.t('btn_del_files')}", "callback_data": f"dc:f:{short_hash}:all:0"}],
                    [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"dt:{short_hash}:all:0"}],
                ]
            }
            self._send_panel(
                chat_id,
                self._tr.t("delete_confirm_msg", name=escape_html(str(torrent.get("name", "Unknown")))),
                reply_markup=mk,
            )
            self._ack(cb_id)
            return
        if action == "ps":
            self._qbt.pause_torrents(fh)
            toast = self._tr.t("action_paused")
            torrent = self._wait_torrent_state(short_hash, lambda t: is_paused_state(str(t.get("state", "")))) or torrent
        elif action == "rs":
            self._qbt.resume_torrents(fh)
            toast = self._tr.t("action_resumed")
            torrent = self._wait_torrent_state(short_hash, lambda t: not is_paused_state(str(t.get("state", "")))) or torrent
        text, markup = self._build_detail_view(torrent, short_hash, "all", 0, is_admin)
        self._send_panel(chat_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _show_detail(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool, toast: str | None = None, torrent: dict[str, Any] | None = None) -> None:
        if torrent is None:
            torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            text, markup = self._render_list(flt, page, is_admin=is_admin, sort_code=self._get_sort(chat_id))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        text, markup = self._build_detail_view(torrent, short_hash, flt, page, is_admin)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _start_live_track(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool) -> None:
        self._stop_live_track(chat_id)
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        text, markup = self._build_detail_view(torrent, short_hash, flt, page, is_admin, live_remaining=_LIVE_DURATION_SEC)
        tmid = self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, self._tr.t("live_started"))
        inc = float(torrent.get("progress", 0.0)) < 1.0
        sev, tok = threading.Event(), uuid.uuid4().hex[:8]
        with self._lock:
            self._live_tracks[chat_id] = {"token": tok, "msg_id": tmid, "short_hash": short_hash, "stop": sev}

        def _loop() -> None:
            et = time.monotonic() + _LIVE_DURATION_SEC
            try:
                while not sev.is_set() and not self._shutdown_event.is_set():
                    if sev.wait(_LIVE_INTERVAL_SEC) or self._shutdown_event.is_set():
                        return
                    with self._lock:
                        cur = self._live_tracks.get(chat_id)
                        if not cur or cur["token"] != tok or self._last_msg_id.get(chat_id, 0) > tmid:
                            return
                    t = self._find_by_short_hash(short_hash)
                    if t is None:
                        return
                    rem = int(round(et - time.monotonic()))
                    done = rem <= 0 or is_paused_state(str(t.get("state", ""))) or (inc and float(t.get("progress", 0.0)) >= 1.0)
                    nt, nm = self._build_detail_view(t, short_hash, flt, page, is_admin, live_remaining=None if done else rem)
                    if sev.is_set():   # a button was pressed meanwhile: never paint the old view over its screen
                        return
                    self._tg.edit_message_text(chat_id, tmid, nt, reply_markup=nm)
                    if done:
                        return
            except (TelegramError, QBittorrentError):
                pass
            finally:
                with self._lock:
                    cur = self._live_tracks.get(chat_id)
                    if cur and cur["token"] == tok:
                        self._live_tracks.pop(chat_id, None)

        threading.Thread(target=self._lang_bound(_loop), name="qbot-live", daemon=True).start()

    def _show_files(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, is_admin: bool, toast: str | None = None) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        files = self._qbt.get_torrent_files(str(torrent["hash"]))
        tn = escape_html(truncate(str(torrent.get("name", "Unknown")), 44))
        if not files:
            self._update_msg(chat_id, msg_id, self._tr.t("files_empty", name=tn), reply_markup={"inline_keyboard": [[{"text": "↩️", "callback_data": f"dt:{short_hash}:{flt}:{page}"}, {"text": "🔄", "callback_data": f"fl:{short_hash}:{flt}:{page}:0"}]]})
            self._ack(cb_id, toast)
            return
        tp = max(1, math.ceil(len(files) / _FILES_PER_PAGE))
        fpage = max(0, min(fpage, tp - 1))
        st = fpage * _FILES_PER_PAGE
        sel_c = sum(1 for f in files if int(f.get("priority", 1)) > 0)
        lines = [self._tr.t("files_header", name=tn, selected=sel_c, total=len(files), page=fpage + 1, pages=tp), self._tr.t("files_prio_legend"), ""]
        rows: list[list[dict[str, str]]] = []
        for pos, f in enumerate(files[st : st + _FILES_PER_PAGE], start=st):
            fi, ic = int(f.get("index", pos)), _prio_icon(int(f.get("priority", 1)))
            rn, sz, pct = str(f.get("name", f"File {fi}")).split("/")[-1], format_size(f.get("size", 0)), float(f.get("progress", 0.0)) * 100.0
            lines.append(f"{ic} <b>{pos + 1}.</b> {escape_html(truncate(rn, 40))} ({sz} • {fmt_pct_sign(pct, 0)})")
            if is_admin:
                rows.append([{"text": f"{ic} {pos + 1}. {truncate(rn, 26)} ({sz})", "callback_data": f"ft:{short_hash}:{flt}:{page}:{fpage}:{fi}"}])
        if is_admin:
            rows.append([{"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"fa:1:{short_hash}:{flt}:{page}:{fpage}"}, {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"fa:0:{short_hash}:{flt}:{page}:{fpage}"}])
        nav: list[dict[str, str]] = []
        if fpage > 0:
            nav.append({"text": "⬅️", "callback_data": f"fl:{short_hash}:{flt}:{page}:{fpage - 1}"})
        nav.append({"text": "↩️", "callback_data": f"dt:{short_hash}:{flt}:{page}"})
        if fpage + 1 < tp:
            nav.append({"text": "➡️", "callback_data": f"fl:{short_hash}:{flt}:{page}:{fpage + 1}"})
        rows.append(nav)
        self._update_msg(chat_id, msg_id, "\n".join(lines), reply_markup={"inline_keyboard": rows})
        self._ack(cb_id, toast)

    def _toggle_file_priority(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, file_idx: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        fh = str(torrent["hash"])
        cp = next((int(f.get("priority", 1)) for pos, f in enumerate(self._qbt.get_torrent_files(fh)) if int(f.get("index", pos)) == file_idx), 1)
        np, toast = (1, self._tr.t("file_prio_on")) if cp <= 0 else ((6, self._tr.t("file_prio_high")) if cp < 6 else (0, self._tr.t("file_prio_off")))
        self._qbt.set_file_priority(fh, [file_idx], np)
        self._show_files(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, is_admin=True, toast=toast)

    def _set_all_files_priority(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, enable: bool) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        fh = str(torrent["hash"])
        fids = [int(f.get("index", pos)) for pos, f in enumerate(self._qbt.get_torrent_files(fh))]
        if fids:
            self._qbt.set_file_priority(fh, fids, 1 if enable else 0)
        self._show_files(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, is_admin=True, toast=self._tr.t("files_all_on" if enable else "files_all_off"))

    def _show_trackers(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        trks = self._qbt.get_torrent_trackers(str(torrent["hash"]))
        lines = [self._tr.t("trackers_header", name=escape_html(truncate(str(torrent.get("name", "Unknown")), 44)), count=len(trks)), ""]
        if not trks:
            lines.append(self._tr.t("trackers_empty"))
        else:
            for trk in trks[:15]:
                s, p = int(trk.get("num_seeds", -1)), int(trk.get("num_peers", -1))
                lines.append(f"• <code>{safe_tracker_host(str(trk.get('url', '')))}</code>\n  {format_tracker_status(int(trk.get('status', 0)))} | S: <b>{s if s >= 0 else '—'}</b> • P: <b>{p if p >= 0 else '—'}</b>")
                if str(trk.get("msg", "")).strip():
                    lines.append(f"  <i>{escape_html(truncate(str(trk['msg']).strip(), 60))}</i>")
        rows: list[list[dict[str, str]]] = (
            [
                [
                    {"text": f"📡 {self._tr.t('btn_reannounce')}", "callback_data": f"ac:ra:{short_hash}:{flt}:{page}"},
                    {"text": f"➕ {self._tr.t('btn_tm_inject_trk')}", "callback_data": f"tm:tk:{short_hash}:{flt}:{page}"},
                ]
            ]
            if is_admin
            else []
        )
        rows.append([{"text": "↩️", "callback_data": f"dt:{short_hash}:{flt}:{page}"}, {"text": "🔄", "callback_data": f"tr:{short_hash}:{flt}:{page}"}])
        self._update_msg(chat_id, msg_id, "\n".join(lines), reply_markup={"inline_keyboard": rows})
        self._ack(cb_id)

    def _show_torrent_limits(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, toast: str | None = None) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        u = self._tr.t("unlimited")
        text = self._tr.t("tlimit_msg", name=escape_html(truncate(str(torrent.get("name", "Unknown")), 48)), dl_limit=format_limit(torrent.get("dl_limit", 0), u), ul_limit=format_limit(torrent.get("up_limit", 0), u))
        rows = [
            [{"text": f"⬇️ {self._preset_label(kb)}", "callback_data": f"ts:d:{kb}:{short_hash}:{flt}:{page}"} for kb in _TORRENT_PRESETS_KB],
            [{"text": f"⬆️ {self._preset_label(kb)}", "callback_data": f"ts:u:{kb}:{short_hash}:{flt}:{page}"} for kb in _TORRENT_PRESETS_KB],
            [{"text": "↩️", "callback_data": f"dt:{short_hash}:{flt}:{page}"}],
        ]
        self._update_msg(chat_id, msg_id, text, reply_markup={"inline_keyboard": rows})
        self._ack(cb_id, toast)

    def _apply_torrent_limit(self, cb_id: str, chat_id: int, msg_id: int, direction: str, limit_bytes: int, short_hash: str, flt: str, page: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        fh = str(torrent["hash"])
        self._qbt.set_torrent_download_limit(fh, limit_bytes) if direction == "d" else self._qbt.set_torrent_upload_limit(fh, limit_bytes)
        self._show_torrent_limits(cb_id, chat_id, msg_id, short_hash, flt, page, toast=self._tr.t("tlimit_updated"))

    def _run_torrent_action(self, cb_id: str, chat_id: int, msg_id: int, action: str, short_hash: str, flt: str, page: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        fh = str(torrent["hash"])
        if action == "dl":
            mk = {"inline_keyboard": [[{"text": f"📄 {self._tr.t('btn_del_keep')}", "callback_data": f"dc:k:{short_hash}:{flt}:{page}"}], [{"text": f"🔥 {self._tr.t('btn_del_files')}", "callback_data": f"dc:f:{short_hash}:{flt}:{page}"}], [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("delete_confirm_msg", name=escape_html(str(torrent.get("name", "Unknown")))), reply_markup=mk)
            self._ack(cb_id)
            return
        # (toast, qBittorrent call, state the detail page waits for). The press is answered at once;
        # the page is redrawn when qBittorrent shows the new state (at most ~2 s).
        actions: dict[str, tuple[str, Callable[[], Any], Callable[[dict[str, Any]], bool] | None]] = {
            "ps": ("action_paused", lambda: self._qbt.pause_torrents(fh), lambda t: is_paused_state(str(t.get("state", "")))),
            "rs": ("action_resumed", lambda: self._qbt.resume_torrents(fh), lambda t: not is_paused_state(str(t.get("state", "")))),
            "fs": ("action_force_started", lambda: self._qbt.force_start_torrents(fh, value=True), _is_forced_state),
            "nf": ("action_normal_mode", lambda: self._qbt.force_start_torrents(fh, value=False), lambda t: not _is_forced_state(t)),
            "rc": ("action_rechecked", lambda: self._qbt.recheck_torrents(fh), lambda t: str(t.get("state", "")).startswith("checking")),
            "ra": ("action_reannounced", lambda: self._qbt.reannounce_torrents(fh), None),
        }
        spec = actions.get(action)
        if spec is None:
            self._show_detail(cb_id, chat_id, msg_id, short_hash, flt, page, is_admin=True)
            return
        toast_key, call, done = spec
        call()
        self._ack(cb_id, self._tr.t(toast_key))
        upd = self._wait_torrent_state(short_hash, done) if done is not None else None
        self._show_detail("", chat_id, msg_id, short_hash, flt, page, is_admin=True, torrent=upd)

    def _run_delete_confirmed(self, cb_id: str, chat_id: int, msg_id: int, mode: str, short_hash: str, flt: str, page: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        df = mode == "f"
        self._qbt.delete_torrents(str(torrent["hash"]), delete_files=df)
        self._ack(cb_id, self._tr.t("deleted_files" if df else "deleted_keep"))
        # bug D (v2.33.1): wait until qBittorrent has actually dropped the torrent, so the refreshed list
        # is correct (and a later page refills from the next ones) instead of still showing the old entry.
        self._wait_torrent_state(short_hash, lambda _t: False, timeout_sec=3.0)
        with self._lock:
            self._hash_cache.pop(short_hash, None)
        text, markup = self._render_list(flt, page, is_admin=True, sort_code=self._get_sort(chat_id))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
