from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from enum import Enum


class Role(Enum):
    """Access levels, highest first.

    ADMIN: everything. OPERATOR: everything a user can do plus torrent control (add, pause/resume,
    delete, priorities, limits, management, batch and global actions, search) - no settings, system,
    terminal, updates, computers or security. USER: read-only torrent views and adding links.
    """

    ADMIN = "admin"
    OPERATOR = "operator"
    USER = "user"
    UNAUTHORIZED = "unauthorized"

    @property
    def can_control(self) -> bool:
        return self in (Role.ADMIN, Role.OPERATOR)


class AuthManager:
    """Thread-safe role-based access manager with live user/operator updates and flood throttling."""

    def __init__(
        self,
        admin_ids: Iterable[int],
        user_ids: Iterable[int] = (),
        unauth_cooldown_sec: int = 300,
        operator_ids: Iterable[int] = (),
    ) -> None:
        self._lock = threading.RLock()
        self._admins: set[int] = {int(uid) for uid in admin_ids}
        self._operators: set[int] = {int(uid) for uid in operator_ids} - self._admins
        self._users: set[int] = {int(uid) for uid in user_ids} - self._admins - self._operators
        self._cooldown = max(30, int(unauth_cooldown_sec))
        self._unauth_last: dict[int, float] = {}
        self._web: dict[int, Role] = {}   # accounts of the WebUI (core/webui_store.py); never listed with the Telegram ones

    def get_role(self, user_id: int) -> Role:
        uid = int(user_id)
        with self._lock:
            if uid in self._web:
                return self._web[uid]
            if uid in self._admins:
                return Role.ADMIN
            if uid in self._operators:
                return Role.OPERATOR
            if uid in self._users:
                return Role.USER
            return Role.UNAUTHORIZED

    def set_web(self, roles: dict[int, Role]) -> None:
        with self._lock:
            self._web = dict(roles)

    def list_admins(self) -> list[int]:
        with self._lock:
            return sorted(self._admins)

    def list_users(self) -> list[int]:
        with self._lock:
            return sorted(self._users)

    def list_operators(self) -> list[int]:
        with self._lock:
            return sorted(self._operators)

    def add_user(self, user_id: int) -> bool:
        uid = int(user_id)
        with self._lock:
            if uid in self._admins or uid in self._users or uid in self._operators:
                return False
            self._users.add(uid)
            return True

    def set_operator(self, user_id: int, operator: bool) -> bool:
        """Promote a user to operator (True) or demote an operator to user (False). False if nothing changed."""
        uid = int(user_id)
        with self._lock:
            if uid in self._admins:
                return False
            if operator and uid in self._users:
                self._users.discard(uid)
                self._operators.add(uid)
                return True
            if not operator and uid in self._operators:
                self._operators.discard(uid)
                self._users.add(uid)
                return True
            return False

    def remove_user(self, user_id: int) -> bool:
        """Remove a user or an operator (admins are only changed in config.json)."""
        uid = int(user_id)
        with self._lock:
            if uid not in self._users and uid not in self._operators:
                return False
            self._users.discard(uid)
            self._operators.discard(uid)
            return True

    def should_notify_unauthorized(self, user_id: int) -> bool:
        uid = int(user_id)
        now = time.monotonic()
        with self._lock:
            if len(self._unauth_last) > 200:
                cutoff = now - self._cooldown
                self._unauth_last = {
                    k: ts for k, ts in self._unauth_last.items() if ts > cutoff
                }
            last = self._unauth_last.get(uid, 0.0)
            if (now - last) < self._cooldown:
                return False
            self._unauth_last[uid] = now
            return True
