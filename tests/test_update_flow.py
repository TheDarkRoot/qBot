"""Updates: channels, packages, what is new, the panel and the shell updater."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import types
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

from tests.helpers import ROOT, _cbs, bare_router, full_router, tmpdir


class ReleaseChannelTests(unittest.TestCase):
    def test_tags_and_ordering(self) -> None:
        from core.release_check import is_newer, is_release_tag, version_key
        self.assertTrue(is_release_tag("v2.29.0"))
        self.assertFalse(is_release_tag("v2.30.0-beta.1"))
        self.assertTrue(is_release_tag("v2.30.0-beta.1", allow_pre=True))
        self.assertFalse(is_release_tag("v2.30.0-beta.1;rm", allow_pre=True))
        order = ["2.29.0", "2.30.0-alpha.1", "2.30.0-beta.1", "2.30.0-beta.2", "2.30.0-rc.1", "2.30.0", "2.30.1"]
        self.assertEqual(sorted(order, key=version_key), order)
        self.assertFalse(is_newer("v2.30.0-beta.1", "2.29.0"), "the stable channel ignores test releases")
        self.assertTrue(is_newer("v2.30.0-beta.1", "2.29.0", allow_pre=True))
        self.assertTrue(is_newer("v2.30.0", "2.30.0-rc.1"), "a beta user moves on to the final release")

    def test_fetch_uses_the_channel(self) -> None:
        import core.release_check as RC

        def fake_urlopen(req: Any, timeout: int = 10, context: Any = None) -> Any:
            body = (json.dumps({"tag_name": "v2.29.0"}) if req.full_url.endswith("/latest")
                    else json.dumps([{"name": "v2.30.0-beta.1"}, {"name": "v2.29.0"}, {"name": "junk"}]))

            class _R:
                def read(self, n: int = -1) -> bytes: return body.encode()
                def __enter__(self) -> _R: return self
                def __exit__(self, *a: Any) -> None: pass
            return _R()

        with mock.patch.object(RC.urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(RC.fetch_latest_version("o/r", "2.29.0")[0], "v2.29.0")
            self.assertEqual(RC.fetch_latest_version("o/r", "2.29.0", channel="beta")[0], "v2.30.0-beta.1")


def _shell_function(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert m, f"{name} not found in {path.name}"
    return m.group(0)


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


class DepsTests(unittest.TestCase):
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


class WhatsNewTests(unittest.TestCase):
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


class UpdateReportTests(unittest.TestCase):
    def setUp(self) -> None:
        import handlers.router_parts.updates as U
        from core.state import StateStore
        self.U = U
        self.d = tmpdir()
        init = self.d / "S99qbot"
        init.write_text("#!/bin/sh\n")
        self.popen: list[list[str]] = []
        for p in (mock.patch.object(U, "_ENTWARE_INIT_SCRIPT", init),
                  mock.patch.object(U, "_UPDATE_RESULT_FILE", self.d / ".update_result.json"),
                  mock.patch.object(U, "_UPDATER_LOCK_DIR", self.d / "lock"),
                  mock.patch.object(U, "_git_update_supported", lambda: True),
                  mock.patch.object(U.subprocess, "Popen", lambda cmd, **k: self.popen.append(cmd)),
                  mock.patch.object(U.threading, "Thread", mock.Mock())):
            p.start()
            self.addCleanup(p.stop)
        r = bare_router(lang="en")
        r._state = StateStore(self.d / "state.json")
        r._app_version = "2.31.0"
        r._github_repo = "TheDarkRoot/qBot"
        r._latest_tag = "v2.32.0"
        self.r = r

    def test_a_second_tap_is_busy_not_failed(self) -> None:
        r = self.r
        press = {"callback_query": {"id": "c", "from": {"id": 7}, "data": "up:go",
                                    "message": {"message_id": 5, "chat": {"id": 100, "type": "private"}}}}
        ctx = types.SimpleNamespace(cb_id="c", chat_id=100, msg_id=5, parts=["up", "go"])
        r._run_bg = lambda fn, *a: fn(*a)
        r._cb_up(ctx)
        self.assertEqual(len(self.popen), 1)
        r._cb_up(ctx)
        self.assertEqual(len(self.popen), 1)
        self.assertEqual(r._tg.calls[-1], ("answer", r._tr.t("update_busy_short"), True))
        self.assertTrue(press)

    def test_updater_lock_with_pid(self) -> None:
        lock = self.d / "lock"
        self.assertFalse(self.U._updater_running(lock))
        lock.mkdir()
        self.assertTrue(self.U._updater_running(lock), "an older updater without a PID file")
        (lock / "pid").write_text(str(os.getpid()))
        self.assertTrue(self.U._updater_running(lock))
        dead = os.posix_spawnp("true", ["true"], dict(os.environ))
        os.waitpid(dead, 0)
        (lock / "pid").write_text(str(dead))
        self.assertFalse(self.U._updater_running(lock), "the PID is gone: stale")
        (lock / "pid").write_text(str(os.getpid()))
        self.assertFalse(self.r._claim_update(), "a running updater blocks a new one")

    def test_busy_result_keeps_the_pending_report(self) -> None:
        r = self.r
        r._state.set("pending_update_report", {"chat_id": 100}, durable=True)
        (self.d / ".update_result.json").write_text(json.dumps({"status": "busy", "error": "Another update is already running",
                                                                  "time": time.time()}))
        with mock.patch.object(self.U.time, "sleep"):
            r._watch_update_result(100)
        self.assertIn(r._tr.t("update_busy").split("\n")[0], r.sent_msgs[-1][0])
        self.assertEqual(r._state.get("pending_update_report"), {"chat_id": 100})

    def test_old_results_are_ignored(self) -> None:
        r = self.r
        (self.d / ".update_result.json").write_text(json.dumps({"status": "failed", "error": "old", "time": time.time() - 3600}))
        with mock.patch.object(self.U.time, "sleep"), mock.patch.object(self.U, "range", lambda n: iter([0, 1]), create=True):
            r._watch_update_result(100, started=time.time())
        self.assertEqual(r.sent_msgs, [])

    def test_manual_rollback_report(self) -> None:
        r = self.r
        r._state.set("pending_update_report", {"chat_id": 100, "from_version": "2.32.0"}, durable=True)
        (self.d / ".update_result.json").write_text(json.dumps({"status": "manual_rollback", "error": "", "time": time.time()}))
        r.send_pending_update_report(qbt_ver="5.0.2")
        text = r.sent_msgs[-1][0]
        self.assertIn(r._tr.t("update_rollback_report", old_ver="v2.32.0", new_ver="v2.31.0", qbt_ver="5.0.2"), text)
        self.assertNotIn("Update Completed", text)

    def test_report_is_retried_until_telegram_answers(self) -> None:
        from telegram.client import TelegramNetworkError
        r = self.r
        r._state.set("pending_update_report", {"chat_id": 100, "from_version": "2.31.0", "started_at": time.time()}, durable=True)
        calls = {"n": 0}
        real_send = r._send_msg

        def flaky(chat_id: int, text: str, reply_markup: Any = None) -> Any:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise TelegramNetworkError("offline")
            return real_send(chat_id, text, reply_markup=reply_markup)
        r._send_msg = flaky
        with mock.patch.object(self.U, "REPORT_RETRY_SEC", 0), \
             mock.patch.object(self.U.threading, "Thread", lambda target, args, **k: types.SimpleNamespace(start=lambda: target(*args))):
            r.send_pending_update_report(qbt_ver="5.0")
        self.assertEqual(calls["n"], 3)
        self.assertIsNone(r._state.get("pending_update_report"), "removed once sent")


@unittest.skipUnless(os.name == "posix" and shutil.which("git") and shutil.which("sh"), "needs git and a POSIX sh")
class UpdaterShellTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = tmpdir()
        self.lock = self.base / "lock"
        self.env = dict(os.environ, QBOT_UPDATE_LOCK=str(self.lock), QBOT_INIT_SCRIPT="/bin/true", QBOT_SKIP_INIT_COPY="1",
                        HOME=str(self.base), GIT_CONFIG_NOSYSTEM="1")

    def _run_updater(self, inst: Path) -> dict[str, Any]:
        inst.mkdir(exist_ok=True)
        subprocess.run(["sh", str(ROOT / "deploy" / "qbot_update.sh"), "update", "v9.9.9", str(inst)], env=self.env, timeout=60)
        return json.loads((inst / ".update_result.json").read_text())

    def test_busy_and_stale_locks(self) -> None:
        self.lock.mkdir()
        (self.lock / "pid").write_text(str(os.getpid()))           # a live updater
        res = self._run_updater(self.base / "i1")
        self.assertEqual((res["status"], res["error"]), ("busy", "Another update is already running"))
        self.assertTrue(self.lock.is_dir(), "the other updater's lock is left alone")
        dead = subprocess.Popen(["true"])
        dead.wait()
        (self.lock / "pid").write_text(str(dead.pid))               # an updater that was killed
        res = self._run_updater(self.base / "i2")
        self.assertEqual(res["status"], "failed", "the stale lock was taken over (then: not a git install)")
        self.assertFalse(self.lock.exists(), "and released at the end")

    def _repo(self) -> tuple[Path, str, str]:
        repo = self.base / "qbot"
        repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=self.env, check=True, capture_output=True, text=True)
        git("init", "-q")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        (repo / "main.py").write_text('APP_VERSION = "1"\n')
        git("add", "-A")
        git("commit", "-qm", "old")
        old = git("rev-parse", "HEAD").stdout.strip()
        (repo / "main.py").write_text('APP_VERSION = "2"\n')
        git("commit", "-qam", "new")
        new = git("rev-parse", "HEAD").stdout.strip()
        return repo, old, new

    def _recover(self, repo: Path) -> None:
        env = dict(self.env, QBOT_DIR=str(repo), QBOT_RUN_DIR=str(self.base / "run"), QBOT_LOG_FILE=str(self.base / "qbot.log"))
        subprocess.run(["sh", str(ROOT / "deploy" / "S99qbot"), "recover"], env=env, check=True, timeout=60)

    def _head(self, repo: Path) -> str:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], env=self.env, capture_output=True, text=True).stdout.strip()

    def test_power_cut_during_an_update_is_undone_at_boot(self) -> None:
        repo, old, new = self._repo()
        (repo / ".update_journal").write_text(f"{old} {new} update\n")
        (repo / ".git" / "index.lock").write_text("")              # left by the interrupted checkout
        (repo / "main.py").write_text("half written")
        self._recover(repo)
        self.assertEqual(self._head(repo), old)
        self.assertEqual((repo / "main.py").read_text(), 'APP_VERSION = "1"\n')
        self.assertFalse((repo / ".update_journal").exists())
        self.assertEqual(json.loads((repo / ".update_result.json").read_text())["status"], "rolled_back")

    def test_an_update_that_already_started_fine_is_kept(self) -> None:
        repo, old, new = self._repo()
        (repo / ".update_journal").write_text(f"{old} {new} update\n")
        past = time.time() - 60
        os.utime(repo / ".update_journal", (past, past))
        (repo / ".qbot_ready").write_text("2\n")                    # the new version wrote its ready marker
        self._recover(repo)
        self.assertEqual(self._head(repo), new)
        self.assertFalse((repo / ".update_journal").exists())

    def test_not_while_the_updater_restarts_the_bot(self) -> None:
        repo, old, new = self._repo()
        (repo / ".update_journal").write_text(f"{old} {new} update\n")
        self.lock.mkdir()
        (self.lock / "pid").write_text(str(os.getpid()))
        self._recover(repo)
        self.assertEqual(self._head(repo), new)
        self.assertTrue((repo / ".update_journal").exists())

    def test_init_script_knows_its_install_dir(self) -> None:
        text = (ROOT / "deploy" / "S99qbot").read_text()
        self.assertEqual(text.count(":-/opt/share/qbot}"), 1, "install.sh and the updater put the real directory there")
        self.assertIn('sed "s|:-/opt/share/qbot}|:-$INSTALL_DIR}|"', (ROOT / "install.sh").read_text())
        self.assertNotIn("init.d/S99qbot.tmp", (ROOT / "deploy" / "qbot_update.sh").read_text() + (ROOT / "install.sh").read_text())
        self.assertIn('sed "s|:-/opt/share/qbot}|:-$DIR}|"', (ROOT / "deploy" / "qbot_update.sh").read_text())


class UpdatePanelTests(unittest.TestCase):
    def test_entware_button_present(self) -> None:
        r = full_router()
        with mock.patch.object(r, "_fetch_latest_github_version", return_value=(None, "offline")):
            _t, mk = r._render_update_panel()
        self.assertIn("op:ck", _cbs(mk))


if __name__ == "__main__":
    unittest.main()
