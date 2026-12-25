from __future__ import annotations

import http.client
import json
import logging
import mimetypes
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

# Telegram limits (UTF-16 code units): message text 4096, document caption 1024.
MESSAGE_LIMIT = 4096
CAPTION_LIMIT = 1024
# Calls that are safe to repeat (same result): retried once after a network error / 5xx.
_IDEMPOTENT = frozenset({
    "editMessageText", "editMessageReplyMarkup", "deleteMessage", "setMyCommands", "setChatMenuButton", "getFile", "getMe",
})
_MAX_RETRY_AFTER = 30
_TAG_OR_ENTITY = re.compile(r"<[^<>]*>|&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);")


class TelegramError(Exception):
    """Base exception for Telegram Bot API errors."""


class TelegramAPIError(TelegramError):
    """Raised when Telegram returns an API-level error (ok=false)."""

    def __init__(
        self,
        description: str,
        error_code: int = 0,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(f"Telegram API error {error_code}: {description}")
        self.error_code = error_code
        self.description = description
        self.retry_after = retry_after


class TelegramNetworkError(TelegramError):
    """Raised on network timeouts, DNS failures, or connection drops."""


def escape_html(text: Any) -> str:
    """Escape HTML special characters safely without extra stdlib imports."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _private_only(chat_id: int, markup: dict[str, Any] | None) -> dict[str, Any] | None:
    """Telegram refuses a whole message with a Mini App button outside private chats, so groups get it without."""
    if not markup or not str(chat_id).startswith("-") or not isinstance(markup.get("inline_keyboard"), list):
        return markup
    rows = [[b for b in row if "web_app" not in b] for row in markup["inline_keyboard"]]
    rows = [row for row in rows if row]
    return {**markup, "inline_keyboard": rows} if rows else None


def _u16len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def truncate_html(text: str, limit: int = MESSAGE_LIMIT, suffix: str = "\n…") -> str:
    """Shorten HTML without breaking it: never cuts inside a tag/entity and closes tags left open.

    The length is measured in UTF-16 code units (as Telegram counts) on the raw text; that is always
    greater than or equal to the tag-free length Telegram counts (the safe side).
    """
    if _u16len(text) <= limit:
        return text
    stack: list[str] = []
    out: list[str] = []
    used = 0
    budget = limit - _u16len(suffix) - 64  # room for the closing tags
    pos = 0
    for m in _TAG_OR_ENTITY.finditer(text):
        for ch in text[pos:m.start()]:
            w = _u16len(ch)
            if used + w > budget:
                return _close("".join(out), stack, suffix)
            out.append(ch)
            used += w
        token = m.group(0)
        w = _u16len(token)
        if used + w > budget:
            return _close("".join(out), stack, suffix)
        if token.startswith("</"):
            name = token[2:-1].strip().split()[0].lower() if len(token) > 3 else ""
            if stack and stack[-1] == name:
                stack.pop()
        elif token.startswith("<") and not token.endswith("/>"):
            name = token[1:-1].strip().split()[0].lower() if len(token) > 2 else ""
            if name:
                stack.append(name)
        out.append(token)
        used += w
        pos = m.end()
    for ch in text[pos:]:
        w = _u16len(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return _close("".join(out), stack, suffix)


def _close(body: str, stack: list[str], suffix: str) -> str:
    closers = "".join(f"</{name}>" for name in reversed(stack))
    return body.rstrip() + closers + suffix


# Bots may upload files of up to 50 MB.
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class _StreamingMultipart:
    """A multipart/form-data body that reads the file part from disk while it is being sent."""

    def __init__(self, fields: dict[str, str], field_name: str, filename: str, path: str) -> None:
        boundary = f"----qbotTg{uuid.uuid4().hex}"
        safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
        ctype = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        head = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()
        )
        head += (f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n").encode()
        self._head = head
        self._tail = f"\r\n--{boundary}--\r\n".encode()
        self._size = os.path.getsize(path)
        self._fh = open(path, "rb")
        self._stage = 0
        self._pos = 0
        self.content_type = f"multipart/form-data; boundary={boundary}"

    def __len__(self) -> int:
        return len(self._head) + self._size + len(self._tail)

    def read(self, n: int = -1) -> bytes:
        out = b""
        want = n if n is not None and n >= 0 else len(self)
        while len(out) < want and self._stage < 3:
            if self._stage == 0:
                chunk = self._head[self._pos:self._pos + want - len(out)]
                self._pos += len(chunk)
                if self._pos >= len(self._head):
                    self._stage, self._pos = 1, 0
            elif self._stage == 1:
                chunk = self._fh.read(want - len(out))
                if not chunk:
                    self._stage = 2
            else:
                chunk = self._tail[self._pos:self._pos + want - len(out)]
                self._pos += len(chunk)
                if self._pos >= len(self._tail):
                    self._stage = 3
            out += chunk
        return out

    def close(self) -> None:
        self._fh.close()


def _encode_multipart(
    fields: dict[str, str],
    files: list[tuple[str, str, bytes]],
) -> tuple[bytes, str]:
    boundary = f"----qbotTg{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        )
        chunks.append(f"{value}\r\n".encode())

    for field_name, filename, content in files:
        safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
        content_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            (
                f'Content-Disposition: form-data; name="{field_name}"; '
                f'filename="{safe_name}"\r\n'
            ).encode()
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode())
        chunks.append(content)
        chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class _PollHandler(urllib.request.HTTPSHandler):
    """HTTPS handler for the long poll that remembers its connection, so a stop request can close it.

    getUpdates waits up to `poll_timeout` seconds for news; a stop signal does not interrupt that wait
    (the read is simply retried), so without this a stop could take longer than the init script waits.
    """

    def __init__(self, owner: TelegramClient, context: ssl.SSLContext) -> None:
        super().__init__(context=context)
        self._owner = owner
        self._ctx = context

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        owner = self._owner

        class _Conn(http.client.HTTPSConnection):
            def connect(self) -> None:
                super().connect()
                owner._poll_conn = self
                if owner._poll_closed:      # the stop came while connecting
                    owner._shutdown_socket(self)

        return self.do_open(_Conn, req, context=self._ctx)


class TelegramClient:
    """Zero-dependency Telegram Bot API client using Python stdlib only."""

    _API_BASE = "https://api.telegram.org"

    def __init__(self, bot_token: str, request_timeout: int = 20, user_agent: str = "qBot") -> None:
        self._token = bot_token.strip()
        self._request_timeout = request_timeout
        self._user_agent = str(user_agent or "qBot")
        self._logger = logging.getLogger("qbot.telegram")
        self._ssl_context = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self._ssl_context)
        )
        self._default_opener = self._opener
        # getUpdates has an opener of its own whose connection can be closed by stop_polling() (used
        # while _opener is the default one; an opener set from outside, as in tests, is used for all).
        self._poll_opener = urllib.request.build_opener(_PollHandler(self, self._ssl_context))
        self._poll_conn: http.client.HTTPConnection | None = None
        self._poll_closed = False
        self._sent_hooks: list[Callable[[int, int], None]] = []

    @staticmethod
    def _shutdown_socket(conn: http.client.HTTPConnection) -> None:
        sock = getattr(conn, "sock", None)
        if sock is None:
            return
        try:
            socket.socket.shutdown(sock, socket.SHUT_RDWR)   # the plain socket call, also for TLS sockets
        except OSError:
            pass

    def stop_polling(self) -> None:
        """End a running getUpdates at once and make further calls return no updates.

        Safe to call from a signal handler: it takes no lock and only closes a socket.
        """
        self._poll_closed = True
        conn = self._poll_conn
        if conn is not None:
            self._shutdown_socket(conn)

    def add_sent_hook(self, hook: Callable[[int, int], None]) -> None:
        """Call `hook(chat_id, message_id)` after every successfully sent message or document."""
        if hook not in self._sent_hooks:
            self._sent_hooks.append(hook)

    def _after_send(self, result: Any) -> Any:
        if isinstance(result, dict) and result.get("message_id"):
            chat_id = (result.get("chat") or {}).get("id")
            if chat_id is not None:
                for hook in list(self._sent_hooks):
                    try:
                        hook(int(chat_id), int(result["message_id"]))
                    except Exception as exc:  # a broken hook must never fail the send itself
                        self._logger.debug("sent hook failed: %s", exc)
        return result

    def _sanitize(self, text: str) -> str:
        if self._token and self._token in text:
            return text.replace(self._token, "[REDACTED]")
        return text

    def _execute_request(
        self,
        method: str,
        req: urllib.request.Request,
        timeout: int | None = None,
    ) -> Any:
        effective_timeout = timeout if timeout is not None else self._request_timeout
        opener = self._poll_opener if method == "getUpdates" and self._opener is self._default_opener else self._opener

        try:
            with opener.open(req, timeout=effective_timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            err_body = b""
            try:
                err_body = exc.read()
            except OSError:
                pass
            description = self._sanitize(str(exc.reason))
            retry_after: int | None = None
            if err_body:
                try:
                    parsed_err = json.loads(err_body.decode("utf-8", errors="replace"))
                    description = self._sanitize(
                        str(parsed_err.get("description", description))
                    )
                    params = parsed_err.get("parameters")
                    if isinstance(params, dict) and "retry_after" in params:
                        retry_after = int(params["retry_after"])
                except (json.JSONDecodeError, ValueError, TypeError):
                    pass
            raise TelegramAPIError(
                description=description,
                error_code=exc.code,
                retry_after=retry_after,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise TelegramNetworkError(
                f"Telegram network error on {method}: {self._sanitize(str(exc))}"
            ) from exc
        finally:
            if method == "getUpdates":
                self._poll_conn = None

        try:
            parsed = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise TelegramError(f"Invalid JSON from Telegram on {method}") from exc

        if not parsed.get("ok"):
            params = parsed.get("parameters") or {}
            retry_after = (
                int(params["retry_after"]) if "retry_after" in params else None
            )
            raise TelegramAPIError(
                description=self._sanitize(str(parsed.get("description", "Unknown error"))),
                error_code=int(parsed.get("error_code", 0)),
                retry_after=retry_after,
            )

        return parsed.get("result")

    def _call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> Any:
        url = f"{self._API_BASE}/bot{self._token}/{method}"
        clean_payload = {
            k: v for k, v in (payload or {}).items() if v is not None
        }
        body = json.dumps(clean_payload, ensure_ascii=False).encode("utf-8")

        req = urllib.request.Request(
            url=url,
            data=body,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": self._user_agent,
            },
            method="POST",
        )
        return self._execute_with_retry(method, req, timeout=timeout)

    def _execute_with_retry(self, method: str, req: urllib.request.Request, timeout: int | None = None) -> Any:
        """On 429 wait as long as Telegram asks (at most 30 s) and retry; retry calls that give the same
        result once more after a network error or 5xx. getUpdates is not retried."""
        attempts = 0
        while True:
            try:
                return self._execute_request(method, req, timeout=timeout)
            except TelegramAPIError as exc:
                attempts += 1
                if method == "getUpdates" or attempts > 2:
                    raise
                if exc.retry_after is not None and 0 < exc.retry_after <= _MAX_RETRY_AFTER:
                    self._logger.warning("Telegram rate limit on %s; retrying in %ss", method, exc.retry_after)
                    time.sleep(exc.retry_after)
                    continue
                if exc.error_code >= 500 and method in _IDEMPOTENT and attempts == 1:
                    time.sleep(1.0)
                    continue
                raise
            except TelegramNetworkError:
                attempts += 1
                if method in _IDEMPOTENT and attempts == 1:
                    time.sleep(1.0)
                    continue
                raise

    # ---- Core bot and polling methods ----

    def get_me(self) -> dict[str, Any]:
        return self._call("getMe")

    def set_my_commands(
        self,
        commands: list[dict[str, str]],
        scope: dict[str, Any] | None = None,
        language_code: str | None = None,
    ) -> bool:
        payload: dict[str, Any] = {"commands": commands}
        if scope:
            payload["scope"] = scope
        if language_code:
            payload["language_code"] = language_code
        return bool(self._call("setMyCommands", payload))

    def set_chat_menu_button(self, chat_id: int, button: dict[str, Any]) -> bool:
        """The button next to the message box in one private chat."""
        return bool(self._call("setChatMenuButton", {"chat_id": int(chat_id), "menu_button": button}))

    def get_updates(
        self,
        offset: int | None = None,
        timeout: int = 30,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "offset": offset,
            "timeout": timeout,
            "allowed_updates": allowed_updates or ["message", "callback_query"],
        }
        if self._poll_closed:
            return []
        http_timeout = timeout + 15
        try:
            result = self._call("getUpdates", payload=payload, timeout=http_timeout)
        except TelegramNetworkError:
            if self._poll_closed:
                return []   # stop_polling() closed the connection on purpose
            raise
        return result if isinstance(result, list) else []

    # ---- Message, document and button methods ----

    def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = "HTML",
        reply_markup: dict[str, Any] | None = None,
        disable_web_page_preview: bool = True,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": truncate_html(text) if parse_mode == "HTML" else text[:MESSAGE_LIMIT],
            "parse_mode": parse_mode,
            "reply_markup": _private_only(chat_id, reply_markup),
            "disable_web_page_preview": disable_web_page_preview,
            "reply_to_message_id": reply_to_message_id,
        }
        if disable_notification:
            payload["disable_notification"] = True
        return self._after_send(self._call("sendMessage", payload=payload))

    def send_document(
        self,
        chat_id: int,
        filename: str,
        content: bytes,
        caption: str | None = None,
        parse_mode: str | None = "HTML",
    ) -> dict[str, Any]:
        """Upload an in-memory file directly to Telegram without writing to disk."""
        url = f"{self._API_BASE}/bot{self._token}/sendDocument"
        fields: dict[str, str] = {"chat_id": str(chat_id)}
        if caption:
            fields["caption"] = truncate_html(caption, CAPTION_LIMIT) if parse_mode == "HTML" else caption[:CAPTION_LIMIT]
            if parse_mode:
                fields["parse_mode"] = parse_mode

        body, content_type = _encode_multipart(
            fields=fields,
            files=[("document", filename, content)],
        )
        req = urllib.request.Request(
            url=url,
            data=body,
            headers={
                "Content-Type": content_type,
                "User-Agent": self._user_agent,
            },
            method="POST",
        )
        return self._after_send(self._execute_with_retry("sendDocument", req, timeout=max(30, self._request_timeout)))

    def send_document_file(
        self,
        chat_id: int,
        path: str,
        filename: str,
        caption: str | None = None,
        parse_mode: str | None = "HTML",
    ) -> dict[str, Any]:
        """Upload a file from disk without reading it into memory (Telegram allows bots 50 MB)."""
        size = os.path.getsize(path)
        if size > MAX_UPLOAD_BYTES:
            raise TelegramError(f"File is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
        url = f"{self._API_BASE}/bot{self._token}/sendDocument"
        fields: dict[str, str] = {"chat_id": str(chat_id)}
        if caption:
            fields["caption"] = truncate_html(caption, CAPTION_LIMIT) if parse_mode == "HTML" else caption[:CAPTION_LIMIT]
            if parse_mode:
                fields["parse_mode"] = parse_mode
        for attempt in range(3):
            body = _StreamingMultipart(fields, "document", filename, path)
            req = urllib.request.Request(
                url=url,
                data=body,
                headers={"Content-Type": body.content_type, "Content-Length": str(len(body)), "User-Agent": self._user_agent},
                method="POST",
            )
            try:
                return self._after_send(self._execute_request("sendDocument", req, timeout=max(300, self._request_timeout)))
            except TelegramAPIError as exc:
                if attempt < 2 and exc.retry_after is not None and 0 < exc.retry_after <= _MAX_RETRY_AFTER:
                    time.sleep(exc.retry_after)
                    continue
                raise
            finally:
                body.close()
        raise TelegramError("sendDocument failed")

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        parse_mode: str | None = "HTML",
        reply_markup: dict[str, Any] | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": truncate_html(text) if parse_mode == "HTML" else text[:MESSAGE_LIMIT],
            "parse_mode": parse_mode,
            "reply_markup": reply_markup,
            "disable_web_page_preview": disable_web_page_preview,
        }
        try:
            return self._call("editMessageText", payload=payload)
        except TelegramAPIError as exc:
            if "message is not modified" in exc.description.lower():
                return None
            raise

    def edit_message_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Update or clear inline keyboard buttons without altering message text/formatting."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": reply_markup if reply_markup is not None else {"inline_keyboard": []},
        }
        try:
            return self._call("editMessageReplyMarkup", payload=payload)
        except TelegramAPIError as exc:
            if "message is not modified" in exc.description.lower():
                return None
            raise

    def delete_message(self, chat_id: int, message_id: int) -> bool:
        try:
            return bool(
                self._call(
                    "deleteMessage",
                    payload={"chat_id": chat_id, "message_id": message_id},
                )
            )
        except TelegramAPIError:
            return False

    def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
        show_alert: bool = False,
    ) -> bool:
        payload: dict[str, Any] = {
            "callback_query_id": callback_query_id,
            "text": text,
            "show_alert": show_alert,
        }
        try:
            return bool(self._call("answerCallbackQuery", payload=payload))
        except TelegramAPIError:
            return False

    # ---- .torrent file download (RAM-protected) ----

    def get_file(self, file_id: str) -> dict[str, Any]:
        return self._call("getFile", payload={"file_id": file_id})

    def get_user_profile_photos(self, user_id: int, limit: int = 1) -> dict[str, Any]:
        return self._call("getUserProfilePhotos", payload={"user_id": user_id, "limit": limit})

    def download_file(
        self, file_path: str, max_size_bytes: int = 2_097_152
    ) -> bytes:
        """Download a file from Telegram servers into RAM with a strict size cap."""
        clean_path = file_path.lstrip("/")
        url = f"{self._API_BASE}/file/bot{self._token}/{clean_path}"
        req = urllib.request.Request(url=url, headers={"User-Agent": self._user_agent})

        try:
            with self._opener.open(req, timeout=self._request_timeout) as resp:
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(16_384)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_size_bytes:
                        raise TelegramError(
                            f"File exceeds maximum allowed size ({max_size_bytes} bytes)."
                        )
                    chunks.append(chunk)
                return b"".join(chunks)
        except urllib.error.HTTPError as exc:
            raise TelegramAPIError(
                description=self._sanitize(str(exc.reason)),
                error_code=exc.code,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TelegramNetworkError(
                f"File download failed: {self._sanitize(str(exc))}"
            ) from exc
