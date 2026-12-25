"""Mini App: what belongs to the person and the phone: profile pictures, the fingerprint in place of the PIN
and the order of the cards on the home page."""

from __future__ import annotations

import base64
import re
import secrets
import time
from typing import Any

from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase

AVATAR_SEC = 600.0                 # how long before a profile picture is looked up again
AVATAR_MAX = 200 * 1024
AVATAR_SIDE = 160
AVATARS_KEPT = 40
BIO_KEY, BIO_MAX = "app_bio", 6    # phones per person
LOOK_KEY = "app_look"
HOME_CARDS = ("wa", "sp", "tr", "dk", "sy", "pc", "tm", "st")


class PhoneSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "avatar"): (Role.USER, "_avatar"),
        ("POST", "bio"): (Role.OPERATOR, "_bio"),
        ("POST", "look"): (Role.USER, "_look_set"),
    }

    # ---- profile pictures: only in memory, so an old one is never left on the disk ----

    def _avatar(self, sess: AppSession, role: Role, args: Args) -> Reply:
        raw = str(args.get("id") or sess.uid)
        uid = int(raw) if raw.isdigit() and len(raw) < 17 else 0
        if uid != sess.uid and (role is not Role.ADMIN or self._r._auth.get_role(uid) is Role.UNAUTHORIZED):
            raise ApiError(403, "forbidden")
        return {"img": self._cached(f"avatar:{uid}", AVATAR_SEC, lambda: self._avatar_read(uid))}

    def _avatar_read(self, uid: int) -> str:
        """The picture as a data: address; empty when there is none, it is hidden, or Telegram does not answer."""
        with self._lock:
            kept: dict[int, tuple[str, str]] = self.__dict__.setdefault("_avatars", {})
            old = kept.get(uid)
        try:
            photos = self._r._tg.get_user_profile_photos(uid).get("photos") or []
            if not photos:
                with self._lock:
                    kept.pop(uid, None)
                return ""
            sizes = sorted(photos[0], key=lambda s: int(s.get("width") or 0))
            best = next((s for s in sizes if int(s.get("width") or 0) >= AVATAR_SIDE), sizes[-1])
            mark = str(best.get("file_unique_id") or "")
            if old and old[0] == mark:
                return old[1]
            data = self._r._tg.download_file(str(self._r._tg.get_file(str(best["file_id"]))["file_path"]), max_size_bytes=AVATAR_MAX)
        except Exception as exc:   # a picture is never worth an error on the page
            from handlers.miniapp.base import LOG
            LOG.info("No profile picture for %s: %s", uid, exc)
            return old[1] if old else ""
        kind = "image/jpeg" if data[:2] == b"\xff\xd8" else "image/png" if data[:4] == b"\x89PNG" else ""
        if not kind:
            return ""
        img = f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"
        with self._lock:
            kept[uid] = (mark, img)   # the new picture takes the place of the old one
            while len(kept) > AVATARS_KEPT:
                kept.pop(next(iter(kept)))
        return img

    # ---- fingerprint ----

    def _bio_all(self) -> dict[str, list[dict[str, Any]]]:
        raw = self._r._state.get(BIO_KEY) if self._r._state is not None else None
        return raw if isinstance(raw, dict) else {}

    def _bio(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """The phone keeps a random key behind its fingerprint reader; the router keeps only a digest of it,
        tied to the present PIN: a new PIN makes every stored key worthless."""
        act, pin, me = args.get("a"), self._r._pin, str(sess.uid)
        device = str(args.get("device") or "")
        if not re.fullmatch(r"[\w.:=+/-]{1,128}", device) or self._r._state is None:
            raise ApiError(400, "bad_request")
        if act == "use":
            minutes = pin.locked_remaining_min(sess.uid)
            if minutes:   # too many wrong PINs: a finger does not open it either
                raise ApiError(423, "pin_locked", minutes=minutes)
            seal = pin.seal(str(args.get("key") or "")[:256])
            with self._lock:
                good = any(row.get("d") == device and secrets.compare_digest(str(row.get("s")), seal) for row in self._bio_all().get(me, []))
            self._r._audit.record(sess.uid, "pin", "ok" if good else "wrong", "app fingerprint")
            if not pin.enabled or not good:
                raise ApiError(403, "bio_gone")
            pin.grant(sess.uid)
            return {"ok": True}
        if act not in ("set", "drop"):
            raise ApiError(400, "bad_request")
        key = ""
        if act == "set":
            if not pin.enabled:
                raise ApiError(409, "need_pin")
            self._need_pin(sess)
            key = secrets.token_urlsafe(32)
        with self._lock:
            everyone = self._bio_all()
            mine = [row for row in everyone.get(me, []) if row.get("d") != device]
            if key:
                mine = [*mine, {"d": device, "s": pin.seal(key), "t": int(time.time())}][-BIO_MAX:]
            everyone[me] = mine
            self._r._state.set(BIO_KEY, {k: v for k, v in everyone.items() if v}, durable=True)
        self._audit(sess, f"fingerprint-{act}")
        return {"key": key}

    # ---- home page ----

    def _look(self, uid: int) -> dict[str, list[str]]:
        raw = self._r._state.get(LOOK_KEY) if self._r._state is not None else None
        mine = raw.get(str(uid)) if isinstance(raw, dict) else None
        return mine if isinstance(mine, dict) else {}

    def _look_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        order, off = args.get("order"), args.get("off")
        for cards in (order, off):
            if not isinstance(cards, list) or len(set(map(str, cards))) != len(cards) or any(c not in HOME_CARDS for c in cards):
                raise ApiError(400, "bad_request")
        if self._r._state is None:
            raise ApiError(500, "save_failed")
        with self._lock:
            raw = self._r._state.get(LOOK_KEY)
            everyone = raw if isinstance(raw, dict) else {}
            if order or off:
                everyone[str(sess.uid)] = {"order": order, "off": off}
            else:
                everyone.pop(str(sess.uid), None)
            self._r._state.set(LOOK_KEY, everyone, durable=True)
        return {"ok": True}
