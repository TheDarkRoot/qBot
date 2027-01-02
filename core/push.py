"""Second notification channel (v2.31): important alerts also go to ntfy or Gotify, so they arrive
even when Telegram cannot be reached.

* ntfy   — POST <url> (the URL contains the topic, e.g. https://ntfy.sh/my-secret-topic),
           optional access token as "Authorization: Bearer …".
* Gotify — POST <url>/message with the application token in the "X-Gotify-Key" header.

Messages are sent from a short-lived background thread, so a slow server never holds up the loop that
raised the alert. HTML is turned into plain text. The alert services call mirror() from their
_broadcast(); it sends once per alert, not once per language group (core/localize.py).
"""

from __future__ import annotations

import html
import json
import logging
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from core import localize, notices, notify_buttons
from core.net import tls

KINDS = ("ntfy", "gotify")
LABELS = {"ntfy": "ntfy", "gotify": "Gotify"}
_LOG = logging.getLogger("qbot.push")
_TAG_RE = re.compile(r"<[^>]+>")


def plain_text(text_html: str) -> str:
    text = _TAG_RE.sub("", str(text_html or "").replace("<br>", "\n"))
    return re.sub(r"\n{3,}", "\n\n", html.unescape(text)).strip()


def validate_url(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("The address must start with http:// or https://")
    return url


def build_request(kind: str, url: str, token: str, text: str, critical: bool) -> urllib.request.Request:
    body = plain_text(text)[:3800]
    if kind == "gotify":
        data = json.dumps({"title": "qBot", "message": body, "priority": 8 if critical else 5}).encode("utf-8")
        return urllib.request.Request(f"{validate_url(url)}/message", data=data, method="POST",
                                      headers={"Content-Type": "application/json", "X-Gotify-Key": token,
                                               "User-Agent": "qBot"})
    headers = {"Title": "qBot", "Priority": "high" if critical else "default", "Tags": "warning" if critical else "bell",
               "User-Agent": "qBot"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(validate_url(url), data=body.encode("utf-8"), method="POST", headers=headers)


class PushChannel:
    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        self._lock = threading.Lock()
        self._cfg: dict[str, Any] = {}
        self.configure(cfg or {})

    def configure(self, cfg: dict[str, Any]) -> None:
        with self._lock:
            self._cfg = {"kind": str(cfg.get("kind") or ""), "url": str(cfg.get("url") or ""),
                         "token": str(cfg.get("token") or ""), "only_critical": bool(cfg.get("only_critical", True))}

    def update(self, **changes: Any) -> None:
        with self._lock:
            cfg = {**self._cfg, **changes}
        self.configure(cfg)

    @property
    def ready(self) -> bool:
        with self._lock:
            kind, url, token = self._cfg["kind"], self._cfg["url"], self._cfg["token"]
        return kind in KINDS and bool(url) and (kind != "gotify" or bool(token))

    def send_now(self, text: str, critical: bool = True, timeout: int = 10) -> tuple[bool, str]:
        """Send one message and wait for the answer: (ok, short error)."""
        with self._lock:
            cfg = dict(self._cfg)
        if not self.ready:
            return False, "not configured"
        try:
            req = build_request(cfg["kind"], cfg["url"], cfg["token"], text, critical)
            with urllib.request.urlopen(req, timeout=timeout, context=tls() if req.type == "https" else None) as resp:
                resp.read(4096)
        except urllib.error.HTTPError as exc:
            return False, f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return False, str(getattr(exc, "reason", exc))[:120]
        return True, ""

    def mirror(self, text: str, critical: bool, markup: dict[str, Any] | None = None) -> None:
        """Called by the alert services: keep the alert for the WebUI and pass it on in the background (once per alert)."""
        notices.LOG.add(text, critical, notify_buttons.page_of(markup))
        with self._lock:
            only_critical = self._cfg["only_critical"]
        if not self.ready or (only_critical and not critical) or not localize.first_group():
            return

        def _run() -> None:
            ok, err = self.send_now(text, critical)
            if not ok:
                _LOG.warning("Push notification failed: %s", err)

        threading.Thread(target=_run, name="qbot-push", daemon=True).start()


# One channel for the whole process: the alert services and the settings panel share it.
CHANNEL = PushChannel()
