"""v2.31.0: review fixes (Jackett key in the URL, qBittorrent 5.2 add answer, daily limit per link and
again at confirm, adder records kept through a qBittorrent restart, find_spec, what's new cache) and the
new features: /me, /requests, per-person category and limits, a daily GB limit, indexer categories,
the traffic plan's reset day and turtle mode at the limit, a second notification channel
(ntfy / Gotify), plural forms and installing missing Entware packages from Telegram."""

from __future__ import annotations

import json
import re
import sys
import time
import unittest
import urllib.error
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_router_crawl as _RC
from tests.helpers import tmpdir, translator

ROOT = Path(__file__).resolve().parent.parent
GIB = 1024 ** 3
_TAG_RE = re.compile(r"</?[a-z]+>")
_PH_RE = re.compile(r"\{[a-z_0-9]+\}")


class _MemState:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return json.loads(json.dumps(self.data[key])) if key in self.data else default

    def set(self, key: str, value: Any, durable: bool = False) -> None:
        self.data[key] = json.loads(json.dumps(value))

    def delete(self, key: str, durable: bool = False) -> None:
        self.data.pop(key, None)


class _SyncThread:
    """Stands in for threading.Thread: runs the target at start()."""

    def __init__(self, target: Any = None, name: str = "", daemon: bool = False, args: tuple = ()) -> None:
        self._target, self._args = target, args

    def start(self) -> None:
        self._target(*self._args)


# ---------------------------------------------------------------------------------------------------
# qBittorrent 5.2 add answer, Prowlarr / Jackett
# ---------------------------------------------------------------------------------------------------
class QbtAddAnswerTests(unittest.TestCase):
    def test_old_and_new_answers(self) -> None:
        from api.qbittorrent import add_succeeded
        self.assertTrue(add_succeeded(b"Ok."))
        self.assertTrue(add_succeeded(b"Ok.\n"))
        self.assertFalse(add_succeeded(b"Fails."))
        self.assertFalse(add_succeeded(b""))
        self.assertFalse(add_succeeded(b"<html>Forbidden</html>"))
        self.assertTrue(add_succeeded(b'{"success_count": 1, "failure_count": 0, "pending_count": 0}'))
        self.assertTrue(add_succeeded(b'{"success_count": 0, "failure_count": 0, "pending_count": 2}'), "metadata pending")
        self.assertFalse(add_succeeded(b'{"success_count": 0, "failure_count": 1, "pending_count": 0}'))
        self.assertTrue(add_succeeded(b'{"added_torrent_ids": ["abc"], "failure_count": 0}'))
        self.assertFalse(add_succeeded(b'{"failure_count": 2}'))
        self.assertFalse(add_succeeded(b"[1, 2]"))
        self.assertFalse(add_succeeded(b"{broken"))

    def test_add_methods_use_it(self) -> None:
        from api.qbittorrent import QBittorrentClient
        client = QBittorrentClient.__new__(QBittorrentClient)
        client._build_add_fields = lambda **k: {}  # type: ignore[method-assign]
        for raw, expected in ((b"Ok.", True), (b'{"success_count":1}', True), (b'{"failure_count":1}', False)):
            client._request = mock.Mock(return_value=raw)  # type: ignore[method-assign]
            self.assertEqual(client.add_magnet("magnet:?xt=urn:btih:" + "a" * 40), expected)
            self.assertEqual(client.add_torrent_file("x.torrent", b"d4:infod4:name1:xee"), expected)


class IndexerV231Tests(unittest.TestCase):
    def test_jackett_key_goes_in_the_url_only(self) -> None:
        from core import indexers
        req = indexers.build_request("jackett", "http://h:9117", "KEY", "a b", categories=[2000, "5000", 1234, 2000])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
        self.assertEqual(query["apikey"], ["KEY"])
        self.assertEqual(query["Query"], ["a b"])
        self.assertEqual(query["Category[]"], ["2000", "5000"], "unknown and repeated categories are dropped")
        self.assertIsNone(req.get_header("X-api-key"))

    def test_prowlarr_asks_torrent_indexers_with_categories(self) -> None:
        from core import indexers
        req = indexers.build_request("prowlarr", "http://h:9696", "KEY", "x", 30, categories=[5000])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
        self.assertEqual((query["indexerIds"], query["categories"], query["limit"]), (["-2"], ["5000"], ["30"]))
        self.assertNotIn("apikey", query)
        self.assertEqual(req.get_header("X-api-key"), "KEY")

    def test_categories_are_normalized_and_passed_on(self) -> None:
        from core import indexers
        self.assertEqual(indexers.normalize_categories(["2000", 3000, "x", None, 9999, 3000]), [2000, 3000])
        self.assertEqual(indexers.normalize_categories("2000"), [])
        seen: list[str] = []

        class _Opener:
            def open(self, req: Any, timeout: int = 0) -> Any:
                seen.append(req.full_url)
                raise urllib.error.URLError("offline")
        cfg = {"indexer_kind": "prowlarr", "indexer_url": "http://h", "indexer_key": "k" * 20, "indexer_categories": [7000]}
        with self.assertRaises(RuntimeError):
            indexers.search(cfg, "book", opener=_Opener())
        self.assertIn("categories=7000", seen[0])


# ---------------------------------------------------------------------------------------------------
# State helpers: per-person settings, adders, requests
# ---------------------------------------------------------------------------------------------------
class UserPrefsTests(unittest.TestCase):
    def test_update_get_and_defaults(self) -> None:
        from core import user_prefs as P
        st = _MemState()
        self.assertTrue(P.notify_done(st, 8), "finish notices are on by default")
        self.assertEqual(P.category(st, 8), "")
        P.update(st, 8, category="  film  ", daily_limit="3", daily_gb=2.5, notify_done=0)
        self.assertEqual(P.get(st, 8), {"category": "film", "daily_limit": 3, "daily_gb": 2.5, "notify_done": False})
        P.update(st, 8, daily_limit=None, category=None)
        self.assertEqual(P.get(st, 8), {"daily_gb": 2.5, "notify_done": False}, "None goes back to the default")
        P.update(st, 8, daily_gb=None, notify_done=None)
        self.assertNotIn("8", st.get(P.STATE_KEY), "an empty entry is removed")
        self.assertEqual(P.get(st, 9), {})

    def test_bad_values(self) -> None:
        from core import user_prefs as P
        st = _MemState()
        for bad in ({"daily_limit": -1}, {"daily_gb": float("nan")}, {"daily_limit": "x"}):
            with self.assertRaises(ValueError):
                P.update(st, 8, **bad)
        with self.assertRaises(KeyError):
            P.update(st, 8, colour="red")
        self.assertEqual(P.update(st, 8, daily_gb=10 ** 9)["daily_gb"], 100_000)
        self.assertEqual(P.update(None, 8, daily_gb=1), {})
        self.assertEqual(P.update(st, 0, daily_gb=1), {})
        st.set(P.STATE_KEY, {"8": "broken", "9": {"category": "x", "unknown": 1}})
        self.assertEqual((P.get(st, 8), P.get(st, 9)), ({}, {"category": "x"}))


