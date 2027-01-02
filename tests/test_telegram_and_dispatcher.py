"""Telegram client, polling, parallel chats and early button answers."""

from __future__ import annotations

import os
import shutil
import ssl
import subprocess
import threading
import time
import unittest
from typing import Any
from unittest import mock

from api.qbittorrent import QBittorrentError
from core.dispatcher import ChatDispatcher, update_chat_key
from tests.helpers import bare_router, press, telegram_html_errors, tmpdir, utf16_len


class TelegramClientTests(unittest.TestCase):
    def _client(self):
        from telegram.client import TelegramClient
        return TelegramClient("1:abc", user_agent="qBot/9.9.9")

    def test_truncate_html_keeps_markup_valid(self):
        from telegram.client import truncate_html
        long = "<b>" + "çok &amp; uzun " * 600 + "</b><i>son</i>"
        cut = truncate_html(long)
        self.assertLessEqual(utf16_len(cut), 4096)
        self.assertEqual(telegram_html_errors(cut), [])
        self.assertTrue(cut.endswith("…"))
        emoji = "<code>" + "😀" * 3000 + "</code>"
        self.assertLessEqual(utf16_len(truncate_html(emoji)), 4096)
        self.assertEqual(truncate_html("short <b>x</b>"), "short <b>x</b>")

    def test_rate_limit_is_retried(self):
        from telegram.client import TelegramAPIError
        c = self._client()
        results = [TelegramAPIError("Too Many Requests", 429, retry_after=1), {"message_id": 5}]

        def fake(method, req, timeout=None):
            r = results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(c, "_execute_request", fake), mock.patch("telegram.client.time.sleep") as sl:
            self.assertEqual(c.send_message(1, "hi"), {"message_id": 5})
        sl.assert_called_once_with(1)

    def test_long_rate_limit_and_get_updates_are_not_retried(self):
        from telegram.client import TelegramAPIError, TelegramNetworkError
        c = self._client()
        with mock.patch.object(c, "_execute_request", side_effect=TelegramAPIError("x", 429, retry_after=120)):
            with self.assertRaises(TelegramAPIError):
                c.send_message(1, "hi")
        with mock.patch.object(c, "_execute_request", side_effect=TelegramNetworkError("down")) as ex:
            with self.assertRaises(TelegramNetworkError):
                c.send_message(1, "hi")  # not sent again (risk of a duplicate message)
            self.assertEqual(ex.call_count, 1)
        with mock.patch.object(c, "_execute_request", side_effect=[TelegramNetworkError("down"), {"ok": 1}]) as ex, \
                mock.patch("telegram.client.time.sleep"):
            c.edit_message_text(1, 2, "x")  # the edit is retried (same result)
            self.assertEqual(ex.call_count, 2)

    def test_long_messages_are_cut_before_sending(self):
        c = self._client()
        sent = {}

        def fake_call(method, payload=None, timeout=None):
            sent.update(payload or {})
            return {"message_id": 1}

        with mock.patch.object(c, "_call", fake_call):
            c.send_message(1, "<b>" + "x" * 9000 + "</b>")
        self.assertLessEqual(utf16_len(sent["text"]), 4096)
        self.assertEqual(telegram_html_errors(sent["text"]), [])

    def test_user_agent_carries_version(self):
        c = self._client()
        captured = {}

        def fake(method, req, timeout=None):
            captured["ua"] = req.get_header("User-agent")
            return {}

        with mock.patch.object(c, "_execute_request", fake):
            c.get_me()
        self.assertEqual(captured["ua"], "qBot/9.9.9")


class TelegramHookTests(unittest.TestCase):
    def test_sent_hook_called_and_isolated(self) -> None:
        from telegram.client import TelegramClient

        tg = TelegramClient("1:abc")
        seen: list[tuple[int, int]] = []
        tg.add_sent_hook(lambda c, m: seen.append((c, m)))
        tg.add_sent_hook(lambda c, m: 1 / 0)
        with mock.patch.object(tg, "_call", return_value={"message_id": 7, "chat": {"id": 42}}):
            res = tg.send_message(42, "hi")
        self.assertEqual(res["message_id"], 7)
        self.assertEqual(seen, [(42, 7)])
        self.assertFalse(hasattr(tg.send_message, "__wrapped__"))


