"""Heartbeat, media server and the second notification channel."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.parse
from typing import Any
from unittest import mock

from tests.helpers import bare_router, press, tmpdir, translator


class HeartbeatTests(unittest.TestCase):
    def _hb(self, healthy=lambda: True, cfg=None):
        import core.heartbeat as H

        calls: list[str] = []

        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(req, timeout=0):
            calls.append(req.full_url)
            return Resp()

        hb = H.Heartbeat(cfg if cfg is not None else {"enabled": True, "url": "https://hc-ping.com/abc", "interval_min": 5},
                         threading.Event(), healthy, opener=opener)
        return hb, calls

    def test_url_validation(self) -> None:
        from core.heartbeat import url_host, validate_ping_url

        self.assertEqual(validate_ping_url(" https://hc-ping.com/x "), "https://hc-ping.com/x")
        for bad in ("ftp://x", "https://", "hc-ping.com/x", "https://a b", "https://x/" + "a" * 500):
            with self.assertRaises(ValueError, msg=bad):
                validate_ping_url(bad)
        self.assertEqual(url_host("https://hc-ping.com/secret-uuid"), "hc-ping.com")

    def test_pings_only_when_enabled_and_healthy(self) -> None:
        state = {"ok": True}
        hb, calls = self._hb(healthy=lambda: state["ok"])
        self.assertTrue(hb.tick())
        state["ok"] = False
        self.assertFalse(hb.tick())
        hb2, _calls2 = self._hb(healthy=lambda: 1 / 0)
        self.assertFalse(hb2.tick(), "a crashing health probe counts as unhealthy")
        hb.update_config(enabled=False)
        state["ok"] = True
        self.assertFalse(hb.tick())
        self.assertEqual(calls, ["https://hc-ping.com/abc"])
        self.assertTrue(hb.status()["ok"])
        self.assertEqual(hb.update_config(interval_min=999999)["interval_min"], 1440)

    def test_failures_and_invalid_start_config(self) -> None:
        import urllib.error

        import core.heartbeat as H

        def opener(req, timeout=0):
            raise urllib.error.URLError("no route")

        hb = H.Heartbeat({"enabled": True, "url": "https://x.example/p"}, threading.Event(), lambda: True, opener=opener)
        with self.assertLogs("qbot.heartbeat", "WARNING"):
            ok, detail = hb.ping_now()
        self.assertFalse(ok)
        self.assertIn("no route", detail)
        broken = H.Heartbeat({"enabled": True, "url": "not a url"}, threading.Event(), lambda: True)
        self.assertEqual((broken.status()["enabled"], broken.status()["url"]), (False, ""))

    def test_panel_flow(self) -> None:
        from tests.helpers import consume

        r = bare_router(tmpdir() / "config.json")
        (tmpdir()).mkdir(exist_ok=True)
        r._config_path.write_text("{}")
        hb, calls = self._hb(cfg={})
        r._heartbeat = hb
        press(r, "hk:tg")
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls), "needs a URL first")
        press(r, "hk:url")
        self.assertTrue(consume(r, "hk:url", "https://hc-ping.com/uuid-1"))
        self.assertEqual(hb.status()["url"], "https://hc-ping.com/uuid-1")
        self.assertTrue(hb.status()["enabled"])
        self.assertNotIn("uuid-1", r.updates[-1][1], "the secret path is never shown")
        self.assertTrue(consume(r, "hk:url", "bogus"))
        self.assertIn("http(s)", r.sent_msgs[-1][0])
        press(r, "hk:iv")
        self.assertEqual(hb.status()["interval_min"], 10)
        r._run_bg = lambda fn, *a, **k: fn(*a)
        press(r, "hk:ts")
        self.assertEqual(calls, ["https://hc-ping.com/uuid-1"])
        press(r, "hk:cl")
        self.assertEqual((hb.status()["url"], hb.status()["enabled"]), ("", False))


class MediaServerTests(unittest.TestCase):
    def test_requests_carry_the_token_in_a_header(self) -> None:
        from core import media_server as M
        plex = M.build_request("plex", "http://192.168.1.20:32400/", "tok")
        self.assertEqual(plex.full_url, "http://192.168.1.20:32400/library/sections/all/refresh")
        self.assertEqual(plex.get_header("X-plex-token"), "tok")
        jf = M.build_request("jellyfin", "https://media.lan:8920", "tok")
        self.assertEqual((jf.full_url, jf.get_method()), ("https://media.lan:8920/Library/Refresh", "POST"))
        self.assertEqual(jf.get_header("X-emby-token"), "tok")
        self.assertNotIn("tok", plex.full_url + jf.full_url)
        for bad in ("ftp://x", "media.lan", "http://x/?api_key=1", ""):
            with self.assertRaises(ValueError, msg=bad):
                M.validate_url(bad)

    def test_refresh_results_and_debounce(self) -> None:
        from core import media_server as M

        class _Resp:
            status = 204
            def __enter__(self) -> _Resp: return self
            def __exit__(self, *a: Any) -> None: pass

        class _Opener:
            def __init__(self) -> None:
                self.calls = 0
                self.fail: Exception | None = None
            def open(self, req: Any, timeout: int = 10) -> _Resp:
                self.calls += 1
                if self.fail:
                    raise self.fail
                return _Resp()

        op = _Opener()
        m = M.MediaRefresher({"enabled": True, "kind": "emby", "url": "http://e:8096", "token": "t"}, opener=op)
        self.assertEqual(m.refresh_now(), (True, "HTTP 204"))
        self.assertTrue(m.status()["ok"])
        op.fail = urllib.error.HTTPError("http://e", 401, "no", {}, None)  # type: ignore[arg-type]
        with self.assertLogs("qbot.media", "WARNING"):
            ok, detail = m.refresh_now()
        self.assertFalse(ok)
        self.assertIn("token rejected", detail)
        started: list[Any] = []

        def capture(timer: Any) -> None:
            started.append(timer)

        with mock.patch.object(threading.Timer, "start", capture):
            m.request_refresh({"name": "a"})
            m.request_refresh({"name": "b"})
        self.assertEqual(len(started), 1, "torrents finishing close together cause one rescan")
        m.cancel()
        m.update_config(enabled=False)
        with mock.patch.object(threading.Timer, "start", capture):
            m.request_refresh({"name": "c"})
        self.assertEqual(len(started), 1)
        self.assertEqual(M.MediaRefresher().refresh_now(), (False, "not configured"))


class _SyncThread:
    """Stands in for threading.Thread: runs the target at start()."""

    def __init__(self, target: Any = None, name: str = "", daemon: bool = False, args: tuple = ()) -> None:
        self._target, self._args = target, args

    def start(self) -> None:
        self._target(*self._args)


class PushTests(unittest.TestCase):
    def tearDown(self) -> None:
        from core import push
        push.CHANNEL.configure({})

    def test_requests(self) -> None:
        from core import push
        req = push.build_request("ntfy", "https://ntfy.sh/topic/", "tok", "<b>Disk</b> &amp; RAM", True)
        self.assertEqual((req.full_url, req.get_method(), req.data), ("https://ntfy.sh/topic", "POST", b"Disk & RAM"))
        self.assertEqual((req.get_header("Priority"), req.get_header("Authorization")), ("high", "Bearer tok"))
        req = push.build_request("ntfy", "http://n.lan/t", "", "x", False)
        self.assertEqual((req.get_header("Priority"), req.get_header("Authorization")), ("default", None))
        req = push.build_request("gotify", "https://g.example", "APP", "<i>hi</i>", False)
        self.assertEqual(req.full_url, "https://g.example/message")
        self.assertEqual(req.get_header("X-gotify-key"), "APP")
        self.assertEqual(json.loads(req.data or b"{}"), {"title": "qBot", "message": "hi", "priority": 5})
        for bad in ("ftp://x", "ntfy.sh/topic", ""):
            with self.assertRaises(ValueError):
                push.validate_url(bad)
        self.assertEqual(push.plain_text("a\n\n\n\n<b>b</b>"), "a\n\nb")

    def test_ready_scope_and_once_per_alert(self) -> None:
        from core import localize, push
        ch = push.PushChannel({"kind": "gotify", "url": "https://g.example"})
        self.assertFalse(ch.ready, "Gotify needs its app token")
        ch.update(token="APP")
        self.assertTrue(ch.ready)
        self.assertEqual(ch.send_now.__self__, ch)
        sent: list[tuple[str, bool]] = []
        with mock.patch.object(push.threading, "Thread", _SyncThread), \
             mock.patch.object(ch, "send_now", lambda text, critical=True, timeout=10: sent.append((text, critical)) or (True, "")):
            ch.mirror("routine", critical=False)
            self.assertEqual(sent, [], "only important alerts by default")
            ch.update(only_critical=False)
            ch.mirror("routine", critical=False)

            class _Service:
                _chat_ids = [1, 2, 3]
                _tr = translator("en")

                @localize.per_recipient_language
                def alert(self) -> None:
                    ch.mirror(self._tr.t("settings_saved"), True)
            _Service._tr.set_user_language(2, "de")
            _Service().alert()
        self.assertEqual(len(sent), 2, "one copy per alert, not one per language")
        ch.configure({})
        self.assertEqual(ch.send_now("x"), (False, "not configured"))

    def test_send_errors(self) -> None:
        from core import push
        ch = push.PushChannel({"kind": "ntfy", "url": "https://ntfy.sh/t"})
        err = urllib.error.HTTPError("u", 403, "no", {}, None)  # type: ignore[arg-type]
        with mock.patch.object(push.urllib.request, "urlopen", side_effect=err):
            self.assertEqual(ch.send_now("x"), (False, "HTTP 403"))
        with mock.patch.object(push.urllib.request, "urlopen", side_effect=urllib.error.URLError("dns")):
            self.assertEqual(ch.send_now("x"), (False, "dns"))

    def test_secrets_are_masked_and_backed_up_without_them(self) -> None:
        import main
        from monitor import backup_ops
        cfg = {"telegram": {"bot_token": "1:abc"}, "qbittorrent": {"password": "pw"}, "push": {"url": "https://ntfy.sh/secret-topic", "token": "tk_123456"}}
        secrets = main.collect_secrets(cfg)
        self.assertIn("https://ntfy.sh/secret-topic", secrets)
        self.assertIn("tk_123456", secrets)
        self.assertIn(("push", "url"), backup_ops._SECRET_FIELDS)
        self.assertIn(("push", "token"), backup_ops._SECRET_FIELDS)


if __name__ == "__main__":
    unittest.main()
