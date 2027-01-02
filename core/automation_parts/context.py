"""Typing base of the automation mixins.

Every mixin works on the attributes AutomationService.__init__ creates (configs, state, translator,
Telegram client, locks …) and calls methods of the other mixins. For the type checker this base
stands in for the assembled class; at run time it adds nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any


class AutomationContext:
    if TYPE_CHECKING:
        _last_oom_check: float
        _last_oom_alert: float
        _last_wan_check: float

        def __getattr__(self, name: str) -> Any: ...