class DispatcherTests(unittest.TestCase):
    def test_chat_key(self) -> None:
        self.assertEqual(update_chat_key({"message": {"chat": {"id": 5}}}), 5)
        self.assertEqual(update_chat_key({"callback_query": {"message": {"chat": {"id": 6}}, "from": {"id": 9}}}), 6)
        self.assertEqual(update_chat_key({"callback_query": {"from": {"id": 9}}}), ("user", 9))
        self.assertEqual(update_chat_key({"update_id": 1}), "-")

    def test_in_order_per_chat_and_parallel_across_chats(self) -> None:
        seen: list[tuple[int, int]] = []
        gate = threading.Event()
        lock = threading.Lock()

        def handler(item: tuple[int, int]) -> None:
            chat, n = item
            if chat == 1 and n == 0:
                gate.wait(5)  # chat 1 is stuck on its first update...
            with lock:
                seen.append(item)

        d = ChatDispatcher(handler, max_workers=3)
        for n in range(3):
            d.submit(1, (1, n))
        for n in range(3):
            d.submit(2, (2, n))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len([s for s in seen if s[0] == 2]) < 3:
            time.sleep(0.01)
        self.assertEqual([s for s in seen if s[0] == 2], [(2, 0), (2, 1), (2, 2)], "...but chat 2 is not held up")
        self.assertEqual([s for s in seen if s[0] == 1], [])
        gate.set()
        self.assertTrue(d.wait_idle(5))
        self.assertEqual([s for s in seen if s[0] == 1], [(1, 0), (1, 1), (1, 2)])
        d.shutdown(1)
        self.assertFalse(d.submit(1, (1, 9)))

    def test_errors_are_isolated_and_backlog_is_bounded(self) -> None:
        done: list[int] = []
        block = threading.Event()

        def handler(n: int) -> None:
            if n == 0:
                block.wait(5)
            if n == 1:
                raise RuntimeError("boom")
            done.append(n)

        d = ChatDispatcher(handler, max_workers=1, max_backlog=3)
        with self.assertLogs("qbot.dispatch", "ERROR"):
            self.assertTrue(d.submit("c", 0))
            for n in (1, 2, 3):
                self.assertTrue(d.submit("c", n))
            with self.assertLogs("qbot.dispatch", "WARNING"):
                self.assertFalse(d.submit("c", 4))
            block.set()
            self.assertTrue(d.wait_idle(5))
        self.assertEqual(done, [0, 2, 3])
        d.shutdown(1)


class PollLoopTests(unittest.TestCase):
    def test_poll_loop_hands_updates_to_workers(self) -> None:
        import main as M

        stop = threading.Event()
        handled: list[tuple[int, str]] = []
        batches = [[{"update_id": 10, "message": {"chat": {"id": 1}}}, {"update_id": 11, "message": {"chat": {"id": 2}}}]]

        def get_updates(offset=None, timeout=0):
            if batches:
                return batches.pop(0)
            stop.set()
            return []

        router = mock.Mock(_tg_health=(False, ""))
        router.handle_update.side_effect = lambda u: handled.append((u["update_id"], threading.current_thread().name))
        svc = mock.Mock(stop_event=stop, cfg={"telegram": {"poll_timeout": 1}}, router=router, logger=M.logging.getLogger("t"))
        svc.tg.get_updates.side_effect = get_updates
        M.poll_updates(svc)
        self.assertEqual(sorted(u for u, _ in handled), [10, 11])
        self.assertTrue(all(name.startswith("qbot-chat") for _, name in handled), handled)
        self.assertTrue(router._tg_health[0])   # the WebUI shows this

    def test_handler_errors_are_logged(self) -> None:
        import main as M

        svc = mock.Mock(logger=M.logging.getLogger("t"))
        svc.router.handle_update.side_effect = QBittorrentError("down")
        with self.assertLogs("t", "ERROR"):
            M.handle_update_safely(svc, {"update_id": 1})
        svc.router.handle_update.side_effect = RuntimeError("bug")
        with self.assertLogs("t", "ERROR"):
            M.handle_update_safely(svc, {"update_id": 2})


class EarlyAnswerTests(unittest.TestCase):
    """Buttons that wait for qBittorrent answer Telegram first, so the spinner stops immediately."""

    def test_pause_all_answers_before_waiting(self) -> None:
        r = bare_router()
        order: list[str] = []
        r._tg.answer_callback_query = lambda *a, **k: order.append("answer")
        r._qbt = mock.Mock()
        r._render_torrents_hub = lambda *a, **k: ("HUB", {"inline_keyboard": []})
        with mock.patch("time.sleep", lambda s: order.append(f"sleep {s}")):
            press(r, "gl:pa")
        self.assertEqual(order[:2], ["answer", "sleep 0.4"])
        self.assertEqual(order.count("answer"), 1)
        r._qbt.pause_torrents.assert_called_once_with("all")

    def test_empty_callback_id_is_not_answered(self) -> None:
        r = bare_router()
        r._ack("")
        self.assertEqual(r._tg.calls, [])


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a test certificate")
class PollAbortTlsTests(unittest.TestCase):
    def test_stop_polling_closes_a_waiting_https_request(self) -> None:
        import socket

        from telegram import client as C
        d = tmpdir()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(d / "k.pem"),
                        "-out", str(d / "c.pem"), "-days", "1", "-subj", "/CN=localhost"], check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(d / "c.pem"), str(d / "k.pem"))
        ls = socket.socket()
        ls.bind(("127.0.0.1", 0))
        ls.listen(2)
        self.addCleanup(ls.close)
        held: list[Any] = []

        def serve() -> None:
            try:
                conn, _ = ls.accept()
                tls = ctx.wrap_socket(conn, server_side=True)
                tls.recv(65536)
                held.append(tls)          # never answers, like a long poll
            except OSError:
                pass
        threading.Thread(target=serve, daemon=True).start()
        tg = C.TelegramClient("1:A")
        tg._API_BASE = f"https://localhost:{ls.getsockname()[1]}"
        tg._ssl_context.load_verify_locations(str(d / "c.pem"))
        with mock.patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
            threading.Timer(0.5, tg.stop_polling).start()
            t0 = time.monotonic()
            self.assertEqual(tg.get_updates(timeout=20), [])
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(tg.get_updates(timeout=20), [], "after a stop no new poll starts")
        for s in held:
            s.close()


if __name__ == "__main__":
    unittest.main()
