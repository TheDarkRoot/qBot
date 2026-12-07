from __future__ import annotations

import threading
import time
from enum import Enum
from typing import Dict, Iterable, List, Set


class Role(Enum):
    ADMIN = "admin"
    USER = "user"
    UNAUTHORIZED = "unauthorized"


class AuthManager:
    """Thread-safe role-based access manager with live user_ids updates and flood throttling."""

    def __init__(
        self,
        admin_ids: Iterable[int],
        user_ids: Iterable[int] = (),
        unauth_cooldown_sec: int = 300,
    ) -> None:
        self._lock = threading.RLock()
        self._admins: Set[int] = {int(uid) for uid in admin_ids}
        self._users: Set[int] = {int(uid) for uid in user_ids} - self._admins
        self._cooldown = max(30, int(unauth_cooldown_sec))
        self._unauth_last: Dict[int, float] = {}

    def get_role(self, user_id: int) -> Role:
        uid = int(user_id)
        with self._lock:
            if uid in self._admins:
                return Role.ADMIN
            if uid in self._users:
                return Role.USER
            return Role.UNAUTHORIZED

    def list_admins(self) -> List[int]:
        with self._lock:
            return sorted(self._admins)

    def list_users(self) -> List[int]:
        with self._lock:
            return sorted(self._users)

    def add_user(self, user_id: int) -> bool:
        uid = int(user_id)
        with self._lock:
            if uid in self._admins or uid in self._users:
                return False
            self._users.add(uid)
            return True

    def remove_user(self, user_id: int) -> bool:
        uid = int(user_id)
        with self._lock:
            if uid not in self._users:
                return False
            self._users.discard(uid)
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