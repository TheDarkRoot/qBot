"""Add wizard: magnet / .torrent preview, category, file and folder selection."""

from __future__ import annotations

import base64
import contextlib
import math
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

from api.qbittorrent import QBittorrentError
from core import adders
from core.auth import Role
from core.bencode import BencodeError, parse_torrent_bytes
from core.formatters import format_size, truncate
from core.magnet import build_magnet
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import (
    _FILES_PER_PAGE,
)
from telegram.client import TelegramError, escape_html

_BTIH_RE = re.compile(r"xt=urn:btih:([A-Za-z0-9]{32,40})", re.IGNORECASE)

_VIDEO_EXTS = {
    ".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv",
    ".webm", ".ts", ".m2ts", ".flv", ".mpg", ".mpeg",
}

_JUNK_EXTS = {
    ".nfo", ".txt", ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".url", ".htm", ".html", ".sfv", ".md5", ".exe", ".diz",
}

_FOLDERS_PER_PAGE = 8


@dataclass
class _PreaddCall:
    """One button press in the add wizard."""

    cb_id: str
    chat_id: int
    msg_id: int
    pid: str
    item: dict[str, Any]


_View = tuple[str, int, str | None] | None


def _num(text: str, default: int) -> int:
    """Non-negative integer from callback data, or `default`."""
    return int(text) if text.isdigit() else default

_PENDING_TTL_SEC = 600

_MAX_PENDING_ADDS = 10


def _is_video_file(file_entry: dict[str, Any]) -> bool:
    return Path(str(file_entry.get("name") or "").lower()).suffix in _VIDEO_EXTS


def _is_junk_or_sample(file_entry: dict[str, Any]) -> bool:
    name = str(file_entry.get("name") or "").lower()
    folder = str(file_entry.get("folder") or "").lower()
    if Path(name).suffix in _JUNK_EXTS or "sample" in name:
        return True
    return bool(folder and any("sample" in seg for seg in folder.split("/")))


def _extract_magnet_hash(link: str) -> str:
    m = _BTIH_RE.search(link or "")
    if not m:
        return ""
    raw = m.group(1).strip()
    if len(raw) == 40:
        return raw.lower()
    if len(raw) == 32:
        try:
            return base64.b32decode(raw.upper()).hex().lower()
        except Exception:
            return ""
    return ""


def _get_free_bytes(path_str: str) -> int | None:
    cleaned = str(path_str or "").strip()
    if not cleaned:
        return None
    p = Path(cleaned)
    while not p.exists() and p.parent != p:
        p = p.parent
    if not p.exists():
        return None
    try:
        if hasattr(os, "statvfs"):
            st = os.statvfs(str(p))
            return int(st.f_bavail * st.f_frsize)
        return int(shutil.disk_usage(str(p)).free)
    except OSError:
        return None


