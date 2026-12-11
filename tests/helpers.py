"""Testler icin ortak sahte nesneler (yalnizca standart kutuphane)."""

from __future__ import annotations

import logging
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "locales"


def translator(lang: str = "tr"):
    from core.i18n import Translator

    return Translator(LOCALES, lang)


def tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="qbot_test_"))


class FakeTG:
    """Telegram istemcisi yerine gecer; tum cagrilari kaydeder."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.sent: List[Dict[str, Any]] = []
        self.docs: List[Dict[str, Any]] = []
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


def bare_router(cfg_path: Optional[Path] = None, lang: str = "tr"):
    """BotRouter'i __init__ calistirmadan, testlerin ihtiyac duydugu alanlarla kur."""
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
    r.updates: List[tuple] = []
    r.sent_msgs: List[tuple] = []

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
    r._init_ops_state()
    r._init_tools_state()
    return r


def callback(data: str, user_id: int = 7, chat_type: str = "private", msg_id: int = 5) -> Dict[str, Any]:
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


# ---- Telegram HTML dogrulayicisi (parse_mode=HTML kurallari) ----

TELEGRAM_TAGS = frozenset({"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a",
                           "tg-spoiler", "span", "blockquote", "tg-emoji"})


def telegram_html_errors(text: str) -> List[str]:
    """Telegram'in HTML ayristiricisinin reddedecegi durumlari listele (bos liste = gecerli)."""
    import re
    from html.parser import HTMLParser

    errors: List[str] = []

    class _V(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=False)
            self.stack: List[str] = []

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
