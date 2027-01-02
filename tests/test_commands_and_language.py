"""Commands, languages, number formats, plural forms and translations."""

from __future__ import annotations

import json
import re
import threading
import unittest

import core.formatters as F
from core.i18n import SUPPORTED_LANGUAGES
from core.localize import per_recipient_language, recipients
from handlers import commands as C
from tests.helpers import LOCALES, ROOT, FakeTG, _MemState, telegram_html_errors, translator, utf16_len

LANGS = [code for code, _f, _n in SUPPORTED_LANGUAGES]

LANGS = [code for code, _f, _n in SUPPORTED_LANGUAGES]

LANGS = [code for code, _f, _n in SUPPORTED_LANGUAGES]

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
        self.assertEqual(sum(1 for s in scopes if "language_code" in s), 17)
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
            seen["other"] = tr.t("btn_cancel")

        with tr.for_user(5):
            self.assertEqual(tr.t("btn_cancel"), "Abbrechen")
            th = threading.Thread(target=worker)
            th.start()
            th.join()
        self.assertEqual(seen["other"], "İptal")  # baska is parcacigi etkilenmez
        self.assertEqual(tr.t("btn_cancel"), "İptal")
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
                    self.sent.append((cid, self._tr.t("btn_cancel")))

        s = Svc()
        s._tr.set_user_language(2, "en")
        s.notify()
        self.assertEqual(sorted(s.sent), [(1, "İptal"), (2, "Cancel"), (3, "İptal")])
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


class TranslatorCacheTests(unittest.TestCase):
    def test_unused_catalogs_are_dropped(self) -> None:
        tr = translator("en")
        tr.load_user_languages({"5": "de"})
        for lang in ("fr", "ja", "de", "tr"):
            with tr.using(lang):
                tr.t("btn_menu")
        self.assertTrue({"fr", "ja", "de", "tr"} <= set(tr._cache))
        self.assertEqual(tr.release_unused(keep=("tr",)), 2)
        self.assertEqual(set(tr._cache), {"en", "de", "tr"}, "English, the users' languages and the kept one")
        self.assertEqual(tr.t("btn_menu"), json.loads((ROOT / "locales" / "en.json").read_text())["btn_menu"])
        self.assertTrue(tr.has_user_language(5))
        self.assertFalse(tr.has_user_language(6))


_PH_RE = re.compile(r"\{[a-z_0-9]+\}")

_TAG_RE = re.compile(r"</?[a-z]+>")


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


if __name__ == "__main__":
    unittest.main()
