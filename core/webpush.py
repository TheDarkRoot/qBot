"""Notifications on a phone or computer whose browser is closed (Web Push, RFC 8030 and 8292).

The browser gives out an address at its maker's push service. A message is an empty POST to it: it only wakes the
WebUI's worker (webui/sw.js), which then asks this bot what is new. So no text ever passes through a service
outside, and no encryption library is needed: the request is signed with ES256, which core/twostep.py can compute.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from core.net import tls
from core.twostep import multiply_base, sign_es256

# Where browsers' addresses are: Chrome, Edge, Samsung, Opera and Brave; Firefox; Edge on Windows; Safari.
SERVICES = ("fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com", "push.apple.com")
MAX_PER_ACCOUNT = 10
TOKEN_SEC = 12 * 3600
WAIT_SEC = 1.5          # alerts that come together wake the phone once
KEEP_SEC = 86400        # how long the service keeps the message for a phone that is off
_LOG = logging.getLogger("qbot.webpush")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def known_service(url: str) -> bool:
    """Only the browser makers' own services: an account must not make this device call other addresses."""
    if not isinstance(url, str) or len(url) > 800 or any(ord(c) <= 32 or ord(c) > 126 for c in url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.port in (None, 443) and "@" not in parts.netloc and any(
            (parts.hostname or "") == s or (parts.hostname or "").endswith("." + s) for s in SERVICES)
    except ValueError:
        return False


class WebPush:
    """`store` keeps the key and the addresses; `news(uid, after)` gives the alerts an account would be shown."""

    def __init__(self, store: Any, news: Callable[[int, int], list[dict[str, Any]]], quiet: Callable[[], bool]) -> None:
        self._store, self._news, self._quiet = store, news, quiet
        self._lock = threading.Lock()
        self._waiting = False
        self._tokens: dict[str, tuple[float, str]] = {}
        self._tests: dict[str, str] = {}   # a trial message, for one device
        self.states: dict[str, str] = {}   # what the service answered last

    # ---- key and signature ----

    def public_key(self) -> str:
        x, y = multiply_base(self._key())
        return _b64(b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big"))

    def _key(self) -> int:
        with self._lock:
            kept: dict[str, Any] = self._store.push()
            if not kept.get("key"):
                kept["key"] = f"{secrets.randbelow(2 ** 255) + 1:064x}"
                self._store.set_push(kept)
            return int(kept["key"], 16)

    def _token(self, url: str) -> str:
        parts, now = urlsplit(url), time.time()
        aud = f"{parts.scheme}://{parts.netloc}"
        until, token = self._tokens.get(aud, (0.0, ""))
        if until - now < 3600:
            until = now + TOKEN_SEC
            text = ".".join(_b64(json.dumps(p, separators=(",", ":")).encode()) for p in (
                {"typ": "JWT", "alg": "ES256"}, {"aud": aud, "exp": int(until), "sub": "https://github.com/TheDarkRoot/qBot"}))
            token = f"{text}.{_b64(sign_es256(self._key(), text.encode()))}"
            self._tokens[aud] = (until, token)
        return token

    # ---- devices ----

    def _subs(self) -> list[dict[str, Any]]:
        return list(self._store.push().get("subs") or [])

    def _save(self, change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]) -> None:
        with self._lock:
            kept = self._store.push()
            kept["subs"] = change(list(kept.get("subs") or []))
            self._store.set_push(kept)

    def add(self, uid: int, session: str, url: str, last: int) -> None:
        if not known_service(url):
            raise ValueError("url")
        row = {"url": url, "uid": uid, "sid": session, "last": last}

        def change(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            rows = [r for r in rows if r["url"] != url]
            mine = [r for r in rows if r["uid"] == uid]
            drop = mine[:max(0, len(mine) - MAX_PER_ACCOUNT + 1)]
            return [r for r in rows if r not in drop] + [row]
        self._save(change)

    def drop(self, url: str) -> None:
        self._save(lambda rows: [r for r in rows if r["url"] != url])

    def on(self, uid: int, url: str) -> bool:
        return any(r["url"] == url and r["uid"] == uid for r in self._subs())

    # ---- sending ----

    def wake(self) -> None:
        """There is something new: called for every alert, so it must return at once."""
        with self._lock:
            if self._waiting or not self._store.push().get("subs"):
                return
            self._waiting = True
        threading.Thread(target=self._after_a_moment, name="webpush", daemon=True).start()

    def _after_a_moment(self) -> None:
        time.sleep(WAIT_SEC)
        with self._lock:
            self._waiting = False
        try:
            self.deliver()
        except Exception as exc:
            _LOG.warning("Notifications could not be sent to the browsers: %s", exc)

    def deliver(self) -> None:
        open_ones, quiet = {s["id"] for s in self._store.sessions()}, self._quiet()
        for row in self._subs():
            if row["sid"] not in open_ones:   # signed out there: nothing is sent to it any more
                self.drop(row["url"])
                continue
            rows = self._news(row["uid"], int(row["last"]))
            if any(r["c"] or not quiet for r in rows):
                self.send(row["url"], urgent=any(r["c"] for r in rows))

    def send(self, url: str, urgent: bool = False) -> str:
        """"ok", "gone" (the browser took its address back) or what went wrong."""
        req = urllib.request.Request(url, data=b"", method="POST", headers={
            "TTL": str(KEEP_SEC), "Urgency": "high" if urgent else "normal", "Topic": "qbot", "Content-Length": "0",
            "Authorization": f"vapid t={self._token(url)}, k={self.public_key()}"})
        try:
            with urllib.request.urlopen(req, timeout=20, context=tls()):
                out = "ok"
        except urllib.error.HTTPError as exc:
            out = "gone" if exc.code in (404, 410) else f"HTTP {exc.code}"
        except (OSError, ValueError) as exc:
            out = str(exc)[:120] or "error"
        if out == "gone":
            self.drop(url)
        elif out != "ok":
            _LOG.warning("The push service %s refused a notification: %s", urlsplit(url).hostname, out)
        self.states[hashlib.sha256(url.encode()).hexdigest()[:16]] = out
        return out

    def test(self, url: str, text: str) -> str:
        self._tests[url] = text[:200]
        return self.send(url, urgent=True)

    def take(self, uid: int, url: str) -> list[dict[str, Any]]:
        """What the woken device should show. It is told once."""
        text = self._tests.pop(url, "")
        row = next((r for r in self._subs() if r["url"] == url and r["uid"] == uid), None)
        if row is None:
            return []
        rows = self._news(uid, int(row["last"]))
        if rows:
            last = rows[-1]["id"]
            self._save(lambda all_: [{**r, "last": max(int(r["last"]), last)} if r["url"] == url else r for r in all_])
        return ([{"id": 0, "t": int(time.time()), "x": text, "c": False, "p": "notif"}] if text else []) + rows[-4:]
