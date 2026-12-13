"""Shared fakes for the tests (standard library only)."""

from __future__ import annotations

import logging
import tempfile
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "locales"


def translator(lang: str = "tr"):
    from core.i18n import Translator

    return Translator(LOCALES, lang)


def tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="qbot_test_"))


class FakeTG:
    """Stands in for the Telegram client; records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.sent: list[dict[str, Any]] = []
        self.docs: list[dict[str, Any]] = []
        self._mid = 1000

    def send_message(self, chat_id, text, reply_markup=None, **kw):
        self._mid += 1
        self.sent.append({"chat_id": chat_id, "text": text, "markup": reply_markup, "message_id": self._mid})
        return {"message_id": self._mid}

    def send_document(self, chat_id, filename, content, caption=None, **kw):
        self.docs.append({"filename": filename, "content": content, "caption": caption})
        return {"message_id": 9}

    def answer_callback_query(self, cb_id, text=None, show_alert=False):
        self.calls.append(("answer", text, show_alert))
        return True

    def delete_message(self, chat_id, message_id):
        self.calls.append(("delete", message_id))
        return True

    def edit_message_reply_markup(self, *a, **k):
        return None


class FakeChat:
    """A Telegram private chat with real message ids: user and bot messages share one sequence, edits and
    deletes of unknown messages fail as on Telegram, and the sent-message hook is called (v2.32.1)."""

    def __init__(self) -> None:
        self.mid = 1000
        self.msgs: dict[int, dict[str, Any]] = {}
        self.hooks: list[Any] = []
        self.answers: list[tuple] = []

    def add_sent_hook(self, fn) -> None:
        self.hooks.append(fn)

    def new(self, who: str, text: str, markup=None) -> int:
        self.mid += 1
        self.msgs[self.mid] = {"who": who, "text": text, "markup": markup}
        return self.mid

    def _sent(self, chat_id, mid):
        for hook in self.hooks:
            hook(chat_id, mid)
        return {"message_id": mid, "chat": {"id": chat_id}}

    def send_message(self, chat_id, text, reply_markup=None, **kw):
        return self._sent(chat_id, self.new("bot", text, reply_markup))

    def send_document(self, chat_id, filename, content, caption=None, **kw):
        return self._sent(chat_id, self.new("bot", caption or filename, kw.get("reply_markup")))

    def edit_message_text(self, chat_id, message_id, text, reply_markup=None, **kw):
        from telegram.client import TelegramAPIError
        if message_id not in self.msgs:
            raise TelegramAPIError("Bad Request: message to edit not found", 400)
        self.msgs[message_id].update(text=text, markup=reply_markup)
        return {"message_id": message_id}

    def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None, **kw):
        from telegram.client import TelegramAPIError
        if message_id not in self.msgs:
            raise TelegramAPIError("Bad Request: message to edit not found", 400)
        self.msgs[message_id]["markup"] = reply_markup

    def delete_message(self, chat_id, message_id):
        from telegram.client import TelegramAPIError
        if message_id not in self.msgs:
            raise TelegramAPIError("Bad Request: message to delete not found", 400)
        del self.msgs[message_id]
        return True

    def answer_callback_query(self, cb_id, text=None, show_alert=False):
        self.answers.append((cb_id, text, show_alert))
        return True

    def bot_texts(self) -> list[str]:
        return [m["text"] for _k, m in sorted(self.msgs.items()) if m["who"] == "bot"]


def bare_router(cfg_path: Path | None = None, lang: str = "tr"):
    """Build a BotRouter without running __init__, with the fields the tests need."""
    import core.security as S
    import handlers.router as R

    r = R.BotRouter.__new__(R.BotRouter)
    r._tr = translator(lang)
    r._tg = FakeTG()
    r._lock = threading.RLock()
    r._pending_inputs = {}
    r._cfg = {}
    r._config_path = cfg_path
    r._logger = logging.getLogger("qbot.test")
    r._pin = S.PinGuard("")
    r._audit = S.AuditLog(tmpdir() / "audit.log")
    r._allow_groups = False
    r._state = None
    r._notifier = None
    r._automation = None
    r._stop_live_track = lambda chat_id: False
    r._track_msg = lambda chat_id, mid: None
    r.updates: list[tuple] = []
    r.sent_msgs: list[tuple] = []

    def _update_msg(chat_id, msg_id, text, reply_markup=None):
        r.updates.append((msg_id, text, reply_markup))
        return msg_id

    def _send_msg(chat_id, text, reply_markup=None):
        res = r._tg.send_message(chat_id, text, reply_markup=reply_markup)
        r.sent_msgs.append((text, reply_markup))
        return res["message_id"]

    r._update_msg = _update_msg
    r._send_msg = _send_msg
    r._render_menu = lambda is_admin: ("MENU", {"inline_keyboard": []})
    r._init_settings()
    r._init_feature_state()
    return r


def callback(data: str, user_id: int = 7, chat_type: str = "private", msg_id: int = 5) -> dict[str, Any]:
    return {"id": "cb1", "from": {"id": user_id}, "data": data, "message": {"message_id": msg_id, "chat": {"id": 100, "type": chat_type}}}


def bencode(obj: Any) -> bytes:
    if isinstance(obj, int):
        return b"i%de" % obj
    if isinstance(obj, str):
        obj = obj.encode()
    if isinstance(obj, bytes):
        return str(len(obj)).encode() + b":" + obj
    if isinstance(obj, list):
        return b"l" + b"".join(bencode(x) for x in obj) + b"e"
    if isinstance(obj, dict):
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in sorted(obj.items())) + b"e"
    raise TypeError(type(obj))


# ---- Telegram HTML validator (parse_mode=HTML rules) ----

TELEGRAM_TAGS = frozenset({"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a",
                           "tg-spoiler", "span", "blockquote", "tg-emoji"})


def telegram_html_errors(text: str) -> list[str]:
    """List what Telegram's HTML parser would reject (empty list = valid)."""
    import re
    from html.parser import HTMLParser

    errors: list[str] = []

    class _V(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=False)
            self.stack: list[str] = []

        def handle_starttag(self, tag: str, attrs: Any) -> None:
            if tag not in TELEGRAM_TAGS:
                errors.append(f"unsupported tag <{tag}>")
            self.stack.append(tag)

        def handle_endtag(self, tag: str) -> None:
            if not self.stack or self.stack[-1] != tag:
                errors.append(f"unbalanced </{tag}>")
            else:
                self.stack.pop()

        def handle_entityref(self, name: str) -> None:
            if name not in ("lt", "gt", "amp", "quot"):
                errors.append(f"unsupported entity &{name};")

    v = _V()
    v.feed(text)
    v.close()
    if v.stack:
        errors.append("unclosed " + ",".join(v.stack))
    if re.search(r"&(?!lt;|gt;|amp;|quot;|#\d+;|#x[0-9a-fA-F]+;)", text):
        errors.append("raw '&' (must be &amp;)")
    if re.search(r"<(?![a-zA-Z/])", text):
        errors.append("raw '<' (must be &lt;)")
    return errors


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


