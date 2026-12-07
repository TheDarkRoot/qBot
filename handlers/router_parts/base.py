"""Router parcalarinin (mixin) ortak alanlari.

Calisma zamaninda hicbir davranisi yoktur: yalnizca tip denetleyicisine (mypy) BotRouter.__init__
icinde kurulan ortak alanlarin tiplerini bildirir. Boylece `self._tr`, `self._qbt`, `self._state` ...
kullanimlari her parcada tipleriyle denetlenir. Baska bir parcada tanimli yardimci metotlar
(`self._update_msg` gibi) icin `__getattr__` bildirimi Any dondurur.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    import logging
    import threading
    from pathlib import Path

    from api.qbittorrent import QBittorrentClient
    from core.auth import AuthManager
    from core.computer import ComputerManager
    from core.i18n import Translator
    from core.security import AuditLog, PinGuard
    from core.state import StateStore
    from core.terminal import TerminalManager
    from telegram.client import TelegramClient


class RouterContext:
    if TYPE_CHECKING:
        _tg: TelegramClient
        _qbt: QBittorrentClient
        _tr: Translator
        _auth: AuthManager
        _cfg: Dict[str, Any]
        _state: Optional[StateStore]
        _pin: PinGuard
        _audit: AuditLog
        _logger: logging.Logger
        _lock: Any  # threading.RLock bir fabrika fonksiyonu; tipi platforma gore degisir
        _shutdown_event: threading.Event
        _config_path: Optional[Path]
        _app_version: str
        _github_repo: str
        _latest_tag: Optional[str]
        _per_page: int
        _secrets: List[str]
        _allow_groups: bool
        _computer: ComputerManager
        _terminal: TerminalManager

        def __getattr__(self, name: str) -> Any: ...
