"""Telegram File Manager (v2.35): browse the filesystem, download files, and rename/move/delete.

Buttons carry an entry's index in the current listing, never a path, so deep paths never overflow Telegram's
64-byte callback_data. The per-chat state (core/filemanager.FileManager does the real work) holds the current
directory, its entries, the page, and an optional "move source". Admin-only; destructive actions confirm."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.filemanager import FileManagerError
from core.formatters import format_size, truncate
from handlers.features._shared import FeatureBase
from telegram.client import TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

FM_PER_PAGE = 10
# Telegram bots can send documents up to 50 MB; above that we tell the user to use the web manager.
FM_MAX_DOWNLOAD = 50 * 1024 * 1024


class FileManagerMixin(FeatureBase):
    """Filesystem browser for Telegram."""

    # ---- state ----

    def _fm_get(self, chat_id: int) -> dict[str, Any]:
        with self._lock:
            return self._fm_state.setdefault(chat_id, {"dir": self._filemanager.default_dir(), "entries": [], "page": 0, "move_src": ""})

    def _fm_load(self, chat_id: int, path: str, page: int = 0) -> tuple[bool, str]:
        """Point the browser at a directory. Returns (ok, error_code)."""
        try:
            real, entries = self._filemanager.list_dir(path)
        except FileManagerError as exc:
            return False, exc.code
        st = self._fm_get(chat_id)
        st["dir"], st["entries"], st["page"] = real, entries, page
        return True, ""

    # ---- rendering ----

    def render_filemanager(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        st = self._fm_get(chat_id)
        ok, code = self._fm_load(chat_id, st["dir"])
        if not ok:
            ok, code = self._fm_load(chat_id, self._filemanager.default_dir())
            if not ok:
                return self._tr.t("fm_error", error=self._fm_err(code)), {"inline_keyboard": [[self._btn_back("hb:sy"), self._btn_home()]]}
        return self._fm_render(chat_id)

    def _fm_render(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        st = self._fm_get(chat_id)
        entries: list[Any] = st["entries"]
        total_pages = max(1, (len(entries) + FM_PER_PAGE - 1) // FM_PER_PAGE)
        page = max(0, min(int(st["page"]), total_pages - 1))
        st["page"] = page
        start = page * FM_PER_PAGE
        shown = entries[start : start + FM_PER_PAGE]
        n_dirs = sum(1 for e in entries if e.is_dir)
        lines = [self._tr.t("fm_header", path=escape_html(truncate(st["dir"], 50)))]
        lines.append(self._tr.t("fm_counts", dirs=n_dirs, files=len(entries) - n_dirs, page=page + 1, pages=total_pages))
        if st.get("move_src"):
            lines.append("\n" + self._tr.t("fm_move_pending", name=escape_html(truncate(_basename(st["move_src"]), 40))))
        if not self._filemanager.allow_write:
            lines.append(self._tr.t("fm_readonly_note"))
        lines.append("")

        rows: list[list[dict[str, str]]] = []
        if st.get("move_src"):
            rows.append([{"text": f"📥 {self._tr.t('btn_fm_paste')}", "callback_data": "fm:mvh"},
                         {"text": f"✖️ {self._tr.t('btn_cancel')}", "callback_data": "fm:mvx"}])
        for pos, e in enumerate(shown, start=start):
            icon = "📁" if e.is_dir else ("🔗" if e.is_link else "📄")
            size = "" if e.is_dir else f" ({format_size(e.size)})"
            lines.append(f"{icon} <b>{pos + 1}.</b> {escape_html(truncate(e.name, 44))}{size}")
            label = f"{icon} {pos + 1}. {truncate(e.name, 22)}"
            cd = f"fm:cd:{pos}" if e.is_dir else f"fm:vw:{pos}"
            rows.append([{"text": label, "callback_data": cd},
                         {"text": "⋯", "callback_data": f"fm:vw:{pos}"}])
        nav: list[dict[str, str]] = []
        if page > 0:
            nav.append(self._btn_prev(f"fm:pg:{page - 1}"))
        nav.append({"text": "⬆️", "callback_data": "fm:up"})
        if page + 1 < total_pages:
            nav.append(self._btn_next(f"fm:pg:{page + 1}"))
        rows.append(nav)
        tools = [{"text": "🔄", "callback_data": "fm:rf"}]
        if self._filemanager.allow_write:
            tools.insert(0, {"text": f"➕ {self._tr.t('btn_fm_mkdir')}", "callback_data": "fm:mkd"})
        rows.append(tools)
        rows.append([self._btn_back("hb:sy"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _fm_entry_view(self, chat_id: int, idx: int) -> tuple[str, dict[str, Any]]:
        st = self._fm_get(chat_id)
        entries = st["entries"]
        if not (0 <= idx < len(entries)):
            return self._fm_render(chat_id)
        e = entries[idx]
        kind = self._tr.t("fm_type_dir" if e.is_dir else "fm_type_file")
        text = self._tr.t("fm_entry_msg", name=escape_html(e.name), type=kind,
                          size=format_size(e.size) if not e.is_dir else "—",
                          mtime=_fmt_mtime(e.mtime), path=escape_html(truncate(e.path, 54)))
        rows: list[list[dict[str, str]]] = []
        if e.is_dir:
            rows.append([{"text": f"📂 {self._tr.t('btn_fm_open')}", "callback_data": f"fm:cd:{idx}"}])
        else:
            rows.append([{"text": f"⬇️ {self._tr.t('btn_fm_download')}", "callback_data": f"fm:dl:{idx}"}])
        if self._filemanager.allow_write:
            rows.append([{"text": f"✏️ {self._tr.t('btn_fm_rename')}", "callback_data": f"fm:rn:{idx}"},
                         {"text": f"📦 {self._tr.t('btn_fm_move')}", "callback_data": f"fm:mv:{idx}"}])
            rows.append([{"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"fm:del:{idx}"}])
        rows.append([self._btn_back("fm:rf"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    # ---- dispatch ----

    def _cb_fm(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        if not self._fm_enabled:
            self._ack(cb_id, self._tr.t("fm_disabled"), alert=True)
            return
        sub = parts[1]
        idx = int(parts[2]) if len(parts) >= 3 and parts[2].lstrip("-").isdigit() else -1

        if sub == "m":
            self._fm_get(chat_id)["dir"] = self._filemanager.default_dir()
            self._fm_show(chat_id, msg_id, cb_id)
        elif sub == "rf":
            self._fm_show(chat_id, msg_id, cb_id)
        elif sub == "pg" and idx >= 0:
            self._fm_get(chat_id)["page"] = idx
            t, mk = self._fm_render(chat_id)
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "up":
            st = self._fm_get(chat_id)
            self._fm_load(chat_id, self._filemanager.parent_of(st["dir"]))
            self._fm_show(chat_id, msg_id, cb_id)
        elif sub == "cd" and idx >= 0:
            self._fm_enter(chat_id, msg_id, cb_id, idx)
        elif sub == "vw" and idx >= 0:
            t, mk = self._fm_entry_view(chat_id, idx)
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "dl" and idx >= 0:
            self._fm_download(ctx, idx)
        elif sub == "rn" and idx >= 0:
            self._fm_prompt_rename(chat_id, user_id, msg_id, cb_id, idx)
        elif sub == "mkd":
            self._set_pending(chat_id, user_id, "fm:mkdir", msg_id)
            self._update_msg(chat_id, msg_id, self._tr.t("fm_prompt_mkdir"), reply_markup={"inline_keyboard": [[self._btn_cancel("fm:rf")]]})
            self._ack(cb_id)
        elif sub == "mv" and idx >= 0:
            self._fm_mark_move(chat_id, msg_id, cb_id, idx)
        elif sub == "mvx":
            self._fm_get(chat_id)["move_src"] = ""
            self._fm_show(chat_id, msg_id, cb_id, toast=self._tr.t("fm_move_cancelled"))
        elif sub == "mvh":
            self._fm_paste(chat_id, msg_id, cb_id)
        elif sub == "del" and idx >= 0:
            self._fm_confirm_delete(chat_id, msg_id, cb_id, idx)
        elif sub == "dy" and idx >= 0:
            recursive = len(parts) >= 4 and parts[3] == "1"
            self._fm_do_delete(chat_id, msg_id, cb_id, idx, recursive)
        else:
            self._ack(cb_id)

    # ---- actions ----

    def _fm_show(self, chat_id: int, msg_id: int, cb_id: str, toast: str = "") -> None:
        t, mk = self.render_filemanager(chat_id)
        self._update_msg(chat_id, msg_id, t, reply_markup=mk)
        self._ack(cb_id, toast or None)

    def _fm_entry_at(self, chat_id: int, idx: int) -> Any:
        entries = self._fm_get(chat_id)["entries"]
        return entries[idx] if 0 <= idx < len(entries) else None

    def _fm_enter(self, chat_id: int, msg_id: int, cb_id: str, idx: int) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None or not e.is_dir:
            self._ack(cb_id)
            return
        ok, code = self._fm_load(chat_id, e.path)
        if not ok:
            self._ack(cb_id, self._fm_err(code), alert=True)
            return
        self._fm_show(chat_id, msg_id, cb_id)

    def _fm_download(self, ctx: CallbackCtx, idx: int) -> None:
        chat_id, cb_id = ctx.chat_id, ctx.cb_id
        e = self._fm_entry_at(chat_id, idx)
        if e is None or e.is_dir:
            self._ack(cb_id)
            return
        try:
            real, size = self._filemanager.open_for_download(e.path, max_bytes=FM_MAX_DOWNLOAD)
            with open(real, "rb") as fh:
                content = fh.read()
        except FileManagerError as exc:
            self._ack(cb_id, self._fm_err(exc.code), alert=True)
            return
        except OSError as exc:
            self._ack(cb_id, self._tr.t("fm_error", error=escape_html(str(exc)[:120])), alert=True)
            return
        self._ack(cb_id, self._tr.t("fm_sending"))
        try:
            self._tg.send_document(chat_id=chat_id, filename=e.name, content=content,
                                   caption=self._tr.t("fm_dl_caption", name=escape_html(truncate(e.name, 60)), size=format_size(size)))
        except TelegramError as exc:
            self._send_msg(chat_id, self._tr.t("fm_error", error=escape_html(str(exc)[:120])))

    def _fm_prompt_rename(self, chat_id: int, user_id: int, msg_id: int, cb_id: str, idx: int) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        self._set_pending(chat_id, user_id, "fm:rename", msg_id, {"path": e.path})
        self._update_msg(chat_id, msg_id, self._tr.t("fm_prompt_rename", name=escape_html(e.name)),
                         reply_markup={"inline_keyboard": [[self._btn_cancel("fm:rf")]]})
        self._ack(cb_id)

    def _fm_mark_move(self, chat_id: int, msg_id: int, cb_id: str, idx: int) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        self._fm_get(chat_id)["move_src"] = e.path
        self._fm_show(chat_id, msg_id, cb_id, toast=self._tr.t("fm_move_marked", name=truncate(e.name, 30)))

    def _fm_paste(self, chat_id: int, msg_id: int, cb_id: str) -> None:
        st = self._fm_get(chat_id)
        src = st.get("move_src") or ""
        if not src:
            self._ack(cb_id)
            return
        try:
            self._filemanager.move(src, st["dir"])
        except FileManagerError as exc:
            self._ack(cb_id, self._fm_err(exc.code), alert=True)
            return
        st["move_src"] = ""
        self._fm_show(chat_id, msg_id, cb_id, toast=self._tr.t("fm_moved"))

    def _fm_confirm_delete(self, chat_id: int, msg_id: int, cb_id: str, idx: int) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        recursive = 1 if e.is_dir else 0
        text = self._tr.t("fm_delete_ask", name=escape_html(e.name)) + (
            "\n" + self._tr.t("fm_delete_dir_warn") if e.is_dir else "")
        rows = [[{"text": f"🗑 {self._tr.t('btn_confirm_delete')}", "callback_data": f"fm:dy:{idx}:{recursive}"}],
                [{"text": f"✖️ {self._tr.t('btn_cancel')}", "callback_data": f"fm:vw:{idx}"}]]
        self._update_msg(chat_id, msg_id, text, reply_markup={"inline_keyboard": rows})
        self._ack(cb_id)

    def _fm_do_delete(self, chat_id: int, msg_id: int, cb_id: str, idx: int, recursive: bool) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        try:
            self._filemanager.delete(e.path, recursive=recursive)
        except FileManagerError as exc:
            self._ack(cb_id, self._fm_err(exc.code), alert=True)
            return
        self._fm_load(chat_id, self._fm_get(chat_id)["dir"])
        self._fm_show(chat_id, msg_id, cb_id, toast=self._tr.t("fm_deleted"))

    # ---- text input (rename, mkdir) ----

    def _input_fm(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        banner = ""
        if not cancelled and val:
            try:
                if field == "fm:rename":
                    self._filemanager.rename(str(meta.get("path") or ""), val.strip())
                    banner = self._tr.t("fm_renamed") + "\n\n"
                elif field == "fm:mkdir":
                    self._filemanager.make_dir(self._fm_get(chat_id)["dir"], val.strip())
                    banner = self._tr.t("fm_created") + "\n\n"
            except FileManagerError as exc:
                banner = self._tr.t("fm_error", error=self._fm_err(exc.code)) + "\n\n"
        self._fm_load(chat_id, self._fm_get(chat_id)["dir"])
        t, mk = self._fm_render(chat_id)
        self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)

    # ---- helpers ----

    def _fm_err(self, code: str) -> str:
        return self._tr.t(f"fm_err_{code}") if _has_key(self._tr, f"fm_err_{code}") else code


def _basename(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1] or path


def _fmt_mtime(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else "—"
    except (ValueError, OSError, OverflowError):
        return "—"


def _has_key(tr: Any, key: str) -> bool:
    try:
        return tr.t(key) != key
    except Exception:
        return False
