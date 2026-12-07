"""Disa aktarma: magnet, .torrent ve torrent listesi yedegi."""

from __future__ import annotations

import re

from api.qbittorrent import QBittorrentError
from core.formatters import format_size, truncate
from core.magnet import COPY_TEXT_LIMIT, build_magnet, short_magnet
from handlers.router_parts.base import RouterContext
from monitor.maintenance import build_export_backup
from telegram.client import escape_html


class ExportMixin(RouterContext):
    """Disa aktarma: magnet, .torrent ve torrent listesi yedegi."""


    # ---- Magnet / .torrent (v2.14.0) ----

    def _send_magnet_message(self, chat_id: int, name: str, info_hash: str, full_magnet: str) -> None:
        body = full_magnet
        header = self._tr.t("mx_msg", name=escape_html(truncate(name or info_hash, 80)))
        if len(header) + len(body) > 3800:
            body = build_magnet(info_hash, name)
        copy_val = full_magnet if len(full_magnet) <= COPY_TEXT_LIMIT else short_magnet(info_hash, name)
        copy_lbl = "btn_copy" if copy_val == full_magnet else "btn_copy_short"
        markup = {"inline_keyboard": [[{"text": f"📋 {self._tr.t(copy_lbl)}", "copy_text": {"text": copy_val}}]]}
        self._send_msg(chat_id, f"{header}\n\n<code>{escape_html(body)}</code>", reply_markup=markup)

    def _handle_torrent_export_callback(self, cb_id: str, chat_id: int, kind: str, short_hash: str) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        fh = str(torrent.get("hash") or "")
        name = str(torrent.get("name") or fh[:12])
        if kind == "mx":
            uri = str(torrent.get("magnet_uri") or "")
            try:
                full = uri if uri.startswith("magnet:?") else build_magnet(fh, name)
            except ValueError:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
                return
            self._send_magnet_message(chat_id, name, fh, full)
            self._tg.answer_callback_query(cb_id)
            return
        try:
            data = self._qbt.export_torrent(fh)
        except QBittorrentError as exc:
            msg = str(exc)
            key = "tx_no_meta" if "409" in msg else ("tx_unsupported" if "404" in msg or "405" in msg else None)
            self._tg.answer_callback_query(cb_id, text=self._tr.t(key) if key else msg[:180], show_alert=True)
            return
        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" ._")[:80] or fh[:12]
        self._tg.answer_callback_query(cb_id, text=self._tr.t("export_preparing"))
        res = self._tg.send_document(
            chat_id=chat_id,
            filename=f"{safe}.torrent",
            content=data,
            caption=self._tr.t("tx_caption", name=escape_html(truncate(name, 80)), size=format_size(len(data))),
        )
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, int(res["message_id"]))

    def _send_export_backup(self, chat_id: int) -> None:
        fn, content, cnt = build_export_backup(self._qbt)
        if cnt == 0:
            self._send_msg(chat_id, self._tr.t("export_empty"))
            return
        res = self._tg.send_document(chat_id=chat_id, filename=fn, content=content, caption=self._tr.t("export_caption", count=cnt, size=format_size(len(content))))
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, res["message_id"])
