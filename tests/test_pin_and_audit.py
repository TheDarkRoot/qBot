"""PIN, actions that run again after the PIN, late answers and the audit log."""

from __future__ import annotations

import json
import threading
import time
import unittest
from typing import Any
from unittest import mock

from api.qbittorrent import QBittorrentError
from core.auth import AuthManager
from core.security import AuditLog, hash_pin
from core.state import StateStore
from tests import test_router_crawl as _RC
from tests.helpers import FakeChat, _MemState, bare_router, tmpdir, translator


class PinGuardTests(unittest.TestCase):
    def test_lockouts_double_persist_and_reset(self) -> None:
        import core.security as S
        pin_hash = S.hash_pin("482913")
        state = _MemState()
        clock = {"t": 1_000_000.0}
        with mock.patch.object(S.time, "time", lambda: clock["t"]):
            g = S.PinGuard(pin_hash, max_attempts=2, lock_min=15, state=state)
            self.assertEqual(g.check(7, "000000"), ("wrong", 1))
            self.assertEqual(g.check(7, "000000"), ("locked", 15))
            self.assertEqual(g.check(7, "482913")[0], "locked", "even the right PIN waits for the lock-out")
            self.assertIn("pin_locks", state.durable)
            restarted = S.PinGuard(pin_hash, max_attempts=2, lock_min=15, state=state)
            self.assertEqual(restarted.locked_remaining_min(7), 15, "a restart does not reset the lock-out")
            clock["t"] += 16 * 60
            restarted.check(7, "111111")
            self.assertEqual(restarted.check(7, "111111"), ("locked", 30), "the second lock-out is twice as long")
            clock["t"] += 31 * 60
            self.assertEqual(restarted.check(7, "482913"), ("ok", 0))
            self.assertEqual(state.get("pin_locks"), {}, "a correct PIN clears the record")

    def test_lock_time_is_capped(self) -> None:
        import core.security as S
        g = S.PinGuard(S.hash_pin("482913"), max_attempts=1, lock_min=60 * 20)
        self.assertEqual(g.check(1, "1"), ("locked", 1200))
        g._records[1]["until"] = 0
        self.assertEqual(g.check(1, "1"), ("locked", 24 * 60))

    def test_pin_format_and_critical_schedule_buttons(self) -> None:
        import core.security as S
        self.assertFalse(S.is_valid_pin_format("1234"))
        self.assertTrue(S.is_valid_pin_format("123456"))
        self.assertTrue(S.is_valid_pin_format("123456789012"))
        self.assertFalse(S.is_valid_pin_format("1234567890123"))
        self.assertTrue(S.verify_pin("1234", S.hash_pin("1234")), "PINs saved by older versions keep working")
        for parts in (["pc", "sb", "off"], ["pc", "sb", "sl"], ["pc", "st", "0"]):
            self.assertTrue(S.is_critical_callback(parts), parts)
        self.assertFalse(S.is_critical_callback(["pc", "sb", "wake"]))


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


ADMIN = _RC.ADMIN

PIN = "246813"

TR = translator("tr")


def _panel(tg: FakeChat, data: str, text: str = "PANEL") -> int:
    return int(tg.send_message(ADMIN, text, reply_markup={"inline_keyboard": [[{"text": "x", "callback_data": data}]]})["message_id"])


_n = [0]


def _press(r: Any, msg_id: int, data: str) -> None:
    _n[0] += 1
    r.handle_update({"callback_query": {"id": str(9000 + _n[0]), "from": {"id": ADMIN}, "data": data,
                                        "message": {"message_id": msg_id, "chat": {"id": ADMIN, "type": "private"}}}})


PROMPT = TR.t("pin_prompt")[:30]


def _prompts(tg: FakeChat) -> list[int]:
    return [k for k, m in tg.msgs.items() if PROMPT in m["text"]]