class AddersV231Tests(unittest.TestCase):
    def test_added_since_and_today(self) -> None:
        from core import adders
        st = _MemState()
        now = time.time()
        adders.record(st, ["a" * 40], 8, now=now - 3 * 86400)
        adders.record(st, ["b" * 40], 8, now=now)
        adders.record(st, ["c" * 40], 9, now=now)
        self.assertEqual(adders.added_since(st, 8, adders.start_of_today(now)), ["b" * 40])
        start = adders.start_of_today(now)
        self.assertLessEqual(start, now)
        self.assertLess(now - start, 86400 + 3600)

    def test_a_returning_torrent_is_kept(self) -> None:
        from core import adders
        st = _MemState()
        t0 = 1_000_000.0
        adders.record(st, ["a" * 40], 8, now=t0)
        later = t0 + adders.PRUNE_GRACE_SEC + 10
        self.assertEqual(adders.prune(st, [], now=later), 0)
        self.assertIn("gone_at", st.get(adders.STATE_KEY)["a" * 40])
        self.assertEqual(adders.prune(st, ["A" * 40], now=later + 60), 0)
        self.assertNotIn("gone_at", st.get(adders.STATE_KEY)["a" * 40], "back in the list: the mark is cleared")
        self.assertEqual(adders.prune(st, [], now=later + 120), 0)
        self.assertEqual(adders.prune(st, [], now=later + 120 + adders.GONE_GRACE_SEC + 1), 1)
        self.assertIsNone(adders.owner(st, "a" * 40))


class AddRequestsV231Tests(unittest.TestCase):
    def test_messages_order_close_and_expire(self) -> None:
        from core import add_requests as A
        st = _MemState()
        t0 = time.time()
        r1 = A.create(st, 8, "links", "One", links=["magnet:?xt=urn:btih:" + "1" * 40], now=t0 - 100)
        r2 = A.create(st, 9, "file", "Two", file_id="F", filename="two.torrent", now=t0 - 50)
        r3 = A.create(st, 8, "links", "Old", links=["x"], now=t0 - A.MAX_AGE_SEC - 5)
        assert r1 and r2 and r3
        A.set_messages(st, r1, {7: 501, 77: 502, 78: 0})
        self.assertEqual(A.admin_messages(A.get(st, r1) or {}), {7: 501, 77: 502}, "a failed send (0) is not kept")
        self.assertEqual([rid for rid, _v in A.pending(st)], [r1, r2], "oldest first, the expired one left out")
        self.assertEqual([rid for rid, _v in A.pending(st, 8)], [r1])
        self.assertIsNone(A.get(st, r3), "expired requests can no longer be approved")
        self.assertIsNone(A.close(st, r1, user_id=9), "only the person who asked may withdraw it")
        self.assertEqual(A.close(st, r1, user_id=8)["label"], "One")
        self.assertIsNone(A.close(st, r1))
        old = A.expire(st, now=t0)
        self.assertEqual([rid for rid, _v in old], [r3])
        self.assertEqual(A.expire(st, now=t0), [])
        self.assertEqual(A.admin_messages({"msgs": {"7": "x", "8": 3}}), {8: 3})
        self.assertEqual(A.admin_messages({"msgs": "bad"}), {})


# ---------------------------------------------------------------------------------------------------
# Plural forms and translation quality
# ---------------------------------------------------------------------------------------------------
class PluralTests(unittest.TestCase):
    def test_categories(self) -> None:
        from core.plural import category
        self.assertEqual([category("en", n) for n in (0, 1, 2)], ["other", "one", "other"])
        self.assertEqual([category("fr", n) for n in (0, 1, 2)], ["one", "one", "other"])
        self.assertEqual([category("ru", n) for n in (1, 2, 5, 11, 21, 22, 25, 112)],
                         ["one", "few", "many", "many", "one", "few", "many", "many"])
        self.assertEqual([category("pl", n) for n in (1, 2, 5, 21, 22)], ["one", "few", "many", "many", "few"])
        self.assertEqual([category("ar", n) for n in (0, 1, 2, 3, 11, 100, 102)],
                         ["zero", "one", "two", "few", "many", "other", "other"])
        self.assertEqual((category("tr", 1), category("ru", "x"), category("uk-UA", 3)), ("other", "other", "few"))

    def test_translator_picks_the_form(self) -> None:
        ru = translator("ru")
        one, few, many = (ru.t("added_magnet", count=n) for n in (1, 3, 5))
        self.assertEqual(len({one, few, many}), 3)
        self.assertIn("<b>21</b>", ru.t("added_magnet", count=21))
        self.assertEqual(ru.t("added_magnet", count=21).replace("21", "1"), one)
        en = translator("en")
        self.assertNotEqual(en.t("added_magnet", count=1), en.t("added_magnet", count=2))
        tr = translator("tr")
        self.assertEqual(tr.t("added_magnet", count=1).replace("1", "2"), tr.t("added_magnet", count=2), "no plural file: base text")
        self.assertNotIn("{count}", ru.t("added_magnet", count="x"))

    def test_plural_files_are_valid(self) -> None:
        from core.plural import CATEGORIES
        files = sorted((ROOT / "locales" / "plural").glob("*.json"))
        self.assertTrue(files)
        for path in files:
            lang = path.stem
            self.assertIn(lang, CATEGORIES, path.name)
            base = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
            data = json.loads(path.read_text(encoding="utf-8"))
            for key, forms in data.items():
                self.assertIn(key, base, f"{lang}: {key}")
                self.assertIn("{count}", base[key], f"{lang}: {key} has no count")
                self.assertTrue(set(forms) <= set(CATEGORIES[lang]), f"{lang}: {key} {sorted(forms)}")
                for cat, text in forms.items():
                    self.assertEqual(sorted(_PH_RE.findall(text)), sorted(_PH_RE.findall(base[key])), f"{lang}/{cat}: {key}")
                    self.assertEqual(sorted(_TAG_RE.findall(text)), sorted(_TAG_RE.findall(base[key])), f"{lang}/{cat}: {key}")


