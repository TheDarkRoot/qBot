"""Torrent management panel: move, rename, category and tags, queue, trackers, seed auto-pause."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.auth import Role
from core.automation import fetch_public_trackers
from core.file_scope import is_inside, open_folders
from core.formatters import safe_category, truncate
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


def _page(raw: str) -> int:
    return int(raw) if raw.isdigit() else 0


class TorrentManageMixin(FeatureBase):
    """Torrent management panel: move, rename, category and tags, queue, trackers, seed auto-pause."""

    def render_torrent_manage(
        self, torrent: dict[str, Any], short_hash: str, flt: str, page: int
    ) -> tuple[str, dict[str, Any]]:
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
        # v2.41.6 layout: no Peers here (it lives on the detail screen); Rename + Auto-reannounce share a row;
        # the queue row (En Üst/Yukarı/Aşağı/En Alt) shows only for a downloading/queued torrent, since queue
        # position has no effect once a torrent is complete/seeding. En Üst / En Alt are icon-only.
        rows: list[list[dict[str, str]]] = [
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
                {"text": f"{'✅' if self._auto_reannounce_active(torrent) else '📡'} {self._tr.t('btn_tm_autoreannounce')}",
                 "callback_data": f"tm:ra:{short_hash}:{flt}:{page}"},
            ],
        ]
        if float(torrent.get("progress", 0.0)) < 1.0:   # downloading / queued only
            rows.append([
                {"text": "⏫", "callback_data": f"tm:qt:{short_hash}:{flt}:{page}"},
                {"text": "🔼", "callback_data": f"tm:qu:{short_hash}:{flt}:{page}"},
                {"text": "🔽", "callback_data": f"tm:qd:{short_hash}:{flt}:{page}"},
                {"text": "⏬", "callback_data": f"tm:qb:{short_hash}:{flt}:{page}"},
            ])
        rows.append([
            {"text": "↩️", "callback_data": f"dt:{short_hash}:{flt}:{page}"},
            {"text": "🔄", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"},
            self._btn_home(),
        ])
        return text, {"inline_keyboard": rows}

    def _render_tm_categories(
        self, chat_id: int, torrent: dict[str, Any], short_hash: str, flt: str, page: int
    ) -> tuple[str, dict[str, Any]]:
        cats = sorted(self._qbt.get_categories().keys())[:20]
        cur_cat = str(torrent.get("category", "")).strip()
        with self._lock:
            self._tm_cats_cache[chat_id] = cats

        rows: list[list[dict[str, str]]] = [
            [
                {
                    "text": f"{'• ' if not cur_cat else ''}{self._tr.t('cat_none')}",
                    "callback_data": f"tm:cs:-1:{short_hash}:{flt}:{page}",
                }
            ]
        ]
        row: list[dict[str, str]] = []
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
            [{"text": "↩️", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"}]
        )
        text = self._tr.t(
            "tm_cat_title",
            name=escape_html(truncate(str(torrent.get("name", "")), 46)),
            current=safe_category(cur_cat),
        )
        return text, {"inline_keyboard": rows}

    def _render_tm_tags(
        self, chat_id: int, torrent: dict[str, Any], short_hash: str, flt: str, page: int
    ) -> tuple[str, dict[str, Any]]:
        all_tags = sorted(set(self._qbt.get_tags()))[:18]
        cur_tags = {
            t.strip() for t in str(torrent.get("tags", "")).split(",") if t.strip()
        }
        merged = sorted(set(all_tags) | cur_tags)[:18]
        with self._lock:
            self._tm_tags_cache[chat_id] = merged

        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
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
            [{"text": "↩️", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"}]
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

    _QUEUE_ACTIONS = {"qt": "top_priority", "qu": "increase_priority", "qd": "decrease_priority", "qb": "bottom_priority"}

    def _handle_tm_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]
    ) -> None:
        sub = parts[1]
        if sub in ("cs", "tt", "ras"):  # tm:<cs|tt|ras>:<index>:<short hash>:<filter>:<page>
            if len(parts) < 6:
                self._ack(cb_id)
                return
            if sub == "ras":
                self._tm_set_reannounce(cb_id, chat_id, msg_id, parts[2], parts[3], parts[4], _page(parts[5]))
                return
            self._tm_pick(cb_id, chat_id, msg_id, sub, parts[2], parts[3], parts[4], _page(parts[5]))
            return
        if len(parts) < 5:  # tm:<action>:<short hash>:<filter>:<page>
            self._ack(cb_id)
            return
        sh, flt, page = parts[2], parts[3], _page(parts[4])
        torrent = self._find_by_short_hash(sh)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        fh = str(torrent["hash"])
        view = (torrent, sh, flt, page)

        if sub in self._QUEUE_ACTIONS:
            getattr(self._qbt, self._QUEUE_ACTIONS[sub])(fh)
            self._tm_redraw(cb_id, chat_id, msg_id, view, self._tr.t("tm_queue_updated"), refresh=True)
        elif sub == "m":
            self._tm_redraw(cb_id, chat_id, msg_id, view)
        elif sub == "ap":
            toast = self._tr.t("off_label")
            if self._notifier is not None:
                toast = self._tr.t("tm_autopause_on" if self._notifier.toggle_torrent_auto_pause(fh) else "tm_autopause_off")
            self._tm_redraw(cb_id, chat_id, msg_id, view, toast)
        elif sub in ("cm", "tg"):
            render = self._render_tm_categories if sub == "cm" else self._render_tm_tags
            text, markup = render(chat_id, torrent, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub in ("ta", "mv"):
            self._tm_ask(cb_id, chat_id, msg_id, user_id, sub, view)
        elif sub == "tk":
            self._ack(cb_id, self._tr.t("tm_trackers_fetching"))
            self._run_bg(self._inject_trackers_bg, chat_id, msg_id, sh, flt, page)
        elif sub == "ra":   # auto re-announce submenu (enh N, v2.33.3)
            text, markup = self._render_tm_reannounce(torrent, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "rax":  # cancel auto re-announce
            if self._notifier is not None:
                self._notifier.cancel_auto_reannounce(fh)
            text, markup = self._render_tm_reannounce(torrent, sh, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("tm_autore_off"))
        else:
            self._ack(cb_id)

    # Auto re-announce presets: (interval_seconds, duration_seconds | None for "until cancelled").
    _REANNOUNCE_PRESETS: tuple[tuple[int, int | None], ...] = (
        (1800, 86400),   # every 30 min for 24 h
        (600, 43200),    # every 10 min for 12 h
        (1800, None),    # every 30 min until cancelled
    )

    def _auto_reannounce_active(self, torrent: dict[str, Any]) -> bool:
        if self._notifier is None:
            return False
        return self._notifier.get_auto_reannounce(str(torrent.get("hash", ""))) is not None

    def _render_tm_reannounce(self, torrent: dict[str, Any], sh: str, flt: str, page: int) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        entry = self._notifier.get_auto_reannounce(str(torrent.get("hash", ""))) if self._notifier is not None else None
        if entry is None:
            status = t("tm_autore_status_off")
        else:
            every = int(float(entry["interval_sec"]) // 60)
            if entry["until_ts"] is None:
                status = t("tm_autore_status_forever", every=every)
            else:
                left = max(0, int((float(entry["until_ts"]) - time.time()) // 60))
                status = t("tm_autore_status_until", every=every, left=left)
        text = t("tm_autore_title", name=escape_html(truncate(str(torrent.get("name", "")), 46)), status=status) + "\n\n" + t("tm_autore_warn")
        labels = (t("tm_autore_p0"), t("tm_autore_p1"), t("tm_autore_p2"))
        rows = [[{"text": f"⏱ {labels[i]}", "callback_data": f"tm:ras:{i}:{sh}:{flt}:{page}"}] for i in range(len(self._REANNOUNCE_PRESETS))]
        if entry is not None:
            rows.append([{"text": f"🛑 {t('btn_tm_autore_cancel')}", "callback_data": f"tm:rax:{sh}:{flt}:{page}"}])
        rows.append([{"text": "↩️", "callback_data": f"tm:m:{sh}:{flt}:{page}"}])
        return text, {"inline_keyboard": rows}

    def _tm_set_reannounce(self, cb_id: str, chat_id: int, msg_id: int, idx_raw: str, sh: str, flt: str, page: int) -> None:
        torrent = self._find_by_short_hash(sh)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        if not idx_raw.isdigit() or not (0 <= int(idx_raw) < len(self._REANNOUNCE_PRESETS)):
            self._ack(cb_id)
            return
        interval, duration = self._REANNOUNCE_PRESETS[int(idx_raw)]
        if self._notifier is not None:
            self._notifier.set_auto_reannounce(str(torrent["hash"]), interval, duration)
        text, markup = self._render_tm_reannounce(torrent, sh, flt, page)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, self._tr.t("tm_autore_on"))

    def _may_move_to(self, user_id: int, path: str) -> bool:
        """Where a torrent may be moved. qBittorrent usually runs as root, so only the owner may name any folder; for
        an operator it is the disks without the system or the bot on them, the download folder and those of the categories."""
        if self._auth.get_role(user_id) is Role.ADMIN:
            return True
        found = [str(s.get("path") or "") for s in self._fm_storages()] + [str(self._default_save_path or "")]
        found += [str((c or {}).get("savePath") or "") for c in self._qbt.get_categories().values()]
        home = self._settings.path.parent if self._settings.path is not None else Path(__file__).resolve().parents[2]
        return path.startswith("/") and is_inside(path, open_folders(found, str(home)))

    def _tm_redraw(
        self, cb_id: str, chat_id: int, msg_id: int, view: tuple[dict[str, Any], str, str, int],
        toast: str | None = None, refresh: bool = False,
    ) -> None:
        torrent, sh, flt, page = view
        if refresh:  # answer at once, give qBittorrent a moment, then show the new state
            self._ack(cb_id, toast)
            cb_id = ""
            time.sleep(0.25)
            torrent = self._find_by_short_hash(sh) or torrent
        text, markup = self.render_torrent_manage(torrent, sh, flt, page)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _tm_ask(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, sub: str, view: tuple[dict[str, Any], str, str, int]
    ) -> None:
        """Ask for a new tag (ta) or a new save path (mv); the answer arrives in _input_tm."""
        torrent, sh, flt, page = view
        meta = {"sh": sh, "flt": flt, "page": page}
        if sub == "ta":
            self._set_pending(chat_id, user_id, "tm:tag", msg_id, meta)
            back, prompt = f"tm:tg:{sh}:{flt}:{page}", self._tr.t("tm_prompt_tag")
        else:
            self._set_pending(chat_id, user_id, "tm:move", msg_id, {**meta, "user_id": user_id})
            back = f"tm:m:{sh}:{flt}:{page}"
            prompt = self._tr.t("tm_prompt_move", current=escape_html(str(torrent.get("save_path", ""))))
        self._update_msg(chat_id, msg_id, prompt, reply_markup={"inline_keyboard": [[self._btn_cancel(back)]]})
        self._ack(cb_id)

    def _tm_pick(self, cb_id: str, chat_id: int, msg_id: int, sub: str, idx_raw: str, sh: str, flt: str, page: int) -> None:
        """A category (cs) or a tag (tt) was picked from the list cached for this chat."""
        torrent = self._find_by_short_hash(sh)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        fh = str(torrent["hash"])
        if sub == "cs":
            with self._lock:
                cats = list(self._tm_cats_cache.get(chat_id, []))
            idx = int(idx_raw) if idx_raw.isdigit() else -1
            self._qbt.set_category(fh, cats[idx] if 0 <= idx < len(cats) else "")
            self._tm_redraw(cb_id, chat_id, msg_id, (torrent, sh, flt, page), self._tr.t("tm_cat_updated"), refresh=True)
            return
        with self._lock:
            tags = list(self._tm_tags_cache.get(chat_id, []))
        self._ack(cb_id, self._tr.t("tm_tags_updated"))
        if idx_raw.isdigit() and int(idx_raw) < len(tags):
            tag = tags[int(idx_raw)]
            current = {t.strip() for t in str(torrent.get("tags", "")).split(",") if t.strip()}
            (self._qbt.remove_tags if tag in current else self._qbt.add_tags)(fh, [tag])
            time.sleep(0.25)
        updated = self._find_by_short_hash(sh) or torrent
        text, markup = self._render_tm_tags(chat_id, updated, sh, flt, page)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _cb_tm(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        self._handle_tm_callback(cb_id, chat_id, msg_id, user_id, parts)

    def _input_tm(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "tm:move":
            sh, flt, page = meta["sh"], meta["flt"], int(meta["page"])
            torrent = self._find_by_short_hash(sh)
            if not torrent:
                return
            banner = ""
            if not cancelled and not self._may_move_to(int(meta["user_id"]), val):
                banner = f"⚠️ {self._tr.t('fm_err_not_allowed')}\n\n"
            elif not cancelled:
                self._qbt.set_location(str(torrent["hash"]), val)
                time.sleep(0.35)
                torrent = self._find_by_short_hash(sh) or torrent
                banner = self._tr.t("tm_moved_ok") + "\n\n"
            text, mk = self.render_torrent_manage(torrent, sh, flt, page)
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return

        if field == "tm:tag":
            sh, flt, page = meta["sh"], meta["flt"], int(meta["page"])
            torrent = self._find_by_short_hash(sh)
            if not torrent:
                return
            if not cancelled:
                self._qbt.add_tags(str(torrent["hash"]), val)
                time.sleep(0.25)
                torrent = self._find_by_short_hash(sh) or torrent
            text, mk = self._render_tm_tags(chat_id, torrent, sh, flt, page)
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=mk)
            return