def _router(pin: str = PIN, sync_bg: bool = True) -> tuple[Any, FakeChat, Any]:
    import handlers.router as R
    d = tmpdir()
    save = d / "downloads"
    save.mkdir()
    cfg = d / "config.json"
    data: dict[str, Any] = {"telegram": {"bot_token": "1:a", "admin_ids": [ADMIN]}, "qbittorrent": {"url": "http://x", "password": "pw"}}
    if pin:
        data["security"] = {"pin_hash": hash_pin(pin)}
    cfg.write_text(json.dumps(data))
    tg = FakeChat()
    qbt = _RC.FakeQbt(str(save))
    qbt.deleted = []
    qbt.delete_torrents = lambda h, delete_files=False: (qbt.deleted.append((h, delete_files)),
                                                          setattr(qbt, "torrents", [t for t in qbt.torrents if t["hash"] != h]))
    r = R.BotRouter(tg=tg, qbt=qbt, auth=AuthManager([ADMIN], []), translator=translator("tr"), state=StateStore(d / "state.json"),
                    config_path=cfg, cfg=json.loads(cfg.read_text()), app_version="2.32.1", default_save_path=str(save),
                    disk_paths=[str(save)], smart_devices=[])
    r._audit = AuditLog(d / "audit.log")
    if sync_bg:
        r._run_bg = lambda fn, *a, **k: fn(*a)
    return r, tg, qbt


def _say(r: Any, tg: FakeChat, text: str) -> int:
    mid = tg.new("user", text)
    r.handle_update({"message": {"message_id": mid, "from": {"id": ADMIN}, "chat": {"id": ADMIN, "type": "private"}, "text": text}})
    return mid


class PinReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = mock.patch("time.sleep", lambda s: None)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_delete_with_files_result_replaces_the_prompt(self) -> None:
        r, tg, qbt = _router()
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")
        self.assertEqual(_prompts(tg), [panel])
        pin_mid = _say(r, tg, PIN)
        self.assertNotIn(pin_mid, tg.msgs)                          # the PIN itself is deleted
        self.assertEqual(qbt.deleted, [(_RC.H1, True)])
        self.assertEqual(_prompts(tg), [])                          # ... and so is the prompt
        self.assertIn("Sayfa", tg.msgs[panel]["text"])              # the list took its place
        self.assertFalse(any(str(a[0]).startswith("pin:") for a in tg.answers))   # no fake ids sent

    def test_prompt_on_a_new_message_is_used_by_the_action(self) -> None:
        r, tg, qbt = _router()
        sh = r._remember_hash(_RC.H2)
        offer = _panel(tg, f"cg:dl:{sh}:1", "delete proposal")
        tg.send_message(ADMIN, "a newer notification")
        _press(r, offer, f"cg:dl:{sh}:1")
        [prompt] = _prompts(tg)
        self.assertGreater(prompt, offer)
        self.assertNotIn(offer, tg.msgs)
        before = set(tg.msgs)
        _say(r, tg, PIN)
        self.assertEqual(_prompts(tg), [])
        self.assertIn("silindi", tg.msgs[prompt]["text"])            # the result is in the prompt's message
        self.assertEqual(set(tg.msgs) - before, set())              # no extra message

    def test_qbittorrent_error_after_the_pin_is_shown(self) -> None:
        r, tg, qbt = _router()
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")

        def timeout(*a: Any, **k: Any) -> None:
            raise QBittorrentError("qBittorrent did not answer (timeout)")
        qbt.delete_torrents = timeout
        _say(r, tg, PIN)
        self.assertEqual(_prompts(tg), [])
        self.assertIn("tamamlanamadı", tg.msgs[panel]["text"])
        self.assertIn("timeout", tg.msgs[panel]["text"])

    def test_list_error_after_a_successful_delete_is_shown(self) -> None:
        r, tg, qbt = _router()
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")
        r._render_list = mock.Mock(side_effect=QBittorrentError("qBittorrent is busy"))
        _say(r, tg, PIN)
        self.assertEqual(qbt.deleted, [(_RC.H1, True)])
        self.assertEqual(_prompts(tg), [])
        self.assertIn("busy", tg.msgs[panel]["text"])

    def test_notice_only_action_shows_its_notice(self) -> None:
        r, tg, _ = _router()
        self.assertTrue(r._setup_begin("qbt"))        # one is running already
        panel = _panel(tg, "su:go:q")
        _press(r, panel, "su:go:q")
        _say(r, tg, PIN)
        self.assertEqual(_prompts(tg), [])
        self.assertIn(TR.t("su_busy")[:20], tg.msgs[panel]["text"])
        self.assertEqual(tg.msgs[panel]["markup"]["inline_keyboard"][0][0]["callback_data"], "mn:home")

    def test_unexpected_error_is_logged_and_shown(self) -> None:
        r, tg, _ = _router()
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")
        r._run_delete_confirmed = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertLogs("qbot.router", "ERROR"):
            _say(r, tg, PIN)
        self.assertEqual(_prompts(tg), [])
        self.assertIn("boom", tg.msgs[panel]["text"])

    def test_background_jobs_are_waited_for(self) -> None:
        r, tg, _ = _router(sync_bg=False)
        self.addCleanup(r._executor.shutdown, False)
        gate = threading.Event()

        def edits(chat_id: int, msg_id: int) -> None:
            gate.wait(5)
            r._update_msg(chat_id, msg_id, "JOB RESULT")

        def only_notice(cb_id: str, chat_id: int, msg_id: int) -> None:
            gate.wait(5)
            r._ack(cb_id, "job notice", alert=True)

        for job, want in ((lambda ctx: r._run_bg(edits, ctx.chat_id, ctx.msg_id), "JOB RESULT"),
                          (lambda ctx: r._run_bg(only_notice, ctx.cb_id, ctx.chat_id, ctx.msg_id), "job notice")):
            gate.clear()
            r._pin._unlocked_until.clear()
            r._cb_wd = job
            panel = _panel(tg, "wd:rs")
            _press(r, panel, "wd:rs")
            _say(r, tg, PIN)
            self.assertEqual(tg.msgs[panel]["text"], TR.t("pin_ok_working"))   # the job is still running
            gate.set()
            deadline = time.monotonic() + 5
            while tg.msgs[panel]["text"] != want and time.monotonic() < deadline:
                threading.Event().wait(0.01)
            self.assertEqual(tg.msgs[panel]["text"], want)
            self.assertEqual(r._pin_replays().entries, {})

    def test_wrong_then_right_pin_after_a_new_message(self) -> None:
        r, tg, qbt = _router()
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")
        tg.send_message(ADMIN, "a notification arrives")
        _say(r, tg, "000000")
        [prompt] = _prompts(tg)                                     # the prompt moved below it
        self.assertIn("Kalan deneme", tg.msgs[prompt]["text"])
        _say(r, tg, PIN)
        self.assertEqual(_prompts(tg), [])
        self.assertIn("Sayfa", tg.msgs[prompt]["text"])
        self.assertEqual(qbt.deleted, [(_RC.H1, True)])

    def test_short_pin_hint_comes_after_the_result(self) -> None:
        r, tg, _ = _router(pin="1234")
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")
        _say(r, tg, "1234")
        self.assertIn("Sayfa", tg.msgs[panel]["text"])              # edited in place, not moved below the hint
        self.assertIn("4 haneli", tg.bot_texts()[-1])

    def test_every_protected_button_leaves_no_prompt(self) -> None:
        from core.security import CRITICAL_CALLBACKS
        tails = {"dc": ":0123456789ab:all:0", "cg": ":0123456789ab:1", "dk": ":x", "sv": ":restart:0",
                 ("us", "rm"): ":8", ("us", "op"): ":8", ("pf", "sw"): ":0", ("pf", "dl"): ":0", ("pc", "do"): ":wake:0",
                 ("pc", "del"): ":0", ("pc", "st"): ":0", ("pc", "sb", "off"): ":0", ("pc", "sb", "sl"): ":0"}
        asked = 0
        with mock.patch("subprocess.run", _RC._no_proc), mock.patch("subprocess.Popen", _RC._NoPopen), \
                mock.patch("urllib.request.urlopen", _RC._offline), mock.patch.object(threading.Thread, "start", lambda self: None):
            for rule in CRITICAL_CALLBACKS:
                data = ":".join(rule) + tails.get(rule, tails.get(rule[0], ""))  # type: ignore[call-overload]
                r, tg, _ = _router()
                r._remember_hash(_RC.H1)
                if rule[0] == "sh":
                    r._terminal.update_config(enabled=True)
                panel = _panel(tg, data)
                _press(r, panel, data)
                if not _prompts(tg):
                    continue                                         # answered with a notice before any PIN
                asked += 1
                _say(r, tg, PIN)
                self.assertEqual(_prompts(tg), [], f"{data}: the PIN prompt stayed")
        self.assertGreater(asked, 25)


