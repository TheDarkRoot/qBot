"""Two-step sign-in of the WebUI: a code or a fingerprint after the password, and the page that sets it up."""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from core import qr, twostep
from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.miniapp.base import ApiError, Args, Reply, Routes

TICKET_SEC, TICKET_TRIES, TICKETS = 300.0, 5, 40
WRONG_PER_ACCOUNT = 12   # within the time window of the sign-in form

if TYPE_CHECKING:
    from core.webui_store import WebUiStore


class StepMixin:
    STEP_ROUTES: Routes = {("GET", "twostep"): (Role.USER, "_step_view"), ("POST", "twostep"): (Role.USER, "_step_set")}
    store: WebUiStore
    _tries: Any
    _hashing: threading.Lock
    _who: Any
    _audit: Callable[..., None]

    def _init_steps(self) -> None:
        self._tickets: dict[str, dict[str, Any]] = {}   # the password was right, the second step is still open
        self._setups: dict[int, dict[str, Any]] = {}    # an account that is setting something up
        self._step_lock = threading.Lock()

    @staticmethod
    def _fresh(rows: dict[Any, dict[str, Any]]) -> None:
        now = time.monotonic()
        for key in [k for k, row in rows.items() if row["until"] < now]:
            del rows[key]

    def _step_ask(self, uid: int, remember: bool) -> Reply | None:
        """What the sign-in form asks next; None when the password is enough."""
        step = (self.store.user(uid) or {}).get("step")
        if not step:
            return None
        ticket, challenge = secrets.token_urlsafe(24), twostep.new_challenge()
        with self._step_lock:
            self._fresh(self._tickets)
            while len(self._tickets) >= TICKETS:
                self._tickets.pop(next(iter(self._tickets)))
            self._tickets[ticket] = {"uid": uid, "remember": remember, "challenge": challenge, "left": TICKET_TRIES, "until": time.monotonic() + TICKET_SEC}
        return {"step": ticket, "challenge": challenge, "keys": [{"id": k["id"], "host": k["host"]} for k in step.get("keys") or []]}

    def _step_answer(self, args: Args) -> dict[str, Any]:
        """The ticket of a right answer (it is used up); ApiError otherwise."""
        name = str(args.get("step") or "")
        with self._step_lock:
            self._fresh(self._tickets)
            row = self._tickets.get(name)
            if row is None:
                raise ApiError(403, "step_gone")
            row["left"] -= 1
            if row["left"] <= 0:
                del self._tickets[name]
        uid = row["uid"]
        if not self._tries.left(f"s:{uid}", WRONG_PER_ACCOUNT):
            raise ApiError(429, "too_many", minutes=10)
        if not self._step_right(uid, args, row["challenge"]):
            self._tries.add(f"s:{uid}")
            raise ApiError(403, "code" if row["left"] > 0 else "step_gone")
        with self._step_lock:
            self._tickets.pop(name, None)
        self._tries.clear(f"s:{uid}")
        return row

    def _step_right(self, uid: int, args: Args, challenge: str) -> bool:
        step = (self.store.user(uid) or {}).get("step") or {}
        if isinstance(args.get("key"), dict):
            key = next((k for k in step.get("keys") or [] if k["id"] == args["key"].get("id")), None)
            with self._hashing:   # a second of work on a small router: one at a time
                return key is not None and twostep.check_key(key, args["key"], challenge)
        code = str(args.get("code") or "")[:40]
        return bool(self.store.use_code(uid, code))

    # ---- the account's own page ----

    def _step_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        step = (self.store.user(sess.uid) or {}).get("step") or {}
        return {"on": bool(step), "spare": len(step.get("spare") or []), "keys": [{"n": k["name"], "at": k["at"], "host": k["host"]} for k in step.get("keys") or []]}

    def _step_password(self, sess: AppSession, args: Args) -> None:
        user = self.store.user(sess.uid) or {}
        with self._hashing:
            good = self._tries.left(f"u:{sess.uid}", 8) and self.store.check(str(user.get("name")), str(args.get("old") or "")) == sess.uid
        if not good:
            self._tries.add(f"u:{sess.uid}")
            raise ApiError(403, "wrong")

    def _step_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """begin -> on: a new secret, then a first code from the app. key -> keyadd: a fingerprint on this device."""
        act = args.get("a")
        name = (self.store.user(sess.uid) or {}).get("name", "")
        step = (self.store.user(sess.uid) or {}).get("step") or {}
        if act in ("on", "keyadd"):   # the password was asked for when this began
            with self._step_lock:
                self._fresh(self._setups)
                begun = self._setups.get(sess.uid)
            if begun is None or begun["a"] != act:
                raise ApiError(403, "step_gone")
            return self._step_on(sess, begun, str(args.get("code") or "")) if act == "on" else self._step_key(sess, begun, args, step)
        if act not in ("begin", "off", "spare", "key", "keydel"):
            raise ApiError(400, "bad_request")
        self._step_password(sess, args)
        if act == "begin":
            secret = twostep.new_secret()
            size, dark = qr.path(twostep.totp_uri(secret, str(name)))
            self._step_begin(sess, {"a": "on", "secret": secret})
            return {"secret": secret, "size": size, "path": dark}
        if not step:
            raise ApiError(409, "failed")
        if act == "key":
            if len(step.get("keys") or []) >= twostep.MAX_KEYS:
                raise ApiError(409, "failed")
            challenge = twostep.new_challenge()
            self._step_begin(sess, {"a": "keyadd", "challenge": challenge})
            return {"challenge": challenge, "name": name, "user": secrets.token_urlsafe(16), "have": [k["id"] for k in step.get("keys") or []]}
        out: Reply = {"ok": True}
        if act == "off":
            self.store.set_step(sess.uid, None)
        elif act == "spare":
            out["codes"] = twostep.new_spares()
            self.store.set_step(sess.uid, {**step, "spare": [twostep.spare_digest(c) for c in out["codes"]]})
        else:
            at, keys = args.get("i"), list(step.get("keys") or [])
            if type(at) is not int or not 0 <= at < len(keys):
                raise ApiError(404, "no_record")
            del keys[at]
            self.store.set_step(sess.uid, {**step, "keys": keys})
        self._audit(sess, "web-twostep", detail=str(act))
        return out

    def _step_begin(self, sess: AppSession, row: dict[str, Any]) -> None:
        with self._step_lock:
            self._setups[sess.uid] = {**row, "until": time.monotonic() + 900.0}

    def _step_on(self, sess: AppSession, begun: dict[str, Any], code: str) -> Reply:
        used = twostep.check_totp(begun["secret"], code)
        if not used:
            raise ApiError(400, "code")
        codes = twostep.new_spares()
        old = (self.store.user(sess.uid) or {}).get("step") or {}
        self.store.set_step(sess.uid, {"totp": begun["secret"], "used": used, "spare": [twostep.spare_digest(c) for c in codes], "keys": old.get("keys") or []})
        with self._step_lock:
            self._setups.pop(sess.uid, None)
        here = self._who.row["id"]
        self.store.close_sessions(lambda s: s["uid"] == sess.uid and s["id"] != here, str(here))
        self._audit(sess, "web-twostep", detail="on")
        return {"codes": codes}

    def _step_key(self, sess: AppSession, begun: dict[str, Any], args: Args, step: dict[str, Any]) -> Reply:
        try:
            key = twostep.read_new_key(args, begun["challenge"])
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "key_bad") from exc
        with self._step_lock:
            self._setups.pop(sess.uid, None)
        keys = [k for k in step.get("keys") or [] if k["id"] != key["id"]]
        name = str(args.get("name") or "").strip()[:40] or key["host"]
        self.store.set_step(sess.uid, {**step, "keys": [*keys, {**key, "name": name, "at": int(time.time())}]})
        self._audit(sess, "web-twostep", detail="key")
        return {"ok": True}
