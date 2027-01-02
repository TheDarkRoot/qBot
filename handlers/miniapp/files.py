"""Mini App: the File Manager: storages, folders, copying and moving with progress, uploads, text files,
picture previews, properties, download links and the trash."""

from __future__ import annotations

import base64
import contextlib
import os
import secrets
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core import fileprops
from core.auth import Role
from core.file_scope import is_inside, touches
from core.filemanager import FileManagerError, total_size
from core.miniapp_auth import AppSession
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase
from telegram.client import MAX_UPLOAD_BYTES

if TYPE_CHECKING:
    from core.filemanager import FileManager
    from handlers.router import BotRouter

MAX_FILE_ROWS = 2000
MAX_ITEMS = 500                    # items of one copy, move or delete
UPLOAD_CHUNK = 2 * 1024 * 1024     # one request of an upload: the router never holds more in memory
UPLOAD_IDLE_SEC = 3600.0
UPLOAD_FULL_SEC = 120.0            # sooner when every place is taken: the app was closed in the middle of them
UPLOADS_MAX = 4
VIEW_SEC = 6 * 3600
THUMBS_MAX = 24                    # pictures of one request
THUMB_WHOLE_MAX = 3 * 1024 * 1024  # a picture without a small one inside is shown itself up to this size
USAGE_KEEP_SEC = 600.0
USAGE_IDLE_SEC = 20.0              # nobody looks any more: stop reading the disk
_PART = ".qbot-upload"
_VIDEO = {".mkv", ".mp4", ".avi", ".mov", ".webm", ".ts", ".m4v", ".3gp"}
SUBTITLE_MAX = 2 * 1024 * 1024


class _Cancelled(Exception):
    pass


class FileSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "drives"): (Role.ADMIN, "_drives"),
        ("GET", "files"): (Role.ADMIN, "_files"),
        ("POST", "files"): (Role.ADMIN, "_file_action"),
        ("GET", "filejob"): (Role.ADMIN, "_job_view"),
        ("POST", "filejob"): (Role.ADMIN, "_job_start"),
        ("POST", "filestop"): (Role.ADMIN, "_job_stop"),
        ("POST", "filelink"): (Role.ADMIN, "_file_link"),
        ("POST", "filesend"): (Role.ADMIN, "_file_send"),
        ("GET", "fileprops"): (Role.ADMIN, "_file_props"),
        ("POST", "fileexif"): (Role.ADMIN, "_file_exif"),
        ("GET", "fileview"): (Role.ADMIN, "_file_view"),
        ("POST", "thumbs"): (Role.ADMIN, "_thumbs"),
        ("GET", "sizes"): (Role.ADMIN, "_sizes"),
        ("GET", "filetext"): (Role.ADMIN, "_text_read"),
        ("POST", "filetext"): (Role.ADMIN, "_text_write"),
        ("POST", "upnew"): (Role.ADMIN, "_upload_new"),
        ("POST", "upchunk"): (Role.ADMIN, "_upload_chunk"),
        ("POST", "upstop"): (Role.ADMIN, "_upload_stop"),
        ("GET", "trash"): (Role.ADMIN, "_trash"),
        ("POST", "trash"): (Role.ADMIN, "_trash_action"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._job: dict[str, Any] = {"id": 0, "running": False}
        self._job_halt = False
        self._uploads: dict[str, dict[str, Any]] = {}
        self._usage: dict[str, Any] = {}      # the folder whose contents are being (or were last) measured

    def _fm(self, write: bool = False) -> FileManager:
        if not self._r._fm_enabled:
            raise ApiError(403, "fm_off")
        if write and not self._writable():
            raise ApiError(403, "readonly")
        return self._r._filemanager

    def _bot_dir(self) -> str:
        path = self._r._settings.path
        return str(path.parent if path is not None else Path(__file__).resolve().parent.parent.parent)

    def _guard(self, sess: AppSession, *paths: str) -> None:
        """The bot's own folder (token, accounts, passwords) needs the PIN, also inside a folder that holds it."""
        if any(p and touches(p, self._bot_dir()) for p in paths):
            self._need_pin(sess)

    def _writable(self) -> bool:
        return bool(self._r._filemanager.allow_write and self._r._cfg_section("web").get("allow_write", True))

    # ---- browsing ----

    def _storage_roots(self) -> list[dict[str, Any]]:
        """The connected storages the file manager may show, or its configured folders when there are none."""
        from handlers.features.filemanager import _clean_storage_name
        fm, out = self._fm(), []
        for s in self._r._fm_storages():
            try:
                path = fm.resolve(str(s.get("path") or ""))
            except FileManagerError:
                continue
            out.append({"n": _clean_storage_name(s), "p": path, **{k: int(s.get(k) or 0) for k in ("total", "used", "free")}})
        known = {s["p"] for s in out}
        for root in fm.roots:
            if root != "/" and root not in known:
                try:
                    du = shutil.disk_usage(root)
                except OSError:
                    continue
                out.append({"n": Path(root).name, "p": root, "total": du.total, "used": du.used, "free": du.free})
        return out

    def _drives(self, sess: AppSession, role: Role, args: Args) -> Reply:
        fm, save = self._fm(), str(self._r._default_save_path or "")
        try:
            save = fm.resolve(save) if save and Path(save).is_dir() else ""
        except FileManagerError:
            save = ""
        return {"list": self._cached("drives", 10, self._storage_roots), "save": save, "root": "/" in fm.roots,
                "write": self._writable(), "trash": len(self._trash_items())}

    def _files(self, sess: AppSession, role: Role, args: Args) -> Reply:
        fm = self._fm()
        real, entries = fm.list_dir(str(args.get("path") or "") or fm.default_dir())
        drives = self._cached("drives", 10, self._storage_roots)
        base = max((d for d in drives if real == d["p"] or real.startswith(d["p"].rstrip("/") + "/")), key=lambda d: len(d["p"]), default=None)
        crumbs, cur = [], real
        while base is None or cur != base["p"]:   # from here up to the storage (or the root)
            crumbs.append([os.path.basename(cur) or "/", cur])
            parent = fm.parent_of(cur)
            if parent == cur:
                break
            cur = parent
        if base is not None:
            crumbs.append([base["n"], base["p"]])
        try:
            free: int | None = shutil.disk_usage(real).free
        except OSError:
            free = None
        shown = [e for e in entries if not e.name.endswith(_PART)]
        return {"dir": real, "crumbs": crumbs[::-1], "free": free, "more": max(0, len(shown) - MAX_FILE_ROWS), "write": self._writable(),
                "list": [{"n": e.name, "p": e.path, "d": e.is_dir, "z": e.size, "t": int(e.mtime), "l": int(e.is_link)}
                         for e in shown[:MAX_FILE_ROWS]]}

    def _file_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        fm, act = self._fm(write=True), str(args.get("a") or "")
        path, name = str(args.get("path") or ""), str(args.get("name") or "").strip()
        self._guard(sess, *(self._paths(args) if act == "trash" else [path]))
        if act == "rename":
            fm.rename(path, name)
        elif act == "mkdir":
            fm.make_dir(path, name)
        elif act == "mkfile":
            fm.make_file(path, name)
        elif act == "trash":
            paths, bad = self._paths(args), []
            for p in paths:
                name, ok = os.path.basename(p), True
                try:
                    fm.trash(p)
                except FileManagerError as exc:
                    ok = False
                    bad.append([name, exc.code])
                self._audit(sess, "file-trash", ok, name)
            return {"done": len(paths) - len(bad), "errors": bad[:20]}
        else:
            raise ApiError(400, "bad_request")
        self._audit(sess, f"file-{act}", detail=f"{Path(path).name} {name}".strip())
        return {"ok": True}

    @staticmethod
    def _paths(args: Args) -> list[str]:
        paths = args.get("paths")
        if not isinstance(paths, list) or not 0 < len(paths) <= MAX_ITEMS or not all(isinstance(p, str) and p.startswith("/") for p in paths):
            raise ApiError(400, "bad_request")
        return list(dict.fromkeys(paths))

    # ---- copy and move: one job at a time, on its own ----

    def _job_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        with self._lock:
            return dict(self._job)

    def _job_stop(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._job_halt = True
        return {"ok": True}

    def _job_start(self, sess: AppSession, role: Role, args: Args) -> Reply:
        fm, act, paths = self._fm(write=True), args.get("a"), self._paths(args)
        if act not in ("copy", "move"):
            raise ApiError(400, "bad_request")
        dest = fm.resolve(str(args.get("dest") or ""))
        if not os.path.isdir(dest):
            raise FileManagerError("not_dir")
        self._guard(sess, *paths, *([dest] if is_inside(dest, [self._bot_dir()]) else []))
        with self._lock:
            if self._job["running"]:
                raise ApiError(409, "busy")
            job = {"id": int(self._job["id"]) + 1, "running": True, "act": act, "dest": dest, "name": os.path.basename(paths[0]), "i": 0,
                   "n": len(paths), "done": 0, "total": 0, "secs": 0, "ok": 0, "errors": [], "cancelled": False}
            self._job, self._job_halt = job, False

        def run() -> None:
            start = time.monotonic()

            def tick(count: int) -> None:
                if self._job_halt or self._r._shutdown_event.is_set():
                    raise _Cancelled
                with self._lock:
                    job["done"] += count
                    job["secs"] = int(time.monotonic() - start)
            try:
                dev = os.stat(dest).st_dev
                sizes = []
                for p in paths:   # a move within one disk is a rename: there is nothing to copy
                    here = act == "move" and os.path.lexists(p) and os.lstat(p).st_dev == dev
                    sizes.append(0 if here else total_size(p))
                with self._lock:
                    job["total"] = sum(sizes)
                for i, p in enumerate(paths):
                    with self._lock:
                        job.update(i=i + 1, name=os.path.basename(p), done=sum(sizes[:i]))
                    try:
                        if self._job_halt:
                            raise _Cancelled
                        (fm.copy if act == "copy" else fm.move)(p, dest, tick)
                        job["ok"] += 1
                        self._audit(sess, f"file-{act}", detail=os.path.basename(p))
                    except FileManagerError as exc:
                        self._audit(sess, f"file-{act}", False, os.path.basename(p))
                        with self._lock:
                            job["errors"] = [*job["errors"], [os.path.basename(p), exc.code]][:20]
            except _Cancelled:
                job["cancelled"] = True
            finally:
                with self._lock:
                    job["running"] = False
                self._stale("drives")
                if not job["cancelled"] and job["secs"] >= 5:
                    done: Any = self   # TodaySection of the same app
                    done._tell(sess, f"job_{act}_done" if job["ok"] else "job_files_failed", "files", count=job["ok"], name=job["name"])
        self._thread(run)
        return {"id": job["id"]}

    # ---- out: links, the chat, pictures, properties ----

    def _file_link(self, sess: AppSession, role: Role, args: Args) -> Reply:
        real = self._fm().resolve(str(args.get("path") or ""))
        self._guard(sess, real)
        return self._links(sess, real)

    def _file_send(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Send a file into the chat (Telegram takes up to 50 MB from a bot); streamed from the disk."""
        real, size = self._fm().open_for_download(str(args.get("path") or ""))
        self._guard(sess, real)
        if not 0 < size <= MAX_UPLOAD_BYTES or not os.path.isfile(real):
            raise ApiError(400, "send_size")
        self._audit(sess, "file-send", detail=Path(real).name)
        self._thread(self._r._sf_upload_bg, self._chat_of(sess), real)
        return {"ok": True}

    def _file_props(self, sess: AppSession, role: Role, args: Args) -> Reply:
        fm = self._fm()
        path = fm.item(str(args.get("path") or ""))
        e = fm.info(path)
        try:
            info = os.stat(e.path)
        except OSError:
            info = os.lstat(path)
        out: Reply = {"path": path, "dir": e.is_dir, "size": e.size, "mtime": int(info.st_mtime), "ctime": int(info.st_ctime),
                      "mode": oct(info.st_mode & 0o7777)[2:], "link": os.readlink(path) if os.path.islink(path) else ""}
        if e.is_dir:
            out["size"], out["dirs"], out["files"] = fileprops.dir_stats(e.path)
        else:
            out["type"] = fileprops.type_label(e.path)
            out["dims"] = fileprops.image_dimensions(e.path)
            out["exif"] = [[str(k), str(v)[:300]] for k, v in fileprops.all_metadata(e.path).items()] if fileprops.is_image(e.path) else []
        return out

    def _file_exif(self, sess: AppSession, role: Role, args: Args) -> Reply:
        real = self._fm().resolve(str(args.get("path") or ""))
        tags = fileprops.all_metadata(real)
        if not tags:
            raise ApiError(404, "no_record")
        name = os.path.basename(real)
        text = f"{name}\n{'=' * len(name)}\n\n" + "\n".join(f"{k}: {v}" for k, v in tags.items())
        return {"url": self._share(text, f"{Path(name).stem}-exif.txt")}

    def _file_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """A short-lived address on this server from which the page shows a picture or plays a video."""
        real, _size = self._fm().open_for_download(str(args.get("path") or ""))
        self._guard(sess, real)
        return {"src": self._view_src(real), "subs": self._subtitles(real)}

    def _subtitles(self, real: str) -> list[dict[str, str]]:
        """The subtitles that lie beside a video: files that begin with its name, and those in a "Subs" folder."""
        video = Path(real)
        if video.suffix.lower() not in _VIDEO:
            return []
        out: list[dict[str, str]] = []
        for folder, all_of_them in ((video.parent, False), *((video.parent / n, True) for n in ("Subs", "subs", "Subtitles"))):
            try:
                found = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".srt", ".vtt") and p.is_file() and not p.is_symlink()
                               and (all_of_them or p.name.startswith(video.stem)) and p.stat().st_size < SUBTITLE_MAX)
            except OSError:
                continue
            out += [{"src": self._view_src(str(p)), "n": p.stem.removeprefix(video.stem).strip(" ._-") or p.suffix[1:].upper()} for p in found]
        return out[:8]

    def _view_src(self, real: str) -> str:
        from core.webserver import sign_download_token
        return f"/d/{sign_download_token(self._r._fm_link_secret(), real, int(time.time()) + VIEW_SEC)}?play"

    def _thumbs(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Small pictures for the gallery: the one inside a photo, or the address of the file. The router
        never scales a picture itself."""
        fm, paths = self._fm(), self._paths(args)
        if len(paths) > THUMBS_MAX:
            raise ApiError(400, "bad_request")
        out: list[dict[str, Any]] = []
        for path in paths:
            try:
                real, size = fm.open_for_download(path)
            except FileManagerError:
                out.append({})
                continue
            kind = real.rsplit(".", 1)[-1].lower()
            small = fileprops.embedded_thumbnail(real) if kind in ("jpg", "jpeg") else None
            if small:
                out.append({"img": "data:image/jpeg;base64," + base64.b64encode(small[0]).decode("ascii"), "o": small[1]})
            elif fileprops.is_image(real) and (kind in ("heic", "heif") or size <= THUMB_WHOLE_MAX):
                out.append({"src": self._view_src(real)})
            else:
                out.append({})
        return {"list": out}

    # ---- what fills the disk ----

    def _sizes(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """The size of everything directly in a folder. Counted by one job in the background; each answer
        holds what is known so far, and the job ends when the page stops asking."""
        real, entries = self._fm().list_dir(str(args.get("path") or ""))
        now = time.monotonic()
        with self._lock:
            use = self._usage
            again = use.get("dir") == real and (use["running"] or (use["whole"] and now - use["at"] < USAGE_KEEP_SEC and args.get("again") != "1"))
            if not again:
                use["halt"] = True   # the old job, if one is running, sees this in its own record
                use = self._usage = {"dir": real, "running": True, "whole": False, "halt": False, "at": now, "asked": now, "rows": {}}
            use["asked"] = now
        if not again:
            folders = [e.path for e in entries if e.is_dir and not e.is_link]
            use["rows"] = {e.path: {"n": e.name, "p": e.path, "d": e.is_dir, "z": 0 if e.is_dir else e.size, "f": 0,
                                    "ok": not e.is_dir or e.is_link} for e in entries if not e.name.endswith(_PART)}
            self._thread(self._measure, use, folders)
        with self._lock:
            return {"dir": real, "running": use["running"], "list": [dict(r) for r in use["rows"].values()]}

    def _measure(self, use: dict[str, Any], folders: list[str]) -> None:
        try:
            for top in folders:
                row, stack = use["rows"].get(top), [] if top in ("/proc", "/sys", "/dev") else [top]
                try:
                    disk = os.stat(top).st_dev
                except OSError:
                    stack = []
                while stack and row is not None:
                    if use["halt"] or self._r._shutdown_event.is_set() or time.monotonic() - use["asked"] > USAGE_IDLE_SEC:
                        return
                    size = files = 0
                    try:
                        with os.scandir(stack.pop()) as found:
                            for item in found:
                                try:
                                    info = item.stat(follow_symlinks=False)
                                    if item.is_dir(follow_symlinks=False):
                                        if info.st_dev == disk:   # not into another disk
                                            stack.append(item.path)
                                    else:
                                        size, files = size + info.st_size, files + 1
                                except OSError:
                                    continue
                    except OSError:
                        continue
                    with self._lock:
                        row["z"] += size
                        row["f"] += files
                if row is not None:
                    row["ok"] = True
            use["whole"] = True
        finally:
            with self._lock:
                use.update(running=False, at=time.monotonic())

    # ---- text files ----

    def _text_read(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._guard(sess, str(args.get("path") or ""))
        text, stamp = self._fm().read_text(str(args.get("path") or ""))
        return {"text": text, "stamp": str(stamp), "write": self._writable()}   # too long for a JavaScript number

    def _text_write(self, sess: AppSession, role: Role, args: Args) -> Reply:
        path, text, stamp = str(args.get("path") or ""), args.get("text"), str(args.get("stamp") or "")
        if not isinstance(text, str) or not stamp.isdigit():
            raise ApiError(400, "bad_request")
        self._guard(sess, path)
        new = self._fm(write=True).write_text(path, text, int(stamp))
        self._audit(sess, "file-edit", detail=Path(path).name)
        return {"stamp": str(new)}

    # ---- uploads: in pieces, straight to the disk ----

    def _upload_new(self, sess: AppSession, role: Role, args: Args) -> Reply:
        size, name = args.get("size"), str(args.get("name") or "")
        if type(size) is not int or size < 0:
            raise ApiError(400, "bad_request")
        target = self._fm(write=True).make_upload_target(str(args.get("dir") or ""), name)
        self._guard(sess, *([target] if is_inside(os.path.dirname(target), [self._bot_dir()]) else []))
        if os.path.lexists(target):
            raise FileManagerError("exists")
        if size > shutil.disk_usage(os.path.dirname(target)).free:
            raise FileManagerError("no_space")
        self._upload_sweep(os.path.dirname(target))
        with self._lock:
            if len(self._uploads) >= UPLOADS_MAX:
                raise ApiError(409, "busy")
            uid = secrets.token_hex(8)
            part = os.path.join(os.path.dirname(target), f".{uid}{_PART}")
            self._uploads[uid] = {"uid": sess.uid, "part": part, "target": target, "size": size, "at": 0, "seen": time.monotonic(), "busy": False}
        try:
            with open(part, "xb"):
                pass
        except OSError as exc:
            self._upload_drop(uid)
            raise FileManagerError("permission" if isinstance(exc, PermissionError) else "io_error") from exc
        return {"id": uid, "chunk": UPLOAD_CHUNK, **(self._upload_finish(sess, uid) if size == 0 else {})}

    def _upload(self, sess: AppSession, args: Args) -> tuple[str, dict[str, Any]]:
        uid = str(args.get("id") or "")
        with self._lock:
            up = self._uploads.get(uid)
        if up is None or up["uid"] != sess.uid:
            raise ApiError(404, "upload_gone")
        return uid, up

    def _upload_chunk(self, sess: AppSession, role: Role, args: Args) -> Reply:
        uid, up = self._upload(sess, args)
        data = args["content"]
        with self._lock:
            if up["busy"]:
                raise ApiError(409, "busy")
            if str(args.get("at")) != str(up["at"]):   # an answer got lost: tell the page where to go on
                return {"at": up["at"]}
            if not data or up["at"] + len(data) > up["size"]:
                raise ApiError(400, "bad_request")
            up["busy"] = True
        try:
            with open(up["part"], "r+b") as fh:
                fh.seek(up["at"])
                fh.write(data)
        except OSError as exc:
            up["busy"] = False
            self._upload_drop(uid)
            raise FileManagerError("no_space" if exc.errno == 28 else "io_error") from exc
        with self._lock:   # together: a repeated piece must not find the old place free again
            up.update(at=up["at"] + len(data), seen=time.monotonic(), busy=False)
        return {"at": up["at"], **(self._upload_finish(sess, uid) if up["at"] == up["size"] else {})}

    def _upload_finish(self, sess: AppSession, uid: str) -> Reply:
        up = self._uploads[uid]
        if os.path.lexists(up["target"]):   # somebody made that file meanwhile
            self._upload_drop(uid)
            raise FileManagerError("exists")
        try:
            os.rename(up["part"], up["target"])
        except OSError as exc:
            self._upload_drop(uid)
            raise FileManagerError("io_error") from exc
        with self._lock:
            self._uploads.pop(uid, None)
        self._audit(sess, "file-upload", detail=os.path.basename(up["target"]))
        return {"ok": True}

    def _upload_drop(self, uid: str) -> None:
        with self._lock:
            up = self._uploads.pop(uid, None)
        if up is not None:
            Path(up["part"]).unlink(missing_ok=True)

    def _upload_sweep(self, folder: str) -> None:
        """Give up uploads nobody continues, and pieces left in this folder by an earlier run of the bot."""
        now = time.monotonic()
        with self._lock:
            idle = UPLOAD_IDLE_SEC if len(self._uploads) < UPLOADS_MAX else UPLOAD_FULL_SEC
            old = [k for k, v in self._uploads.items() if now - v["seen"] > idle and not v["busy"]]
            active = {v["part"] for v in self._uploads.values()}
        for uid in old:
            self._upload_drop(uid)
        for left in Path(folder).glob(f".*{_PART}"):
            with contextlib.suppress(OSError):
                if str(left) not in active and time.time() - left.stat().st_mtime > UPLOAD_IDLE_SEC:
                    left.unlink()

    def _upload_stop(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._upload_drop(self._upload(sess, args)[0])
        return {"ok": True}

    # ---- trash ----

    def _trash_items(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self._r._fm_trash_items()
        return found

    def _trash_roots(self) -> list[str] | None:
        return [s["path"] for s in self._r._fm_storages()] or None

    def _trash(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._fm()
        rows = []
        for it in self._trash_items():
            stamp = str(it["name"]).split("_", 1)[0]
            rows.append({"n": it["display"], "p": it["path"], "d": it["is_dir"], "z": it["size"], "from": os.path.dirname(it["original"]),
                         "t": int(stamp) if stamp.isdigit() else int(it["mtime"])})
        return {"list": sorted(rows, key=lambda r: -r["t"]), "write": self._writable()}

    def _trash_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        fm, act = self._fm(write=True), args.get("a")
        if act == "empty":
            self._need_pin(sess)   # gone for good
            count = fm.empty_trash(self._trash_roots())
            self._audit(sess, "trash-empty", detail=f"{count} items")
            self._stale("drives")
            return {"count": count}
        path = str(args.get("path") or "")
        if path not in {it["path"] for it in self._trash_items()}:
            raise FileManagerError("not_found")
        if act == "restore":
            back = fm.restore(path)
            self._audit(sess, "trash-restore", detail=os.path.basename(back))
            return {"dir": os.path.dirname(back)}
        if act == "purge":
            self._need_pin(sess)
            fm.purge(path)
            self._audit(sess, "trash-purge", detail=os.path.basename(path))
            return {"ok": True}
        raise ApiError(400, "bad_request")
