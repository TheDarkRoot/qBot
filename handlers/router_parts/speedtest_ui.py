"""Speed test screen: run, sources, history and the automatic test (split from monitoring, v2.45.0)."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from handlers.features._shared import auto_hour
from handlers.router_parts.base import RouterContext
from telegram.client import TelegramError, escape_html

SPEEDTEST_SOURCE_GAP_SEC = 10   # settle time between providers in a multi-source speed test (v2.43.0, S5)


class SpeedtestMixin(RouterContext):
    """The 🚀 speed test panel and its scheduler."""

    def _toggle_speedtest_source(self, key: str) -> None:
        """Add/remove a provider from the scheduled-test source set (v2.43.0, S5). 'all' clears the specific
        selection so every provider is used."""
        from monitor.speedtest import provider_keys
        if key == "all":
            self._settings.save({("speedtest", "auto_sources"): []})
            return
        if key not in provider_keys():
            return
        cur = [str(s).lower() for s in (self._cfg_section("speedtest").get("auto_sources") or [])]
        cur = [c for c in cur if c != "all"]
        if key in cur:
            cur = [c for c in cur if c != key]
        else:
            cur.append(key)
        self._settings.save({("speedtest", "auto_sources"): cur})

    def _send_speedtest_record_file(self, chat_id: int, entry: dict[str, Any]) -> None:
        """Send one speed-test record as a readable .txt (v2.43.0, S6)."""
        when = str(entry.get("when") or "record").replace(":", "").replace(" ", "_")
        body = str(entry.get("report") or "—")
        # strip the HTML tags the report uses for Telegram so the file reads cleanly
        import re
        text = re.sub(r"<[^>]+>", "", body)
        try:
            self._tg.send_document(chat_id=chat_id, filename=f"speedtest-{when}.txt",
                                   content=text.encode("utf-8"), caption=self._tr.t("st_hist_download"))
        except TelegramError as exc:
            self._send_msg(chat_id, self._tr.t("fm_error", error=escape_html(str(exc)[:120])))

    def _run_speedtest_jobs(self, chat_id: int, source_keys: list[str] | None) -> None:
        """Run the test against one or several providers (v2.43.0, S4/S5). With several, each is tested in turn
        with a short settle gap between them, and each produces its own notification + history entry so past
        records keep every source separately (S6). Runs in a background worker, so the UI never blocks."""
        from monitor.speedtest import resolve_providers, run_speedtest
        # source_keys None -> one test with the built-in provider fallback; otherwise one job per chosen
        # provider ('all'/[] expands to every provider), each tested in turn.
        jobs: list[list[dict[str, Any]] | None] = [None] if source_keys is None else [[p] for p in resolve_providers(source_keys)]
        for i, provs in enumerate(jobs):
            res = run_speedtest(providers=provs)
            msg = self._format_speedtest_report(res)
            if res["ok"]:
                self._speedtest_record(res, msg)
            self._send_msg(chat_id, msg)   # standalone notification, not embedded in a menu
            if i + 1 < len(jobs):
                time.sleep(SPEEDTEST_SOURCE_GAP_SEC)   # let the line settle before the next provider

    # ---- Speed-test report, history and auto scheduler (v2.42.0, B4-B8) ----

    @staticmethod
    def _quality_bar(score: int) -> str:
        """A compact five-segment bar, colored by quality (v2.43.0, S3) — clearer than uniform circles."""
        fill = {0: 1, 1: 2, 2: 4, 3: 5}.get(score, 1)
        dot = {3: "🟢", 2: "🟢", 1: "🟡", 0: "🔴"}.get(score, "🔴")
        return f"{dot} " + "▰" * fill + "▱" * (5 - fill)

    def _format_speedtest_report(self, res: dict[str, Any]) -> str:
        """A visual report: speeds + per-use quality scores (B4/B5) + OS line (B7)."""
        t = self._tr.t
        if not res["ok"]:
            return t("speedtest_failed", error=escape_html(res.get("error") or "—"))
        ping = f"{res['ping_ms']:.0f}" if res["ping_ms"] >= 0 else "—"
        head = t("speedtest_result", down=f"{res['download_mbps']:.1f}", up=f"{res['upload_mbps']:.1f}" if res.get("bytes_up", 1) else "—",
                 ping=ping, server=escape_html(str(res.get("server") or "—")))
        scores = res.get("scores") or {}
        labels = {3: t("st_q_excellent"), 2: t("st_q_good"), 1: t("st_q_fair"), 0: t("st_q_poor")}
        lines = [head, "", t("st_quality_title")]
        # v2.43.1 (#F): label on its own line, bar + verdict on the next — visually balanced.
        for key, lk in (("browsing", "st_use_browsing"), ("streaming", "st_use_streaming"),
                        ("gaming", "st_use_gaming"), ("videocall", "st_use_videocall")):
            if key not in scores:
                continue   # not measured (e.g. no upload endpoint), so no verdict
            sc = int(scores[key])
            lines.append(f"{t(lk)}:")
            lines.append(f"{self._quality_bar(sc)} {labels.get(sc, labels[0])}")
        os_label = str(res.get("os") or "").strip()
        if os_label:
            lines += ["", t("st_os_line", os=escape_html(os_label))]
        return "\n".join(lines)

    def _speedtest_record(self, res: dict[str, Any], report: str) -> None:
        self._speedtest_history_add({
            "when": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "down": round(float(res["download_mbps"]), 1),
            "up": round(float(res["upload_mbps"]), 1),
            "ping": round(float(res["ping_ms"])) if res["ping_ms"] >= 0 else -1,
            "server": str(res.get("server") or ""),
            "scores": dict(res.get("scores") or {}),
            "report": report,
        })

    def _speedtest_history_add(self, entry: dict[str, Any]) -> None:
        if self._state is None:
            return
        hist = list(self._state.get("speedtest_history") or [])
        hist.insert(0, entry)
        keep = max(1, int(self._cfg_section("speedtest").get("history_keep", 20) or 20))
        del hist[keep:]
        self._state.set("speedtest_history", hist, durable=True)

    def _speedtest_history(self) -> list[dict[str, Any]]:
        return list((self._state.get("speedtest_history") if self._state is not None else None) or [])

    def _render_speedtest_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        from monitor.speedtest import PROVIDERS
        t = self._tr.t
        sources = ", ".join(str(p["name"]) for p in PROVIDERS)
        text = t("st_panel_msg") + "\n\n" + t("st_sources_line", sources=escape_html(sources))
        if banner:
            text = f"{banner}\n\n{text}"
        rows = [
            [{"text": f"⚡ {t('st_run_btn')}", "callback_data": "sz:go"}],
            [{"text": f"📑 {t('st_hist_btn')}", "callback_data": "sz:hl"},
             {"text": f"⏰ {t('st_auto_btn')}", "callback_data": "sz:au"}],
            [self._btn_back("hb:sy"), self._btn_refresh("sz:m"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _render_speedtest_sources(self) -> tuple[str, dict[str, Any]]:
        """Pick which site the manual test runs against (v2.43.0, S4): All, or one named provider."""
        from monitor.speedtest import PROVIDERS
        t = self._tr.t
        rows: list[list[dict[str, str]]] = [[{"text": f"⚡ {t('st_src_all')}", "callback_data": "sz:run:all"}]]
        pair: list[dict[str, str]] = []
        for p in PROVIDERS:
            key = str(p["name"]).lower()
            pair.append({"text": str(p["name"]), "callback_data": f"sz:run:{key}"})
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([self._btn_back("sz:m"), self._btn_home()])
        return t("st_src_prompt"), {"inline_keyboard": rows}

    def _render_speedtest_history(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        hist = self._speedtest_history()
        keep = int(self._cfg_section("speedtest").get("history_keep", 20) or 20)
        # S1: show the keep count, where records are stored, and how many exist now.
        store_path = str(getattr(self._state, "_path", "") or "state.json")
        lines = [t("st_hist_title"),
                 t("st_hist_keep", keep=keep),
                 t("st_hist_count", count=len(hist)),
                 t("st_hist_path", path=escape_html(store_path)), ""]
        if not hist:
            lines.append(t("st_hist_empty"))
        rows: list[list[dict[str, str]]] = []
        for i, e in enumerate(hist[:20]):
            ping = f"{int(e['ping'])}ms" if e.get("ping", -1) >= 0 else "—"
            src = str(e.get("server") or "")
            label = f"{e.get('when', '—')}" + (f" · {src}" if src else "") + f" · ⬇{e.get('down', 0)} ⬆{e.get('up', 0)} ⏱{ping}"
            rows.append([{"text": label, "callback_data": f"sz:hg:{i}"}])
        rows.append([{"text": f"🔢 {t('st_hist_setkeep')}", "callback_data": "sz:hk"}])
        rows.append([self._btn_back("sz:m"), self._btn_refresh("sz:hl"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_speedtest_auto(self) -> tuple[str, dict[str, Any]]:
        from monitor.speedtest import PROVIDERS
        t = self._tr.t
        sec = self._cfg_section("speedtest")
        on = bool(sec.get("auto_enabled"))
        freq = str(sec.get("auto_frequency") or "weekly")
        hour = auto_hour(sec)
        chosen = [str(s).lower() for s in (sec.get("auto_sources") or [])]
        freq_lbl = {"daily": t("smart_auto_daily"), "weekly": t("smart_auto_weekly"),
                    "monthly": t("smart_auto_monthly")}.get(freq, freq)
        src_lbl = t("st_src_all") if (not chosen or "all" in chosen) else ", ".join(
            str(p["name"]) for p in PROVIDERS if str(p["name"]).lower() in chosen)
        text = t("st_auto_msg", status=t("on_label" if on else "off_label"), freq=freq_lbl, hour=f"{hour:02d}:00") \
            + "\n" + t("st_auto_sources", sources=escape_html(src_lbl or "—"))
        rows = [
            [{"text": f"{'🟢' if on else '⚪'} {t('smart_auto_toggle')}", "callback_data": "sz:at"}],
            [{"text": f"{'• ' if freq == 'daily' else ''}{t('smart_auto_daily')}", "callback_data": "sz:af:daily"},
             {"text": f"{'• ' if freq == 'weekly' else ''}{t('smart_auto_weekly')}", "callback_data": "sz:af:weekly"},
             {"text": f"{'• ' if freq == 'monthly' else ''}{t('smart_auto_monthly')}", "callback_data": "sz:af:monthly"}],
            [{"text": f"🕐 {t('smart_auto_sethour')}", "callback_data": "sz:ah"}],
        ]
        # S5: multi-select sources — tap to toggle; "All" clears the specific selection.
        all_on = not chosen or "all" in chosen
        rows.append([{"text": f"{'• ' if all_on else ''}⚡ {t('st_src_all')}", "callback_data": "sz:as:all"}])
        pair: list[dict[str, str]] = []
        for p in PROVIDERS:
            key = str(p["name"]).lower()
            mark = "• " if (not all_on and key in chosen) else ""
            pair.append({"text": f"{mark}{p['name']}", "callback_data": f"sz:as:{key}"})
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([self._btn_back("sz:m"), self._btn_refresh("sz:au"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _speedtest_auto_tick(self, now: datetime) -> None:
        """Start a scheduled speed test when one is due (B8). Called from the power-schedule loop;
        guarded by a per-day last-run date so the test runs at most once per due day."""
        sec = self._cfg_section("speedtest")
        if not sec.get("auto_enabled"):
            return
        if now.hour != auto_hour(sec):
            return
        today = now.strftime("%Y-%m-%d")
        if str(sec.get("auto_last_run") or "") == today:
            return
        freq = str(sec.get("auto_frequency") or "weekly")
        if freq == "weekly" and now.weekday() != 0:      # Mondays
            return
        if freq == "monthly" and now.day != 1:           # 1st of the month
            return
        self._settings.save({("speedtest", "auto_last_run"): today})
        admins = self._auth.list_admins()
        chat = admins[0] if admins else 0
        if chat:
            sources = [str(s).lower() for s in (sec.get("auto_sources") or [])] or None
            self._run_bg(self._run_speedtest_jobs, chat, sources)

    def _handle_speedtest_callback(self, ctx: Any) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        sub = parts[1] if len(parts) > 1 else "m"
        toast: str | None = None
        if sub == "go":   # S4: let the user choose the source before running
            text, markup = self._render_speedtest_sources()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        if sub == "run" and len(parts) > 2:
            key = parts[2]
            keys = ["all"] if key == "all" else [key]
            self._run_bg(self._run_speedtest_jobs, chat_id, keys)
            text, markup = self._render_speedtest_panel(self._tr.t("st_started"))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("speedtest_running"))
            return
        if sub == "hg" and len(parts) > 2 and parts[2].isdigit():
            hist = self._speedtest_history()
            i = int(parts[2])
            if 0 <= i < len(hist):
                mk = {"inline_keyboard": [[{"text": f"⬇️ {self._tr.t('st_hist_download')}", "callback_data": f"sz:hd:{i}"}],
                                          [self._btn_back("sz:hl"), self._btn_home()]]}
                self._update_msg(chat_id, msg_id, str(hist[i].get("report") or "—"), reply_markup=mk)
            self._ack(cb_id)
            return
        if sub == "hd" and len(parts) > 2 and parts[2].isdigit():   # S6: download a record as a text file
            hist = self._speedtest_history()
            i = int(parts[2])
            if 0 <= i < len(hist):
                self._run_bg(self._send_speedtest_record_file, chat_id, dict(hist[i]))
            self._ack(cb_id, self._tr.t("fm_sending"))
            return
        if sub == "as" and len(parts) > 2:   # S5: toggle an auto-test source
            self._toggle_speedtest_source(parts[2])
            text, markup = self._render_speedtest_auto()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        if sub == "at":
            new = not bool(self._cfg_section("speedtest").get("auto_enabled"))
            self._settings.save({("speedtest", "auto_enabled"): new})
            toast = self._tr.t("on_label" if new else "off_label")
            text, markup = self._render_speedtest_auto()
        elif sub == "af" and len(parts) > 2 and parts[2] in ("daily", "weekly", "monthly"):
            self._settings.save({("speedtest", "auto_frequency"): parts[2]})
            text, markup = self._render_speedtest_auto()
        elif sub == "ah":
            self._arm_input(chat_id, ctx.user_id, "speedtest_hour", msg_id, {})
            self._update_msg(chat_id, msg_id, self._tr.t("smart_auto_prompt_hour"),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("sz:au")]]})
            self._ack(cb_id)
            return
        elif sub == "hk":
            self._arm_input(chat_id, ctx.user_id, "speedtest_keep", msg_id, {})
            self._update_msg(chat_id, msg_id, self._tr.t("smart_hist_prompt_keep"),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("sz:hl")]]})
            self._ack(cb_id)
            return
        elif sub == "hl":
            text, markup = self._render_speedtest_history()
        elif sub == "au":
            text, markup = self._render_speedtest_auto()
        else:
            text, markup = self._render_speedtest_panel()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _consume_speedtest_hour_input(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        if val.lower() not in ("/cancel", "/iptal"):
            raw = val.strip()
            if not raw.isdigit() or not (0 <= int(raw) <= 23):
                self._arm_input(chat_id, user_id, "speedtest_hour", panel_msg_id, {})
                self._update_msg(chat_id, panel_msg_id,
                                 f"{self._tr.t('smart_auto_hour_invalid')}\n\n{self._tr.t('smart_auto_prompt_hour')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("sz:au")]]})
                return True
            self._settings.save({("speedtest", "auto_hour"): int(raw)})
        text, markup = self._render_speedtest_auto()
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True

    def _consume_speedtest_keep_input(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        if val.lower() not in ("/cancel", "/iptal"):
            raw = val.strip()
            if not raw.isdigit() or not (1 <= int(raw) <= 200):
                self._arm_input(chat_id, user_id, "speedtest_keep", panel_msg_id, {})
                self._update_msg(chat_id, panel_msg_id,
                                 f"{self._tr.t('smart_hist_keep_invalid')}\n\n{self._tr.t('smart_hist_prompt_keep')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("sz:hl")]]})
                return True
            self._settings.save({("speedtest", "history_keep"): int(raw)})
        text, markup = self._render_speedtest_history()
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True