class TerminalPinTests(unittest.TestCase):
    def test_terminal_prompt_and_a_terminal_switched_off_meanwhile(self) -> None:
        r, tg, _ = _router()
        r._terminal.update_config(enabled=True)
        panel = _panel(tg, "sh:o")
        tg.send_message(ADMIN, "a newer message")
        _press(r, panel, "sh:o")
        prompt = max(k for k, m in tg.msgs.items() if m["who"] == "bot")
        self.assertEqual(tg.msgs[prompt]["text"], TR.t("sh_pin_prompt"))
        self.assertEqual(r._pending_inputs[ADMIN]["msg_id"], prompt)  # armed on the message that asks
        r._terminal.update_config(enabled=False)
        _say(r, tg, PIN)
        self.assertNotEqual(tg.msgs[prompt]["text"], TR.t("sh_pin_prompt"))


class NotificationHourglassTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = mock.patch("time.sleep", lambda s: None)
        self.p.start()
        self.addCleanup(self.p.stop)

    def _hourglasses(self, tg: FakeChat) -> list[int]:
        return [k for k, m in tg.msgs.items() if m["text"].strip() == "⏳"]

    def test_hourglass_is_used_by_the_panel(self) -> None:
        r, tg, _ = _router(pin="")
        note = _panel(tg, "nw:ls:all:0", "notification")
        _press(r, note, "nw:ls:all:0")
        self.assertEqual(self._hourglasses(tg), [])
        self.assertIn("notification", tg.msgs[note]["text"])        # the notification is kept
        self.assertIn("Sayfa", tg.bot_texts()[-1])

    def test_hourglass_goes_when_the_panel_cannot_open(self) -> None:
        r, tg, qbt = _router(pin="")

        def down(*a: Any, **k: Any) -> None:
            raise QBittorrentError("qBittorrent is not answering")
        qbt.get_torrents = down
        note = _panel(tg, "nw:ls:all:0", "notification")
        _press(r, note, "nw:ls:all:0")
        self.assertEqual(self._hourglasses(tg), [])
        self.assertEqual(tg.answers[-1][1:], ("qBittorrent is not answering", True))   # told on the button
        self.assertEqual(tg.bot_texts(), ["notification"])

    def test_failing_background_job_reports_in_the_hourglass(self) -> None:
        r, tg, qbt = _router(pin="", sync_bg=False)
        self.addCleanup(r._executor.shutdown, False)

        def down(*a: Any, **k: Any) -> None:
            raise QBittorrentError("qBittorrent is not answering")
        qbt.get_torrents = down
        note = _panel(tg, "nw:bk:ex", "notification")
        _press(r, note, "nw:bk:ex")
        deadline = time.monotonic() + 5
        while not any("not answering" in t for t in tg.bot_texts()) and time.monotonic() < deadline:
            threading.Event().wait(0.01)
        self.assertTrue(any("tamamlanamadı" in t for t in tg.bot_texts()))
        self.assertEqual(self._hourglasses(tg), [])


class ExpiredInputTests(unittest.TestCase):
    def _expire(self, r: Any) -> None:
        for p in r._pending_inputs.values():
            p["created_at"] -= 3600

    def test_late_pin_is_deleted_and_the_prompt_says_so(self) -> None:
        r, tg, qbt = _router()
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")
        self._expire(r)
        pin_mid = _say(r, tg, PIN)
        self.assertNotIn(pin_mid, tg.msgs)                          # the secret does not stay in the chat
        self.assertEqual(qbt.deleted, [])                           # ... and nothing was deleted
        self.assertIn("Süre doldu", tg.msgs[panel]["text"])
        self.assertEqual(_prompts(tg), [])

    def test_late_command_is_handled_as_usual(self) -> None:
        r, tg, _ = _router()
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, f"dc:f:{sh}:all:0")
        _press(r, panel, f"dc:f:{sh}:all:0")
        self._expire(r)
        cmd = _say(r, tg, "/menu")
        self.assertIn(cmd, tg.msgs)
        self.assertEqual(_prompts(tg), [])
        self.assertGreater(len(tg.bot_texts()), 1)                  # the menu was opened

    def test_late_plain_reply_is_not_swallowed(self) -> None:
        r, tg, _ = _router(pin="")
        r._arm_input(ADMIN, ADMIN, "cg:path", _panel(tg, "x"), {"idx": 0})
        self._expire(r)
        self.assertFalse(r._consume_pending_input(ADMIN, ADMIN, tg.new("user", "/data"), "/data"))
        r._arm_input(ADMIN, ADMIN, "cg:path", _panel(tg, "x"), {"idx": 0})
        self._expire(r)
        mid = tg.new("user", "/opt/x")
        self.assertFalse(r._consume_pending_input(ADMIN, ADMIN, mid, "some text"))
        self.assertIn(mid, tg.msgs)


