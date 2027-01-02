"""Telegram File Manager (v2.37 redesign): storages-first, two columns, a "…" action menu per item, a
trash bin, and a 3+3 bottom navigation.

Opening the File Manager shows the connected storages (like "This PC"); picking one browses it. Folders and
files are laid out two per row; tapping any of them opens its action menu (open/download, rename, move, copy,
delete-to-trash). Deletes go to a per-filesystem trash and can be restored. Buttons carry an item's index in
the current listing, never a path, so deep paths never overflow Telegram's callback limit. Admin-only.
"""

from __future__ import annotations

import secrets
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.config import ConfigError
from core.file_scope import touches
from core.filemanager import FileManagerError
from core.formatters import format_size, truncate
from handlers.features._shared import FeatureBase
from monitor.system_info import discover_storage_mounts
from telegram.client import TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

FM_PER_PAGE = 12          # 6 rows of 2
FM_MAX_DOWNLOAD = 50 * 1024 * 1024   # at/above this a file is offered as a link, never sent through Telegram
FM_SEND_RETRIES = 3               # attempts per document before giving up (v2.42.0, D1)
FM_SEND_BACKOFF = 2.0             # seconds; multiplied by the attempt number between retries


class FileManagerMixin(FeatureBase):
    """Filesystem browser for Telegram."""

    # ---- state ----

    def _fm_get(self, chat_id: int) -> dict[str, Any]:
        with self._lock:
            return self._fm_state.setdefault(chat_id, {"dir": "", "entries": [], "page": 0, "clip": None})

    def _fm_storages(self) -> list[dict[str, Any]]:
        pref = str(getattr(self, "_default_save_path", "") or "")
        try:
            return discover_storage_mounts(explicit_paths=[pref] if pref else None, preferred_path=pref)
        except OSError:
            return []

    def _fm_load(self, chat_id: int, path: str) -> tuple[bool, str]:
        try:
            real, entries = self._filemanager.list_dir(path)
        except FileManagerError as exc:
            return False, exc.code
        st = self._fm_get(chat_id)
        st["dir"], st["entries"], st["page"] = real, entries, 0
        return True, ""

    # ---- rendering ----

    def render_filemanager(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        st = self._fm_get(chat_id)
        if not st.get("dir"):
            return self._fm_storages_view(chat_id)
        ok, _code = self._fm_load(chat_id, st["dir"])
        if not ok:
            return self._fm_storages_view(chat_id)
        return self._fm_dir_view(chat_id)

    def _fm_storages_view(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        st = self._fm_get(chat_id)
        st["dir"] = ""
        storages = self._fm_storages()
        st["storages"] = storages
        lines = [self._tr.t("fm_storages_title"), ""]
        rows: list[list[dict[str, str]]] = []
        t = self._tr.t
        for i, s in enumerate(storages):
            # discover_storage_mounts reports usage as "used_pct" (float); earlier this read a non-existent
            # "percent" key, so every disk showed %0 (fixed v2.41.1).
            pct = round(float(s.get("used_pct", 0) or 0))
            name = truncate(_clean_storage_name(s), 20)   # short, clean name (v2.41.6, A6)
            total = int(s.get("total", 0) or 0)
            used = int(s.get("used", 0) or 0)
            free = int(s.get("free", 0) or 0)
            # v2.41.6 (A6): numbered name (no 💾 prefix), colored bar (green→yellow→red), capacity/used/free.
            lines.append(f"<b>{i + 1}.</b> <b>{escape_html(name)}</b>  {_colored_disk_bar(pct)} %{pct}")
            lines.append(f"   {t('fm_cap')}: {format_size(total)} · {t('fm_used')}: {format_size(used)} · {t('fm_free')}: {format_size(free)}")
            rows.append([{"text": f"{i + 1}. {name} (%{pct})", "callback_data": f"fm:st:{i}"}])
        if not storages:
            lines.append(self._tr.t("fm_no_storage"))
            rows.append([{"text": f"/ {self._tr.t('btn_fm_open')}", "callback_data": "fm:st:/"}])
        # Trash as an icon-only button in the bottom row (user request: "sadece simge"), count shown
        # as a bare number beside the icon rather than the "Trash" label.
        n_trash = len(self._fm_trash_items())
        rows.append([{"text": f"🗑 {n_trash}" if n_trash else "🗑", "callback_data": "fm:tr"},
                     self._btn_refresh("fm:m"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _fm_dir_view(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        st = self._fm_get(chat_id)
        entries: list[Any] = st["entries"]
        total_pages = max(1, (len(entries) + FM_PER_PAGE - 1) // FM_PER_PAGE)
        page = max(0, min(int(st["page"]), total_pages - 1))
        st["page"] = page
        shown = entries[page * FM_PER_PAGE : page * FM_PER_PAGE + FM_PER_PAGE]
        n_dirs = sum(1 for e in entries if e.is_dir)
        lines = [self._tr.t("fm_header", path=escape_html(truncate(st["dir"], 48)))]
        lines.append(self._tr.t("fm_counts", dirs=n_dirs, files=len(entries) - n_dirs, page=page + 1, pages=total_pages))
        clip = st.get("clip")
        if clip:
            op = self._tr.t("fm_clip_move" if clip[1] == "mv" else "fm_clip_copy")
            lines.append(self._tr.t("fm_clip_line", op=op, name=escape_html(truncate(_basename(clip[0]), 36))))
        if not self._filemanager.allow_write:
            lines.append(self._tr.t("fm_readonly_note"))

        rows: list[list[dict[str, str]]] = []
        if clip:
            rows.append([{"text": f"📥 {self._tr.t('btn_fm_paste')}", "callback_data": "fm:pst"},
                         {"text": f"✖️ {self._tr.t('btn_cancel')}", "callback_data": "fm:clx"}])
        pair: list[dict[str, str]] = []
        for pos, e in enumerate(shown, start=page * FM_PER_PAGE):
            icon = "📁" if e.is_dir else ("🔗" if e.is_link else "📄")
            extra = "" if e.is_dir else f" · {format_size(e.size)}"
            pair.append({"text": f"{icon} {truncate(e.name, 18)}{extra}", "callback_data": f"fm:e:{pos}"})
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        # Bottom navigation (v2.41.1): [⬆️ up · ➕ new] then the shared icon nav row with working
        # ⬅️ previous / ➡️ next page buttons (matches the torrent list, which always had both).
        row1 = [{"text": "⬆️", "callback_data": "fm:up"}]
        if self._filemanager.allow_write:
            row1.append({"text": f"➕ {self._tr.t('btn_fm_new')}", "callback_data": "fm:new"})
        rows.append(row1)
        rows.append(self._nav_row(
            back="fm:m",
            prev=f"fm:pg:{page - 1}" if page > 0 else None,
            refresh="fm:rf",
            next=f"fm:pg:{page + 1}" if page + 1 < total_pages else None,
        ))
        return "\n".join(lines), {"inline_keyboard": rows}

    def _fm_entry_menu(self, chat_id: int, idx: int) -> tuple[str, dict[str, Any]]:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            return self._fm_dir_view(chat_id)
        kind = self._tr.t("fm_type_dir" if e.is_dir else "fm_type_file")
        text = self._tr.t("fm_entry_msg", name=escape_html(e.name), type=kind,
                          size=format_size(e.size) if not e.is_dir else "—",
                          mtime=_fmt_mtime(e.mtime), path=escape_html(truncate(e.path, 54)))
        first = ({"text": f"📂 {self._tr.t('btn_fm_open')}", "callback_data": f"fm:op:{idx}"} if e.is_dir
                 else {"text": f"⬇️ {self._tr.t('btn_fm_download')}", "callback_data": f"fm:dl:{idx}"})
        # v2.43.1: Download/Open on the left, Properties on the right — one row. EXIF lives inside Properties.
        rows = [[first, {"text": f"ℹ️ {self._tr.t('btn_fm_props')}", "callback_data": f"fm:pr:{idx}"}]]
        if self._fm_link_available():   # external + local passwordless link, for files and folders (v2.43.1)
            rows.append([{"text": f"🔗 {self._tr.t('btn_fm_link')}", "callback_data": f"fm:lk:{idx}"}])
        if self._filemanager.allow_write:
            rows.append([{"text": f"✏️ {self._tr.t('btn_fm_rename')}", "callback_data": f"fm:rn:{idx}"},
                         {"text": f"📦 {self._tr.t('btn_fm_move')}", "callback_data": f"fm:mv:{idx}"}])
            rows.append([{"text": f"📋 {self._tr.t('btn_fm_copy')}", "callback_data": f"fm:cp:{idx}"},
                         {"text": f"🗑 {self._tr.t('btn_fm_delete')}", "callback_data": f"fm:del:{idx}"}])
        rows.append([self._btn_back("fm:rf"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _fm_properties(self, chat_id: int, idx: int) -> tuple[str, dict[str, Any]]:
        """Detailed properties for an entry (v2.42.0/v2.43.0, D3): type, size (human + bytes), folder content
        counts, dates, path, and image resolution. Full EXIF lives behind its own button (v2.43.0)."""
        import os as _os

        from core import fileprops
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            return self._fm_dir_view(chat_id)
        t = self._tr.t
        kind = t("fm_type_dir") if e.is_dir else fileprops.type_label(e.path)
        lines = [t("fm_props_title", name=escape_html(truncate(e.name, 48))), ""]
        lines.append(t("fm_props_type", type=escape_html(kind)))
        if e.is_dir:
            # v2.43.0 (D3): folder size (human + bytes) and content counts via a bounded recursive walk.
            total, n_dirs, n_files = fileprops.dir_stats(e.path)
            lines.append(f"{t('fm_props_size', size=format_size(total))} ({total:,} B)")
            lines.append(t("fm_props_content", dirs=n_dirs, files=n_files))
        else:
            lines.append(f"{t('fm_props_size', size=format_size(e.size))} ({e.size:,} B)")
        try:
            st = _os.stat(e.path)
            lines.append(t("fm_props_modified", when=_fmt_mtime(st.st_mtime)))
            lines.append(t("fm_props_created", when=_fmt_mtime(getattr(st, "st_ctime", 0))))
        except OSError:
            lines.append(t("fm_props_modified", when=_fmt_mtime(e.mtime)))
        if not e.is_dir:
            dims = fileprops.image_dimensions(e.path)
            if dims:
                lines.append(t("fm_props_resolution", w=dims[0], h=dims[1]))
        lines.append(t("fm_props_path", path=escape_html(truncate(e.path, 60))))
        row = [self._btn_back(f"fm:e:{idx}")]
        if (not e.is_dir) and fileprops.is_image(e.path):
            row.append({"text": f"📷 {t('btn_fm_exif')}", "callback_data": f"fm:ex:{idx}"})
        row.append(self._btn_home())
        return "\n".join(lines), {"inline_keyboard": [row]}

    def _fm_exif(self, chat_id: int, idx: int, page: int = 0) -> tuple[str, dict[str, Any]]:
        """Full EXIF/metadata listing for an image (v2.43.0), with a button to download it as a text file."""
        from core import fileprops
        e = self._fm_entry_at(chat_id, idx)
        if e is None or e.is_dir:
            return self._fm_dir_view(chat_id)
        t = self._tr.t
        tags = fileprops.all_metadata(e.path)
        lines = [t("fm_exif_title", name=escape_html(truncate(e.name, 48))), ""]
        if not tags:
            lines.append(t("fm_exif_none"))
            rows = [[self._btn_back(f"fm:pr:{idx}"), self._btn_home()]]
            return "\n".join(lines), {"inline_keyboard": rows}
        items = list(tags.items())
        per = 28
        pages = max(1, (len(items) + per - 1) // per)
        page = max(0, min(page, pages - 1))
        for k, v in items[page * per:page * per + per]:
            lines.append(f"• <b>{escape_html(str(k))}</b>: {escape_html(str(v))}")
        if pages > 1:
            lines.append("")
            lines.append(t("fm_exif_page", page=page + 1, pages=pages))
        rows = [[{"text": f"⬇️ {t('fm_exif_download')}", "callback_data": f"fm:exd:{idx}"}]]
        nav = [self._btn_back(f"fm:pr:{idx}")]
        if page > 0:
            nav.append({"text": "⬅️", "callback_data": f"fm:exp:{idx}:{page - 1}"})
        if page + 1 < pages:
            nav.append({"text": "➡️", "callback_data": f"fm:exp:{idx}:{page + 1}"})
        nav.append(self._btn_home())
        rows.append(nav)
        return "\n".join(lines), {"inline_keyboard": rows}

    def _cb_fm_exif(self, chat_id: int, msg_id: int, cb_id: str, sub: str, idx: int, parts: list[str]) -> None:
        if sub == "exd":   # download EXIF as a text file
            e = self._fm_entry_at(chat_id, idx)
            if e is not None and not e.is_dir:
                self._run_bg(self._fm_send_exif_file, chat_id, e.path, e.name)
            self._ack(cb_id, self._tr.t("fm_sending"))
            return
        page = int(parts[3]) if sub == "exp" and len(parts) >= 4 and parts[3].isdigit() else 0
        text, mk = self._fm_exif(chat_id, idx, page)
        self._update_msg(chat_id, msg_id, text, reply_markup=mk)
        self._ack(cb_id)

    def _fm_send_exif_file(self, chat_id: int, path: str, name: str) -> None:
        """Send the full metadata as a readable .txt (v2.43.0)."""
        from core import fileprops
        tags = fileprops.all_metadata(path)
        if not tags:
            self._send_msg(chat_id, self._tr.t("fm_exif_none"))
            return
        body = f"{name}\n" + "=" * len(name) + "\n\n" + "\n".join(f"{k}: {v}" for k, v in tags.items())
        base = name.rsplit(".", 1)[0] if "." in name else name
        try:
            self._tg.send_document(chat_id=chat_id, filename=f"{base}-exif.txt",
                                   content=body.encode("utf-8"), caption=self._tr.t("fm_exif_download"))
        except TelegramError as exc:
            self._send_msg(chat_id, self._tr.t("fm_error", error=escape_html(str(exc)[:120])))

    def _fm_trash_items(self) -> list[dict[str, Any]]:
        roots = [s["path"] for s in self._fm_storages()] or None
        try:
            return self._filemanager.list_trash(roots)
        except FileManagerError:
            return []

    def _fm_trash_view(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        items = self._fm_trash_items()
        self._fm_get(chat_id)["trash"] = items
        lines = [self._tr.t("fm_trash_title", count=len(items))]
        rows: list[list[dict[str, str]]] = []
        for i, it in enumerate(items[:FM_PER_PAGE]):
            icon = "📁" if it["is_dir"] else "📄"
            lines.append(f"{icon} {escape_html(truncate(it['display'], 40))}")
            rows.append([{"text": f"♻️ {truncate(it['display'], 16)}", "callback_data": f"fm:rs:{i}"},
                         {"text": "🗑", "callback_data": f"fm:pu:{i}"}])
        if items:
            rows.append([{"text": f"🧹 {self._tr.t('btn_fm_empty_trash')}", "callback_data": "fm:emp"}])
        else:
            lines.append(self._tr.t("fm_trash_empty"))
        rows.append([self._btn_back("fm:m"), self._btn_refresh("fm:tr"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    # ---- dispatch ----

    def _cb_fm(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        if not self._fm_enabled:
            self._ack(cb_id, self._tr.t("fm_disabled"), alert=True)
            return
        sub = parts[1]
        arg = parts[2] if len(parts) >= 3 else ""
        idx = int(arg) if arg.lstrip("-").isdigit() else -1

        if sub in ("m", "nop"):
            if sub == "m":
                self._fm_get(chat_id)["dir"] = ""
            self._fm_show(chat_id, msg_id, cb_id)
        elif sub == "rf":
            self._fm_show(chat_id, msg_id, cb_id)
        elif sub in ("dl", "lk", "ex", "exp", "exd", "rn", "mv", "cp", "del") and idx >= 0 and self._fm_is_bots(chat_id, idx) and not self._pin.is_unlocked(user_id):
            self._ask_pin(ctx.cb, cb_id, chat_id, msg_id, user_id, parts)   # the bot's token, accounts and passwords
        elif sub == "st":
            self._fm_enter_storage(chat_id, msg_id, cb_id, arg)
        elif sub == "pg" and idx >= 0:
            self._fm_get(chat_id)["page"] = idx
            self._fm_render_to(chat_id, msg_id, cb_id)
        elif sub == "up":
            st = self._fm_get(chat_id)
            parent = self._filemanager.parent_of(st["dir"]) if st.get("dir") else ""
            if not st.get("dir") or parent == st["dir"]:
                st["dir"] = ""   # already at a storage root: go back to the storages list
            else:
                self._fm_load(chat_id, parent)
            self._fm_show(chat_id, msg_id, cb_id)
        elif sub == "e" and idx >= 0:
            text, mk = self._fm_entry_menu(chat_id, idx)
            self._update_msg(chat_id, msg_id, text, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "op" and idx >= 0:
            self._fm_open_dir(chat_id, msg_id, cb_id, idx)
        elif sub == "dl" and idx >= 0:
            self._fm_download(ctx, idx)
        elif sub == "lk" and idx >= 0:
            self._fm_make_link(chat_id, msg_id, cb_id, idx)
        elif sub == "pr" and idx >= 0:
            text, mk = self._fm_properties(chat_id, idx)
            self._update_msg(chat_id, msg_id, text, reply_markup=mk)
            self._ack(cb_id)
        elif sub in ("ex", "exp", "exd") and idx >= 0:   # v2.43.0: EXIF view / paging / download
            self._cb_fm_exif(chat_id, msg_id, cb_id, sub, idx, parts)
        elif sub in ("rn", "new", "mkd", "mkf", "mv", "cp", "clx", "pst", "del"):
            self._cb_fm_edit(chat_id, msg_id, cb_id, user_id, sub, idx)
        elif sub in ("tr", "rs", "pu", "emp"):
            self._cb_fm_trash(chat_id, msg_id, cb_id, sub, idx)
        else:
            self._ack(cb_id)

    def _fm_is_bots(self, chat_id: int, idx: int) -> bool:
        entry, path = self._fm_entry_at(chat_id, idx), self._settings.path
        return entry is not None and path is not None and touches(entry.path, str(path.parent))

    def _cb_fm_edit(self, chat_id: int, msg_id: int, cb_id: str, user_id: int, sub: str, idx: int) -> None:
        if sub == "rn" and idx >= 0:
            self._fm_prompt(chat_id, user_id, msg_id, cb_id, idx, "fm:rename", "fm_prompt_rename")
        elif sub == "new":
            self._update_msg(chat_id, msg_id, self._tr.t("fm_new_title"), reply_markup={"inline_keyboard": [
                [{"text": f"📁 {self._tr.t('btn_fm_newfolder')}", "callback_data": "fm:mkd"},
                 {"text": f"📄 {self._tr.t('btn_fm_newfile')}", "callback_data": "fm:mkf"}],
                [self._btn_back("fm:rf")]]})
            self._ack(cb_id)
        elif sub == "mkd":
            self._set_pending(chat_id, user_id, "fm:mkdir", msg_id)
            self._update_msg(chat_id, msg_id, self._tr.t("fm_prompt_mkdir"),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("fm:rf")]]})
            self._ack(cb_id)
        elif sub == "mkf":
            self._set_pending(chat_id, user_id, "fm:mkfile", msg_id)
            self._update_msg(chat_id, msg_id, self._tr.t("fm_prompt_mkfile"),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("fm:rf")]]})
            self._ack(cb_id)
        elif sub in ("mv", "cp") and idx >= 0:
            self._fm_clip(chat_id, msg_id, cb_id, idx, sub)
        elif sub == "clx":
            self._fm_get(chat_id)["clip"] = None
            self._fm_render_to(chat_id, msg_id, cb_id, toast=self._tr.t("fm_clip_cancelled"))
        elif sub == "pst":
            self._fm_paste(chat_id, msg_id, cb_id)
        elif sub == "del" and idx >= 0:
            self._fm_trash_entry(chat_id, msg_id, cb_id, idx)
        else:
            self._ack(cb_id)

    def _cb_fm_trash(self, chat_id: int, msg_id: int, cb_id: str, sub: str, idx: int) -> None:
        if sub == "tr":
            text, mk = self._fm_trash_view(chat_id)
            self._update_msg(chat_id, msg_id, text, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "rs" and idx >= 0:
            self._fm_trash_action(chat_id, msg_id, cb_id, idx, restore=True)
        elif sub == "pu" and idx >= 0:
            self._fm_trash_action(chat_id, msg_id, cb_id, idx, restore=False)
        elif sub == "emp":
            try:
                n = self._filemanager.empty_trash([s["path"] for s in self._fm_storages()] or None)
            except FileManagerError as exc:
                self._ack(cb_id, self._fm_err(exc.code), alert=True)
                return
            text, mk = self._fm_trash_view(chat_id)
            self._update_msg(chat_id, msg_id, text, reply_markup=mk)
            self._ack(cb_id, self._tr.t("fm_trash_emptied", count=n))
        else:
            self._ack(cb_id)

    # ---- actions ----

    def _fm_show(self, chat_id: int, msg_id: int, cb_id: str, toast: str = "") -> None:
        t, mk = self.render_filemanager(chat_id)
        self._update_msg(chat_id, msg_id, t, reply_markup=mk)
        self._ack(cb_id, toast or None)

    def _fm_render_to(self, chat_id: int, msg_id: int, cb_id: str, toast: str = "") -> None:
        t, mk = self._fm_dir_view(chat_id)
        self._update_msg(chat_id, msg_id, t, reply_markup=mk)
        self._ack(cb_id, toast or None)

    def _fm_entry_at(self, chat_id: int, idx: int) -> Any:
        entries = self._fm_get(chat_id)["entries"]
        return entries[idx] if 0 <= idx < len(entries) else None

    def _fm_enter_storage(self, chat_id: int, msg_id: int, cb_id: str, arg: str) -> None:
        st = self._fm_get(chat_id)
        storages = st.get("storages") or self._fm_storages()
        if arg == "/":
            path = "/"
        elif arg.isdigit() and int(arg) < len(storages):
            path = storages[int(arg)]["path"]
        else:
            self._ack(cb_id)
            return
        ok, code = self._fm_load(chat_id, path)
        if not ok:
            self._ack(cb_id, self._fm_err(code), alert=True)
            return
        self._fm_render_to(chat_id, msg_id, cb_id)

    def _fm_open_dir(self, chat_id: int, msg_id: int, cb_id: str, idx: int) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None or not e.is_dir:
            self._ack(cb_id)
            return
        ok, code = self._fm_load(chat_id, e.path)
        if not ok:
            self._ack(cb_id, self._fm_err(code), alert=True)
            return
        self._fm_render_to(chat_id, msg_id, cb_id)

    def _fm_web_cfg_live(self) -> dict[str, Any]:
        raw = self._cfg.get("web") if isinstance(self._cfg.get("web"), dict) else {}
        return raw or {}

    def _fm_link_bases(self) -> list[tuple[str, str]]:
        """Configured external bases as (label_key, base_url), WAN first — the 'smart' part: only what's set."""
        web = self._fm_web_cfg_live()
        out: list[tuple[str, str]] = []
        wan = str(web.get("public_url") or "").rstrip("/")
        lan = str(web.get("lan_url") or "").rstrip("/")
        if wan:
            out.append(("fm_link_wan", wan))
        if lan:
            out.append(("fm_link_lan", lan))
        return out

    def _fm_link_available(self) -> bool:
        """A shareable link needs the web server on and at least one external base configured."""
        web = self._fm_web_cfg_live()
        return bool(web.get("enabled")) and bool(self._fm_link_bases())

    def _fm_link_secret(self) -> str:
        """The HMAC secret for links; generated and persisted on first use if still empty."""
        web = self._fm_web_cfg_live()
        secret = str(web.get("link_secret") or "")
        if not secret:
            secret = secrets.token_urlsafe(32)
            try:
                self._settings.save({("web", "link_secret"): secret})
                web["link_secret"] = secret
            except ConfigError:
                return ""
        return secret

    def _fm_make_link(self, chat_id: int, msg_id: int, cb_id: str, idx: int) -> None:
        from core.webserver import sign_download_token
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        bases = self._fm_link_bases()
        secret = self._fm_link_secret()
        if not bases or not secret:
            self._ack(cb_id, self._tr.t("fm_link_unavailable"), alert=True)
            return
        ttl_min = max(1, int(self._fm_web_cfg_live().get("link_ttl_min", 60) or 60))
        token = sign_download_token(secret, e.path, int(time.time()) + ttl_min * 60)
        # v2.43.1: folders download as a zip through the link; files as themselves.
        title = self._tr.t("fm_link_folder_title" if e.is_dir else "fm_link_title", name=escape_html(truncate(e.name, 60)))
        lines = [title, self._tr.t("fm_link_expiry", minutes=ttl_min), ""]
        for label_key, base in bases:
            url = f"{base}/d/{token}"
            lines.append(f"<b>{self._tr.t(label_key)}</b>")
            lines.append(f"<code>{escape_html(url)}</code>")
        markup = {"inline_keyboard": [[self._btn_back(f"fm:e:{idx}"), self._btn_home()]]}
        self._update_msg(chat_id, msg_id, "\n".join(lines), reply_markup=markup)
        self._ack(cb_id)

    def _fm_download(self, ctx: CallbackCtx, idx: int) -> None:
        chat_id, cb_id = ctx.chat_id, ctx.cb_id
        e = self._fm_entry_at(chat_id, idx)
        if e is None or e.is_dir:
            self._ack(cb_id)
            return
        try:
            real, size = self._filemanager.open_for_download(e.path)
        except FileManagerError as exc:
            self._ack(cb_id, self._fm_err(exc.code), alert=True)
            return
        # v2.43.0 (D1): a file ≥ 50 MB is NEVER pushed through Telegram. On a weak MIPS router, reading and
        # TLS-encrypting 100+ MB on the request thread saturated CPU/USB/WAN and locked the whole device.
        # Instead we hand back a local + external download link (no heavy work on the router).
        if size >= FM_MAX_DOWNLOAD:
            if self._fm_link_available():
                self._fm_make_link(chat_id, ctx.msg_id, cb_id, idx)
            else:
                self._ack(cb_id, self._tr.t("fm_too_big_link_off", size=format_size(size)), alert=True)
            return
        # Small file: do the read + upload in a background worker so the bot stays responsive (never blocks).
        self._ack(cb_id, self._tr.t("fm_sending"))
        self._run_bg(self._fm_send_small_file, chat_id, real, e.name, size)

    def _fm_send_small_file(self, chat_id: int, real: str, name: str, size: int) -> None:
        """Read and send a sub-50 MB file off the request thread (v2.43.0, D1)."""
        try:
            with open(real, "rb") as fh:
                content = fh.read()
        except OSError as exc:
            self._send_msg(chat_id, self._tr.t("fm_error", error=escape_html(str(exc)[:120])))
            return
        try:
            self._fm_send_document(chat_id, name, content,
                                   self._tr.t("fm_dl_caption", name=escape_html(truncate(name, 60)), size=format_size(size)))
        except TelegramError as exc:
            self._send_msg(chat_id, self._tr.t("fm_error", error=escape_html(str(exc)[:120])))

    def _fm_send_document(self, chat_id: int, filename: str, content: bytes, caption: str) -> None:
        """Send one document, retrying transient network failures (v2.42.0, D1). Large uploads over a slow
        uplink often fail once on a timeout or DNS hiccup; a few spaced retries let them through instead of
        giving up on the whole download."""
        last: TelegramError | None = None
        for attempt in range(FM_SEND_RETRIES):
            try:
                self._tg.send_document(chat_id=chat_id, filename=filename, content=content, caption=caption)
                return
            except TelegramError as exc:
                last = exc
                self._logger.warning("send_document failed (try %d/%d): %s", attempt + 1, FM_SEND_RETRIES, exc)
                if attempt + 1 < FM_SEND_RETRIES:
                    time.sleep(FM_SEND_BACKOFF * (attempt + 1))
        if last is not None:
            raise last

    def _fm_prompt(self, chat_id: int, user_id: int, msg_id: int, cb_id: str, idx: int, field: str, key: str) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        self._set_pending(chat_id, user_id, field, msg_id, {"path": e.path})
        self._update_msg(chat_id, msg_id, self._tr.t(key, name=escape_html(e.name)),
                         reply_markup={"inline_keyboard": [[self._btn_cancel("fm:rf")]]})
        self._ack(cb_id)

    def _fm_clip(self, chat_id: int, msg_id: int, cb_id: str, idx: int, op: str) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        self._fm_get(chat_id)["clip"] = (e.path, op)
        self._fm_render_to(chat_id, msg_id, cb_id,
                           toast=self._tr.t("fm_clip_set", name=truncate(e.name, 30)))

    def _fm_paste(self, chat_id: int, msg_id: int, cb_id: str) -> None:
        st = self._fm_get(chat_id)
        clip = st.get("clip")
        if not clip or not st.get("dir"):
            self._ack(cb_id)
            return
        src, op = clip
        try:
            if op == "mv":
                self._filemanager.move(src, st["dir"])
            else:
                self._filemanager.copy(src, st["dir"])
        except FileManagerError as exc:
            self._ack(cb_id, self._fm_err(exc.code), alert=True)
            return
        st["clip"] = None
        self._fm_load(chat_id, st["dir"])
        self._fm_render_to(chat_id, msg_id, cb_id, toast=self._tr.t("fm_pasted"))

    def _fm_trash_entry(self, chat_id: int, msg_id: int, cb_id: str, idx: int) -> None:
        e = self._fm_entry_at(chat_id, idx)
        if e is None:
            self._ack(cb_id)
            return
        try:
            self._filemanager.trash(e.path)
        except FileManagerError as exc:
            self._ack(cb_id, self._fm_err(exc.code), alert=True)
            return
        self._fm_load(chat_id, self._fm_get(chat_id)["dir"])
        self._fm_render_to(chat_id, msg_id, cb_id, toast=self._tr.t("fm_trashed"))

    def _fm_trash_action(self, chat_id: int, msg_id: int, cb_id: str, idx: int, restore: bool) -> None:
        items = self._fm_get(chat_id).get("trash") or self._fm_trash_items()
        if not (0 <= idx < len(items)):
            self._ack(cb_id)
            return
        path = items[idx]["path"]
        try:
            if restore:
                self._filemanager.restore(path)
            else:
                self._filemanager.purge(path)
        except FileManagerError as exc:
            self._ack(cb_id, self._fm_err(exc.code), alert=True)
            return
        text, mk = self._fm_trash_view(chat_id)
        self._update_msg(chat_id, msg_id, text, reply_markup=mk)
        self._ack(cb_id, self._tr.t("fm_restored" if restore else "fm_purged"))

    # ---- text input ----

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
                elif field == "fm:mkfile":
                    self._filemanager.make_file(self._fm_get(chat_id)["dir"], val.strip())
                    banner = self._tr.t("fm_file_created") + "\n\n"
            except FileManagerError as exc:
                banner = self._tr.t("fm_error", error=self._fm_err(exc.code)) + "\n\n"
        self._fm_load(chat_id, self._fm_get(chat_id)["dir"])
        t, mk = self._fm_dir_view(chat_id)
        self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)

    # ---- helpers ----

    def _fm_err(self, code: str) -> str:
        key = f"fm_err_{code}"
        label = self._tr.t(key)
        return label if label != key else code


def _basename(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1] or path


def _colored_disk_bar(pct: int, width: int = 10) -> str:
    """Fill bar whose colour rises with usage: green < 70%, yellow 70–89%, red ≥ 90% (v2.41.6, A6)."""
    pct = max(0, min(100, int(pct)))
    filled = max(0, min(width, round(pct * width / 100)))
    block = "🟩" if pct < 70 else ("🟨" if pct < 90 else "🟥")
    return block * filled + "⬜" * (width - filled)


def _clean_storage_name(s: dict[str, Any]) -> str:
    """A short, human name for a storage mount — the volume label where there is one, never the raw
    '/dev/sdb1: LABEL="…"' device line (v2.41.6, A6)."""
    import re
    for key in ("vol_label", "label"):
        raw = str(s.get(key) or "").strip()
        if not raw:
            continue
        m = re.search(r'LABEL="?([^"\s]+)"?', raw)
        if m:
            return m.group(1)
        if not raw.startswith("/dev") and ":" not in raw:
            return raw
    path = str(s.get("path") or "")
    return _basename(path) or str(s.get("display_path") or "disk")


def _fmt_mtime(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else "—"
    except (ValueError, OSError, OverflowError):
        return "—"