class LocaleMarkupTests(unittest.TestCase):
    def test_every_translation_keeps_the_markup_and_placeholders(self) -> None:
        en = json.loads((ROOT / "locales" / "en.json").read_text(encoding="utf-8"))
        problems: list[str] = []
        for path in sorted((ROOT / "locales").glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            for key, text in data.items():
                if key not in en:
                    continue
                if sorted(_TAG_RE.findall(text)) != sorted(_TAG_RE.findall(en[key])):
                    problems.append(f"{path.stem}:{key} tags")
                if sorted(set(_PH_RE.findall(text))) != sorted(set(_PH_RE.findall(en[key]))):
                    problems.append(f"{path.stem}:{key} placeholders")
        self.assertEqual(problems, [])

    def test_no_english_left_in_new_texts(self) -> None:
        en = json.loads((ROOT / "locales" / "en.json").read_text(encoding="utf-8"))
        keys = ["rq_list_empty", "me_requests_empty", "nt_panel_msg", "ix_cats_msg", "tf_prompt_reset_day",
                "deps_install_failed", "us_person_msg", "quota_gb_reached"]
        for path in sorted((ROOT / "locales").glob("*.json")):
            if path.stem == "en":
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            for key in keys:
                self.assertNotEqual(data[key], en[key], f"{path.stem}: {key}")


# ---------------------------------------------------------------------------------------------------
# Traffic plan period, push channel, deps, what's new
# ---------------------------------------------------------------------------------------------------
class TrafficPeriodTests(unittest.TestCase):
    def test_billing_period(self) -> None:
        from core.traffic import billing_period, clamp_reset_day
        self.assertEqual(billing_period(date(2026, 12, 20), 15), (date(2026, 12, 15), date(2027, 1, 14)))
        self.assertEqual(billing_period(date(2026, 12, 10), 15), (date(2026, 11, 15), date(2026, 12, 14)))
        self.assertEqual(billing_period(date(2027, 1, 5), 28), (date(2026, 12, 28), date(2027, 1, 27)))
        self.assertEqual(billing_period(date(2027, 3, 1), 1), (date(2027, 3, 1), date(2027, 3, 31)))
        self.assertEqual([clamp_reset_day(v) for v in (0, "15", 31, "x", None, -3)], [1, 15, 28, 1, 1, 1])

    def test_status_and_alerts_follow_the_plan_period(self) -> None:
        from core.traffic import TrafficMeter
        st = _MemState()
        m = TrafficMeter(st, None, enabled=True, cap_gb=10, reset_day=15)
        m._data["days"]["2026-12-14"] = [50 * GIB, 0, 0, 0]          # previous period
        m._data["days"]["2026-12-15"] = [4 * GIB, 1 * GIB, 0, 0]
        m._data["days"]["2026-12-20"] = [4 * GIB, 0, 0, 0]
        m._data["months"]["2026-12"] = [58 * GIB, 1 * GIB, 0, 0]
        status = m.cap_status(date(2026, 12, 20))
        self.assertEqual((status["used"], status["pct"], status["period"]), (9 * GIB, 90, "2026-12-15"))
        self.assertEqual(status["month"], "15.12–14.01.2027")
        self.assertEqual(m.take_cap_alert(date(2026, 12, 20)), 80)
        self.assertIsNone(m.take_cap_alert(date(2026, 12, 21)))
        m._data["days"]["2027-01-15"] = [9 * GIB, 0, 0, 0]
        self.assertEqual(m.take_cap_alert(date(2027, 1, 15)), 80, "a new plan period starts over")
        m.set_reset_day(1)
        self.assertEqual(m.cap_status(date(2026, 12, 20))["used"], 59 * GIB, "reset day 1: the calendar month")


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


class DepsV231Tests(unittest.TestCase):
    def test_modules_are_found_without_importing_them(self) -> None:
        from core import deps
        d = tmpdir()
        (d / "qb_boom_mod.py").write_text("raise SystemExit('imported')\n")
        sys.path.insert(0, str(d))
        self.addCleanup(sys.path.remove, str(d))
        self.assertTrue(deps._available("qb_boom_mod"))
        self.assertNotIn("qb_boom_mod", sys.modules)
        self.assertFalse(deps._available("qb_no_such_module"))
        self.assertFalse(deps._available("qb_no_pkg.sub"))
        self.assertEqual(deps.valid_package_names(["python3-xml", "bad;rm", "", "ca-bundle"]), ["python3-xml", "ca-bundle"])

    def test_install_opkg_packages(self) -> None:
        import subprocess

        from monitor import entware_ops as E
        calls: list[list[str]] = []
        results = iter([1, 0, 0])

        def run(cmd: list[str], **kw: Any) -> Any:
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, next(results), "", "Unknown package")
        with mock.patch.object(E, "_find_binary", return_value="/opt/bin/opkg"), mock.patch.object(E.subprocess, "run", run):
            self.assertEqual(E.install_opkg_packages(["python3-xml", "x; reboot"]), {"ok": True, "error": ""})
        self.assertEqual(calls, [["/opt/bin/opkg", "install", "python3-xml"], ["/opt/bin/opkg", "update"],
                                 ["/opt/bin/opkg", "install", "python3-xml"]], "no shell, bad names dropped, update once")
        self.assertFalse(E.install_opkg_packages(["$(x)"])["ok"])
        with mock.patch.object(E, "_find_binary", return_value=""):
            self.assertEqual(E.install_opkg_packages(["python3-xml"])["error"], "opkg binary not found")
        with mock.patch.object(E, "_find_binary", return_value="/opt/bin/opkg"), \
             mock.patch.object(E.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 255, "", "Collected errors")):
            self.assertEqual(E.install_opkg_packages(["python3-xml"]), {"ok": False, "error": "Collected errors"})


