"""Auto recovery: torrents in an error state after a restart are resumed, then rechecked, once their
files are back (never while the disk is missing: a recheck would start them from 0 %)."""

from __future__ import annotations

import os
import time
import urllib.parse

from core import notify_buttons as nb
from core.localize import per_recipient_language
from core.notifier_parts.context import NotifierContext
from core.pausing import HOLD
from telegram.client import escape_html


class RecoveryMixin(NotifierContext):
    _ERROR_STATES = ("missingFiles", "error")

    @property
    def recover_enabled(self) -> bool:
        with self._lock:
            return self._recover_enabled

    def set_recover_enabled(self, value: bool) -> None:
        with self._lock:
            self._recover_enabled = bool(value)
            if not value:
                self._recover.clear()

    def qbt_is_local(self) -> bool:
        try:
            host = urllib.parse.urlparse(str(self._qbt.get_connection_info().get("url") or "")).hostname or ""
        except Exception:
            return False
        return host in ("127.0.0.1", "localhost", "::1") or host.startswith("127.")

    @staticmethod
    def _torrent_path(item: dict) -> str:
        return str(item.get("content_path") or item.get("save_path") or "").strip()

    def recover_now(self) -> int:
        """Try to resume errored torrents right away (those whose files are in place)."""
        if not self.qbt_is_local():
            return 0
        torrents = self._qbt.get_torrents()
        targets = [
            str(t["hash"]) for t in torrents
            if str(t.get("state", "")) in self._ERROR_STATES and os.path.exists(self._torrent_path(t))
        ]
        if targets:
            self._qbt.resume_torrents(targets)
            now = time.monotonic()
            with self._lock:
                for h in targets:
                    self._recover[h] = {"step": 1, "ts": now, "name": "", "missing_since": None, "missing_sent": False}
        return len(targets)

    def _auto_recover(self, torrents: list) -> None:
        if not self.recover_enabled or not self.qbt_is_local() or HOLD.on:
            return
        now = time.monotonic()
        errored = {str(t["hash"]): t for t in torrents if t.get("hash") and str(t.get("state", "")) in self._ERROR_STATES}
        recovered: list = []
        to_resume: list = []
        to_recheck: list = []
        failed: list = []
        missing: list = []
        with self._lock:
            for h in list(self._recover):
                if h not in errored:
                    if self._recover[h]["step"] >= 1:
                        recovered.append(self._recover[h]["name"] or h[:10])
                    del self._recover[h]
            for h, t in errored.items():
                name = str(t.get("name") or h[:10])
                e = self._recover.setdefault(h, {"step": 0, "ts": now, "name": name, "missing_since": None, "missing_sent": False})
                e["name"] = name
                if not os.path.exists(self._torrent_path(t)):
                    # The disk may not be mounted yet: NEVER recheck while the files are missing
                    # (a recheck would drop the torrent to 0% and download it again).
                    e["missing_since"] = e["missing_since"] or now
                    if not e["missing_sent"] and now - e["missing_since"] >= 600:
                        e["missing_sent"] = True
                        missing.append(name)
                    continue
                e["missing_since"] = None
                if e["step"] == 0:
                    to_resume.append(h)
                    e.update(step=1, ts=now)
                elif e["step"] == 1 and now - e["ts"] >= self._recover_wait:
                    to_recheck.append(h)
                    e.update(step=2, ts=now)
                elif e["step"] == 2 and now - e["ts"] >= 1800:
                    e["step"] = 3
                    failed.append(name)
        if to_resume:
            self._logger.info("Auto-recover: resuming %d errored torrent(s)", len(to_resume))
            self._qbt.resume_torrents(to_resume)
        if to_recheck:
            self._logger.info("Auto-recover: rechecking %d torrent(s)", len(to_recheck))
            self._qbt.recheck_torrents(to_recheck)

        self._send_recover_report(recovered, failed, missing)

    @per_recipient_language
    def _send_recover_report(self, recovered: list, failed: list, missing: list) -> None:
        def _names(items: list) -> str:
            shown = "\n".join(f"• {escape_html(n[:60])}" for n in items[:10])
            return shown + (f"\n<i>… +{len(items) - 10}</i>" if len(items) > 10 else "")

        if recovered:
            self._broadcast(
                self._tr.t("rc_recovered_msg", count=len(recovered), names=_names(recovered)),
                reply_markup=nb.with_nav(self._tr, [nb.LIST_ALL, nb.RECOVER]),
            )
        if failed:
            self._broadcast(
                self._tr.t("rc_failed_msg", count=len(failed), names=_names(failed)),
                reply_markup=nb.with_nav(self._tr, [nb.LIST_ERR, nb.LOGS_QBT]),
                critical=True,
            )
        if missing:
            self._broadcast(
                self._tr.t("rc_missing_msg", count=len(missing), names=_names(missing)),
                reply_markup=nb.with_nav(self._tr, [nb.LIST_ERR, nb.DISKS]),
                critical=True,
            )
