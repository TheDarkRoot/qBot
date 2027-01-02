"""End-to-end test of deploy/qbot_update.sh (needs git + a POSIX sh)."""

import json
import os
import re
import shutil
import subprocess
import unittest

from tests.helpers import ROOT, tmpdir

FAKE_INIT = """#!/bin/sh
D="{dir}"; PID="{pid}"
case "$1" in
start) (cd "$D"; if [ -f CRASH ]; then sleep 1; exit 1; fi; sed -n 's/^APP_VERSION = "\\(.*\\)"/\\1/p' main.py > .qbot_ready; exec sleep 300) </dev/null >/dev/null 2>&1 & echo $! > "$PID";;
stop) [ -f "$PID" ] && kill $(cat "$PID") 2>/dev/null; rm -f "$PID"; true;;
restart) "$0" stop; sleep 0.3; "$0" start;;
status) [ -f "$PID" ] && kill -0 $(cat "$PID") 2>/dev/null;;
esac
"""

IGNORE = shutil.ignore_patterns(".git", "__pycache__", "tests", "logs", "*.pyc")


@unittest.skipUnless(os.name == "posix" and shutil.which("git") and shutil.which("sh"), "git ve POSIX sh gerekir")
class UpdaterEndToEnd(unittest.TestCase):
    def setUp(self):
        self.base = tmpdir()
        self.home = self.base / "home"; self.home.mkdir()
        self.bare = self.base / "bare.git"
        (self.home / ".gitconfig").write_text(
            "[user]\n\tname = t\n\temail = t@t\n[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n"
            f'[url "{self.bare}"]\n\tinsteadOf = https://github.com/test/qbot\n'
        )
        # Use the test's own gitconfig: point GIT_CONFIG_GLOBAL at it so the push rewrite (insteadOf ->
        # the local bare repo) applies even when the host sets GIT_CONFIG_GLOBAL in the environment.
        self.env = dict(os.environ, HOME=str(self.home), GIT_CONFIG_GLOBAL=str(self.home / ".gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1", QBOT_SKIP_INIT_COPY="1")
        self.git("init", "-q", "--bare", str(self.bare))
        self.src = self.base / "src"
        shutil.copytree(ROOT, self.src, ignore=IGNORE)
        # These scenarios use unsigned versions: an empty template instead of the repository's real key list.
        (self.src / "deploy" / "allowed_signers").write_text("# imza dogrulamasi kapali (test)\n", encoding="utf-8")
        self.git("init", "-q", cwd=self.src)
        self.release("2.7.0", first=True)
        self.git("remote", "add", "origin", "https://github.com/test/qbot", cwd=self.src)
        self.release("2.7.1")
        with (self.src / "core" / "formatters.py").open("a") as fh:
            fh.write("\nimport nonexistent_mod_xyz\n")
        self.release("2.7.2")                                  # cannot pass the import test
        self.git("checkout", "-q", "v2.7.1", "--", "core/formatters.py", cwd=self.src)
        (self.src / "CRASH").write_text("x")
        self.release("2.7.3")                                  # crashes at start-up
        (self.src / "CRASH").unlink()
        self.release("2.6.0")                                  # older version (downgrade test)
        self.release("2.8.0-beta.1")                           # a test release (beta channel)
        self.git("push", "-q", "origin", "main", "--tags", cwd=self.src)

        self.dir = self.base / "install"
        self.git("clone", "-q", "https://github.com/test/qbot", str(self.dir))
        self.git("checkout", "-q", "v2.7.0", cwd=self.dir)
        (self.dir / "config.json").write_text('{"secret": 1}')
        self.init = self.base / "S99qbot"
        self.init.write_text(FAKE_INIT.format(dir=self.dir, pid=self.base / "qbot.pid"))
        self.init.chmod(0o755)
        self.env["QBOT_INIT_SCRIPT"] = str(self.init)
        subprocess.run([str(self.init), "start"], env=self.env, check=True)

    def tearDown(self):
        subprocess.run([str(self.init), "stop"], env=self.env)
        shutil.rmtree("/tmp/qbot_update.lock", ignore_errors=True)

    def git(self, *args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def release(self, ver, first=False):
        main = self.src / "main.py"
        main.write_text(re.sub(r'APP_VERSION = "[0-9.]+"', f'APP_VERSION = "{ver}"', main.read_text()))
        self.git("add", "-A", cwd=self.src)
        self.git("commit", "-qm", ver, cwd=self.src)
        self.git("tag", f"v{ver}", cwd=self.src)

    def run_updater(self, mode, target):
        subprocess.run(["sh", str(self.dir / "deploy" / "qbot_update.sh"), mode, target, str(self.dir)], env=self.env, timeout=300)
        res_file = self.dir / ".update_result.json"
        res = json.loads(res_file.read_text()) if res_file.exists() else {}
        if res_file.exists():
            res_file.unlink()
        tag = subprocess.run(["git", "-C", str(self.dir), "describe", "--tags"], env=self.env, capture_output=True, text=True).stdout.strip()
        self.assertFalse((self.dir / ".update_journal").exists(), "the journal only exists while files are switched")
        self.assertFalse(os.path.exists("/tmp/qbot_update.lock"), "the lock is released")
        return tag, res

    def test_scenarios(self):
        tag, res = self.run_updater("update", "1.0;rm -rf /")
        self.assertEqual((tag, res.get("status")), ("v2.7.0", "failed"))
        tag, res = self.run_updater("update", "v9.9.9")
        self.assertIn("not found", res.get("error", ""))
        tag, res = self.run_updater("update", "v2.7.1")
        self.assertEqual(tag, "v2.7.1")
        tag, res = self.run_updater("update", "v2.7.2")
        self.assertEqual((tag, res.get("status")), ("v2.7.1", "failed"))
        self.assertIn("Import test failed", res["error"])
        tag, res = self.run_updater("update", "v2.7.3")
        self.assertEqual((tag, res.get("status")), ("v2.7.1", "rolled_back"))
        tag, res = self.run_updater("update", "v2.6.0")
        self.assertIn("Downgrade blocked", res.get("error", ""))
        tag, res = self.run_updater("rollback", "-")
        self.assertEqual((tag, res.get("status")), ("v2.7.0", "manual_rollback"))
        self.assertEqual(json.loads((self.dir / "config.json").read_text()), {"secret": 1})
        tag, res = self.run_updater("update", "v2.8.0-beta.1")
        self.assertEqual((tag, res.get("status")), ("v2.8.0-beta.1", None), res)
        tag, res = self.run_updater("update", "v2.7.1")       # 2.7.1 is older than the installed 2.8.0-beta.1
        self.assertIn("Downgrade blocked", res.get("error", ""))



@unittest.skipUnless(os.name == "posix" and shutil.which("git") and shutil.which("sh"), "git ve POSIX sh gerekir")
class SignedUpdaterEndToEnd(UpdaterEndToEnd):
    """v2.23.0: the tag signature is verified with deploy/allowed_signers of the installed version."""

    def setUp(self):
        from tests import sigtools as st

        self.st = st
        self.key_a, self.key_b = bytes(range(32)), bytes(range(1, 33))
        self.base = tmpdir()
        self.home = self.base / "home"; self.home.mkdir()
        self.bare = self.base / "bare.git"
        (self.home / ".gitconfig").write_text(
            "[user]\n\tname = t\n\temail = t@t\n[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n"
            f'[url "{self.bare}"]\n\tinsteadOf = https://github.com/test/qbot\n'
        )
        # Use the test's own gitconfig: point GIT_CONFIG_GLOBAL at it so the push rewrite (insteadOf ->
        # the local bare repo) applies even when the host sets GIT_CONFIG_GLOBAL in the environment.
        self.env = dict(os.environ, HOME=str(self.home), GIT_CONFIG_GLOBAL=str(self.home / ".gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1", QBOT_SKIP_INIT_COPY="1")
        self.git("init", "-q", "--bare", str(self.bare))
        self.src = self.base / "src"
        shutil.copytree(ROOT, self.src, ignore=IGNORE)
        signers = self.src / "deploy" / "allowed_signers"
        signers.write_text(st.signer_line(st.public_key(self.key_a)) + "\n")
        self.git("init", "-q", cwd=self.src)
        self.release("2.7.0")                                   # installed version: trusts key A only
        self.git("remote", "add", "origin", "https://github.com/test/qbot", cwd=self.src)
        self.release("2.7.1", key=self.key_a)                   # valid signature
        self.release("2.7.2")                                   # imzasiz
        self.release("2.7.3", key=self.key_b)                   # foreign key
        self.release("2.7.4", key=self.key_a, tamper=True)      # modified after signing
        with signers.open("a") as fh:                           # key rotation: B is added, signed with A
            fh.write(st.signer_line(st.public_key(self.key_b), "new@example.com") + "\n")
        self.release("2.7.5", key=self.key_a)
        self.release("2.7.6", key=self.key_b)                   # B is valid now too
        self.release("2.7.7")                                   # unsigned (emergency key test)
        self.git("push", "-q", "origin", "main", "--tags", cwd=self.src)

        self.dir = self.base / "install"
        self.git("clone", "-q", "https://github.com/test/qbot", str(self.dir))
        self.git("checkout", "-q", "v2.7.0", cwd=self.dir)
        self.init = self.base / "S99qbot"
        self.init.write_text(FAKE_INIT.format(dir=self.dir, pid=self.base / "qbot.pid"))
        self.init.chmod(0o755)
        self.env["QBOT_INIT_SCRIPT"] = str(self.init)
        subprocess.run([str(self.init), "start"], env=self.env, check=True)

    def release(self, ver, first=False, key=None, tamper=False):
        main = self.src / "main.py"
        main.write_text(re.sub(r'APP_VERSION = "[0-9.]+"', f'APP_VERSION = "{ver}"', main.read_text()))
        self.git("add", "-A", cwd=self.src)
        self.git("commit", "-qm", ver, cwd=self.src)
        if key is None:
            self.git("tag", f"v{ver}", cwd=self.src)
        else:
            self.st.make_signed_tag(self.src, f"v{ver}", key, self.env, tamper=tamper)

    def test_scenarios(self):
        tag, res = self.run_updater("update", "v2.7.2")
        self.assertEqual((tag, res.get("status")), ("v2.7.0", "failed"))
        self.assertIn("Signature check failed", res["error"])
        tag, res = self.run_updater("update", "v2.7.1")
        self.assertEqual((tag, res.get("status")), ("v2.7.1", None))
        for bad, why in (("v2.7.3", "unknown key"), ("v2.7.4", "does not match")):
            tag, res = self.run_updater("update", bad)
            self.assertEqual((tag, res.get("status")), ("v2.7.1", "failed"), bad)
            self.assertIn(why, res["error"])
        tag, res = self.run_updater("update", "v2.7.5")
        self.assertEqual(tag, "v2.7.5")
        tag, res = self.run_updater("update", "v2.7.6")   # key B is now trusted by the installed version
        self.assertEqual(tag, "v2.7.6")
        tag, res = self.run_updater("update", "v2.7.7")
        self.assertEqual((tag, res.get("status")), ("v2.7.6", "failed"))
        (self.dir / ".allow_unsigned_update").write_text("")
        tag, res = self.run_updater("update", "v2.7.7")   # the emergency file on the device
        self.assertEqual(tag, "v2.7.7")
        log = (self.dir / "logs" / "update.log").read_text()
        self.assertIn(".allow_unsigned_update exists", log)


if __name__ == "__main__":
    unittest.main()