class PreaddMixin(RouterContext):
    """Add wizard: magnet / .torrent preview, category, file and folder selection."""


    # =========================================================================
    # PRE-ADD WIZARD + SMART FILTERS + FOLDER BROWSER
    # =========================================================================

    def _prune_pending(self) -> None:
        now = time.monotonic()
        gone = []
        with self._lock:
            for pid in [k for k, v in self._pending_adds.items() if (now - v["created_at"]) > _PENDING_TTL_SEC]:
                gone.append(self._pending_adds.pop(pid))
            while len(self._pending_adds) >= _MAX_PENDING_ADDS:
                gone.append(self._pending_adds.pop(min(self._pending_adds, key=lambda k: self._pending_adds[k]["created_at"])))
        for item in gone:   # a torrent added only for its file list goes with its forgotten dialog
            if item.get("already_added_hash"):
                with contextlib.suppress(QBittorrentError):
                    self._qbt.delete_torrents(item["already_added_hash"], delete_files=True)

    def _create_pending(
        self, user_id: int, kind: str, label: str, links: list[str] | None = None, filename: str = "", content: bytes = b""
    ) -> str:
        self._prune_pending()
        pid = uuid.uuid4().hex[:8]
        cat_paths: dict[str, str] = {}
        try:
            raw_cats = self._qbt.get_categories()
            cats = sorted(raw_cats.keys())
            for cname, cinfo in raw_cats.items():
                if isinstance(cinfo, dict) and cinfo.get("savePath"):
                    cat_paths[cname] = str(cinfo["savePath"]).strip()
        except QBittorrentError:
            cats = []

        info_hash, files, folders, selected = "", [], [], set()
        trackers: list[str] = []
        if kind == "file" and content:
            try:
                parsed = parse_torrent_bytes(content)
                info_hash, files, folders = parsed["info_hash"], parsed["files"], parsed["folders"]
                trackers = list(parsed.get("trackers") or [])
                selected = {int(f["index"]) for f in files}
                if parsed.get("name"):
                    label = truncate(str(parsed["name"]), 54)
            except BencodeError:
                pass
        elif kind == "links" and links and len(links) == 1:
            info_hash = _extract_magnet_hash(links[0])

        is_dup = False
        if info_hash:
            try:
                is_dup = self._qbt.get_torrent(info_hash) is not None
            except QBittorrentError:
                pass

        assigned = self._default_category_for(user_id)   # an admin's choice for this person (Users → person)
        if assigned and assigned not in cat_paths:
            assigned = ""                                  # the category was removed in qBittorrent
        with self._lock:
            self._pending_adds[pid] = {
                "user_id": user_id, "kind": kind, "label": label, "links": links or [], "filename": filename,
                "content": content, "info_hash": info_hash, "is_duplicate": is_dup, "already_added_hash": "",
                "fetching": False, "files": files, "folders": folders, "selected": selected, "category": assigned,
                "category_locked": bool(assigned), "categories": cats[:16], "cat_paths": cat_paths,
                "sequential": False, "paused": False, "trackers": trackers, "created_at": time.monotonic(),
            }
        return pid

    def _open_preadd_for_links(self, chat_id: int, user_id: int, links: list[str], approved: bool = False,
                               label: str = "", request: dict[str, Any] | None = None) -> None:
        if label:
            label = truncate(label, 54)   # e.g. a search result title: an indexer link may carry its API key
        else:
            label = self._extract_magnet_name(links[0]) if len(links) == 1 else f"{len(links)} link"
        pid = self._create_pending(user_id=user_id, kind="links", label=label, links=links)
        self._pending_adds[pid]["approved"] = approved   # an admin approved this user's request
        self._pending_adds[pid]["request"] = request
        text, markup = self._render_preadd(pid)
        self._send_msg(chat_id, text, reply_markup=markup)

    @staticmethod
    def _extract_magnet_name(link: str) -> str:
        m = re.search(r"[?&]dn=([^&]+)", link)
        return truncate(unquote_plus(m.group(1)), 54) if m else truncate(link, 54)

    def _handle_document_upload(self, chat_id: int, user_id: int, is_admin: bool, document: dict[str, Any]) -> None:
        filename = str(document.get("file_name") or "")
        if filename.lower().endswith(".json"):
            if not is_admin:
                self._send_msg(chat_id, self._tr.t("admin_only"))
                return
            if int(document.get("file_size") or 0) > 2_097_152:
                self._send_msg(chat_id, self._tr.t("file_too_large"))
                return
            try:
                file_path = str(self._tg.get_file(str(document["file_id"])).get("file_path") or "")
                if not file_path:
                    return
                content = self._tg.download_file(file_path, max_size_bytes=2_097_152)
                self.handle_json_backup_document(chat_id, user_id, filename, content)
            except TelegramError as exc:
                self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))
            return
        self._handle_torrent_document(chat_id, user_id, document)

    def _handle_torrent_document(self, chat_id: int, user_id: int, document: dict[str, Any], approved: bool = False,
                                 request: dict[str, Any] | None = None) -> None:
        filename = str(document.get("file_name") or "file.torrent")
        if not (filename.lower().endswith(".torrent") or str(document.get("mime_type") or "") == "application/x-bittorrent"):
            return
        if int(document.get("file_size") or 0) > 2_097_152:
            self._send_msg(chat_id, self._tr.t("file_too_large"))
            return
        try:
            file_path = str(self._tg.get_file(str(document["file_id"])).get("file_path") or "")
            if not file_path:
                self._send_msg(chat_id, self._tr.t("add_failed"))
                return
            content = self._tg.download_file(file_path, max_size_bytes=2_097_152)
            try:
                parse_torrent_bytes(content)
            except BencodeError as exc:
                self._send_msg(chat_id, self._tr.t("torrent_invalid", name=escape_html(truncate(filename, 54)), error=escape_html(str(exc)[:160])))
                return
            pid = self._create_pending(user_id=user_id, kind="file", label=truncate(filename, 54), filename=filename, content=content)
            self._pending_adds[pid]["approved"] = approved
            self._pending_adds[pid]["request"] = request
            text, markup = self._render_preadd(pid)
            self._send_msg(chat_id, text, reply_markup=markup)
        except TelegramError as exc:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    def _preadd_target_dir(self, item: dict[str, Any]) -> str:
        cat = item.get("category") or ""
        if cat and (item.get("cat_paths") or {}).get(cat):
            return item["cat_paths"][cat]
        return self._default_save_path

    def _render_preadd(self, pid: str) -> tuple[str, dict[str, Any]]:
        item = self._pending_adds[pid]
        target_dir = self._preadd_target_dir(item)
        text = self._tr.t(
            "preadd_msg",
            label=escape_html(item["label"]),
            category=escape_html(item["category"]) if item["category"] else self._tr.t("cat_none"),
            sequential=self._tr.t("on_label" if item["sequential"] else "off_label"),
            paused=self._tr.t("on_label" if item["paused"] else "off_label"),
            save_path=escape_html(target_dir) if target_dir else self._tr.t("qbt_default_path"),
        )
        files, selected = item["files"], item["selected"]
        if files:
            sel_b = sum(int(f["size"]) for f in files if f["index"] in selected)
            tot_b = sum(int(f["size"]) for f in files)
            f_info = f" • {len(item['folders'])} 📁" if item["folders"] else ""
            text += f"\n📂 <b>{len(selected)}/{len(files)}</b>{f_info} (<b>{format_size(sel_b)}</b> / {format_size(tot_b)})"
            free_b = _get_free_bytes(target_dir)
            if free_b is not None and sel_b > free_b:
                text += "\n" + self._tr.t("preadd_low_space_warn", needed=format_size(sel_b), free=format_size(free_b))
        if item.get("is_duplicate"):
            text += "\n" + self._tr.t("preadd_duplicate_warn")

        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'🔒' if item.get('category_locked') else '🏷'} {self._tr.t('btn_category')}: {item['category'] or '—'}",
              "callback_data": f"pa:{pid}:cm"}]
        ]
        if len(files) > 1:
            pr = [{"text": f"📂 {self._tr.t('btn_preadd_files')} ({len(selected)}/{len(files)})", "callback_data": f"pa:{pid}:fm:0"}]
            if item["folders"]:
                pr.append({"text": f"📁 {self._tr.t('btn_folders')} ({len(item['folders'])})", "callback_data": f"pa:{pid}:dr:0"})
            rows.append(pr)
        elif item["kind"] == "links" and len(item["links"]) == 1 and item["info_hash"] and not item["already_added_hash"]:
            rows.append([{"text": f"📂 {self._tr.t('btn_preadd_magnet_files')}", "callback_data": f"pa:{pid}:mg"}])
        if item["kind"] == "file" and item.get("info_hash"):
            rows.append([{"text": f"🧲 {self._tr.t('btn_magnet')}", "callback_data": f"pa:{pid}:mx"}])

        rows.append([
            {"text": f"{'✅' if item['sequential'] else '⬜'} {self._tr.t('btn_sequential')}", "callback_data": f"pa:{pid}:sq"},
            {"text": f"{'✅' if item['paused'] else '⬜'} {self._tr.t('btn_start_paused')}", "callback_data": f"pa:{pid}:ps"},
        ])
        rows.append([
            {"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"},
            {"text": "❌", "callback_data": f"pa:{pid}:no"},
        ])
        return text, {"inline_keyboard": rows}

    def _render_preadd_files(self, pid: str, fpage: int) -> tuple[str, dict[str, Any]]:
        item = self._pending_adds[pid]
        files, folders, selected = item["files"], item["folders"], item["selected"]
        total_pages = max(1, math.ceil(len(files) / _FILES_PER_PAGE))
        fpage = max(0, min(fpage, total_pages - 1))
        start = fpage * _FILES_PER_PAGE
        sel_b = sum(int(f["size"]) for f in files if f["index"] in selected)
        tot_b = sum(int(f["size"]) for f in files)
        lines = [self._tr.t("preadd_files_header", name=escape_html(truncate(item["label"], 46)), selected=len(selected), total=len(files), sel_size=format_size(sel_b), tot_size=format_size(tot_b), page=fpage + 1, pages=total_pages)]
        free_b = _get_free_bytes(self._preadd_target_dir(item))
        if free_b is not None and sel_b > free_b:
            lines.append(self._tr.t("preadd_low_space_warn", needed=format_size(sel_b), free=format_size(free_b)))
        lines.append("")
        rows: list[list[dict[str, str]]] = [[
            {"text": f"🎬 {self._tr.t('btn_filter_video')}", "callback_data": f"pa:{pid}:fv:{fpage}"},
            {"text": f"🚫 {self._tr.t('btn_filter_nojunk')}", "callback_data": f"pa:{pid}:fj:{fpage}"},
        ]]
        if folders:
            rows.append([{"text": f"📁 {self._tr.t('btn_folders')} ({len(folders)})", "callback_data": f"pa:{pid}:dr:0"}])
        for pos, f in enumerate(files[start : start + _FILES_PER_PAGE], start=start):
            idx = int(f["index"])
            ic = "✅" if idx in selected else "⬜"
            sz = format_size(f["size"])
            dp = f"{f['folder'].split('/')[-1]}/" if f["folder"] else ""
            lines.append(f"{ic} <b>{pos + 1}.</b> {escape_html(truncate(dp + f['name'], 42))} ({sz})")
            rows.append([{"text": f"{ic} {pos + 1}. {truncate(f['name'], 24)} ({sz})", "callback_data": f"pa:{pid}:ft:{fpage}:{idx}"}])
        rows.append([{"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"pa:{pid}:fa:1:{fpage}"}, {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"pa:{pid}:fa:0:{fpage}"}])
        nav: list[dict[str, str]] = []
        if fpage > 0:
            nav.append({"text": "⬅️", "callback_data": f"pa:{pid}:fm:{fpage - 1}"})
        nav.append({"text": "↩️", "callback_data": f"pa:{pid}:bk"})
        if fpage + 1 < total_pages:
            nav.append({"text": "➡️", "callback_data": f"pa:{pid}:fm:{fpage + 1}"})
        rows.append(nav)
        rows.append([{"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"}, {"text": "❌", "callback_data": f"pa:{pid}:no"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_preadd_folders(self, pid: str, dpage: int) -> tuple[str, dict[str, Any]]:
        item = self._pending_adds[pid]
        files, folders, selected = item["files"], item["folders"], item["selected"]
        total_pages = max(1, math.ceil(len(folders) / _FOLDERS_PER_PAGE))
        dpage = max(0, min(dpage, total_pages - 1))
        start = dpage * _FOLDERS_PER_PAGE
        sel_b = sum(int(f["size"]) for f in files if f["index"] in selected)
        tot_b = sum(int(f["size"]) for f in files)
        lines = [self._tr.t("preadd_folders_header", name=escape_html(truncate(item["label"], 46)), selected=len(selected), total=len(files), sel_size=format_size(sel_b), tot_size=format_size(tot_b), page=dpage + 1, pages=total_pages)]
        free_b = _get_free_bytes(self._preadd_target_dir(item))
        if free_b is not None and sel_b > free_b:
            lines.append(self._tr.t("preadd_low_space_warn", needed=format_size(sel_b), free=format_size(free_b)))
        lines.append("")
        rows: list[list[dict[str, str]]] = []
        btn_row: list[dict[str, str]] = []
        for off, fn in enumerate(folders[start : start + _FOLDERS_PER_PAGE]):
            fidx = start + off
            inf = [f for f in files if f["folder"] == fn]
            dids = [int(f["index"]) for f in inf]
            si = sum(1 for i in dids if i in selected)
            ic = "✅" if si == len(dids) else ("⬜" if si == 0 else "◐")
            lines.append(f"{ic} <b>{fidx + 1}.</b> 📁 {escape_html(truncate(fn, 38))} ({si}/{len(dids)} • {format_size(sum(int(f['size']) for f in inf))})")
            btn_row.append({"text": f"{ic} {fidx + 1}. {truncate(fn.split('/')[-1], 14)} ({si}/{len(dids)})", "callback_data": f"pa:{pid}:dt:{dpage}:{fidx}"})
            if len(btn_row) == 2:
                rows.append(btn_row)
                btn_row = []
        if btn_row:
            rows.append(btn_row)
        rows.append([{"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"pa:{pid}:da:1:{dpage}"}, {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"pa:{pid}:da:0:{dpage}"}])
        nav: list[dict[str, str]] = []
        if dpage > 0:
            nav.append({"text": "⬅️", "callback_data": f"pa:{pid}:dr:{dpage - 1}"})
        nav.append({"text": f"📄 {self._tr.t('btn_files')}", "callback_data": f"pa:{pid}:fm:0"})
        if dpage + 1 < total_pages:
            nav.append({"text": "➡️", "callback_data": f"pa:{pid}:dr:{dpage + 1}"})
        rows.append(nav)
        rows.append([{"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"}, {"text": "❌", "callback_data": f"pa:{pid}:no"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_preadd_categories(self, pid: str) -> tuple[str, dict[str, Any]]:
        item = self._pending_adds[pid]
        rows: list[list[dict[str, str]]] = [[{"text": f"{'• ' if not item['category'] else ''}{self._tr.t('cat_none')}", "callback_data": f"pa:{pid}:cs:-1"}]]
        row: list[dict[str, str]] = []
        for idx, cat in enumerate(item["categories"]):
            row.append({"text": f"{'• ' if item['category'] == cat else ''}{truncate(cat, 22)}", "callback_data": f"pa:{pid}:cs:{idx}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": "↩️", "callback_data": f"pa:{pid}:bk"}])
        return self._tr.t("preadd_cat_msg"), {"inline_keyboard": rows}

    def _wait_for_torrent_files(self, info_hash: str, timeout_sec: float = 4.0,
                                wanted: Callable[[], bool] = lambda: True) -> tuple[str, list[dict[str, Any]]]:
        deadline = time.monotonic() + timeout_sec
        target = info_hash.lower()
        while time.monotonic() < deadline and wanted():
            t = self._qbt.get_torrent(target) if len(target) == 40 else None
            if t is not None:
                h = str(t.get("hash", ""))
                self._remember_hash(h)
                files = self._qbt.get_torrent_files(h)
                if files:
                    return h, files
            else:
                for cand in self._qbt.get_torrents():
                    h = str(cand.get("hash", ""))
                    if target and h.lower().startswith(target):
                        self._remember_hash(h)
                        files = self._qbt.get_torrent_files(h)
                        if files:
                            return h, files
            time.sleep(0.4)
        return "", []

    def _apply_preadd_selection_to_qbt(self, full_hash: str, qbt_files: list[dict[str, Any]], item: dict[str, Any]) -> None:
        sel = item["selected"]
        pf = item["files"]
        off_rel = {f["rel_path"].replace("\\", "/").lstrip("/") for f in pf if f["index"] not in sel}
        on_rel = {f["rel_path"].replace("\\", "/").lstrip("/") for f in pf if f["index"] in sel}
        off_ids, on_ids = [], []
        for pos, qf in enumerate(qbt_files):
            qidx = int(qf.get("index", pos))
            qn = str(qf.get("name", "")).replace("\\", "/").lstrip("/")
            mo = any(qn == rp or qn.endswith("/" + rp) for rp in off_rel)
            mn = any(qn == rp or qn.endswith("/" + rp) for rp in on_rel)
            if mo and not mn:
                off_ids.append(qidx)
            elif mn and not mo:
                on_ids.append(qidx)
            elif len(qbt_files) == len(pf):
                (on_ids if pos in sel else off_ids).append(qidx)
        if off_ids:
            self._qbt.set_file_priority(full_hash, off_ids, 0)
        if on_ids:
            self._qbt.set_file_priority(full_hash, on_ids, 1)

    def _fetch_magnet_metadata_for_picker(self, chat_id: int, msg_id: int, pid: str) -> None:
        try:
            self._fetch_magnet_metadata_inner(chat_id, msg_id, pid)
        except QBittorrentError:
            # Do not leave a half-added torrent downloading on its own or a dialog that can never finish.
            with self._lock:
                item = self._pending_adds.pop(pid, None)
            info_hash = str((item or {}).get("info_hash") or "")
            if info_hash:
                try:
                    t = self._find_by_short_hash(info_hash[:12])
                    if t:
                        self._qbt.pause_torrents(str(t["hash"]))
                except QBittorrentError:
                    pass
            raise

    def _fetch_magnet_metadata_inner(self, chat_id: int, msg_id: int, pid: str) -> None:
        msg_id = self._update_msg(chat_id, msg_id, self._tr.t("preadd_fetching_meta"))
        outcome = self._fetch_metadata(pid)
        if outcome == "ok":
            with self._lock:
                text, markup = self._render_preadd_files(pid, 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        elif outcome:
            self._update_msg(chat_id, msg_id, self._tr.t("add_failed" if outcome == "failed" else "preadd_meta_timeout"))

    def _fetch_metadata(self, pid: str, timeout_sec: float = 15.0, keep: bool = True) -> str:
        """Add the magnet, wait for its file list and stop it again: "ok", "failed", "timeout" (the dialog
        is over then), or "" when the dialog was closed meanwhile. With keep=False a torrent whose list did
        not come is taken out again and the dialog stays open."""
        with self._lock:
            item = self._pending_adds.get(pid)
            if not item:
                return ""
            info_hash, links, cat, seq = item["info_hash"], list(item["links"]), item["category"], item["sequential"]
        if info_hash and self._qbt.get_torrent(info_hash) is not None:
            # Already in the list: the dialog must never take over (and on Cancel delete) that torrent.
            with self._lock:
                self._pending_adds.pop(pid, None)
            return "failed"
        ok = self._qbt.add_magnet(urls="\n".join(links), save_path="" if cat else self._default_save_path, category=cat, paused=False, sequential=seq, first_last_piece_prio=seq,
                                  metadata_only=True)
        if not ok:
            with self._lock:
                self._pending_adds.pop(pid, None)
            return "failed"
        if info_hash:
            with contextlib.suppress(QBittorrentError):   # a full download queue would keep it waiting for ever
                self._qbt.force_start_torrents(info_hash, value=True)
        full_hash, qbt_files = self._wait_for_torrent_files(info_hash, timeout_sec=timeout_sec, wanted=lambda: pid in self._pending_adds)
        if not full_hash or not qbt_files:
            t = self._find_by_short_hash(info_hash[:12]) if info_hash else None
            with self._lock:
                closed = pid not in self._pending_adds
            if t and (closed or not keep):   # it was only added for its file list
                self._qbt.delete_torrents(str(t["hash"]), delete_files=True)
            elif t:
                self._qbt.pause_torrents(str(t["hash"]))
            with self._lock:
                if keep:
                    self._pending_adds.pop(pid, None)
            return "" if closed else "timeout"
        self._qbt.pause_torrents(full_hash)
        parsed_files: list[dict[str, Any]] = []
        folders: list[str] = []
        seen_f: set[str] = set()
        for pos, qf in enumerate(qbt_files):
            qidx = int(qf.get("index", pos))
            rp = str(qf.get("name", f"file_{qidx}")).replace("\\", "/").lstrip("/")
            pts = [p for p in rp.split("/") if p]
            rel_p = pts[1:] if len(pts) > 1 else pts
            folder = "/".join(rel_p[:-1]) if len(rel_p) > 1 else ""
            if folder and folder not in seen_f:
                seen_f.add(folder)
                folders.append(folder)
            parsed_files.append({"index": qidx, "name": pts[-1] if pts else rp, "rel_path": rp, "folder": folder, "size": int(qf.get("size", 0) or 0)})
        with self._lock:
            item = self._pending_adds.get(pid)
        if not item:   # cancelled while waiting: the torrent was only added for its file list
            self._qbt.delete_torrents(full_hash, delete_files=True)
            return ""
        timer = threading.Timer(_PENDING_TTL_SEC + 30, self._prune_pending)   # nobody may come back to this dialog
        timer.daemon = True
        timer.start()
        with self._lock:
            item.update({"already_added_hash": full_hash, "fetched_category": cat, "fetching": False, "files": parsed_files, "folders": folders, "selected": {int(f["index"]) for f in parsed_files}})
        return "ok"

    def _toggle_preadd_folder(self, item: dict[str, Any], didx: int) -> None:
        if 0 <= didx < len(item["folders"]):
            td = item["folders"][didx]
            dids = [int(f["index"]) for f in item["files"] if f["folder"] == td]
            if all(i in item["selected"] for i in dids):
                item["selected"].difference_update(dids)
            else:
                item["selected"].update(dids)

    # ---- callback dispatch ----
    # act -> (handler method, minimum callback parts). Handlers return the view to redraw
    # ("main" | "cats" | "files" | "dirs", page, toast) or None when they answered the query themselves.
    _PREADD_ACTIONS: dict[str, tuple[str, int]] = {
        "sq": ("_preadd_toggle_sequential", 3),
        "ps": ("_preadd_toggle_paused", 3),
        "cm": ("_preadd_category_menu", 3),
        "cs": ("_preadd_category_set", 4),
        "fm": ("_preadd_files_page", 4),
        "ft": ("_preadd_file_toggle", 5),
        "fv": ("_preadd_only_videos", 4),
        "fj": ("_preadd_drop_junk", 4),
        "dr": ("_preadd_folders_page", 4),
        "dt": ("_preadd_folder_toggle", 5),
        "da": ("_preadd_folders_all", 5),
        "fd": ("_preadd_files_folder_toggle", 5),
        "fa": ("_preadd_files_all", 5),
        "mx": ("_preadd_magnet_text", 3),
        "mg": ("_preadd_fetch_metadata", 3),
        "bk": ("_preadd_back", 3),
        "no": ("_preadd_cancel", 3),
        "ok": ("_preadd_confirm", 3),
    }

    def _handle_preadd_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, role: Role, parts: list[str]) -> None:
        self._prune_pending()
        pid, act = parts[1], parts[2]
        with self._lock:
            item = self._pending_adds.get(pid)
        if not item:
            self._ack(cb_id, self._tr.t("preadd_expired"), alert=True)
            return
        if item["user_id"] != user_id and role is not Role.ADMIN:
            self._deny(cb_id)
            return
        if act in ("cm", "cs") and item.get("category_locked") and role is not Role.ADMIN:
            self._ack(cb_id, self._tr.t("preadd_category_locked"), alert=True)
            return
        spec = self._PREADD_ACTIONS.get(act)
        if item.get("fetching") or spec is None or len(parts) < spec[1]:
            self._ack(cb_id)
            return
        call = _PreaddCall(cb_id, chat_id, msg_id, pid, item)
        view = getattr(self, spec[0])(call, parts[3:])
        if view is not None:
            kind, page, toast = view
            text, markup = self._render_preadd_view(pid, kind, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, toast)

    def _render_preadd_view(self, pid: str, kind: str, page: int) -> tuple[str, dict[str, Any]]:
        if kind == "cats":
            return self._render_preadd_categories(pid)
        if kind == "files":
            return self._render_preadd_files(pid, page)
        if kind == "dirs":
            return self._render_preadd_folders(pid, page)
        return self._render_preadd(pid)

    # ---- options ----
    def _preadd_toggle_sequential(self, call: _PreaddCall, args: list[str]) -> _View:
        call.item["sequential"] = not call.item["sequential"]
        return ("main", 0, None)

    def _preadd_toggle_paused(self, call: _PreaddCall, args: list[str]) -> _View:
        call.item["paused"] = not call.item["paused"]
        return ("main", 0, None)

    def _preadd_category_menu(self, call: _PreaddCall, args: list[str]) -> _View:
        return ("cats", 0, None)

    def _preadd_category_set(self, call: _PreaddCall, args: list[str]) -> _View:
        item, idx = call.item, _num(args[0], -2)
        if args[0] == "-1":
            item["category"] = ""
        elif 0 <= idx < len(item["categories"]):
            item["category"] = item["categories"][idx]
        return ("main", 0, None)

    def _preadd_back(self, call: _PreaddCall, args: list[str]) -> _View:
        return ("main", 0, None)

    # ---- file selection ----
    def _preadd_files_page(self, call: _PreaddCall, args: list[str]) -> _View:
        return ("files", _num(args[0], 0), None)

    def _preadd_file_toggle(self, call: _PreaddCall, args: list[str]) -> _View:
        selected = call.item["selected"]
        fi = _num(args[1], -1)
        if fi in {int(f["index"]) for f in call.item["files"]}:
            if fi in selected:
                selected.discard(fi)
            else:
                selected.add(fi)
        return ("files", _num(args[0], 0), None)

    def _preadd_only_videos(self, call: _PreaddCall, args: list[str]) -> _View:
        vids = {int(f["index"]) for f in call.item["files"] if _is_video_file(f)}
        if not vids:
            self._ack(call.cb_id, self._tr.t("preadd_no_video"), alert=True)
            return None
        call.item["selected"] = vids
        return ("files", _num(args[0], 0), self._tr.t("preadd_video_applied", count=len(vids)))

    def _preadd_drop_junk(self, call: _PreaddCall, args: list[str]) -> _View:
        jids = {int(f["index"]) for f in call.item["files"] if _is_junk_or_sample(f)}
        removed = len(call.item["selected"] & jids)
        if removed == 0:
            self._ack(call.cb_id, self._tr.t("preadd_nojunk_none"))
            return None
        call.item["selected"] -= jids
        return ("files", _num(args[0], 0), self._tr.t("preadd_nojunk_applied", count=removed))

    def _preadd_files_folder_toggle(self, call: _PreaddCall, args: list[str]) -> _View:
        self._toggle_preadd_folder(call.item, _num(args[1], -1))
        return ("files", _num(args[0], 0), None)

    def _preadd_files_all(self, call: _PreaddCall, args: list[str]) -> _View:
        self._select_all_preadd(call.item, args[0] == "1")
        return ("files", _num(args[1], 0), None)

    # ---- folder selection ----
    def _preadd_folders_page(self, call: _PreaddCall, args: list[str]) -> _View:
        return ("dirs", _num(args[0], 0), None)

    def _preadd_folder_toggle(self, call: _PreaddCall, args: list[str]) -> _View:
        self._toggle_preadd_folder(call.item, _num(args[1], -1))
        return ("dirs", _num(args[0], 0), None)

    def _preadd_folders_all(self, call: _PreaddCall, args: list[str]) -> _View:
        self._select_all_preadd(call.item, args[0] == "1")
        return ("dirs", _num(args[1], 0), None)

    @staticmethod
    def _select_all_preadd(item: dict[str, Any], select: bool) -> None:
        item["selected"] = {int(f["index"]) for f in item["files"]} if select else set()

    # ---- magnet helpers ----
    def _preadd_magnet_text(self, call: _PreaddCall, args: list[str]) -> _View:
        item = call.item
        try:
            full = build_magnet(item["info_hash"], str(item.get("label") or ""), item.get("trackers") or [])
        except ValueError:
            self._ack(call.cb_id, self._tr.t("tx_no_meta"), alert=True)
            return None
        self._send_magnet_message(call.chat_id, str(item.get("label") or ""), item["info_hash"], full)
        self._ack(call.cb_id)
        return None

    def _preadd_fetch_metadata(self, call: _PreaddCall, args: list[str]) -> _View:
        call.item["fetching"] = True
        self._ack(call.cb_id)
        self._run_bg(self._fetch_magnet_metadata_for_picker, call.chat_id, call.msg_id, call.pid)
        return None

    # ---- finish ----
    def _preadd_cancel(self, call: _PreaddCall, args: list[str]) -> _View:
        self._preadd_discard(call.pid, call.item)
        self._update_msg(call.chat_id, call.msg_id, self._tr.t("preadd_cancelled"))
        self._ack(call.cb_id)
        return None

    def _preadd_discard(self, pid: str, item: dict[str, Any]) -> None:
        """Close the dialog without adding; a torrent that was only added for its file list goes again."""
        added_hash = item.get("already_added_hash", "")
        with self._lock:
            self._pending_adds.pop(pid, None)
        if added_hash:
            try:
                self._qbt.delete_torrents(added_hash, delete_files=True)
            except QBittorrentError:
                pass
        self._finish_request(item, None)

    def _preadd_confirm(self, call: _PreaddCall, args: list[str]) -> _View:
        item = call.item
        files, selected = item["files"], item["selected"]
        if files and not selected:
            self._ack(call.cb_id, self._tr.t("preadd_select_one"), alert=True)
            return None
        uid = int(item.get("user_id") or 0)
        if not item.get("approved"):
            # checked again here: several add dialogs may have been opened before any was confirmed
            problem = self._quota_problem(uid, self._auth.get_role(uid), max(1, len(item.get("links") or [])))
            if problem:
                self._ack(call.cb_id, truncate(re.sub(r"<[^>]+>", "", problem), 190), alert=True)
                return None
        with self._lock:
            self._pending_adds.pop(call.pid, None)
        self._ack(call.cb_id)  # answered at once: adding may wait a few seconds for qBittorrent
        _ok, done = self._preadd_commit(item)
        self._update_msg(call.chat_id, call.msg_id, done)
        return None

    def _preadd_commit(self, item: dict[str, Any]) -> tuple[bool, str]:
        """Add the torrent(s) of a finished dialog as chosen: (added?, text for the person)."""
        files, selected = item["files"], item["selected"]
        added_hash = item.get("already_added_hash", "")
        self._record_adder(item)
        ok = True
        if added_hash:  # metadata was fetched by adding the magnet paused: apply the selection to it
            if item["category"] != item.get("fetched_category", item["category"]):   # chosen after that
                self._qbt.set_category(added_hash, item["category"])
                target = self._preadd_target_dir(item)
                if target:
                    self._qbt.set_location(added_hash, target)
            self._apply_preadd_selection_to_qbt(added_hash, self._qbt.get_torrent_files(added_hash), item)
            if not item["paused"]:
                self._qbt.resume_torrents(added_hash)
            done = self._tr.t("preadd_added_selective", selected=len(selected), total=len(files))
        elif item["kind"] == "links":
            ok, done = self._preadd_add_links(item)
        else:
            ok, done = self._preadd_add_file(item)
        self._finish_request(item, bool(ok))
        return bool(ok), done

    def _record_adder(self, item: dict[str, Any]) -> None:
        """Remember who added the torrent(s): finish notice, "My torrents", daily limit (core/adders.py)."""
        uid = int(item.get("user_id") or 0)
        hashes = [str(item.get("already_added_hash") or ""), str(item.get("info_hash") or "")]
        hashes += adders.hashes_from_links(item.get("links") or [])
        adders.record(self._state, [h for h in hashes if h], uid)
        if uid and not item.get("approved") and self._auth.get_role(uid) is not Role.ADMIN:
            adders.count_add(self._state, uid, max(1, len(item.get("links") or [])))

    def _preadd_add_links(self, item: dict[str, Any]) -> tuple[bool, str]:
        ok = self._qbt.add_magnet(
            urls="\n".join(item["links"]),
            save_path="" if item["category"] else self._default_save_path,
            category=item["category"],
            paused=item["paused"],
            sequential=item["sequential"],
            first_last_piece_prio=item["sequential"],
        )
        return ok, (self._tr.t("added_magnet", count=len(item["links"])) if ok else self._tr.t("add_failed"))

    def _preadd_add_file(self, item: dict[str, Any]) -> tuple[bool, str]:
        files, selected = item["files"], item["selected"]
        partial = bool(files) and len(selected) < len(files)
        ok = self._qbt.add_torrent_file(
            filename=item["filename"],
            content=item["content"],
            save_path="" if item["category"] else self._default_save_path,
            category=item["category"],
            paused=True if partial else item["paused"],  # partial: start only after the selection is applied
            sequential=item["sequential"],
            first_last_piece_prio=item["sequential"],
        )
        if not ok:
            return False, self._tr.t("add_failed")
        if partial and item["info_hash"]:
            full_hash, qbt_files = self._wait_for_torrent_files(item["info_hash"], timeout_sec=5.0)
            if full_hash and qbt_files:
                self._apply_preadd_selection_to_qbt(full_hash, qbt_files, item)
                if not item["paused"]:
                    self._qbt.resume_torrents(full_hash)
                return True, self._tr.t("preadd_added_selective", selected=len(selected), total=len(files))
            self._logger.warning("File selection could not be applied to %s; the torrent stays paused.", item["filename"])
        return True, self._tr.t("added_file", filename=escape_html(item["filename"]))
