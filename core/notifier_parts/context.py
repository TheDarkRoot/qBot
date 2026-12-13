"""Typing base of the notifier mixins: they work on the attributes CompletionNotifier.__init__ creates.
For the type checker this base stands in for the assembled class; at run time it adds nothing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any


class NotifierContext:
    if TYPE_CHECKING:
        _wd_enabled: bool
        _wd_threshold: int
        _wd_cooldown_sec: float
        _wd_fail_count: int
        _wd_is_down: bool
        _wd_last_alert_at: float
        _wd_restart_cmd: str
        _recover_enabled: bool
        _recover_wait: float
        _recover: dict[str, dict[str, Any]]

        def __getattr__(self, name: str) -> Any: ...
