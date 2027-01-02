"""Mini App and WebUI: the extras that can be switched off on a device with little memory: my series with their dates,
opening archives, converting videos and the film library. Their code is loaded only when they are used."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.auth import Role
from core.filemanager import FileManagerError
from core.miniapp_auth import AppSession
from handlers.miniapp.base import LOG, ApiError, Args, Reply, Routes, is_bool
from handlers.miniapp.files import FileSection, _Cancelled

if TYPE_CHECKING:
    from handlers.router import BotRouter

NAMES = ("shows", "unpack", "convert", "movies", "gate", "frame")


class ExtrasSection(FileSection):
    ROUTES: Routes = {
        **FileSection.ROUTES,
        ("GET", "extras"): (Role.ADMIN, "_extras"),
        ("POST", "extras"): (Role.ADMIN, "_extras_set"),
        ("POST", "extrakit"): (Role.ADMIN, "_extra_kit"),
        ("GET", "shows"): (Role.ADMIN, "_shows"),
        ("GET", "showfind"): (Role.ADMIN, "_show_find"),
        ("POST", "showpick"): (Role.ADMIN, "_show_pick"),
        ("GET", "movies"): (Role.ADMIN, "_movies"),
        ("POST", "movies"): (Role.ADMIN, "_movies_do"),
        ("POST", "unpack"): (Role.ADMIN, "_unpack"),
        ("GET", "convert"): (Role.ADMIN, "_convert_look"),
        ("POST", "convert"): (Role.ADMIN, "_convert"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._kit: dict[str, str] = {}

    # ---- switches ----

    def _extras_on(self, role: Role) -> dict[str, bool]:
        return {k: bool(v) for k, v in self._r._cfg_section("extras").items() if k in NAMES} if role is Role.ADMIN else {}

    def _need_extra(self, name: str) -> None:
        if not self._r._cfg_section("extras").get(name):
            raise ApiError(409, "extra_off")

    def _extras(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from core import convert, unpack
        ram = 0
        try:
            with open("/proc/meminfo", encoding="ascii") as fh:
                ram = int(fh.readline().split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return {"on": self._extras_on(role), "ram": ram, "free": convert.free_kb(), "tools": {**unpack.ready(), "ffmpeg": bool(convert.program())}, "kit": dict(self._kit)}

    def _extras_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._store_checked("extras", args, dict.fromkeys(NAMES, is_bool))
        self._audit(sess, "extras", detail=", ".join(f"{k}={args[k]}" for k in NAMES if k in args))
        if "gate" in args or "frame" in args:
            me: Any = self   # DivoomSection of the same app
            me._divoom_apply()
        return {"on": self._extras_on(role)}

    def _extra_kit(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Install the program an extra needs from Entware; the names differ between devices, so each is tried."""
        from core import unpack
        from monitor.entware_ops import install_opkg_packages, opkg_available
        kinds = {**unpack.PACKAGES, "ffmpeg": ("ffmpeg",)}
        kind = str(args.get("kind") or "")
        if kind not in kinds:
            raise ApiError(400, "bad_request")
        if not opkg_available():
            raise ApiError(409, "no_opkg")
        if "run" in self._kit.values():
            raise ApiError(409, "busy")
        self._kit = {kind: "run"}
        self._audit(sess, "extras:install", detail=kind)

        def work() -> None:
            error = ""
            try:
                for name in kinds[kind]:
                    res = install_opkg_packages([name])
                    if res.get("ok"):
                        self._kit = {kind: "ok"}
                        return
                    error = str(res.get("error") or "opkg")
            except Exception as exc:
                LOG.warning("Package for %s could not be installed: %s", kind, exc)
                error = str(exc)
            self._kit = {kind: error[-160:] or "opkg"}
        self._thread(work)
        return {"ok": True}

    # ---- my series ----

    def _show_book(self) -> Any:
        from core.shows import Shows
        book = self.__dict__.get("_book")
        if book is None:
            book = self.__dict__["_book"] = Shows(self._r._state, self._r._shutdown_event.is_set)
        return book

    def _shows(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_extra("shows")
        goal, book = self._r._flows.config()["goals"]["series"], self._show_book()
        followed = goal["shows"]
        old, failed = book.old(followed), book.failed()
        if old and not book.busy and not failed:
            self._thread(book.refresh, old, {s["id"] for s in followed})
        known = book.info()
        keys = ("tv", "t", "th", "w", "y", "st", "d", "next", "prev")
        return {"on": goal["on"], "busy": bool(old) and not failed, "gone": bool(old) and failed, "list": [
            {**s, **self._r._flows.show_state(s), "i": {k: known.get(s["id"], {}).get(k) for k in keys} if known.get(s["id"], {}).get("tv") else None} for s in followed]}

    def _show_find(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_extra("shows")
        from core.shows import search
        text = str(args.get("q") or "").strip()[:80]
        if len(text) < 2:
            raise ApiError(400, "field", field="q")
        try:
            return {"list": search(text)}
        except (OSError, ValueError) as exc:
            raise ApiError(502, "no_tvmaze") from exc

    def _show_pick(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_extra("shows")
        show, tv = str(args.get("id") or ""), args.get("tv")
        if type(tv) is not int or not 0 < tv < 10_000_000 or all(s["id"] != show for s in self._r._flows.config()["goals"]["series"]["shows"]):
            raise ApiError(400, "bad_request")
        self._show_book().pick(show, tv)
        return {"ok": True}

    # ---- films and series on the disks ----

    def _library(self) -> Any:
        from core.library import Library
        lib = self.__dict__.get("_lib")
        if lib is None:
            lib = self.__dict__["_lib"] = Library(Path(self._bot_dir()), lambda: bool(self._r._cfg_section("extras")["movies"]), self._r._shutdown_event.is_set)
        return lib

    def _movies(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_extra("movies")
        lib = self._library()
        data = lib.load()
        rows = [{**{k: i[k] for k in ("p", "z", "t", "k", "n", "y")}, **({"s": i["s"], "e": i["e"]} if i["k"] == "s" else {}), "g": lib.key(i)} for i in data["items"]]
        return {"at": data["at"], "busy": lib.busy, "left": lib.left, "cut": data["cut"], "list": rows, "info": {k: v for k, v in data["info"].items() if v}}

    def _movies_do(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_extra("movies")
        lib = self._library()
        if args.get("a") == "again":
            lib.again(str(args.get("g") or ""))
        elif args.get("a") != "scan":
            raise ApiError(400, "bad_request")
        if lib.busy:
            raise ApiError(409, "busy")
        roots = [d["p"] for d in self._cached("drives", 10, self._storage_roots)]
        save = str(self._r._default_save_path or "")
        if save and not any(save == r or save.startswith(r.rstrip("/") + "/") for r in roots):
            roots.append(save)
        self._thread(lib.run, roots, sess.lang)
        return {"ok": True}

    # ---- archives and videos: the same place for a running job as copying ----

    def _long_job(self, sess: AppSession, act: str, path: str, total: int, work: Callable[[Callable[[int], None]], str], broken: type[Exception]) -> Reply:
        folder = os.path.dirname(path)
        with self._lock:
            if self._job["running"]:
                raise ApiError(409, "busy")
            job: dict[str, Any] = {"id": int(self._job["id"]) + 1, "running": True, "act": act, "dest": folder, "name": os.path.basename(path), "i": 1, "n": 1,
                   "done": 0, "total": total, "secs": 0, "ok": 0, "errors": [], "cancelled": False, "made": ""}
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
                made = work(tick)
                job.update(ok=1, made=os.path.basename(made))
            except _Cancelled:
                job["cancelled"] = True
            except broken as exc:
                job["errors"] = [[job["name"], str(exc)]]
            except OSError as exc:
                job["errors"] = [[job["name"], "no_space" if exc.errno == 28 else "io_error"]]
            except Exception as exc:
                LOG.warning("%s of %s failed: %s", act, job["name"], exc)
                job["errors"] = [[job["name"], "io_error"]]
            finally:
                self._audit(sess, f"file-{act}", bool(job["ok"]), str(job["name"]))
                with self._lock:
                    job["running"] = False
                self._stale("drives")
                if not job["cancelled"] and int(time.monotonic() - start) >= 5:
                    done: Any = self   # TodaySection of the same app
                    done._tell(sess, f"job_{act}_done" if job["ok"] else "job_files_failed", "files", name=job["made"] or job["name"])
        self._thread(run)
        return {"id": job["id"]}

    def _job_file(self, sess: AppSession, path: str) -> str:
        real, _size = self._fm(write=True).open_for_download(path)
        self._guard(sess, real)
        if not os.path.isfile(real):
            raise FileManagerError("is_dir")
        return real

    def _unpack(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_extra("unpack")
        from core import unpack
        real = self._job_file(sess, str(args.get("path") or ""))
        kind = unpack.kind_of(real)
        if not kind:
            raise ApiError(400, "up_kind")
        if kind in ("rar", "7z") and not unpack.program(kind):
            raise ApiError(409, "up_tool")
        return self._long_job(sess, "unpack", real, unpack.size_hint(real), lambda tick: unpack.unpack(real, os.path.dirname(real), tick), unpack.UnpackError)

    def _convert_look(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """What a video is made of and what can be done with it here."""
        self._need_extra("convert")
        from core import convert
        real = self._job_file(sess, str(args.get("path") or ""))
        try:
            seen = convert.look(real)
        except convert.ConvertError as exc:
            raise ApiError(409, f"cv_{exc}") from exc
        return {**seen, "slow": convert.can_encode(), "ext": real.rsplit(".", 1)[-1].lower()}

    def _convert(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_extra("convert")
        from core import convert
        mode = str(args.get("mode") or "")
        if mode not in convert.MODES:
            raise ApiError(400, "bad_request")
        real = self._job_file(sess, str(args.get("path") or ""))
        try:
            seen = convert.look(real)
        except convert.ConvertError as exc:
            raise ApiError(409, f"cv_{exc}") from exc
        if convert.free_kb() < convert.FEW_KB[mode]:
            raise ApiError(409, "cv_memory")
        return self._long_job(sess, "convert", real, seen["secs"], lambda tick: convert.convert(real, mode, tick, seen), convert.ConvertError)
