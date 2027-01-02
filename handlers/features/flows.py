"""/flows: the automation engine's hands (what it sees and does) and its panel in the chat."""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core import push
from core.filemanager import FileManagerError
from core.flows.engine import KEEP_ASKS, Engine
from core.flows.model import LEVELS
from core.formatters import truncate
from core.localize import per_recipient_language, recipients
from core.notify_buttons import app_rows, with_app
from handlers.features._shared import FeatureBase
from monitor.entware_ops import check_opkg_updates, run_opkg_upgrade
from telegram.client import TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

_GOALS = ("series", "disk", "repair", "night")
_MARK = {"done": "✅", "failed": "⚠️", "asked": "❓", "told": "👀", "trial": "🧪", "no": "✋", "late": "⌛", "limit": "🛑"}


def _tree_bytes(path: str, most: int = 200_000) -> int:
    """Size of a file or folder; a folder with very many entries is only counted in part."""
    if os.path.islink(path) or not os.path.isdir(path):
        try:
            return os.lstat(path).st_size
        except OSError:
            return 0
    total = seen = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            seen += 1
            if seen > most:
                return total
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return total


class FlowHands:
    """Everything the engine may look at or do, through the parts of the bot that do the same for a person."""

    def __init__(self, router: Any) -> None:
        self._r = router

    # ---- seeing ----

    def torrents(self) -> list[dict[str, Any]]:
        return list(self._r._qbt.get_torrents())

    def free(self) -> tuple[str, int | None]:
        auto = self._r._automation
        return auto.disk_guard_free_bytes() if auto is not None else ("", None)

    def same_disk(self, torrent: dict[str, Any], path: str) -> bool:
        return bool(self._r._automation._same_device(str(torrent.get("save_path") or path), path))

    def forecast_hours(self) -> float | None:
        found = self._r._automation.disk_forecast() if self._r._automation is not None else None
        hours = (found or {}).get("hours")
        return float(hours) if isinstance(hours, (int, float)) else None

    def traffic_pct(self) -> int | None:
        found = self._r._automation.traffic.cap_status() if self._r._automation is not None else None
        return int(found["pct"]) if found else None

    def offline(self) -> bool:
        return self._r._automation is not None and self._r._automation.wan.outage_since() is not None

    def qbt_down_min(self) -> float:
        return float(self._r._notifier.qbt_down_sec()) / 60 if self._r._notifier is not None else 0.0

    def pc_online(self, index: int) -> bool | None:
        pcs = self._r._pc_list()
        found = pcs[index].is_online(max_age=45) if index < len(pcs) else None
        return found if isinstance(found, bool) else None

    def pc_name(self, index: int) -> str:
        return str(self._r._pc_name(index))

    def search(self, query: str) -> list[dict[str, Any]]:
        return self._r._automation.find_torrents(query) if self._r._automation is not None else []

    def updates(self) -> list[dict[str, str]]:
        found = check_opkg_updates()
        return list(found.get("packages") or []) if found.get("ok") else []

    def _old(self, days: int) -> list[dict[str, Any]]:
        """Items that were put into the trash that long ago; their names begin with the time of it."""
        until, out = datetime.now().timestamp() - days * 86400, []
        for item in self._r._fm_trash_items() if self._r._fm_enabled else []:
            when = re.match(r"(\d{9,11})(?:_\d+)?__", str(item["name"]))
            if when and int(when[1]) <= until:
                out.append(item)
        return out

    def old_trash(self, days: int) -> tuple[int, int]:
        items = self._old(days)
        return len(items), sum(_tree_bytes(str(i["path"])) for i in items)

    def memory_kb(self) -> int:
        try:
            with open("/proc/meminfo", encoding="ascii") as fh:
                found = re.search(r"MemAvailable:\s+(\d+)", fh.read())
        except OSError:
            found = None
        return int(found[1]) if found else 1 << 30

    # ---- doing ----

    def do(self, act: dict[str, Any]) -> None:
        """One action. Whatever it raises is reported as a failure."""
        kind, r = act["k"], self._r
        hashes = [str(h) for h in act.get("h") or []]
        getattr(self, f"_do_{kind}", self._do_torrent)(act, hashes)
        r._audit.record("-", f"flow:{kind}", "ok", str(act.get("n") or act.get("v") or ""))

    def _do_torrent(self, act: dict[str, Any], hashes: list[str]) -> None:
        kind, qbt = act["k"], self._r._qbt
        if not hashes or not qbt.get_torrents(hashes=hashes):
            raise RuntimeError(self._r._tr.t("fl_gone"))
        if kind == "delete":
            qbt.delete_torrents(hashes, delete_files=bool(act["v"]))
        elif kind == "cat":
            if act["v"] not in qbt.get_categories():
                qbt.create_category(act["v"])
            qbt.set_category(hashes, act["v"])
        elif kind == "move":
            qbt.set_location(hashes, act["v"])
        else:
            {"pause": qbt.pause_torrents, "resume": qbt.resume_torrents, "recheck": qbt.recheck_torrents, "reannounce": qbt.reannounce_torrents}[kind](hashes)

    def _do_unpack(self, _act: dict[str, Any], hashes: list[str]) -> None:
        """Open what a finished torrent brought as an archive, beside it. The torrent and its files stay."""
        from core import unpack
        if not self._r._cfg_section("extras")["unpack"]:
            raise RuntimeError(self._r._tr.t("fl_unpack_off"))
        found = [path for t in self._r._qbt.get_torrents(hashes=hashes) for path in unpack.archives(str(t.get("content_path") or ""))]
        if not found:
            raise RuntimeError(self._r._tr.t("fl_no_archive"))

        def tick(_n: int) -> None:
            if self._r._shutdown_event.is_set():
                raise RuntimeError("stopped")
        for path in found:
            real = self._r._filemanager.resolve(path)
            try:
                unpack.unpack(real, os.path.dirname(real), tick)
            except unpack.UnpackError as exc:
                raise RuntimeError(self._r._tr.t(f"up_{exc}", name=os.path.basename(real))) from exc

    def _do_add(self, act: dict[str, Any], _hashes: list[str]) -> None:
        self._r._qbt.add_magnet(act["u"], save_path=act.get("path") or "", category=act.get("cat") or "")
        self._r._flows.took(act)

    def _do_tell(self, act: dict[str, Any], _hashes: list[str]) -> None:
        self._r._flow_send(f"🔔 {escape_html(act['v'])}", {"inline_keyboard": []}, "", False)

    def _do_pause_all(self, _act: dict[str, Any], _hashes: list[str]) -> None:
        self._r._qbt.pause_torrents("all")

    def _do_resume_all(self, _act: dict[str, Any], _hashes: list[str]) -> None:
        self._r._qbt.resume_torrents("all")

    def _slow(self, on: bool) -> None:
        if self._r._qbt.get_speed_limits_mode() is not on:
            self._r._qbt.toggle_speed_limits_mode()

    def _do_slow_on(self, _act: dict[str, Any], _hashes: list[str]) -> None:
        self._slow(True)

    def _do_slow_off(self, _act: dict[str, Any], _hashes: list[str]) -> None:
        self._slow(False)

    def _do_trash(self, act: dict[str, Any], _hashes: list[str]) -> None:
        errors = []
        for item in self._old(int(act["v"])):
            try:
                self._r._filemanager.purge(item["path"])
            except FileManagerError as exc:
                errors.append(str(exc))
        if errors:
            raise RuntimeError(errors[0])

    def _do_restart_qbt(self, _act: dict[str, Any], _hashes: list[str]) -> None:
        ok, text = self._r._restart_qbt()
        if not ok:
            raise RuntimeError(re.sub(r"<[^>]+>", "", text))

    def _do_opkg(self, _act: dict[str, Any], _hashes: list[str]) -> None:
        result = run_opkg_upgrade()
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error") or "opkg"))

    def _do_media(self, _act: dict[str, Any], _hashes: list[str]) -> None:
        server = self._r._md()
        ok, error = server.refresh_now() if server is not None else (False, "-")
        if not ok:
            raise RuntimeError(error)

    def _power(self, action: str, index: int) -> None:
        pc = self._r._pc(index) if index < len(self._r._pc_list()) else None
        if pc is None or (action == "wake" and not pc.configured()):
            raise RuntimeError(self._r._tr.t("fl_no_pc"))
        if action == "wake":
            pc.wake()
            return
        if pc.is_online(max_age=0):
            ok, out = pc.power(action)
            if not ok:
                raise RuntimeError(out)

    def _do_pc_wake(self, act: dict[str, Any], _hashes: list[str]) -> None:
        self._power("wake", act["v"])

    def _do_pc_sl(self, act: dict[str, Any], _hashes: list[str]) -> None:
        self._power("sl", act["v"])

    def _do_pc_off(self, act: dict[str, Any], _hashes: list[str]) -> None:
        self._power("off", act["v"])

    # ---- speaking ----

    def ask(self, ask: dict[str, Any]) -> None:
        self._r._flow_ask(ask)

    def tell(self, entry: dict[str, Any], important: bool) -> None:
        self._r._flow_tell(entry, important)


