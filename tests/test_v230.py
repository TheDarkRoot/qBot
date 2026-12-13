"""v2.30.0: Entware packages (python3-xml), stable installer tags, state flag migration, backlog-only stale
check, shutdown budget, signed-only updates, masked crash log, locale cache, short PIN hint, and the new
features: add requests, "Mine" / own-only lists, daily limit, Telegram language, Prowlarr / Jackett,
"What's new", monthly traffic limit, weekday speed modes and Disk Guard cleanup offers."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import unittest
import urllib.error
from datetime import date, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_router_crawl as _RC
from tests.helpers import tmpdir, translator

ROOT = Path(__file__).resolve().parent.parent


class _MemState:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.durable: list[str] = []

    def get(self, key: str, default: Any = None) -> Any:
        return json.loads(json.dumps(self.data[key])) if key in self.data else default

    def set(self, key: str, value: Any, durable: bool = False) -> None:
        self.data[key] = json.loads(json.dumps(value))
        if durable:
            self.durable.append(key)

    def delete(self, key: str, durable: bool = False) -> None:
        self.data.pop(key, None)


def _shell_function(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert m, f"{name} not found in {path.name}"
    return m.group(0)


# ---------------------------------------------------------------------------------------------------
# Entware packages
# ---------------------------------------------------------------------------------------------------
class PackageTests(unittest.TestCase):
    def test_package_list_installer_and_module_map_agree(self) -> None:
        from core import deps
        required = deps.required_packages()
        self.assertIn("python3-xml", required)
        self.assertIn("ca-bundle", required)
        line = next(ln for ln in (ROOT / "install.sh").read_text().splitlines() if "install python3-light" in ln)
        self.assertEqual(line.split("install", 1)[1].split(), required, "install.sh and deploy/entware-packages.txt")
        self.assertTrue(set(deps.ENTWARE_MODULES.values()) <= set(required))

    def test_missing_packages_and_bad_names(self) -> None:
        from core import deps
        self.assertEqual(deps.missing_packages({"json": "python3-light", "no_such_module_qb": "python3-x",
                                                "no_such_module_qb2": "python3-x"}), ["python3-x"])
        self.assertEqual(deps.missing_packages(), [], "the test machine has the full standard library")
        f = tmpdir() / "p.txt"
        f.write_text("python3-xml  # comment\n\nBad Name\n; rm -rf /\npython3-xml\nca-bundle\n")
        self.assertEqual(deps.required_packages(f), ["python3-xml", "ca-bundle"])
        self.assertEqual(deps.required_packages(f.parent / "missing.txt"), [])

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "needs a POSIX shell")
    def test_updater_installs_only_what_is_missing(self) -> None:
        d = tmpdir()
        log = d / "opkg.log"
        opkg = d / "opkg"
        opkg.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n[ "$1" = list-installed ] && printf "python3-light - 3.11\\nca-bundle - 1\\n"\nexit 0\n')
        opkg.chmod(0o755)
        pkgs = d / "pkgs.txt"
        pkgs.write_text("python3-light\npython3-xml # new in 2.30\nca-bundle\nbad;name\n")
        func = _shell_function(ROOT / "deploy" / "qbot_update.sh", "ensure_packages")
        env = {**os.environ, "PATH": f"{d}{os.pathsep}{os.environ.get('PATH', '')}"}
        env.pop("QBOT_SKIP_OPKG", None)
        out = subprocess.run(["sh", "-c", f'{func}\nensure_packages "$1"', "sh", str(pkgs)], env=env,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("install python3-xml", log.read_text())
        self.assertNotIn("install python3-light", log.read_text())
        log.unlink()
        env["QBOT_SKIP_OPKG"] = "1"
        subprocess.run(["sh", "-c", f'{func}\nensure_packages "$1"', "sh", str(pkgs)], env=env, timeout=30)
        self.assertFalse(log.exists(), "QBOT_SKIP_OPKG turns it off")
        self.assertIn('ensure_packages "$TMP/deploy/entware-packages.txt"', (ROOT / "deploy" / "qbot_update.sh").read_text())

    @unittest.skipUnless(shutil.which("git") and shutil.which("sh") and os.name == "posix", "needs git and sh")
    def test_installer_picks_the_newest_stable_tag(self) -> None:
        d = tmpdir()
        git = ["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        for tag in ("v2.29.0", "v2.30.0-beta.1", "v2.9.9", "v2.30.0-rc.2"):
            subprocess.run([*git, "tag", tag], check=True)
        func = _shell_function(ROOT / "install.sh", "latest_tag")
        out = subprocess.run(["sh", "-c", f"{func}\nlatest_tag"], env={**os.environ, "INSTALL_DIR": str(d)},
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "v2.29.0")

    def test_search_works_without_the_xml_package_until_nyaa_is_used(self) -> None:
        code = ("import sys; sys.modules['xml'] = None; sys.modules['xml.etree'] = None; "
                "sys.modules['xml.etree.ElementTree'] = None\n"
                "import core.search_engines as S, core.automation_parts.watchlist\n"
                "try:\n    S.parse_xml(b'<a/>')\nexcept RuntimeError as e:\n    print(e)\n")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("python3-xml", out.stdout)
        from core.search_engines import parse_xml
        self.assertEqual(parse_xml(b"<rss><item/></rss>").tag, "rss")

    def test_admins_hear_about_missing_packages(self) -> None:
        from tests.helpers import bare_router
        r = bare_router(lang="en")
        r.notify_missing_packages([1, 2], ["python3-xml"])
        self.assertEqual(len(r._tg.sent), 2)
        self.assertIn("opkg install python3-xml", r._tg.sent[0]["text"])
        r.notify_missing_packages([1], [])
        self.assertEqual(len(r._tg.sent), 2)


# ---------------------------------------------------------------------------------------------------
# main.py: legacy flags, stale updates, shutdown budget
# ---------------------------------------------------------------------------------------------------
class MainTests(unittest.TestCase):
    def test_legacy_state_flags_move_to_config_once(self) -> None:
        import main
        from core.state import StateStore
        d = tmpdir()
        cfg_path = d / "config.json"
        cfg = {"telegram": {"bot_token": "1:a", "admin_ids": [1]}, "qbittorrent": {"url": "http://x"},
               "scheduler": {"enabled": False}, "monitor": {"enabled": True}}
        cfg_path.write_text(json.dumps(cfg))
        state = StateStore(d / "state.json")
        state.set("scheduler_enabled", True)
        state.set("alerts_enabled", True)
        main.migrate_legacy_state_flags(cfg, cfg_path, state, logging.getLogger("t"))
        saved = json.loads(cfg_path.read_text())
        self.assertTrue(saved["scheduler"]["enabled"], "the newer state value wins once")
        self.assertTrue(cfg["scheduler"]["enabled"])
        self.assertIsNone(state.get("scheduler_enabled"))
        self.assertIsNone(state.get("alerts_enabled"))
        before = cfg_path.read_text()
        main.migrate_legacy_state_flags(cfg, cfg_path, state, logging.getLogger("t"))
        self.assertEqual(cfg_path.read_text(), before, "nothing left to move")

    def test_only_the_backlog_can_be_stale(self) -> None:
        import main
        old_cmd = {"message": {"text": "/pauseall", "date": 100}}
        press = {"callback_query": {"data": "x"}}
        self.assertTrue(main.is_stale_update(old_cmd, 1000.0, backlog=True))
        self.assertTrue(main.is_stale_update(press, 1000.0, backlog=True))
        self.assertFalse(main.is_stale_update(old_cmd, 1000.0, backlog=False), "a wrong router clock is no reason")
        self.assertFalse(main.is_stale_update(press, 1000.0, backlog=False))

    def test_shutdown_fits_in_the_supervisors_wait(self) -> None:
        import main
        self.assertLessEqual(main.SHUTDOWN_BUDGET_SEC, 15)
        unit = (ROOT / "deploy" / "qbot.service").read_text()
        self.assertIn("TimeoutStopSec=40", unit)
        self.assertIn("UMask=0077", unit)
        self.assertRegex((ROOT / "deploy" / "S99qbot").read_text(), r"STOP_WAIT=40")

    def test_shutdown_spends_the_budget_once(self) -> None:
        import main
        calls: list[tuple[str, float]] = []
        clock = {"t": 100.0}

        class Svc:
            def __init__(self, name: str) -> None:
                self.name = name

            def join(self, timeout: float = 0.0) -> None:   # a service that never stops uses all it gets
                calls.append((self.name, timeout))
                clock["t"] += timeout

        router = mock.Mock()
        state = mock.Mock()
        svc = mock.Mock(router=router, state=state, scheduler=Svc("s"), watcher=Svc("w"), notifier=Svc("n"),
                        automation=Svc("a"), heartbeat=Svc("h"), dispatcher=None)
        with mock.patch.object(main.time, "monotonic", lambda: clock["t"]):
            main.shutdown(svc, budget=8.0)
        self.assertEqual(state.flush.call_count, 2, "written first and again at the end")
        router.shutdown.assert_called_once()
        self.assertEqual(calls[0], ("n", 5.0), "at most 5 s for one service")
        self.assertLessEqual(sum(t for _n, t in calls), 8.0)
        self.assertEqual(calls[-1][1], 0.0, "nothing is left for the last one")

    def test_secrets_include_the_indexer_key(self) -> None:
        import main
        cfg = {"telegram": {"bot_token": "1:tok"}, "qbittorrent": {"password": "pw"},
               "search": {"indexer_key": "abcdef0123456789"}, "media_server": {"token": ""}}
        self.assertIn("abcdef0123456789", main.collect_secrets(cfg))


# ---------------------------------------------------------------------------------------------------
# Crash log, translations, PIN hint, updates
# ---------------------------------------------------------------------------------------------------
class CrashRedactionTests(unittest.TestCase):
    def test_crash_log_is_masked_and_private(self) -> None:
        from core import crash
        d = tmpdir()
        try:
            raise RuntimeError("token 123:SECRET failed")
        except RuntimeError as exc:
            text = crash._append_crash(d, "MainThread", type(exc), exc, exc.__traceback__,
                                       redact=lambda s: s.replace("123:SECRET", "***"))
        log = (d / crash.CRASH_LOG).read_text()
        self.assertNotIn("SECRET", log)
        self.assertIn("***", text)
        if os.name == "posix":
            self.assertEqual((d / crash.CRASH_LOG).stat().st_mode & 0o777, 0o600)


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


class ShortPinTests(unittest.TestCase):
    def test_short_pin_hint_at_most_weekly(self) -> None:
        from tests.helpers import bare_router
        r = bare_router(lang="en")
        r._state = _MemState()
        r._note_pin_length(100, "1234")
        r._note_pin_length(100, "1234")
        self.assertEqual(len(r.sent_msgs), 1, "once a week")
        self.assertIn("4", r.sent_msgs[0][0])
        self.assertTrue(r._state.get("pin_is_short"))
        r._note_pin_length(100, "123456")
        self.assertEqual(len(r.sent_msgs), 1)


class UpdateTests(unittest.TestCase):
    def test_no_unsigned_update_path_is_left(self) -> None:
        src = (ROOT / "handlers" / "router_parts" / "updates.py").read_text()
        self.assertNotIn("curl", src)
        self.assertNotIn("_parse_semver", src)

    def test_changelog_highlights(self) -> None:
        from core.release_check import changelog_highlights
        md = ("# Changelog\n\n## [2.31.0] — 2027-01\n\n### Added\n- **Feature A** (Settings → X): does `a`. More text.\n"
              "- [Linked](https://x) thing that is described in a very long sentence that goes on and on and on and on "
              "and on and on and on and on and on and on and on.\n\n### Fixed\n- A fix.\n\n## [2.30.0]\n- Old.\n")
        items = changelog_highlights(md, "v2.31.0")
        self.assertEqual(items[0], "Feature A (Settings → X): does a.")
        self.assertTrue(items[1].startswith("Linked thing") and items[1].endswith("…") and len(items[1]) <= 110)
        self.assertEqual(items[2], "A fix.")
        self.assertEqual(changelog_highlights(md, "v2.30.0"), ["Old."])
        self.assertEqual(changelog_highlights(md, "v9.0.0"), [])
        self.assertEqual(len(changelog_highlights(md * 1, "v2.31.0", max_items=2)), 2)

    def test_whats_new_is_fetched_once_per_version(self) -> None:
        import core.release_check as RC
        import handlers.router_parts.updates as U
        from tests.helpers import bare_router
        self.assertEqual(RC.fetch_whats_new("bad repo", "v2.30.0", "2.29.0"), [])
        with mock.patch.object(RC.urllib.request, "urlopen", side_effect=urllib.error.URLError("offline")):
            self.assertEqual(RC.fetch_whats_new("o/r", "v2.30.0", "2.29.0"), [])
        r = bare_router(lang="en")
        r._github_repo = "TheDarkRoot/qBot"
        r._app_version = "2.29.0"
        fetch = mock.Mock(return_value=[("2.30.0", ["One & two", "Three"])])
        with mock.patch.object(U, "fetch_whats_new", fetch):
            block = r._whats_new_block("v2.30.0")
            r._whats_new_block("v2.30.0")
        self.assertEqual(fetch.call_count, 1)
        self.assertIn("• One &amp; two", block)
        self.assertIn("https://github.com/TheDarkRoot/qBot/releases/tag/v2.30.0", block)
        with mock.patch.object(U, "fetch_whats_new", return_value=[]):
            self.assertEqual(r._whats_new_block("v2.31.0"), "", "nothing shown when unreadable")


# ---------------------------------------------------------------------------------------------------
# Prowlarr / Jackett
# ---------------------------------------------------------------------------------------------------
class _Resp:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self, n: int = -1) -> bytes:
        return self.body if n < 0 else self.body[:n]

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *a: Any) -> None:
        pass


class IndexerTests(unittest.TestCase):
    H = "0123456789abcdef0123456789abcdef01234567"

    def test_prowlarr_answer(self) -> None:
        from core import indexers
        raw = json.dumps([
            {"title": "Ubuntu", "size": 100, "seeders": 5, "leechers": 1, "infoHash": self.H, "magnetUrl": f"magnet:?xt=urn:btih:{self.H}",
             "indexer": "Private", "protocol": "torrent"},
            {"title": "Arch", "size": 50, "seeders": 9, "downloadUrl": "http://p:9696/1/download?apikey=SECRET", "indexer": "Pub"},
            {"title": "Usenet", "protocol": "usenet", "downloadUrl": "http://x"},
            {"title": "", "magnetUrl": "magnet:?xt=urn:btih:" + self.H},
        ]).encode()
        res = indexers.parse_answer("prowlarr", raw)
        self.assertEqual([r["title"] for r in res], ["Arch", "Ubuntu"], "sorted by seeders, usenet left out")
        self.assertEqual(res[0]["link"], "http://p:9696/1/download?apikey=SECRET")
        self.assertEqual(res[0]["magnet"], "")
        self.assertEqual(res[1]["source"], "Prowlarr: Private")
        self.assertEqual(res[1]["info_hash"], self.H)

    def test_jackett_answer_and_magnet_from_hash(self) -> None:
        from core import indexers
        raw = json.dumps({"Results": [{"Title": "Debian", "Size": 7, "Seeders": 3, "Peers": 4, "InfoHash": self.H.upper(),
                                       "MagnetUri": None, "Link": "http://j/dl?apikey=K", "Tracker": "T"}]}).encode()
        res = indexers.parse_answer("jackett", raw)
        self.assertTrue(res[0]["magnet"].startswith(f"magnet:?xt=urn:btih:{self.H}"))
        self.assertEqual(res[0]["link"], "", "a magnet link is preferred")
        self.assertEqual(res[0]["leechers"], 1, "v2.31: Jackett's Peers include the seeders")

    def test_requests_urls_and_errors(self) -> None:
        from core import indexers
        req = indexers.build_request("prowlarr", "http://h:9696/", "KEY", "a b", 20)
        self.assertEqual(req.full_url, "http://h:9696/api/v1/search?query=a+b&type=search&limit=20&indexerIds=-2")
        self.assertEqual(req.get_header("X-api-key"), "KEY")
        self.assertIn("/api/v2.0/indexers/all/results?apikey=K&Query=a+b", indexers.build_request("jackett", "https://h", "K", "a b").full_url)
        for bad in ("ftp://h", "h:9696", "http://h/?x=1", ""):
            with self.assertRaises(ValueError):
                indexers.validate_url(bad)
        cfg = {"indexer_kind": "prowlarr", "indexer_url": "http://h:9696", "indexer_key": "k" * 20}
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError("u", 401, "no", {}, None)  # type: ignore[arg-type]
        with self.assertRaisesRegex(RuntimeError, "API key"):
            indexers.search(cfg, "x", opener=opener)
        opener.open.side_effect = None
        opener.open.return_value = _Resp(b"<html>")
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            indexers.search(cfg, "x", opener=opener)
        with self.assertRaises(RuntimeError):
            indexers.search({}, "x")

    def test_engine_is_used_only_when_set_up(self) -> None:
        import core.search_engines as S
        calls: list[str] = []

        def fake(cfg: Any, q: str, limit: int = 50, timeout: int = 15) -> list[dict[str, Any]]:
            calls.append(q)
            return [{"title": "T", "magnet": "", "link": "http://x/dl", "info_hash": "", "size": 1, "seeders": 1, "leechers": 0,
                     "source": "Prowlarr: X"}]
        others = {name: mock.patch.object(S, name, return_value=[]) for name in dir(S)
                  if name.startswith("_search_") and callable(getattr(S, name))}
        for p in others.values():
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(S.indexers, "search", fake):
            res = S.search_torrents("ubuntu", engines=["indexer"], indexer={})
            self.assertEqual(calls, [], "not set up: the other engines are used instead")
            res = S.search_torrents("ubuntu", engines=["indexer"],
                                    indexer={"indexer_url": "http://h", "indexer_key": "k" * 20})
        self.assertEqual(calls, ["ubuntu"])
        self.assertEqual(res["results"][0]["link"], "http://x/dl")


# ---------------------------------------------------------------------------------------------------
# Traffic limit, weekday modes, disk cleanup
# ---------------------------------------------------------------------------------------------------
class TrafficCapTests(unittest.TestCase):
    def test_levels_once_per_month(self) -> None:
        from core.traffic import TrafficMeter, clamp_cap
        st = _MemState()
        m = TrafficMeter(st, None, enabled=True, cap_gb=10)
        gib = 1024 ** 3
        dec = date(2026, 12, 15)
        self.assertIsNone(m.take_cap_alert(dec))
        m._data["months"]["2026-12"] = [7 * gib, int(1.5 * gib), 0, 0]
        self.assertEqual(m.cap_status(dec)["pct"], 85)
        self.assertEqual(m.take_cap_alert(dec), 80)
        self.assertIsNone(m.take_cap_alert(dec), "told once")
        m._data["months"]["2026-12"] = [9 * gib, 2 * gib, 0, 0]
        self.assertEqual(m.take_cap_alert(dec), 100)
        self.assertIsNone(m.take_cap_alert(dec))
        m._data["months"]["2027-01"] = [int(9.5 * gib), 0, 0, 0]
        self.assertEqual(m.take_cap_alert(date(2027, 1, 20)), 80, "a new month starts over")
        m.set_cap(0)
        self.assertIsNone(m.cap_status(dec))
        self.assertEqual((clamp_cap("x"), clamp_cap(-5), clamp_cap(float("nan")), clamp_cap(10**9)), (0.0, 0.0, 0.0, 100_000.0))


class WeekdayModeTests(unittest.TestCase):
    def test_modes_override_the_night_window(self) -> None:
        import threading

        from core.scheduler import SpeedScheduler, normalize_day_modes
        self.assertEqual(normalize_day_modes(["day", "bogus"]), ["day"] + ["window"] * 6)
        s = SpeedScheduler(mock.Mock(), mock.Mock(), translator("en"), [], threading.Event(),
                           {"night_start": "01:00", "night_end": "07:00",
                            "day_modes": ["window", "window", "window", "window", "window", "night", "day"]})
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 14, 3, 0)), "night")   # Monday 03:00
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 14, 12, 0)), "day")
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 19, 12, 0)), "night")  # Saturday: night all day
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 20, 3, 0)), "day")     # Sunday: day all day
        s.update_config(day_modes=["day"] * 7)
        self.assertEqual(s.config_values()["day_modes"], ["day"] * 7)


class DiskCleanupTests(unittest.TestCase):
    def T(self, h: str, ratio: float, done_at: int, size: int = 10, progress: float = 1.0, seeding: int = 0) -> dict[str, Any]:
        return {"hash": h, "name": f"t{h}", "ratio": ratio, "completion_on": done_at, "size": size, "progress": progress,
                "seeding_time": seeding}

    def test_candidates_order_and_amount(self) -> None:
        from core.automation_parts.disk import cleanup_candidates
        torrents = [self.T("a", 0.2, 100), self.T("b", 1.5, 300), self.T("c", 0.1, 50, seeding=80 * 3600),
                    self.T("d", 2.0, 10, progress=0.5), self.T("e", 3.0, 0, size=0)]
        picked = cleanup_candidates(torrents, 15)
        self.assertEqual([p["hash"] for p in picked], ["c", "b"], "seeded enough first, oldest first, until enough")
        self.assertEqual([p["hash"] for p in cleanup_candidates(torrents, 10**9)], ["c", "b", "a"])
        self.assertEqual(cleanup_candidates(torrents, 15, lambda t: t["hash"] != "c")[0]["hash"], "b")

    def test_offer_once_and_single_use(self) -> None:
        from core.automation_parts import disk as D
        auto = mock.Mock()
        auto._state = _MemState()
        auto._same_device = lambda a, b: True
        sent: list[Any] = []
        auto._send_cleanup_offer = lambda path, items, offer: sent.append((items, offer))
        torrents = [self.T("b", 1.5, 300)]
        self.assertTrue(D.DiskMixin._offer_cleanup(auto, torrents, "/d", 5, now=1000.0))
        self.assertFalse(D.DiskMixin._offer_cleanup(auto, torrents, "/d", 5, now=2000.0), "at most every 12 hours")
        offer = sent[0][1]
        self.assertIn(D.CLEANUP_KEY, auto._state.durable)
        self.assertIsNone(D.DiskMixin.take_cleanup_offer(auto, "wrong", now=1100.0))
        self.assertEqual(D.DiskMixin.take_cleanup_offer(auto, offer["id"], now=1100.0)["hashes"], ["b"])
        self.assertIsNone(D.DiskMixin.take_cleanup_offer(auto, offer["id"], now=1200.0), "used once")
        auto._state.set(D.CLEANUP_KEY, {**offer, "used": False})
        self.assertIsNone(D.DiskMixin.take_cleanup_offer(auto, offer["id"], now=1000.0 + D.CLEANUP_TTL_SEC + 1), "expired")

    def test_only_the_cleanup_needs_the_pin(self) -> None:
        from core.security import is_critical_callback
        self.assertTrue(is_critical_callback(["dk", "cd", "abcd1234"]))
        self.assertFalse(is_critical_callback(["dk", "ck", "abcd1234"]))
        self.assertFalse(is_critical_callback(["dk", "fc"]), "the forecast switch stays free")


# ---------------------------------------------------------------------------------------------------
# Router level (the crawl fixture with every service): requests, own-only, limit, language, panels
# ---------------------------------------------------------------------------------------------------
class RouterV230Tests(_RC.FullServicesCrawlTests):
    RC = _RC

    def _message(self, text: str, uid: int | None = None, lang: str = "tr") -> dict[str, Any]:  # type: ignore[override]
        msg = super()._message(text, uid if uid is not None else self.RC.ADMIN)
        msg["message"]["from"]["language_code"] = lang
        return msg

    def _press(self, data: str, uid: int | None = None, mid: int = 5) -> None:
        self.r.handle_update({"callback_query": {"id": "c", "from": {"id": uid if uid is not None else self.RC.ADMIN}, "data": data,
                                                 "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}}})

    def _texts(self, start: int = 0) -> str:
        return "\n".join(m["text"] for m in self.tg.out[start:])

    def _data(self, start: int = 0) -> list[str]:
        return [d for d, _mid in self._buttons(start)]

    def _cfg(self) -> dict[str, Any]:
        return json.loads((self.d / "config.json").read_text())

    def test_request_is_approved_by_an_admin(self) -> None:
        self.r._save_cfg({("telegram", "users_can_add"): False})
        link = "magnet:?xt=urn:btih:" + "b" * 40 + "&dn=Wanted"
        before = len(self.tg.out)
        self.r.handle_update(self._message(link, uid=8))
        to_admin = [m for m in self.tg.out[before:] if m["chat_id"] == self.RC.ADMIN and "rq:ok:" in json.dumps(m["markup"])]
        self.assertEqual(len(to_admin), 1)
        rid = next(d for d in self._data(before) if d.startswith("rq:ok:")).split(":")[2]
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        self.assertFalse(any(m["chat_id"] == 8 for m in self.tg.out[before:]), "v2.31: told only once it was added")
        self.assertTrue(any(d.startswith("pa:") for d in self._data(before)), "the admin gets the add dialog")
        before = len(self.tg.out)
        self._press(f"rq:no:{rid}")
        self.assertIn(self.r._tr.t("rq_gone"), [a[0] for a in self.tg.answers])

    def test_request_rejected_and_per_user_cap(self) -> None:
        from core import add_requests
        self.r._save_cfg({("telegram", "users_can_add"): False})
        for n in range(add_requests.MAX_PER_USER + 1):
            self.r.handle_update(self._message("magnet:?xt=urn:btih:" + f"{n + 1:040x}", uid=8))
        self.assertIn(self.r._tr.t("rq_too_many", count=add_requests.MAX_PER_USER).split("{")[0][:20], self._texts())
        rid = next(d for d in self._data() if d.startswith("rq:no:")).split(":")[2]
        before = len(self.tg.out)
        self._press(f"rq:no:{rid}")
        self.assertTrue(any(m["chat_id"] == 8 for m in self.tg.out[before:]))
        self.assertFalse(any(d.startswith("pa:") for d in self._data(before)))

    def test_mine_filter_and_own_only(self) -> None:
        from core import adders
        adders.record(self.r._state, [self.RC.H2], 8)
        self.r._save_cfg({("telegram", "users_see_own_only"): True})
        before = len(self.tg.out)
        self.r.handle_update(self._message("/list", uid=8))
        text = self._texts(before)
        self.assertIn("Debian", text)
        self.assertNotIn("Ubuntu", text, "someone else's torrent is hidden")
        with mock.patch.object(type(self.r), "_viewer_uid", lambda _self: 8):
            self.assertIsNone(self.r._find_by_short_hash(self.RC.H1[:8]), "not reachable by its hash either")
            self.assertIsNotNone(self.r._find_by_short_hash(self.RC.H2[:8]))
        before = len(self.tg.out)
        self.r.handle_update(self._message("/list"))
        self.assertIn("Ubuntu", self._texts(before), "admins see everything")
        self.assertIn("ls:my:0", self._data(before))
        adders.record(self.r._state, [self.RC.H1], self.RC.ADMIN)
        before = len(self.tg.out)
        self._press("ls:my:0")
        self.assertIn("Ubuntu", self._texts(before))
        self.assertNotIn("Debian", self._texts(before), "Mine: only the torrents I added through the bot")

    def test_daily_limit(self) -> None:
        from core import adders
        self.r._save_cfg({("telegram", "user_daily_limit"): 3})
        adders.count_add(self.r._state, 8, 3)
        before = len(self.tg.out)
        self.r.handle_update(self._message("magnet:?xt=urn:btih:" + "c" * 40, uid=8))
        self.assertIn(self.r._tr.t("quota_reached", limit=3), self._texts(before))
        before = len(self.tg.out)
        self.r.handle_update(self._message("magnet:?xt=urn:btih:" + "c" * 40))
        self.assertNotIn(self.r._tr.t("quota_reached", limit=3), self._texts(before), "admins have no limit")
        self.assertEqual(adders.added_today(self.r._state, 8), 3)

    def test_language_comes_from_telegram_once(self) -> None:
        self.r.handle_update(self._message("/start", uid=8, lang="de-DE"))
        self.assertEqual((self.r._state.get("user_languages") or {}).get("8"), "de")
        self.r.handle_update(self._message("/start", uid=8, lang="fr"))
        self.assertEqual(self.r._state.get("user_languages")["8"], "de", "a chosen language is kept")
        self.r.handle_update(self._message("/start", uid=self.RC.ADMIN, lang="ja"))
        self.assertNotIn(str(self.RC.ADMIN), self.r._state.get("user_languages"), "admins use the bot language")

    def test_indexer_panel_and_key_is_masked(self) -> None:
        self._press("sr:eg")
        self.assertIn("ix:m", self._data())
        self._press("ix:url")
        self.r.handle_update(self._message("http://192.168.1.20:9696/"))
        self._press("ix:key")
        self.r.handle_update(self._message("abcdef0123456789abcdef"))
        search = self._cfg()["search"]
        self.assertEqual((search["indexer_url"], search["indexer_key"]), ("http://192.168.1.20:9696", "abcdef0123456789abcdef"))
        self.assertIn("indexer", search["engines"], "switched on once set up")
        self.assertIn("abcdef0123456789abcdef", self.r._secrets)
        self.assertNotIn("abcdef0123456789abcdef", self._texts())
        self._press("ix:kd")
        self.assertEqual(self._cfg()["search"]["indexer_kind"], "jackett")
        self._press("ix:ts")
        self.assertIn(self.r._tr.t("ix_test_fail", detail="").split(":")[0], self._texts())
        self._press("ix:cl")
        search = self._cfg()["search"]
        self.assertEqual(search["indexer_key"], "")
        self.assertNotIn("indexer", search["engines"])

    def test_search_result_link_is_never_shown(self) -> None:
        def fake(query: str, engines: Any = None, qbt: Any = None, max_results: int = 25, **kw: Any) -> dict[str, Any]:
            return {"results": [{"title": "Private Thing", "info_hash": "", "magnet": "", "size": 1, "seeders": 9, "leechers": 0,
                                 "link": "http://p:9696/dl?apikey=TOPSECRET", "source": "Prowlarr: X"}],
                    "stats": {"indexer": {"ok": True, "count": 1, "error": ""}}, "elapsed_sec": 0.1}
        with mock.patch("handlers.features.search.search_torrents", fake):
            self.r.handle_update(self._message("/search private"))
            add = next(d for d in self._data() if d.startswith("sr:ad:"))
            self._press(add)
        self.assertNotIn("TOPSECRET", self._texts())
        self.assertIn("Private Thing", self._texts())

    def test_traffic_limit_input_and_alert(self) -> None:
        self._press("tf:cap")
        self.r.handle_update(self._message("abc"))
        self.assertIn(self.r._tr.t("tf_cap_invalid"), self._texts())
        self.r.handle_update(self._message("12,5"))
        self.assertEqual(self._cfg()["traffic"]["monthly_cap_gb"], 12.5)
        self.assertEqual(self.auto.traffic.cap_gb, 12.5, "applied live")
        gib = 1024 ** 3
        self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [13 * gib, 0, 0, 0]
        before = len(self.tg.out)
        self.auto._check_traffic_cap_once()
        self.auto._check_traffic_cap_once()
        alerts = [m for m in self.tg.out[before:] if "tf:m" in json.dumps(m["markup"])]
        self.assertEqual(len(alerts), 1)
        self._press("tf:m")
        self.assertIn("12.5 GB", json.dumps(self.tg.out[-1]["markup"], ensure_ascii=False))

    def test_weekday_panel(self) -> None:
        self._press("ss:dw")
        self.assertEqual(sum(1 for d in self._data() if d.startswith("ss:dw:")), 7)
        self._press("ss:dw:5")
        self._press("ss:dw:5")
        self.assertEqual(self._cfg()["scheduler"]["day_modes"][5], "night")
        self.assertEqual(self.r._scheduler.config_values()["day_modes"][5], "night")

    def test_disk_cleanup_offer_is_confirmed(self) -> None:
        from core.automation_parts.disk import CLEANUP_KEY
        torrents = self.qbt.get_torrents()
        self.assertTrue(self.auto._offer_cleanup(torrents, str(self.d / "downloads"), 1 << 30))
        offer = self.r._state.get(CLEANUP_KEY)
        self.assertEqual(offer["hashes"], [self.RC.H2], "only the finished torrent")
        self.assertIn(f"dk:cd:{offer['id']}", self._data())
        self._press(f"dk:cd:{offer['id']}")
        self.assertIn("delete_torrents", self.qbt.calls)
        self._press(f"dk:cd:{offer['id']}")
        self.assertIn(self.r._tr.t("dg_cleanup_gone"), [a[0] for a in self.tg.answers])
        self.assertIn("dk:cleanup", (self.d / "audit.log").read_text())
        self._press("dk:sc")
        self.assertFalse(self._cfg()["disk_guard"]["suggest_cleanup"])
        self.assertFalse(self.auto.get_disk_guard_config()["suggest_cleanup"])

    def test_update_panel_shows_whats_new(self) -> None:
        import handlers.router_parts.updates as U
        with mock.patch.object(U, "fetch_latest_version", return_value=("v2.30.0", "")), \
             mock.patch.object(U, "fetch_whats_new", return_value=[("2.30.0", ["Requests"])]):
            text, _mk = self.r._render_update_panel()
        self.assertIn("• Requests", text)


# The crawls themselves run in tests/test_router_crawl.py; only the tests above run here.
for _name in [n for n in dir(_RC.FullServicesCrawlTests) if n.startswith("test_")]:
    if _name not in RouterV230Tests.__dict__:
        setattr(RouterV230Tests, _name, None)


if __name__ == "__main__":
    unittest.main()