class FeatureInputRetryTests(unittest.TestCase):
    def test_rejected_answer_keeps_the_question_open(self) -> None:
        r, tg, _ = _router(pin="")
        question = _panel(tg, "x", "question")
        r._arm_input(ADMIN, ADMIN, "qh:start", question, {})
        _say(r, tg, "25:99")
        # v2.36: the validation error is shown inline on the same prompt (not a separate "failed" message)
        self.assertIn("geçerli", tg.bot_texts()[-1].lower())
        self.assertEqual(r._pending_inputs[ADMIN]["msg_id"], question)   # still listening
        _say(r, tg, "23:30")
        self.assertEqual(r._cfg["quiet_hours"]["start"], "23:30")
        self.assertNotIn(ADMIN, r._pending_inputs)

    def test_question_already_replaced_is_not_reopened(self) -> None:
        r, tg, _ = _router(pin="")
        question = _panel(tg, "x", "question")

        def replaces_then_fails(chat_id: int, field: str, msg_id: int, val: str, meta: Any, cancelled: bool) -> None:
            r._update_msg(chat_id, msg_id, "panel again")
            raise ValueError("bad")
        r._input_qh = replaces_then_fails
        r._arm_input(ADMIN, ADMIN, "qh:start", question, {})
        _say(r, tg, "x")
        self.assertNotIn(ADMIN, r._pending_inputs)
        self.assertEqual(r._pin_replays().entries, {})


class LiveViewTests(unittest.TestCase):
    def test_live_view_never_paints_over_a_newer_screen(self) -> None:
        import handlers.router_parts.torrents as TM
        r, tg, _ = _router(pin="")
        sh = r._remember_hash(_RC.H1)
        panel = _panel(tg, "x")
        started: list[threading.Thread] = []
        real = r._build_detail_view

        def build_while_a_button_is_pressed(*a: Any, **k: Any) -> Any:
            out = real(*a, **k)
            if started:
                r._stop_live_track(ADMIN)           # e.g. Delete pressed while the refresh is being built
            return out
        r._build_detail_view = build_while_a_button_is_pressed

        def keep(thread: threading.Thread) -> None:
            started.append(thread)
        with mock.patch.object(TM, "_LIVE_INTERVAL_SEC", 0.0), mock.patch.object(threading.Thread, "start", keep):
            r._start_live_track("", ADMIN, panel, sh, "all", 0, True)
            tg.msgs[panel]["text"] = "NEW SCREEN"
            started[0].run()
        self.assertEqual(tg.msgs[panel]["text"], "NEW SCREEN")


class PinOriginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = bare_router()

    def test_origin_maps_to_panel(self) -> None:
        self.assertEqual(self.r._pin_origin(["up", "go"]), "up:ck")
        self.assertEqual(self.r._pin_origin(["sv", "ac", "restart", "0"]), "sv:ls")
        self.assertEqual(self.r._pin_origin(["pc", "do", "off"]), "pc:m")
        self.assertEqual(self.r._pin_origin(["cf", "in", "pass"]), "cf:sec")
        self.assertEqual(self.r._pin_origin(["cf", "pin", "set"]), "cf:pin")
        self.assertEqual(self.r._pin_origin(["zz", "x"]), "mn:home")   # unknown -> main menu
        self.assertEqual(self.r._pin_origin(None), "mn:home")


class AuditDownloadTests(unittest.TestCase):
    def test_audit_file_is_sent(self) -> None:
        r = bare_router()
        from core.security import AuditLog
        r._audit = AuditLog(tmpdir() / "audit.log")
        r._audit.record(7, "pin", "ok")
        r._audit.record(7, "up:go", "ok")
        r._send_audit_file(100, "cb1")
        self.assertTrue(r._tg.docs, "a document should have been sent")
        self.assertIn(".log", r._tg.docs[-1]["filename"])
        self.assertIn(b"up:go", r._tg.docs[-1]["content"])


if __name__ == "__main__":
    unittest.main()
