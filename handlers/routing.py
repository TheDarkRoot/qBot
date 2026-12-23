"""Callback (button) routing table.

Every inline button carries `callback_data` in the form `<kind>:<arg1>:<arg2>...`. This table is
the single place that says which method handles a kind, whether it is admin-only and how many
parts it needs; `BotRouter._handle_callback` does the common checks (authorisation, PIN for
critical actions, admin-only) once, then calls `self._cb_<kind>(ctx)`.

Text replies to a prompt ("type the new value") are routed the same way: a pending input field
named `<kind>:<name>` is handled by `self._input_<kind>(...)`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.auth import Role
from handlers.features import FEATURE_ROUTES, OPERATOR_FEATURES, PUBLIC_FEATURES


@dataclass(frozen=True)
class Route:
    admin: bool = True
    min_parts: int = 2
    operator: bool = False  # an admin route that operators may use too (torrent control)

    def allows(self, role: Role) -> bool:
        return not self.admin or role is Role.ADMIN or (self.operator and role is Role.OPERATOR)


@dataclass
class CallbackCtx:
    """Everything a button handler needs about the press."""

    cb: dict[str, Any]
    cb_id: str
    chat_id: int
    msg_id: int
    user_id: int
    parts: list[str]
    role: Role

    @property
    def is_admin(self) -> bool:
        return self.role is Role.ADMIN

    @property
    def can_control(self) -> bool:
        """Admins and operators: torrent control buttons are shown and accepted."""
        return self.role.can_control

    @property
    def kind(self) -> str:
        return self.parts[0] if self.parts else ""

    @property
    def sub(self) -> str:
        return self.parts[1] if len(self.parts) > 1 else ""

    def arg(self, index: int, default: str = "") -> str:
        return self.parts[index] if len(self.parts) > index else default

    def num(self, index: int, default: int = 0) -> int:
        raw = self.arg(index)
        return int(raw) if raw.isdigit() else default


# Core screens (handled in handlers/router_parts/*). admin=False routes check per action inside.
CORE_ROUTES: dict[str, Route] = {
    "nf": Route(admin=False, min_parts=3),
    "cf": Route(admin=True, min_parts=2),
    "ln": Route(admin=False, min_parts=2),
    "fn": Route(admin=False, min_parts=3),
    "so": Route(admin=False, min_parts=4),
    "up": Route(admin=True, min_parts=2),
    "wd": Route(admin=True, min_parts=2),
    "mn": Route(admin=False, min_parts=2),
    "lg": Route(admin=True, min_parts=2),
    "cl": Route(admin=True, min_parts=2),
    "ba": Route(admin=True, min_parts=2, operator=True),
    "pa": Route(admin=False, min_parts=3),
    "sy": Route(admin=True, min_parts=2),
    "st": Route(admin=False, min_parts=1),
    "pc": Route(admin=True, min_parts=2),
    "sh": Route(admin=True, min_parts=2),
    "hb": Route(admin=False, min_parts=2),
    "az": Route(admin=True, min_parts=2),
    "gl": Route(admin=True, min_parts=2, operator=True),
    "sp": Route(admin=True, min_parts=2, operator=True),
    "sc": Route(admin=True, min_parts=2),
    "ls": Route(admin=False, min_parts=3),
    "dt": Route(admin=False, min_parts=4),
    "lv": Route(admin=False, min_parts=5),
    "fl": Route(admin=False, min_parts=5),
    "ft": Route(admin=True, min_parts=6, operator=True),
    "fa": Route(admin=True, min_parts=6, operator=True),
    "tr": Route(admin=False, min_parts=4),
    "tl": Route(admin=True, min_parts=4, operator=True),
    "ts": Route(admin=True, min_parts=6, operator=True),
    "ac": Route(admin=True, min_parts=5, operator=True),
    "mx": Route(admin=False, min_parts=2),
    "tx": Route(admin=False, min_parts=2),
    "rc": Route(admin=True, min_parts=2),
    "wn": Route(admin=True, min_parts=2),
    "tf": Route(admin=True, min_parts=2),
    "sz": Route(admin=True, min_parts=2),
    "dk": Route(admin=True, min_parts=2),
    "dc": Route(admin=True, min_parts=5, operator=True),
}

ROUTES: dict[str, Route] = dict(CORE_ROUTES)
for _kind, (_min_parts, _takes_input) in FEATURE_ROUTES.items():
    if _kind in ROUTES:
        raise ValueError(f"duplicate callback kind: {_kind}")
    ROUTES[_kind] = Route(admin=_kind not in PUBLIC_FEATURES, min_parts=_min_parts, operator=_kind in OPERATOR_FEATURES)

# Pending text inputs named "<kind>:<field>" -> self._input_<kind>(...)
INPUT_KINDS = frozenset(k for k, (_m, takes_input) in FEATURE_ROUTES.items() if takes_input)


def handler_name(kind: str) -> str:
    # "mx" and "tx" share one handler (magnet / .torrent export)
    return "_cb_export" if kind in ("mx", "tx") else f"_cb_{kind}"
