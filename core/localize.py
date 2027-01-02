"""Helpers for sending notifications in each recipient's own language.

Background services (notifier, automation, health watcher, scheduler) build a text once and send it to
every admin. Admins may have chosen different languages, so methods that only build and send a message
(no side effects) are marked with `@per_recipient_language`. The recipients are grouped by language and
the method runs once per group, in that language; the `_broadcast` inside sends to that group only
(see `recipients`).
"""

from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from typing import Any, TypeVar

_LOCAL = threading.local()
F = TypeVar("F", bound=Callable[..., Any])


def first_group() -> bool:
    """True outside a language group and in the first one: things that should happen once per alert
    (the ntfy / Gotify copy, core/push.py) check this."""
    return bool(getattr(_LOCAL, "first", True))


def recipients(service: Any) -> list[int]:
    """Recipients of the current language group; without a group, all of the service's recipients."""
    override = getattr(_LOCAL, "ids", None)
    if override is not None:
        return list(override)
    return [int(c) for c in getattr(service, "_chat_ids", [])]


def group_by_language(translator: Any, chat_ids: list[int]) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = {}
    for cid in chat_ids:
        groups.setdefault(str(translator.user_language(int(cid))), []).append(int(cid))
    return groups


def per_recipient_language(method: F) -> F:
    """Run a side-effect-free "build and send a message" method once per language group."""

    @functools.wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(_LOCAL, "ids", None) is not None:  # already inside a language group
            return method(self, *args, **kwargs)
        tr = self._tr
        # Without anybody on Telegram the message is still made once: for the WebUI's bell and ntfy / Gotify.
        groups = group_by_language(tr, [int(c) for c in getattr(self, "_chat_ids", [])]) or {str(tr.language): []}
        try:
            for index, (lang, ids) in enumerate(groups.items()):
                _LOCAL.ids = ids
                _LOCAL.first = index == 0
                with tr.using(lang):
                    method(self, *args, **kwargs)
        finally:
            _LOCAL.ids = None
            _LOCAL.first = True
        return None

    return wrapper  # type: ignore[return-value]
