"""v2.26.0: command registry, personal language, localized formats, Telegram resilience,
.torrent parser robustness, installer language and text checks."""

from __future__ import annotations

import json
import random
import re
import threading
import unittest
from unittest import mock

import core.bencode as B
import core.formatters as F
from core.i18n import SUPPORTED_LANGUAGES
from core.localize import per_recipient_language, recipients
from handlers import commands as C
from tests.helpers import LOCALES, ROOT, FakeTG, bencode, telegram_html_errors, translator, utf16_len

LANGS = [code for code, _f, _n in SUPPORTED_LANGUAGES]


class CommandRegistryTests(unittest.TestCase):
    def test_every_command_has_handler_and_description(self):
        import handlers.router as R
        en = json.loads((LOCALES / "en.json").read_text(encoding="utf-8"))
        for c in C.COMMANDS:
            self.assertTrue(callable(getattr(R.BotRouter, c.handler, None)), c.name)
            self.assertIn(c.desc_key, en, c.name)
            self.assertIn(c.group, C.GROUPS)
            self.assertRegex(c.name, r"^[a-z0-9_]{1,32}$")
            if c.usage_key:
                self.assertIn(c.usage_key, en)

    def test_resolve_names_aliases_and_bot_suffix(self):
        self.assertEqual(C.resolve("/list").name, "list")
        self.assertEqual(C.resolve("/ALL@my_qbot").name, "list")
        self.assertEqual(C.resolve("/kesinti").name, "outages")
        self.assertIsNone(C.resolve("/nope"))

    def test_help_shows_only_what_the_person_can_use(self):
        tr = translator("en")
        admin = C.build_help(tr, True, "9.9.9")
        user = C.build_help(tr, False, "9.9.9")
        self.assertIn("qBot v9.9.9", admin)
        for c in C.COMMANDS:
            self.assertIn(f"/{c.name}", admin)
            if c.admin:
                self.assertNotRegex(user, rf"(^|\n)/{c.name}\b")
            else:
                self.assertIn(f"/{c.name}", user)
        self.assertNotIn("v2.4", admin)

    def test_help_and_menu_valid_in_every_language(self):
        for lang in LANGS:
            tr = translator(lang)
            for is_admin in (True, False):
                text = C.build_help(tr, is_admin, "2.26.0")
                self.assertEqual(telegram_html_errors(text), [], lang)
                self.assertLess(utf16_len(text), 4096, lang)
                menu = C.menu_payload(tr, is_admin)
                self.assertLessEqual(len(menu), 100)
                for item in menu:
                    self.assertTrue(1 <= len(item["description"]) <= 256, (lang, item))
                    self.assertNotIn("cmd_", item["description"], lang)

    def test_menu_plan_scopes(self):
        tr = translator("tr")
        tr.load_user_languages({"7": "de", "8": "fr", "9": "es"})
        plan = C.plan_menu_registration(tr, LANGS, [7], {7: "de", 8: "fr", 9: "es"})
        scopes = [opts for opts, _cmds in plan]
        self.assertEqual(scopes[0], {})
        self.assertEqual(sum(1 for s in scopes if "language_code" in s), 13)
        admin = next(cmds for opts, cmds in plan if opts.get("scope", {}).get("chat_id") == 7)
        user = next(cmds for opts, cmds in plan if opts.get("scope", {}).get("chat_id") == 8)
        self.assertIn("settings", {c["command"] for c in admin})
        self.assertNotIn("settings", {c["command"] for c in user})
        de = json.loads((LOCALES / "de.json").read_text(encoding="utf-8"))
        self.assertEqual(next(c["description"] for c in admin if c["command"] == "menu"), de["cmd_menu"])
        self.assertEqual(C.plan_signature(plan), C.plan_signature(plan))

    def test_apply_plan_continues_after_failure(self):
        calls = []

        class TG:
            def set_my_commands(self, commands, scope=None, language_code=None):
                calls.append(language_code)
                if language_code == "de":
                    raise RuntimeError("boom")

        plan = [({}, []), ({"language_code": "de"}, []), ({"language_code": "fr"}, [])]
        self.assertEqual(C.apply_menu_plan(TG(), plan), 2)
        self.assertEqual(calls, [None, "de", "fr"])

    def test_readme_command_list_matches_registry(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        block = readme.split("# Commands", 1)[1].split("```", 2)[1]
        names = set(re.findall(r"^/([a-z0-9_]+)", block, re.M))
        self.assertEqual(names, {c.name for c in C.COMMANDS})
        for alias in re.findall(r"\[/([a-z0-9_]+)\]", block):
            self.assertIsNotNone(C.resolve("/" + alias), alias)


class UserLanguageTests(unittest.TestCase):
    def test_thread_local_and_per_user(self):
        tr = translator("tr")
        tr.set_user_language(5, "de")
        self.assertEqual(tr.user_language(5), "de")
        self.assertEqual(tr.user_language(6), "tr")
        self.assertEqual(tr.user_language(6, "fr"), "fr")
        self.assertEqual(tr.user_language(6, "xx"), "tr")
        seen = {}

        def worker():
            seen["other"] = tr.t("btn_back")

        with tr.for_user(5):
            self.assertEqual(tr.t("btn_back"), "Zurück")
            th = threading.Thread(target=worker)
            th.start()
            th.join()
        self.assertEqual(seen["other"], "Geri")  # baska is parcacigi etkilenmez
        self.assertEqual(tr.t("btn_back"), "Geri")
        self.assertEqual(tr.export_user_languages(), {"5": "de"})
        tr.load_user_languages({"5": "xx", "bad": "de", "7": "ru"})
        self.assertEqual(tr.export_user_languages(), {"7": "ru"})

    def test_broadcast_goes_out_once_per_language_group(self):
        class Svc:
            def __init__(self) -> None:
                self._tr = translator("tr")
                self._chat_ids = [1, 2, 3]
                self.sent = []
                self.runs = 0

            @per_recipient_language
            def notify(self):
                self.runs += 1
                for cid in recipients(self):
                    self.sent.append((cid, self._tr.t("btn_back")))

        s = Svc()
        s._tr.set_user_language(2, "en")
        s.notify()
        self.assertEqual(sorted(s.sent), [(1, "Geri"), (2, "Back"), (3, "Geri")])
        self.assertEqual(s.runs, 2)  # two language groups: tr (1, 3) and en (2)

    def test_language_choice_is_personal_for_users(self):
        from tests.test_router_crawl import RouterCrawlTests

        t = RouterCrawlTests()
        t.setUp()
        try:
            r = t.r
            cb = {"id": "c", "from": {"id": 8}, "data": "ln:set:de",
                  "message": {"message_id": 5, "chat": {"id": 8, "type": "private"}}}
            r.handle_update({"callback_query": cb})
            self.assertEqual(r._tr.user_language(8), "de")
            self.assertEqual(r._tr.default_language, "tr")  # a user's choice does not change the default
            self.assertEqual(t.state.get("user_languages"), {"8": "de"})
            r.handle_update(t._message("/help", uid=8))
            self.assertIn("Befehle", t.tg.out[-1]["text"])
            r.handle_update(t._message("/help", uid=7))
            self.assertIn("Komutlar", t.tg.out[-1]["text"])
            cb = {"id": "c", "from": {"id": 7}, "data": "ln:set:en",
                  "message": {"message_id": 5, "chat": {"id": 100, "type": "private"}}}
            r.handle_update({"callback_query": cb})
            self.assertEqual(r._tr.default_language, "en")  # an admin's choice becomes the default
            self.assertEqual(t.state.get("language"), "en")
        finally:
            t.tearDown()

    def test_unknown_user_language_from_telegram(self):
        from tests.test_router_crawl import RouterCrawlTests

        t = RouterCrawlTests()
        t.setUp()
        try:
            msg = t._message("/help", uid=8)
            msg["message"]["from"]["language_code"] = "fr"
            t.r.handle_update(msg)
            self.assertIn("Commandes", t.tg.out[-1]["text"])
        finally:
            t.tearDown()


class FormatterLocaleTests(unittest.TestCase):
    def tearDown(self):
        F.set_translator(None)

    def test_numbers_units_and_states_follow_language(self):
        tr = translator("tr")
        F.set_translator(tr)
        self.assertEqual(F.format_size(1536), "1,50 KB")
        self.assertEqual(F.format_speed(2048), "2,00 KB/sn")
        self.assertEqual(F.fmt_pct_sign(42.5), "%42,5")
        self.assertEqual(F.format_eta(93784), "1 g 2 sa")
        self.assertEqual(F.format_state("downloading"), "⬇️ İndiriliyor")
        self.assertEqual(F.format_state("stoppedDL"), "⏸ Duraklatıldı")
        self.assertEqual(F.format_tracker_status(2), "🟢 Çalışıyor")
        self.assertEqual(F.fmt_hours(5123), "5.123 sa")
        with tr.using("en"):
            self.assertEqual(F.format_size(1536), "1.50 KB")
            self.assertEqual(F.fmt_pct_sign(42.5), "42.5%")
            self.assertEqual(F.format_eta(3725), "1h 2m")
            self.assertEqual(F.format_state("uploading"), "⬆️ Seeding")
        with tr.using("fr"):
            self.assertEqual(F.fmt_pct_sign(5), "5,0 %")

    def test_defaults_without_translator(self):
        F.set_translator(None)
        self.assertEqual(F.format_size(0), "0 B")
        self.assertEqual(F.format_duration(65), "1m 5s")
        self.assertEqual(F.format_duration(0), "—")
        self.assertEqual(F.format_hours_total(180300), "50h 5m (2d 2h)")
        self.assertEqual(F.format_state("weird<x>"), "ℹ️ Unknown (weird&lt;x&gt;)")
        self.assertEqual(F.format_tracker_status("x"), "ℹ️ Unknown")

    def test_every_state_and_unit_key_exists_everywhere(self):
        keys = {k for _i, k, _d in F._STATES.values()} | {k for _i, k, _d in F._TRACKER_STATUS.values()}
        keys |= {"state_unknown", "num_decimal", "pct_fmt", "speed_suffix", "dur_d", "dur_h", "dur_m", "dur_s"}
        for lang in LANGS:
            data = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
            self.assertEqual(keys - set(data), set(), lang)
            for k in ("dur_d", "dur_h", "dur_m", "dur_s", "pct_fmt"):
                self.assertIn("{n}", data[k], (lang, k))
            self.assertIn(data["num_decimal"], (".", ","))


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


class BencodeFuzzTests(unittest.TestCase):
    VALID = bencode({"announce": "udp://t.example:80", "creation date": 1700000000,
                     "info": {"files": [{"length": 5, "path": ["a.iso"]}, {"length": 7, "path": ["sub", "b.mkv"]}],
                              "name": "test", "piece length": 16384, "pieces": b"x" * 20}})

    def test_valid_sample(self):
        res = B.parse_torrent_bytes(self.VALID)
        self.assertEqual(res["total_size"], 12)
        self.assertEqual(res["folders"], ["sub"])

    def test_random_corruption_only_raises_bencode_error(self):
        rng = random.Random(2610)
        for _ in range(3000):
            data = bytearray(self.VALID)
            for _m in range(rng.randint(1, 6)):
                op = rng.random()
                pos = rng.randrange(len(data))
                if op < 0.4:
                    data[pos] = rng.randrange(256)
                elif op < 0.7:
                    del data[pos:pos + rng.randint(1, 8)]
                else:
                    data[pos:pos] = bytes(rng.choice(b"ldie0123456789:-") for _ in range(rng.randint(1, 8)))
                if not data:
                    break
            try:
                B.parse_torrent_bytes(bytes(data))
            except B.BencodeError:
                pass

    def test_hostile_inputs(self):
        for bad in (b"l" * 50000 + b"e" * 50000, b"d4:infod6:lengthi-5e4:name1:xee", b"", b"i" + b"9" * 5000 + b"e",
                    b"99999999999:abc", b"d4:infoli1eee"):
            with self.assertRaises(B.BencodeError):
                B.parse_torrent_bytes(bad)


class SetupLanguageTests(unittest.TestCase):
    def test_detect_console_language(self):
        import setup
        self.assertEqual(setup.detect_console_language({"QBOT_LANG": "tr"}), "tr")
        self.assertEqual(setup.detect_console_language({"QBOT_LANG": "EN", "LANG": "tr_TR.UTF-8"}), "en")
        self.assertEqual(setup.detect_console_language({"LANG": "tr_TR.UTF-8"}), "tr")
        self.assertEqual(setup.detect_console_language({"LANG": "C.UTF-8"}), "")
        self.assertEqual(setup.detect_console_language({}), "")

    def test_messages_exist_in_both_languages(self):
        import setup
        for key, (en, tr) in setup._MSG.items():
            self.assertTrue(en and tr, key)
            self.assertEqual(set(re.findall(r"\{(\w+)\}", en)), set(re.findall(r"\{(\w+)\}", tr)), key)
        setup._UI["lang"] = "tr"
        self.assertIn("Yönetici", setup._m("s2"))
        setup._UI["lang"] = "en"
        self.assertIn("Administrator", setup._m("s2"))

    def test_setup_version_comes_from_main(self):
        import main
        import setup
        self.assertEqual(setup.VERSION, main.APP_VERSION)


class LocaleTextTests(unittest.TestCase):
    def test_markup_strings_are_valid_telegram_html(self):
        """Every text with tags (message template) follows Telegram's HTML rules."""
        for lang in LANGS:
            data = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
            for key, val in data.items():
                if "<" not in val:
                    continue
                sample = re.sub(r"\{\w+(?::[^}]*)?\}", "1", val)
                self.assertEqual(telegram_html_errors(sample), [], f"{lang}:{key}")

    def test_no_stale_brand_or_version(self):
        for lang in LANGS:
            data = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
            for key, val in data.items():
                self.assertNotRegex(val, r"\bqbot v\d", f"{lang}:{key}")
                self.assertNotIn("v2.4 ", val, f"{lang}:{key}")
                self.assertNotIn("...", re.sub(r"<code>.*?</code>", "", val, flags=re.S), f"{lang}:{key}")

    def test_turkish_terminology(self):
        tr = json.loads((LOCALES / "tr.json").read_text(encoding="utf-8"))
        for key, val in tr.items():
            self.assertNotIn("Auto-Pause", val, key)
            self.assertNotRegex(val, r"\bRouter", key)
        self.assertEqual(tr["filter_ps"], "Duraklatılan")


class FakeTGUsage(unittest.TestCase):
    def test_fake_tg_records(self):
        tg = FakeTG()
        tg.send_message(1, "x")
        self.assertEqual(tg.sent[0]["text"], "x")


if __name__ == "__main__":
    unittest.main()