class FlowsMixin(FeatureBase):
    """The engine's messages and its panel."""

    _flows: Engine
    _flow_msgs: dict[str, list[tuple[int, int]]]   # question -> its messages

    @property
    def _chat_ids(self) -> list[int]:   # for core/localize.py: whom the engine's messages go to
        return self._auth.list_admins()

    def start_flows(self, stop: threading.Event) -> None:
        if self._notifier is not None:
            self._notifier.on_torrents = self._flows.feed
        if self._automation is not None:
            self._automation.flows = self._flows
        self._flows.start(stop)

    # ---- texts ----

    def _flow_words(self, key: str, values: dict[str, Any], html: bool = True) -> str:
        return self._tr.t(key, **{k: escape_html(str(v)) if html else str(v) for k, v in values.items()})

    def _flow_what(self, entry: dict[str, Any], html: bool = True) -> str:
        """What an entry is about, with the steps of a rule: "Rule X, torrent Y: pause, move"."""
        text = self._flow_words(str(entry["w"]), entry["v"], html)
        kinds = [a["k"] if isinstance(a, dict) else a for a in entry.get("acts") or entry.get("a") or []]
        if entry["src"].startswith("goal:") or not kinds:
            return text
        return f"{text}: {', '.join(self._tr.t(f'fl_a_{k}') for k in kinds)}"

    def _flow_why(self, entry: dict[str, Any], html: bool = True) -> str:
        return self._flow_words(str(entry["why"]), entry["wv"], html)

    @per_recipient_language
    def _flow_ask(self, ask: dict[str, Any]) -> None:
        t = self._tr.t
        yes = f"fw:{'yd' if ask['pin'] else 'y'}:{ask['id']}"
        rows = [[{"text": f"✅ {t('btn_fl_yes')}", "callback_data": yes}, {"text": f"✋ {t('btn_fl_no')}", "callback_data": f"fw:n:{ask['id']}"}]]
        self._flow_send(t("fl_ask", what=self._flow_what(ask), why=self._flow_why(ask)), {"inline_keyboard": rows}, "flows", False, silent=ask["src"] == "goal:night", ask_id=ask["id"])

    @per_recipient_language
    def _flow_tell(self, entry: dict[str, Any], important: bool) -> None:
        text = f"{_MARK.get(entry['s'], '🤖')} {self._tr.t('fl_s_' + entry['s'])}\n{self._flow_what(entry)}\n<i>{self._flow_why(entry)}</i>"
        if entry.get("e"):
            text += f"\n{self._tr.t('fl_error', error=escape_html(entry['e']))}"
        self._flow_send(text, {"inline_keyboard": []}, "flows", important)

    def _flow_send(self, text: str, markup: dict[str, Any], page: str, important: bool, silent: bool = False, ask_id: str = "") -> None:
        full = with_app(self._tr, page, markup) or markup
        push.CHANNEL.mirror(text, important, full)
        quiet = silent or not important and self._automation is not None and self._automation.is_quiet_now()
        for chat_id in recipients(self):
            try:
                sent = self._tg.send_message(chat_id, text, reply_markup=full if full.get("inline_keyboard") else None, disable_notification=quiet)
                if ask_id and isinstance(sent, dict) and sent.get("message_id"):
                    self._flow_msgs.setdefault(ask_id, []).append((chat_id, int(sent["message_id"])))
            except TelegramError as exc:
                self._logger.warning("Automation message to %s failed: %s", chat_id, exc)

    # ---- the panel ----

    def _render_flows(self) -> tuple[str, dict[str, Any]]:
        t, view = self._tr.t, self._flows.view()
        lines, rows = [t("fl_title"), ""], []
        for name in _GOALS:
            goal = view["goals"][name]
            state = t(f"fl_l_{goal['level']}") if goal["on"] else t("fl_off")
            lines.append(f"{'🟢' if goal['on'] else '⚪️'} <b>{t(f'fl_g_{name}')}</b>: {state}")
            rows.append([{"text": f"{'🟢' if goal['on'] else '⚪️'} {t(f'fl_g_{name}')}", "callback_data": f"fw:g:{name}"},
                         {"text": f"🎚 {t('fl_l_' + goal['level'])}", "callback_data": f"fw:l:{name}"}])
        if view["rules"]:
            lines += ["", f"<b>{t('fl_rules')}</b>"]
        for rule in view["rules"][:12]:
            lines.append(f"{'🟢' if rule['on'] else '⚪️'} {escape_html(rule['name'])}")
            rows.append([{"text": f"{'🟢' if rule['on'] else '⚪️'} {truncate(rule['name'], 30)}", "callback_data": f"fw:r:{rule['id']}"}])
        lines += ["", t("fl_hint")]
        if view["asks"]:
            rows.append([{"text": f"❓ {t('btn_fl_asks', count=len(view['asks']))}", "callback_data": "fw:asks"}])
            if sum(not a["pin"] for a in view["asks"]) > 1:
                rows.append([{"text": f"✅ {t('btn_fl_yes_all')}", "callback_data": "fw:ya"}])
        rows.append([{"text": f"🧾 {t('btn_fl_log')}", "callback_data": "fw:log"}])
        return "\n".join(lines), {"inline_keyboard": [*app_rows(self._tr, "flows"), *rows, [self._btn_back("cf:c:aut"), self._btn_home()]]}

    def _render_flow_log(self) -> tuple[str, dict[str, Any]]:
        rows = self._flows.view()["log"][:12]
        lines = [f"{_MARK.get(e['s'], '•')} {datetime.fromtimestamp(e['t']).strftime('%d.%m %H:%M')} {self._flow_what(e)}\n   <i>{self._flow_why(e)}</i>" for e in rows]
        return "\n".join([self._tr.t("fl_log_title"), "", *(lines or [self._tr.t("fl_log_empty")])]), {"inline_keyboard": [[self._btn_back("fw:m"), self._btn_home()]]}

    def _cmd_flows(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        text, markup = self._render_flows()
        self._send_panel(chat_id, text, reply_markup=markup)

    def _flow_goal(self, name: str, change: dict[str, Any]) -> None:
        goals = self._flows.config()["goals"]
        self._settings.save({("flows", "goals"): {**goals, name: {**goals[name], **change}}})

    def _cb_fw(self, ctx: CallbackCtx) -> None:
        sub, arg = ctx.sub, ctx.arg(2)
        if sub in ("y", "yd", "n") and arg:
            self._flow_answer(ctx, arg, sub)
            return
        if sub == "ya":
            self._ack(ctx.cb_id)
            self._audit.record(ctx.user_id, "flows:answer", "ok", "all")
            self._run_bg(self._flow_yes_all, ctx.chat_id, ctx.msg_id)
            return
        if sub == "asks":
            for ask in self._flows.view()["asks"][:5]:
                with self._tr.for_user(ctx.user_id):
                    yes = f"fw:{'yd' if ask['pin'] else 'y'}:{ask['id']}"
                    rows = [[{"text": f"✅ {self._tr.t('btn_fl_yes')}", "callback_data": yes}, {"text": f"✋ {self._tr.t('btn_fl_no')}", "callback_data": f"fw:n:{ask['id']}"}]]
                    self._send_msg(ctx.chat_id, self._tr.t("fl_ask", what=self._flow_what(ask), why=self._flow_why(ask)), reply_markup={"inline_keyboard": rows})
            self._ack(ctx.cb_id)
            return
        config = self._flows.config()
        if sub == "g" and arg in _GOALS:
            goal = config["goals"][arg]
            if arg == "series" and not goal["on"] and not goal["shows"]:
                self._ack(ctx.cb_id, self._tr.t("fl_no_shows"), alert=True)
                return
            self._flow_goal(arg, {"on": not goal["on"]})
            self._audit.record(ctx.user_id, f"flows:{arg}", "ok", "off" if goal["on"] else "on")
        elif sub == "l" and arg in _GOALS:
            level = LEVELS[(LEVELS.index(config["goals"][arg]["level"]) + 1) % len(LEVELS)]
            self._flow_goal(arg, {"level": level})
            self._audit.record(ctx.user_id, f"flows:{arg}", "ok", level)
        elif sub == "r":
            self._settings.save({("flows", "rules"): [{**r, "on": not r["on"]} if r["id"] == arg else r for r in config["rules"]]})
            self._audit.record(ctx.user_id, "flows:rule", "ok", arg)
        text, markup = self._render_flow_log() if sub == "log" else self._render_flows()
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id)

    def _flow_yes_all(self, chat_id: int, msg_id: int) -> None:
        """Yes to every open question; one that deletes something keeps waiting for its own answer."""
        done = [e for e in (self._flow_settle(a["id"], True) for a in self._flows.view()["asks"] if not a["pin"]) if e is not None]
        self._update_msg(chat_id, msg_id, "\n\n".join(self._flow_result(e) for e in done[:10]) or self._tr.t("fl_ask_gone"))

    def _flow_answer(self, ctx: CallbackCtx, ask_id: str, sub: str) -> None:
        ask = next((a for a in self._flows.view()["asks"] if a["id"] == ask_id), None)
        if ask is None or (sub == "y" and ask["pin"]):   # "yd" is the one that has been through the PIN
            self._ack(ctx.cb_id, self._tr.t("fl_ask_gone"), alert=True)
            return
        self._ack(ctx.cb_id)
        self._audit.record(ctx.user_id, "flows:answer", "ok" if sub != "n" else "no", str(ask["v"].get("name") or ask["n"] or ask["src"]))
        if sub == "n":
            self._flow_done(ctx.chat_id, ctx.msg_id, ask_id, False)
        else:
            self._run_bg(self._flow_done, ctx.chat_id, ctx.msg_id, ask_id, True)

    def _flow_done(self, chat_id: int, msg_id: int, ask_id: str, yes: bool) -> None:
        entry = self._flow_settle(ask_id, yes, (chat_id, msg_id))
        self._update_msg(chat_id, msg_id, self._tr.t("fl_ask_gone") if entry is None else self._flow_result(entry))

    def _flow_result(self, entry: dict[str, Any]) -> str:
        text = f"{_MARK.get(entry['s'], '🤖')} {self._tr.t('fl_s_' + entry['s'])}\n{self._flow_what(entry)}"
        return text + (f"\n{self._tr.t('fl_error', error=escape_html(entry['e']))}" if entry.get("e") else "")

    def _flow_settle(self, ask_id: str, yes: bool, here: tuple[int, int] | None = None) -> dict[str, Any] | None:
        """Answer a question, wherever it was answered. Its messages in the chats show what came of it."""
        entry = self._flows.answer(ask_id, yes)
        for chat_id, msg_id in self._flow_msgs.pop(ask_id, []):
            if entry is None or (chat_id, msg_id) == here:
                continue
            with self._tr.for_user(chat_id):
                try:
                    self._tg.edit_message_text(chat_id, msg_id, self._flow_result(entry))
                except TelegramError as exc:
                    self._logger.info("An answered question could not be updated in %s: %s", chat_id, exc)
        while len(self._flow_msgs) > KEEP_ASKS:   # of questions nobody answered
            self._flow_msgs.pop(next(iter(self._flow_msgs)))
        return entry