class WhatsNewV231Tests(unittest.TestCase):
    MD = ("# Changelog\n\n## [2.32.0] — 2027-02\n- Next one.\n- Two.\n- Three.\n- Four.\n- Five.\n\n"
          "## [2.31.0] — 2027-01\n### Added\n- Alpha.\n- Beta.\n\n## [2.31.0-beta.1]\n- Pre.\n\n## [2.30.0]\n- Old.\n")

    def test_every_skipped_version_is_listed(self) -> None:
        from core.release_check import changelog_highlights_since
        groups = changelog_highlights_since(self.MD, "2.30.0", "v2.32.0")
        self.assertEqual([v for v, _i in groups], ["2.32.0", "2.31.0", "2.31.0-beta.1"])
        self.assertEqual(groups[0][1], ["Next one.", "Two.", "Three.", "Four."], "at most 4 each when several")
        self.assertEqual(sum(len(i) for _v, i in groups), 7)
        self.assertEqual(changelog_highlights_since(self.MD, "2.31.0", "v2.32.0")[0][1][-1], "Five.", "one version: up to 8")
        self.assertEqual(changelog_highlights_since(self.MD, "2.32.0", "v2.32.0"), [])
        self.assertEqual(len(changelog_highlights_since(self.MD, "2.29.0", "v2.32.0", max_items=3)[0][1]), 3)

    def test_unreadable_changelog_is_not_asked_again_at_once(self) -> None:
        import handlers.router_parts.updates as U
        from tests.helpers import bare_router
        r = bare_router(lang="en")
        r._github_repo = "TheDarkRoot/qBot"
        r._app_version = "2.30.0"
        fetch = mock.Mock(return_value=[])
        clock = [1000.0]
        with mock.patch.object(U, "fetch_whats_new", fetch), mock.patch.object(U.time, "monotonic", lambda: clock[0]):
            self.assertEqual(r._whats_new_block("v2.31.0"), "")
            self.assertEqual(r._whats_new_block("v2.31.0"), "")
            self.assertEqual(fetch.call_count, 1)
            clock[0] += U.WHATS_NEW_RETRY_SEC + 1
            fetch.return_value = [("2.31.0", ["A"]), ("2.30.1", ["B"])]
            block = r._whats_new_block("v2.31.0")
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("<b>v2.31.0</b>\n• A\n<b>v2.30.1</b>\n• B", block)


class RoutingV231Tests(unittest.TestCase):
    def test_routes_commands_and_pin(self) -> None:
        from core.security import is_critical_callback
        from handlers import commands as C
        from handlers.routing import ROUTES
        self.assertFalse(ROUTES["me"].admin, "/me is for everyone the bot knows")
        for kind in ("rq", "nt", "ix", "us"):
            self.assertTrue(ROUTES[kind].admin, kind)
        by_name = {c.name: c for c in C.COMMANDS}
        self.assertFalse(by_name["me"].admin)
        self.assertTrue(by_name["requests"].admin)
        self.assertTrue(is_critical_callback(["qs", "pk"]), "installing packages needs the PIN")
        self.assertFalse(is_critical_callback(["qs", "rt"]))
        self.assertFalse(hasattr(C, "Access"), "unused alias removed")

    def test_router_file_stays_small(self) -> None:
        for rel, limit in (("handlers/router.py", 700), ("core/notifier.py", 800)):
            self.assertLess(len((ROOT / rel).read_text(encoding="utf-8").splitlines()), limit, rel)


