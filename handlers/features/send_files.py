"""Send finished files of a torrent to the chat (Telegram allows bots files of up to 50 MB).

Only completed files that exist on this device are offered; the path qBittorrent reports must stay
inside the torrent's save folder. The upload is streamed from disk (never read into memory).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from core.formatters import format_size, truncate
from handlers.features._shared import FeatureBase
from telegram.client import MAX_UPLOAD_BYTES, escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

_PER_PAGE = 8


def resolve_file(save_path: str, relative: str) -> str | None:
    """The absolute path of a torrent file, or None if it leaves the save folder or is not a file."""
    if not save_path or not relative:
        return None
    base = os.path.realpath(save_path)
    full = os.path.realpath(os.path.join(base, relative))
    try:
        if os.path.commonpath([base, full]) != base:
            return None
    except ValueError:
        return None
    return full if os.path.isfile(full) else None


class SendFilesMixin(FeatureBase):
    """📤 in the torrent details: pick a finished file and receive it in the chat."""

    def _sf_files(self, torrent: dict[str, Any]) -> list[dict[str, Any]]:
        files = [dict(f) for f in self._qbt.get_torrent_files(str(torrent["hash"])) or []]
        for position, f in enumerate(files):
            f.setdefault("index", position)   # qBittorrent before 4.4 did not report the file index
        return [f for f in files if float(f.get("progress") or 0) >= 1.0 and 0 < int(f.get("size") or 0) <= MAX_UPLOAD_BYTES]

    def render_send_files(self, torrent: dict[str, Any], short_hash: str, page: int = 0) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        files = self._sf_files(torrent)
        pages = max(1, (len(files) + _PER_PAGE - 1) // _PER_PAGE)
        page = max(0, min(page, pages - 1))
        chunk = files[page * _PER_PAGE:(page + 1) * _PER_PAGE]
        lines = [t("sf_title", name=escape_html(truncate(str(torrent.get("name") or ""), 60)))]
        if not files:
            lines.append(t("sf_none"))
        rows: list[list[dict[str, str]]] = []
        buttons = []
        for n, f in enumerate(chunk, start=page * _PER_PAGE + 1):
            name = os.path.basename(str(f.get("name") or ""))
            lines.append(f"{n}. {escape_html(truncate(name, 60))} · {format_size(int(f.get('size') or 0))}")
            buttons.append({"text": f"📤 {n}", "callback_data": f"sf:s:{short_hash}:{int(f['index'])}"})
        rows.extend(buttons[i:i + 4] for i in range(0, len(buttons), 4))
        if pages > 1:
            nav = []
            if page > 0:
                nav.append({"text": "◀️", "callback_data": f"sf:l:{short_hash}:{page - 1}"})
            nav.append({"text": f"{page + 1}/{pages}", "callback_data": f"sf:l:{short_hash}:{page}"})
            if page < pages - 1:
                nav.append({"text": "▶️", "callback_data": f"sf:l:{short_hash}:{page + 1}"})
            rows.append(nav)
        rows.append([self._btn_back(f"dt:{short_hash}:all:0"), self._btn_home()])
        lines.append("")
        lines.append(t("sf_hint"))
        return "\n".join(lines), {"inline_keyboard": rows}

    def _cb_sf(self, ctx: CallbackCtx) -> None:
        parts, t = ctx.parts, self._tr.t
        sub = parts[1]
        torrent = self._find_by_short_hash(parts[2]) if len(parts) >= 3 else None
        if not torrent:
            self._ack(ctx.cb_id, t("torrent_not_found"), alert=True)
            return
        if sub == "l":
            page = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 0
            text, markup = self.render_send_files(torrent, parts[2], page)
            self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
            self._ack(ctx.cb_id)
            return
        if sub == "s" and len(parts) >= 4 and parts[3].isdigit():
            index = int(parts[3])
            match = next((f for f in self._sf_files(torrent) if int(f.get("index", -1)) == index), None)
            path = resolve_file(str(torrent.get("save_path") or ""), str(match.get("name") or "")) if match else None
            if not path:
                self._ack(ctx.cb_id, t("sf_missing"), alert=True)
                return
            self._ack(ctx.cb_id, t("sf_uploading"))
            self._audit.record(ctx.user_id, "sf:send", "ok", os.path.basename(path)[:80])
            self._run_bg(self._sf_upload_bg, ctx.chat_id, path)
            return
        self._ack(ctx.cb_id)

    def _sf_upload_bg(self, chat_id: int, path: str) -> None:
        name = os.path.basename(path)
        res = self._tg.send_document_file(chat_id, path, name, caption=f"📤 {escape_html(name)}")
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, int(res["message_id"]))

    def _sf_button(self, short_hash: str) -> dict[str, str]:
        return {"text": f"📤 {self._tr.t('btn_send_files')}", "callback_data": f"sf:l:{short_hash}:0"}



