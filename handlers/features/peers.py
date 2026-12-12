"""Peer list with IP ban, and torrent rename."""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Any

from core.formatters import fmt_pct_sign, format_speed, truncate
from handlers.features._shared import _PEERS_PER_PAGE, FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class PeersMixin(FeatureBase):
    """Peer list with IP ban, and torrent rename."""

    def _render_peers(
        self, chat_id: int, torrent: dict[str, Any], sh: str, flt: str, page: int, ppage: int
    ) -> tuple[str, dict[str, Any]]:
        fh = str(torrent["hash"])
        raw = self._qbt.get_torrent_peers(fh)
        peers_map = raw.get("peers") if isinstance(raw, dict) else {}
        plist: list[dict[str, Any]] = []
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
        with self._lock:
            self._peers_cache[chat_id] = plist

        tname = escape_html(truncate(str(torrent.get("name", "Unknown")), 44))
        if not plist:
            mk = {
                "inline_keyboard": [
                    [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{sh}:{flt}:{page}"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"pr:ls:{sh}:{flt}:{page}:0"}]
                ]
            }
            return self._tr.t("pr_empty", name=tname), mk

        tp = max(1, math.ceil(len(plist) / _PEERS_PER_PAGE))
        ppage = max(0, min(ppage, tp - 1))
        st = ppage * _PEERS_PER_PAGE
        lines = [self._tr.t("pr_header", name=tname, count=len(plist), page=ppage + 1, pages=tp), ""]
        rows: list[list[dict[str, str]]] = []
        for idx, p in enumerate(plist[st : st + _PEERS_PER_PAGE], start=st):
            cc = f"[{p['country']}] " if p["country"] else ""
            lines.append(
                f"<b>{idx + 1}.</b> {cc}<code>{escape_html(p['addr'])}</code> ({fmt_pct_sign(p['progress'] * 100.0, 0)})\n"
                f"   💻 {escape_html(truncate(p['client'], 26))} | ⬇️ {format_speed(p['dl'])} ⬆️ {format_speed(p['ul'])}"
            )
            rows.append([{"text": f"🚫 Ban {idx + 1}. {truncate(p['addr'], 22)}", "callback_data": f"pr:bn:{sh}:{flt}:{page}:{ppage}:{idx}"}])

        nav: list[dict[str, str]] = []
        if ppage > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"pr:ls:{sh}:{flt}:{page}:{ppage - 1}"})
        nav.append({"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{sh}:{flt}:{page}"})
        if ppage + 1 < tp:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"pr:ls:{sh}:{flt}:{page}:{ppage + 1}"})
        rows.append(nav)
        rows.append([{"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"pr:ls:{sh}:{flt}:{page}:{ppage}"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _cb_pr(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub, sh, flt = parts[1], parts[2], parts[3]
        page = int(parts[4]) if parts[4].isdigit() else 0
        torrent = self._find_by_short_hash(sh)
        if not torrent:
            self._ack(cb_id, self._tr.t("torrent_not_found"), alert=True)
            return
        if sub == "ls":
            ppage = int(parts[5]) if len(parts) >= 6 and parts[5].isdigit() else 0
            t, mk = self._render_peers(chat_id, torrent, sh, flt, page, ppage)
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "bn" and len(parts) >= 7:
            ppage = int(parts[5]) if parts[5].isdigit() else 0
            pidx = int(parts[6]) if parts[6].isdigit() else -1
            with self._lock:
                plist = list(self._peers_cache.get(chat_id, []))
            if 0 <= pidx < len(plist):
                addr = plist[pidx]["addr"]
                self._qbt.ban_peers([addr])
                self._ack(cb_id, self._tr.t("pr_banned", peer=addr))
                time.sleep(0.3)
                t, mk = self._render_peers(chat_id, torrent, sh, flt, page, ppage)
                self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            else:
                self._ack(cb_id)
        elif sub == "rn":
            self._set_pending(chat_id, user_id, "pr:rn", msg_id, {"sh": sh, "flt": flt, "page": page})
            mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"tm:m:{sh}:{flt}:{page}"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("rn_prompt", current=escape_html(str(torrent.get("name", "")))), reply_markup=mk)
            self._ack(cb_id)

    def _input_pr(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "pr:rn":
            sh, flt, page = meta["sh"], meta["flt"], int(meta["page"])
            torrent = self._find_by_short_hash(sh)
            if not torrent:
                return
            banner = ""
            if not cancelled:
                self._qbt.rename_torrent(str(torrent["hash"]), val)
                time.sleep(0.3)
                torrent = self._find_by_short_hash(sh) or torrent
                banner = self._tr.t("rn_done") + "\n\n"
            t, mk = self.render_torrent_manage(torrent, sh, flt, page)
            self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
            return
