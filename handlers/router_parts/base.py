"""Shared fields of the router parts (mixins).

Has no runtime behaviour: it only tells the type checker (mypy) the types of the shared fields set up
in BotRouter.__init__, so uses of `self._tr`, `self._qbt`, `self._state` ... are type-checked in every
part. For helper methods defined in another part (such as `self._update_msg`), the `__getattr__`
declaration returns Any.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import logging
    import threading
    from pathlib import Path

    from api.qbittorrent import QBittorrentClient
    from core.auth import AuthManager
    from core.computer import ComputerManager
    from core.filemanager import FileManager
    from core.i18n import Translator
    from core.multi_backend import MultiBackend
    from core.security import AuditLog, PinGuard
    from core.settings_store import SettingsStore
    from core.state import StateStore
    from core.terminal import TerminalManager
    from telegram.client import TelegramClient


# Callback id of an action that runs again after a correct PIN. Telegram's own ids are digits only, so
# this prefix never clashes with a real button press (see SecurityUIMixin._replay_after_pin).
PIN_REPLAY_PREFIX = "pin:"


class RouterContext:
    if TYPE_CHECKING:
        _tg: TelegramClient
        _qbt: QBittorrentClient
        _tr: Translator
        _auth: AuthManager
        _cfg: dict[str, Any]
        _state: StateStore | None
        _pin: PinGuard
        _audit: AuditLog
        _logger: logging.Logger
        _lock: Any  # threading.RLock is a factory function; its type depends on the platform
        _shutdown_event: threading.Event
        _config_path: Path | None
        _settings: SettingsStore
        _app_version: str
        _github_repo: str
        _latest_tag: str | None
        _update_claimed_at: float
        _whats_new_cache: dict[str, Any]
        _per_page: int
        _secrets: list[str]
        _allow_groups: bool
        _computer: ComputerManager
        _terminal: TerminalManager
        _filemanager: FileManager
        _fm_enabled: bool

        def __getattr__(self, name: str) -> Any: ...

    # ---- Shared UI helpers (the same look in every part) ----

    def _ack(self, cb_id: str, text: str | None = None, alert: bool = False) -> None:
        """Answer the button press (stops Telegram's spinner), optionally with a short notice.

        An empty cb_id means "already answered": handlers that must wait for qBittorrent answer first
        (so the spinner stops at once) and pass "" to the helpers that would answer again.
        """
        if not cb_id:
            return
        if cb_id.startswith(PIN_REPLAY_PREFIX):
            # The real button press was answered when the PIN was asked: keep the notice for the message.
            self._replay_note(cb_id, text, alert)
            return
        self._tg.answer_callback_query(cb_id, text=text, show_alert=alert)

    def _deny(self, cb_id: str) -> None:
        self._ack(cb_id, self._tr.t("admin_only"), alert=True)

    def _btn(self, icon: str, key: str, data: str, **fmt: Any) -> dict[str, str]:
        return {"text": f"{icon} {self._tr.t(key, **fmt)}", "callback_data": data}

    # Navigation buttons are icon-only (v2.33): everyone knows these glyphs, they need no translation
    # and they fit one row on a phone. Order wherever several appear: ↩️ ⬅️ 🔄 ➡️ 🏠 (see _nav_row).
    def _btn_icon(self, icon: str, data: str) -> dict[str, str]:
        return {"text": icon, "callback_data": data}

    def _btn_back(self, data: str) -> dict[str, str]:
        return self._btn_icon("↩️", data)

    def _btn_home(self) -> dict[str, str]:
        return self._btn_icon("🏠", "mn:home")

    def _btn_cancel(self, data: str) -> dict[str, str]:
        return self._btn_icon("❌", data)

    def _btn_refresh(self, data: str) -> dict[str, str]:
        return self._btn_icon("🔄", data)

    def _multi(self) -> MultiBackend | None:
        """The torrent client as a MultiBackend when several clients run at once, else None."""
        from core.multi_backend import MultiBackend as _MB
        qbt = getattr(self, "_qbt", None)
        return qbt if isinstance(qbt, _MB) else None

    def _caps_for_torrent(self, torrent: dict[str, Any]) -> Any:
        """Capabilities of the client that holds this torrent, for UI gating. In multi-client mode it is
        resolved per source; with a single client it is that client's caps (None if the client predates
        the capability system)."""
        multi = self._multi()
        if multi is not None:
            return multi.source_caps(str(torrent.get("hash", "")))
        return getattr(getattr(self, "_qbt", None), "capabilities", None)

    @staticmethod
    def _cap(caps: Any, flag: str) -> bool:
        """True when the capability is present, or unknown (no caps object) — so single-client qBittorrent
        behaves exactly as before."""
        return bool(getattr(caps, flag, True)) if caps is not None else True

    def _btn_prev(self, data: str) -> dict[str, str]:
        return self._btn_icon("⬅️", data)

    def _btn_next(self, data: str) -> dict[str, str]:
        return self._btn_icon("➡️", data)

    def _nav_row(
        self,
        *,
        back: str | None = None,
        prev: str | None = None,
        refresh: str | None = None,
        next: str | None = None,
        home: bool = True,
    ) -> list[dict[str, str]]:
        """One icon-only navigation row: ↩️ back · ⬅️ prev · 🔄 refresh · ➡️ next · 🏠 home.

        Pass prev/next only when there is a previous/next page, so the first page shows no ⬅️ and the
        last shows no ➡️ (a single page shows neither). back is the one-level-up target, never a page."""
        row: list[dict[str, str]] = []
        if back is not None:
            row.append(self._btn_back(back))
        if prev is not None:
            row.append(self._btn_prev(prev))
        if refresh is not None:
            row.append(self._btn_refresh(refresh))
        if next is not None:
            row.append(self._btn_next(next))
        if home:
            row.append(self._btn_home())
        return row
