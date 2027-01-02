"""WebUI: the phones with the Android app: pairing them (core/applink.py) and telling them about a new version of it."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from core import notices
from core.app_release import RELEASE, STATE_KEY
from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.miniapp.base import Args, Reply, SectionBase

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable

    from core.webui_store import WebUiStore

_APP = re.compile(r"qBotApp/(\d{1,3}\.\d{1,3}\.\d{1,3})")
PAGE = "app"   # the alert's page; only those whose app is older see the alert


class AndroidMixin(SectionBase):
    store: WebUiStore
    _who: threading.local
    _changed: Callable[..., Any]

    def _init_android(self) -> None:
        RELEASE.on_new = self.app_released

    def _app_link(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """The page runs in the Android app: its key, the addresses it can use and the last alert there is."""
        web, last = self._r._cfg_section("web"), notices.LOG.rows()
        version = _APP.search(getattr(self._who, "agent", ""))
        found = self._changed(lambda: self.store.pair_app(sess.uid, str(self._who.row["id"]), str(args.get("id") or "")[:32], version[1] if version else ""))
        return {**found, "wan": str(web.get("public_url") or ""), "lan": str(web.get("lan_url") or ""), "last": last[-1]["id"] if last else 0}

    def _app_newest(self) -> dict[str, str]:
        """{"v", "url"} of the newest app there is to download, {} when none is known."""
        kept = self._r._state.get(STATE_KEY) if self._r._state is not None else None
        return kept if isinstance(kept, dict) and kept.get("v") and kept.get("url") else {}

    def _app_old(self, uid: int) -> bool:
        return self.store.old_app(uid, self._app_newest().get("v", ""))

    def app_released(self) -> None:
        """One alert for each new version, and only when somebody still has an older one."""
        version, state = self._app_newest().get("v", ""), self._r._state
        if state is None or not version or state.get("app_told") == version or not self.store.old_app(None, version):
            return
        state.set("app_told", version)
        notices.LOG.add(self._r._tr.t("app_new_version", version=version), False, PAGE)
