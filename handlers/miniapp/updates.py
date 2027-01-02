"""Mini App: qBot's own updates and the Entware packages."""

from __future__ import annotations

import shutil
import subprocess
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.app_release import RELEASE
from core.auth import Role
from core.deps import missing_packages, valid_package_names
from core.miniapp_auth import AppSession
from core.release_check import is_release_tag, version_key
from core.release_verify import fingerprint, load_allowed_signers
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase
from handlers.router_parts import updates as U
from monitor.entware_ops import check_opkg_updates, install_opkg_packages, run_opkg_upgrade

if TYPE_CHECKING:
    from handlers.router import BotRouter


class UpdateSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "update"): (Role.ADMIN, "_update_view"),
        ("POST", "update"): (Role.ADMIN, "_update_start"),
        ("POST", "channel"): (Role.ADMIN, "_channel"),
        ("GET", "opkg"): (Role.ADMIN, "_opkg_view"),
        ("POST", "opkg"): (Role.ADMIN, "_opkg_start"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._opkg: dict[str, Any] = {"running": "", "found": None, "result": None}

    # ---- qBot ----

    def _update_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r = self._r
        out: Reply = {"version": r._app_version, "error": r._update_error, "running": U._updater_running()}
        if args.get("brief"):   # asked every few seconds while an update runs
            return out
        channel, git = r._update_channel(), U._git_update_supported()

        def read() -> dict[str, Any]:
            latest, err = r._fetch_latest_github_version()
            r._record_update_check(latest, err)
            RELEASE.look(r._github_repo, r._app_version, r._state, channel == "beta")
            if latest and is_release_tag(latest, allow_pre=True):
                r._latest_tag = latest
            newer = bool(latest) and version_key(str(latest)) > version_key(r._app_version)
            return {"latest": latest or "", "check_error": err if latest is None else "", "newer": newer,
                    "notes": r._whats_new_items(str(latest)) if newer else [],
                    "url": f"https://github.com/{r._github_repo}/releases/tag/{latest}" if latest else "",
                    "checked": datetime.now().strftime("%d.%m.%Y %H:%M"), "changed": self._local_changes() if git else 0}
        return {**out, **self._cached(f"update-{channel}", 600, read), "channel": channel, "can": git,
                "keys": [fingerprint(k) for k in load_allowed_signers(U._BASE_DIR / "deploy" / "allowed_signers")[:3]],
                "back": git and U._UPDATE_PREV_FILE.is_file()}

    @staticmethod
    def _local_changes() -> int:
        """Files of the installation that were changed by hand: an update puts the released ones back."""
        git = shutil.which("git", path="/opt/bin:/usr/bin:/bin")
        if not git:
            return 0
        try:
            out = subprocess.run([git, "-C", str(U._BASE_DIR), "status", "--porcelain", "--untracked-files=no"],
                                 capture_output=True, text=True, timeout=15, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            return 0
        return len(out.splitlines())

    def _update_start(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Start the update (or the way back). The updater restarts the bot; the page waits for that."""
        if args.get("a") not in ("update", "rollback"):
            raise ApiError(400, "bad_request")
        self._need_pin(sess)
        r, back = self._r, args["a"] == "rollback"
        if not r._claim_update():
            raise ApiError(409, "update_busy")
        started = False
        try:
            problem = r._update_blocker(back) or r._spawn_updater(self._chat_of(sess), back)
            started = not problem
        finally:
            if not started:
                r._release_update_claim()
        self._audit(sess, str(args["a"]), started, str(r._latest_tag or ""))
        if problem:
            raise ApiError(409, "failed", msg=self._plain(problem)[:300])
        return {"ok": True}

    def _channel(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if args.get("channel") not in ("stable", "beta"):
            raise ApiError(400, "bad_request")
        self._store({("bot", "update_channel"): args["channel"]})
        self._r._latest_tag = None
        self._audit(sess, "channel", detail=args["channel"])
        return {"ok": True}

    # ---- Entware packages ----

    def _opkg_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        with self._lock:
            return {**self._opkg, "missing": missing_packages()}

    def _opkg_start(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Both take up to minutes, so they run on their own and the page asks how far they are."""
        act = args.get("a")
        if act not in ("check", "upgrade", "deps"):
            raise ApiError(400, "bad_request")
        if act != "check":
            self._need_pin(sess)
        missing = missing_packages() if act == "deps" else []
        with self._lock:
            if self._opkg["running"]:
                raise ApiError(409, "busy")
            packages = list((self._opkg["found"] or {}).get("packages") or [])
            if act == "upgrade" and not packages or act == "deps" and not missing:
                raise ApiError(400, "bad_request")
            self._opkg = {**self._opkg, "running": act, "result": None}

        def run() -> None:
            found, result, began = None, None, time.monotonic()
            try:
                if act == "deps":   # Python modules the bot needs but Entware ships separately
                    done = install_opkg_packages(valid_package_names(missing))
                    left = missing_packages()
                    result = {"ok": bool(done.get("ok")) and not left, "error": str(done.get("error") or "")[:300], "duration_sec": int(time.monotonic() - began),
                              "upgraded": [{"name": p, "old": "", "new": ""} for p in missing if p not in left], "remaining": left}
                    self._audit(sess, "opkg-install", bool(result["ok"]), " ".join(missing))
                    return
                if act == "upgrade":
                    done = run_opkg_upgrade(packages)
                    result = {k: done.get(k) for k in ("ok", "error", "upgraded", "remaining", "duration_sec")}
                    self._audit(sess, "opkg-upgrade", bool(done.get("ok")))
                found = check_opkg_updates()
                self._r._record_opkg_check(found)
            finally:
                with self._lock:
                    self._opkg = {"running": "", "found": found or self._opkg["found"], "result": result}
        self._thread(run)
        return {"ok": True}