# ---------------------------------------------------------------------------------------------------
# Router level (the crawl fixture with every service)
# ---------------------------------------------------------------------------------------------------
class RouterV231Tests(_RC.FullServicesCrawlTests):
    RC = _RC
    MAG = "magnet:?xt=urn:btih:"

    def setUp(self) -> None:
        super().setUp()
        from core import push
        self.addCleanup(push.CHANNEL.configure, {})

    def _message(self, text: str, uid: int | None = None, lang: str = "tr") -> dict[str, Any]:  # type: ignore[override]
        msg = super()._message(text, uid if uid is not None else self.RC.ADMIN)
        msg["message"]["from"]["language_code"] = lang
        return msg

    def _send(self, text: str, uid: int | None = None) -> None:
        self.r.handle_update(self._message(text, uid))

    def _press(self, data: str, uid: int | None = None, mid: int = 5) -> None:
        self.r.handle_update({"callback_query": {"id": "c", "from": {"id": uid if uid is not None else self.RC.ADMIN}, "data": data,
                                                 "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}}})

    def _texts(self, start: int = 0, chat: int | None = None) -> str:
        return "\n".join(m["text"] for m in self.tg.out[start:] if chat is None or m["chat_id"] == chat)

    def _data(self, start: int = 0) -> list[str]:
        return [d for d, _mid in self._buttons(start)]

    def _cfg(self) -> dict[str, Any]:
        return json.loads((self.d / "config.json").read_text())

    def _pid(self, start: int = 0) -> str:
        return next(d for d in reversed(self._data(start)) if d.startswith("pa:") and d.endswith(":ok")).split(":")[1]

    def t(self, key: str, **kw: Any) -> str:
        return self.r._tr.t(key, **kw)

    # ---- daily limits ----

    def test_every_link_counts_against_the_limit(self) -> None:
        from core import adders
        self.r._save_cfg({("telegram", "user_daily_limit"): 3})
        adders.count_add(self.r._state, 8, 2)
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}\n{self.MAG}{'2' * 40}", uid=8)
        self.assertIn(self.t("quota_left", limit=3, count=1), self._texts(before))
        self.assertFalse(any(d.startswith("pa:") for d in self._data(before)))
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}", uid=8)
        self.assertTrue(any(d.startswith("pa:") for d in self._data(before)), "one more fits")

    def test_limit_is_checked_again_when_adding(self) -> None:
        from core import adders
        self.r._save_cfg({("telegram", "user_daily_limit"): 1})
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}", uid=8)
        first = self._pid(before)
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'2' * 40}", uid=8)
        second = self._pid(before)
        self._press(f"pa:{first}:ok", uid=8)
        self.assertEqual(adders.added_today(self.r._state, 8), 1)
        self._press(f"pa:{second}:ok", uid=8)
        text, alert = self.tg.answers[-1]
        self.assertTrue(alert)
        self.assertEqual(text, re.sub(r"<[^>]+>", "", self.t("quota_reached", limit=1)))
        self.assertEqual(self.qbt.add_magnet.call_count, 1, "the second dialog adds nothing")
        self.assertIn(second, self.r._pending_adds, "the dialog stays open")

    def test_daily_gigabytes_and_personal_limits(self) -> None:
        from core import adders, user_prefs
        torrents = self.qbt.torrents

        def only(hashes: Any = None, **_k: Any) -> list[dict[str, Any]]:
            wanted = set(hashes or [])
            return [dict(t) for t in torrents if not wanted or t["hash"] in wanted]
        self.qbt.get_torrents = only  # type: ignore[method-assign]
        self.r._save_cfg({("telegram", "user_daily_gb"): 5})
        adders.record(self.r._state, [self.RC.H1], 8)              # 3 GiB today
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)), "")
        adders.record(self.r._state, [self.RC.H2], 8)              # 6 GiB today
        from core.formatters import format_size
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)),
                         self.t("quota_gb_reached", limit="5 GB", used=format_size(6 * GIB)))
        user_prefs.update(self.r._state, 8, daily_gb=0)          # this person: no GB limit
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)), "")
        user_prefs.update(self.r._state, 8, daily_limit=1)
        adders.count_add(self.r._state, 8, 1)
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)), self.t("quota_reached", limit=1))
        self.assertEqual(self.r._quota_problem(self.RC.ADMIN, self.r._auth.get_role(self.RC.ADMIN), 50), "", "admins: no limit")

    def test_assigned_category_is_locked_for_the_person(self) -> None:
        from core import user_prefs
        user_prefs.update(self.r._state, 8, category="linux")
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}", uid=8)
        pid = self._pid(before)
        item = self.r._pending_adds[pid]
        self.assertEqual((item["category"], item["category_locked"]), ("linux", True))
        self.assertIn("🔒", json.dumps(self.tg.out[-1]["markup"], ensure_ascii=False))
        self._press(f"pa:{pid}:cm", uid=8)
        self.assertEqual(self.tg.answers[-1], (self.t("preadd_category_locked"), True))
        self._press(f"pa:{pid}:cm")
        self.assertNotEqual(self.tg.answers[-1][0], self.t("preadd_category_locked"), "an admin may change it")
        user_prefs.update(self.r._state, 8, category="removed-in-qbt")
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'2' * 40}", uid=8)
        item = self.r._pending_adds[self._pid(before)]
        self.assertEqual((item["category"], item["category_locked"]), ("", False), "a deleted category is ignored")

    # ---- requests ----

    def _request(self, n: int = 1) -> str:
        from core import add_requests
        self.r._save_cfg({("telegram", "users_can_add"): False})
        self._send(f"{self.MAG}{n:040x}&dn=Wanted{n}", uid=8)
        rid = add_requests.pending(self.r._state, 8)[-1][0]
        entry = add_requests.get(self.r._state, rid) or {}
        msgs = add_requests.admin_messages(entry)
        self.assertIn(self.RC.ADMIN, msgs)
        add_requests.set_messages(self.r._state, rid, {**msgs, 77: 555})   # a second admin's copy
        return rid

    def test_approved_request_is_reported_after_adding(self) -> None:
        rid = self._request()
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        edits = [m for m in self.tg.out[before:] if m["chat_id"] == 77]
        self.assertEqual([m["message_id"] for m in edits], [555], "the other admin's copy is updated")
        self.assertIn("Wanted1", edits[0]["text"])
        self.assertEqual(self._texts(before, chat=8), "", "nothing for the user yet")
        pid = self._pid(before)
        before = len(self.tg.out)
        self._press(f"pa:{pid}:ok")
        self.assertEqual(self._texts(before, chat=8), self.t("rq_approved_user", label="Wanted1"))

    def test_failed_and_cancelled_approvals(self) -> None:
        rid = self._request(1)
        self.qbt.add_magnet = mock.Mock(return_value=False)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        self._press(f"pa:{self._pid(before)}:ok")
        self.assertIn(self.t("rq_failed_user", label="Wanted1"), self._texts(before, chat=8))
        rid = self._request(2)
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        self._press(f"pa:{self._pid(before)}:no")
        self.assertIn(self.t("rq_rejected_user", label="Wanted2"), self._texts(before, chat=8))

    def test_requests_list(self) -> None:
        rid = self._request(1)
        self._request(2)
        before = len(self.tg.out)
        self._send("/requests")
        self.assertIn("Wanted1", self._texts(before))
        self.assertIn(f"rq:ok:{rid}:l", self._data(before))
        self.assertIn("rq:ls", self._data(before))
        before = len(self.tg.out)
        self._press(f"rq:no:{rid}:l")
        self.assertIn(self.t("rq_rejected_user", label="Wanted1"), self._texts(before, chat=8))
        listed = self._texts(before, chat=100)
        self.assertNotIn("Wanted1", listed)
        self.assertIn("Wanted2", listed, "the list is drawn again")
        self._press(f"rq:no:{rid}:l")
        self.assertEqual(self.tg.answers[-1], (self.t("rq_gone"), True))
        before = len(self.tg.out)
        self._press("us:m")
        self.assertIn("rq:ls", self._data(before), "Settings → Users links to the waiting requests")

    def test_me_page_and_withdrawing_a_request(self) -> None:
        from core import add_requests, user_prefs
        rid = self._request()
        before = len(self.tg.out)
        self._send("/me", uid=8)
        self.assertIn(self.t("me_title"), self._texts(before))
        self.assertIn(self.t("me_role", role=self.t("me_role_user")), self._texts(before))
        self.assertEqual({"me:nd", "ln:open", "me:rq"} - set(self._data(before)), set())
        self._press("me:nd", uid=8)
        self.assertFalse(user_prefs.notify_done(self.r._state, 8))
        before = len(self.tg.out)
        self._press("me:rq", uid=8)
        self.assertIn(f"me:cx:{rid}", self._data(before))
        before = len(self.tg.out)
        self._press(f"me:cx:{rid}", uid=8)
        self.assertEqual(self.tg.answers[-1][0], self.t("me_request_cancelled"))
        self.assertIsNone(add_requests.get(self.r._state, rid))
        self.assertTrue(any(m["chat_id"] == 77 and m["message_id"] == 555 for m in self.tg.out[before:]))
        self._press(f"me:cx:{rid}", uid=8)
        self.assertEqual(self.tg.answers[-1][0], self.t("rq_gone"))
        before = len(self.tg.out)
        self._send("/me", uid=9)
        self.assertIn(self.t("me_role", role=self.t("me_role_operator")), self._texts(before))
        before = len(self.tg.out)
        self._send("/me")
        self.assertNotIn(self.t("me_today_count", done=0, limit="∞"), self._texts(before), "admins have no limits")

    def test_old_requests_expire(self) -> None:
        from core import add_requests
        old = add_requests.create(self.r._state, 8, "links", "Stale", links=["x"], now=time.time() - add_requests.MAX_AGE_SEC - 60)
        assert old
        add_requests.set_messages(self.r._state, old, {self.RC.ADMIN: 900})
        before = len(self.tg.out)
        self.assertEqual(self.r.expire_requests(), 1)
        self.assertIn(self.t("rq_expired_user", label="Stale"), self._texts(before, chat=8))
        self.assertTrue(any(m["message_id"] == 900 for m in self.tg.out[before:]))
        self.assertEqual(self.r.expire_requests(), 0)
        self.assertTrue(any(job[0] == self.r.expire_requests for job in self.auto._periodic), "run hourly by the automation loop")

    def test_finish_notice_can_be_turned_off(self) -> None:
        from core import adders, user_prefs
        notifier = self.r._notifier
        adders.record(self.r._state, [self.RC.H2], 8)
        user_prefs.update(self.r._state, 8, notify_done=False)
        before = len(self.tg.out)
        notifier._notify_adder({"hash": self.RC.H2, "name": "Debian", "size": 1})
        self.assertEqual(self._texts(before, chat=8), "")
        adders.record(self.r._state, [self.RC.H3], 8)
        user_prefs.update(self.r._state, 8, notify_done=True)
        notifier._notify_adder({"hash": self.RC.H3, "name": "Fedora", "size": 1})
        self.assertIn("Fedora", self._texts(before, chat=8))

    # ---- Settings → Users → person ----

    def test_person_page(self) -> None:
        from core import user_prefs
        before = len(self.tg.out)
        self._press("us:m")
        self.assertIn("us:u:8", self._data(before))
        self._press("us:u:8")
        self.assertIn("us:ul:8", self._data(before))
        self._press("us:ul:8")
        self.assertEqual(user_prefs.get(self.r._state, 8).get("daily_limit"), 0)
        self._press("us:ul:8")
        self.assertEqual(user_prefs.get(self.r._state, 8).get("daily_limit"), 3)
        self._press("us:ug:8")
        self.assertEqual(user_prefs.get(self.r._state, 8).get("daily_gb"), 0)
        before = len(self.tg.out)
        self._press("us:uc:8")
        self.assertIn("us:us:8:-1", self._data(before))
        self._press("us:us:8:1")
        self.assertEqual(user_prefs.category(self.r._state, 8), sorted(self.qbt.get_categories())[1])
        self._press("us:us:8:-1")
        self.assertEqual(user_prefs.category(self.r._state, 8), "")
        before = len(self.tg.out)
        self._press("us:u:4242")
        self.assertIn("us:add", self._data(before), "not a user: back to the list")
        self.assertNotIn("4242", json.dumps(self.r._state.get(user_prefs.STATE_KEY) or {}))
        self._press("us:qg")
        self.assertEqual(self._cfg()["telegram"]["user_daily_gb"], 5)

    # ---- panels: indexer categories, traffic, push, packages ----

    def test_indexer_categories(self) -> None:
        before = len(self.tg.out)
        self._press("ix:cg")
        self.assertEqual(sum(1 for d in self._data(before) if d.startswith("ix:ct:")), 8)
        self._press("ix:ct:2000")
        self._press("ix:ct:5000")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [2000, 5000])
        self._press("ix:ct:2000")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [5000])
        self._press("ix:ct:0")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [])
        self._press("ix:ct:1234")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [])

    def test_traffic_reset_day_and_turtle_switch(self) -> None:
        self._press("tf:rd")
        self._send("31")
        self.assertIn(self.t("tf_reset_day_invalid"), self._texts())
        self._send("15")
        self.assertEqual(self._cfg()["traffic"]["cap_reset_day"], 15)
        self.assertEqual(self.auto.traffic.reset_day, 15, "applied live")
        self._press("tf:ct")
        self.assertEqual(self._cfg()["traffic"]["cap_action"], "turtle")
        self.assertEqual(self.auto._cap_action, "turtle")
        self.r._save_cfg({("traffic", "monthly_cap_gb"): 10})
        before = len(self.tg.out)
        self._press("tf:m")
        period = self.auto.traffic.cap_status()["month"]
        self.assertIn(self.t("tf_cap_period", period=period), self._texts(before))

    def test_turtle_mode_at_the_limit_and_off_in_the_next_period(self) -> None:
        mode = [False]
        self.qbt.get_speed_limits_mode = lambda: mode[0]  # type: ignore[method-assign]

        def toggle() -> None:
            mode[0] = not mode[0]
        self.qbt.toggle_speed_limits_mode = toggle  # type: ignore[attr-defined]
        self.auto.traffic.set_cap(1)
        self.auto.set_cap_action("turtle")
        self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [2 * GIB, 0, 0, 0]
        before = len(self.tg.out)
        self.auto._check_traffic_cap_once()
        self.assertTrue(mode[0])
        self.assertIn(self.t("tf_cap_turtle_on"), self._texts(before))
        next_period = dict(self.auto.traffic.cap_status(), period="next", pct=0)
        before = len(self.tg.out)
        with mock.patch.object(self.auto.traffic, "cap_status", return_value=next_period):
            self.auto._check_traffic_cap_once()
        self.assertFalse(mode[0])
        self.assertIn(self.t("tf_cap_turtle_off"), self._texts(before))

    def test_turtle_already_on_by_hand_is_left_alone(self) -> None:
        self.qbt.get_speed_limits_mode = lambda: True  # type: ignore[method-assign]
        self.auto.traffic.set_cap(1)
        self.auto.set_cap_action("turtle")
        self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [2 * GIB, 0, 0, 0]
        before = len(self.tg.out)
        self.auto._check_traffic_cap_once()
        self.assertNotIn("toggle_speed_limits_mode", self.qbt.calls)
        self.assertNotIn(self.t("tf_cap_turtle_on"), self._texts(before))
        self.assertIsNone(self.r._state.get("traffic_cap_turtle"), "not switched on by qBot: not switched off either")

    def test_periodic_jobs(self) -> None:
        ran: list[str] = []

        def bad() -> None:
            raise RuntimeError("boom")
        self.auto._periodic = []
        self.auto.add_periodic(bad, 60, first_after=0)
        self.auto.add_periodic(lambda: ran.append("ok"), 60, first_after=0)
        with self.assertLogs("qbot", level="ERROR"):
            self.auto._run_periodic()
        self.assertEqual(ran, ["ok"], "one failing job does not stop the others")
        self.auto._run_periodic()
        self.assertEqual(ran, ["ok"], "not due again yet")

    def test_push_panel(self) -> None:
        from core import push
        before = len(self.tg.out)
        self._press("cf:c:ntf")
        self.assertIn("nt:m", self._data(before))
        self._press("nt:m")
        self._press("nt:kd")
        self.assertEqual(self._cfg()["push"]["kind"], "ntfy")
        self._press("nt:url")
        self._send("ntfy.sh/no-scheme")
        self.assertIn(self.t("md_bad_url"), self._texts())
        self._press("nt:url")
        self._send("https://ntfy.sh/qbot-secret-topic-123/")
        self.assertEqual(self._cfg()["push"]["url"], "https://ntfy.sh/qbot-secret-topic-123")
        self.assertTrue(push.CHANNEL.ready, "applied live")
        self.assertIn("https://ntfy.sh/qbot-secret-topic-123", self.r._secrets)
        self.assertNotIn("qbot-secret-topic", self._texts())
        with mock.patch.object(push.CHANNEL, "send_now", return_value=(True, "")) as send:
            before = len(self.tg.out)
            self._press("nt:ts")
        send.assert_called_once()
        self.assertIn(self.t("nt_test_ok"), self._texts(before))
        self._press("nt:oc")
        self.assertFalse(self._cfg()["push"]["only_critical"])
        self._press("nt:kd")
        self.assertEqual(self._cfg()["push"]["kind"], "gotify")
        self.assertFalse(push.CHANNEL.ready, "Gotify needs a token")
        self._press("nt:tok")
        self._send("bad token")
        self.assertIn(self.t("md_bad_token"), self._texts())
        self._press("nt:tok")
        self._send("AbCdEf123")
        self.assertTrue(push.CHANNEL.ready)
        self._press("nt:cl")
        self.assertEqual((self._cfg()["push"]["url"], self._cfg()["push"]["token"]), ("", ""))
        self.assertFalse(push.CHANNEL.ready)

    def test_alerts_are_mirrored(self) -> None:
        from core import push
        push.CHANNEL.configure({"kind": "ntfy", "url": "https://ntfy.sh/t", "only_critical": True})
        sent: list[tuple[str, bool]] = []
        with mock.patch.object(push.threading, "Thread", _SyncThread), \
             mock.patch.object(push.CHANNEL, "send_now", lambda text, critical=True, timeout=10: sent.append((text, critical)) or (True, "")):
            self.auto.traffic.set_cap(1)
            self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [2 * GIB, 0, 0, 0]
            self.auto._check_traffic_cap_once()
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0][1])

    def test_missing_packages_can_be_installed(self) -> None:
        import handlers.features.startup as S
        self.r.notify_missing_packages([self.RC.ADMIN], ["python3-xml"])
        self.assertIn("qs:pk", self._data())
        with mock.patch.object(S.deps, "missing_packages", return_value=[]):
            self._press("qs:pk")
        self.assertEqual(self.tg.answers[-1], (self.t("deps_all_present"), True))
        install = mock.Mock(return_value={"ok": True, "error": ""})
        with mock.patch.object(S.deps, "missing_packages", side_effect=[["python3-xml"], []]), \
             mock.patch.object(S, "install_opkg_packages", install):
            before = len(self.tg.out)
            self._press("qs:pk")
        install.assert_called_once_with(["python3-xml"])
        self.assertIn(self.t("deps_installed", packages="python3-xml"), self._texts(before))
        self.assertIn("qs:pk", (self.d / "audit.log").read_text())
        with mock.patch.object(S.deps, "missing_packages", side_effect=[["python3-xml"], ["python3-xml"]]), \
             mock.patch.object(S, "install_opkg_packages", return_value={"ok": False, "error": "no space"}):
            before = len(self.tg.out)
            self._press("qs:pk")
        self.assertIn(self.t("deps_install_failed", error="no space"), self._texts(before))

    # ---- add dialog: file selection, magnet metadata ----

    def test_torrent_file_with_a_partial_selection(self) -> None:
        doc = {"message": {"message_id": 2, "from": {"id": self.RC.ADMIN, "language_code": "tr"}, "chat": {"id": 100, "type": "private"},
                           "document": {"file_id": "F", "file_name": "arch.torrent", "file_size": 200}}}
        before = len(self.tg.out)
        self.r.handle_update(doc)
        pid = self._pid(before)
        item = self.r._pending_adds[pid]
        self.assertEqual(item["selected"], {0, 1})
        self._press(f"pa:{pid}:fm:0")
        self._press(f"pa:{pid}:fj:0")
        self.assertEqual(item["selected"], {0}, "the sample is dropped")
        self._press(f"pa:{pid}:fj:0")
        self.assertEqual(self.tg.answers[-1][0], self.t("preadd_nojunk_none"))
        self._press(f"pa:{pid}:fv:0")
        self.assertEqual(item["selected"], {1}, "only videos")
        self._press(f"pa:{pid}:fa:1:0")
        self.assertEqual(item["selected"], {0, 1})
        self._press(f"pa:{pid}:ft:0:1")
        self.assertEqual(item["selected"], {0})
        self._press(f"pa:{pid}:dr:0")
        self._press(f"pa:{pid}:dt:0:0")
        self.assertEqual(item["selected"], {0, 1}, "the folder is switched on")
        self._press(f"pa:{pid}:dt:0:0")
        self._press(f"pa:{pid}:da:0:0")
        self._press(f"pa:{pid}:ok")
        self.assertEqual(self.tg.answers[-1], (self.t("preadd_select_one"), True))
        self._press(f"pa:{pid}:da:1:0")
        self._press(f"pa:{pid}:ft:0:1")
        self._press(f"pa:{pid}:bk")
        full = "f" * 40
        self.qbt.add_torrent_file = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        self.qbt.set_file_priority = mock.Mock()  # type: ignore[attr-defined]
        self.r._wait_for_torrent_files = lambda h, timeout_sec=0: (full, [{"index": 0, "name": "Arch ISO/arch.iso"},
                                                                          {"index": 1, "name": "Arch ISO/sample/s.mkv"}])
        before = len(self.tg.out)
        self._press(f"pa:{pid}:ok")
        self.assertTrue(self.qbt.add_torrent_file.call_args.kwargs["paused"], "started only after the selection")
        self.assertEqual(self.qbt.set_file_priority.call_args_list, [mock.call(full, [1], 0), mock.call(full, [0], 1)])
        self.assertIn("resume_torrents", self.qbt.calls)
        self.assertIn(self.t("preadd_added_selective", selected=1, total=2), self._texts(before))

    def test_magnet_metadata_is_fetched_for_the_file_list(self) -> None:
        h = "a" * 40
        files = [{"index": 0, "name": "Show/e01.mkv", "size": 5}, {"index": 1, "name": "Show/Extras/info.nfo", "size": 1}]
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        self.r._wait_for_torrent_files = lambda info_hash, timeout_sec=0: (h, files)
        before = len(self.tg.out)
        self._send(f"{self.MAG}{h}&dn=Show")
        pid = self._pid(before)
        self._press(f"pa:{pid}:mg")
        item = self.r._pending_adds[pid]
        self.assertEqual((item["already_added_hash"], item["folders"], item["fetching"]), (h, ["Extras"], False))
        self.assertIn("pause_torrents", self.qbt.calls)
        self._press(f"pa:{pid}:fj:0")
        self.qbt.get_torrent_files = lambda _h: files  # type: ignore[method-assign]
        self.qbt.set_file_priority = mock.Mock()  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._press(f"pa:{pid}:ok")
        self.assertEqual(self.qbt.set_file_priority.call_args_list, [mock.call(h, [1], 0), mock.call(h, [0], 1)])
        self.assertIn(self.t("preadd_added_selective", selected=1, total=2), self._texts(before))

    def test_magnet_metadata_timeout_and_failure(self) -> None:
        self.r._wait_for_torrent_files = lambda info_hash, timeout_sec=0: ("", [])
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'b' * 40}")
        pid = self._pid(before)
        self._press(f"pa:{pid}:mg")
        self.assertIn(self.t("preadd_meta_timeout"), self._texts(before))
        self.assertNotIn(pid, self.r._pending_adds)
        self.qbt.add_magnet = mock.Mock(return_value=False)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'c' * 40}")
        pid = self._pid(before)
        self._press(f"pa:{pid}:mg")
        self.assertIn(self.t("add_failed"), self._texts(before))
        self.assertNotIn(pid, self.r._pending_adds)

    def test_waiting_for_the_files_of_a_torrent(self) -> None:
        h, files = self.r._wait_for_torrent_files(self.RC.H1, timeout_sec=1)
        self.assertEqual(h, self.RC.H1)
        self.assertTrue(files)
        h, _files = self.r._wait_for_torrent_files(self.RC.H2[:12], timeout_sec=1)
        self.assertEqual(h, self.RC.H2, "a short hash is looked up in the list")
        self.assertEqual(self.r._wait_for_torrent_files("0" * 40, timeout_sec=0), ("", []))

    # ---- watchdog (core/notifier_parts/watchdog.py) ----

    def test_watchdog_down_and_back(self) -> None:
        from core import push
        n = self.r._notifier
        n._wd_threshold = 2
        n._wd_restart_cmd = "/opt/etc/init.d/S89qbittorrent restart"
        mirror = mock.Mock()
        with mock.patch.object(push.CHANNEL, "mirror", mirror):
            before = len(self.tg.out)
            n._handle_poll_error(ConnectionError("refused"))
            self.assertEqual(self._texts(before), "", "one failure is not enough")
            n._handle_poll_error(ConnectionError("refused"))
            self.assertIn("refused", self._texts(before))
            self.assertIn("wd:rs", self._data(before))
            count = len(self.tg.out)
            n._handle_poll_error(ConnectionError("refused"))
            self.assertEqual(len(self.tg.out), count, "not again within the cool-down")
            n._handle_poll_success()
            self.assertIn(self.t("watchdog_recovered"), self._texts(count))
            n._handle_poll_success()
        self.assertEqual([c.args[1] for c in mirror.call_args_list], [True, True], "both copied to the second channel")
        n._wd_enabled = False
        before = len(self.tg.out)
        for _ in range(3):
            n._handle_poll_error(ConnectionError("x"))
        self.assertEqual(len(self.tg.out), before, "switched off: silent")

    # ---- dashboard ----

    def test_dashboard_counts_only_own_torrents_and_compares_versions(self) -> None:
        from core import adders
        adders.record(self.r._state, [self.RC.H2], 8)
        self.r._save_cfg({("telegram", "users_see_own_only"): True})
        with mock.patch.object(type(self.r), "_viewer_uid", lambda _self: 8):
            _lines, own = self.r._dash_qbt_section(False)
        with mock.patch.object(type(self.r), "_viewer_uid", lambda _self: self.RC.ADMIN):
            _lines, every = self.r._dash_qbt_section(True)
        self.assertEqual([t["hash"] for t in own], [self.RC.H2])
        self.assertEqual(len(every), 3)
        from core.release_check import version_key
        self.assertGreater(version_key("v2.31.0"), version_key("2.31.0-beta.2"))
        self.assertGreater(version_key("2.31.0-rc.1"), version_key("2.31.0-beta.9"))
        self.assertGreater(version_key("2.31.10"), version_key("2.31.9"))


for _name in [n for n in dir(_RC.FullServicesCrawlTests) if n.startswith("test_")]:
    if _name not in RouterV231Tests.__dict__:
        setattr(RouterV231Tests, _name, None)


if __name__ == "__main__":
    unittest.main()