# ---- Helpers for the routing table (handlers/routing.py) ----

def press(r, data: str, uid: int = 7, admin: bool = True, chat_id: int = 100, msg_id: int = 5) -> bool:
    """Call the matching `_cb_<kind>` handler as if a button was pressed (with the routing table's rules).

    False when there is no route; a non-admin pressing an admin button gets the "admin_only" answer."""
    from core.auth import Role
    from handlers.routing import ROUTES, CallbackCtx, handler_name

    parts = data.split(":")
    route = ROUTES.get(parts[0])
    if route is None:
        return False
    if len(parts) < route.min_parts:
        r._tg.answer_callback_query("cb")
        return True
    if route.admin and not admin:
        r._tg.answer_callback_query("cb", text=r._tr.t("admin_only"), show_alert=True)
        return True
    ctx = CallbackCtx(cb={"id": "cb", "data": data}, cb_id="cb", chat_id=chat_id, msg_id=msg_id, user_id=uid,
                      parts=parts, role=Role.ADMIN if admin else Role.USER)
    getattr(r, handler_name(parts[0]))(ctx)
    return True


def consume(r, field: str, val: str, meta=None, chat_id: int = 100, msg_id: int = 5) -> bool:
    """Call the matching `_input_<kind>` handler as if the pending text input was answered."""
    from handlers.routing import INPUT_KINDS

    kind = field.split(":", 1)[0]
    if kind not in INPUT_KINDS:
        return False
    return r._consume_feature_input(kind, chat_id, field, msg_id, val, meta or {})


def encrypt_v1_payload(plaintext: bytes, password: str, iterations: int = 20_000) -> dict:
    """Write a backup in the old v1 format (PBKDF2): qBot no longer writes it but must still open it."""
    import base64
    import hashlib
    import hmac
    import secrets

    from monitor import backup_ops as B

    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = B._enc_keys(password, salt, iterations)
    ct = B._keystream_xor(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, B._mac_input(iterations, salt, nonce, ct), hashlib.sha256).hexdigest()
    return {"kdf": "pbkdf2_sha256", "iterations": iterations, "salt": salt.hex(), "nonce": nonce.hex(),
            "cipher": "hmac_sha256_ctr", "ciphertext": base64.b64encode(ct).decode("ascii"), "mac": tag}
