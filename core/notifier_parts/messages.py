"""The notifier's messages: torrent finished, seeding target, smart rules, summaries and delete offers.

Mixed into core.notifier.CompletionNotifier; each message is built in every recipient's language.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core import notify_buttons as nb
from core.formatters import fmt_num, format_hours_total, format_size, safe_category, truncate
from core.localize import per_recipient_language
from core.notifier_parts.context import NotifierContext
from telegram.client import escape_html


def _format_ts(ts: Any) -> str:
    try:
        val = int(ts or 0)
        if val <= 0:
            return "—"
        return datetime.fromtimestamp(val).strftime("%d.%m.%Y %H:%M")
    except (ValueError, OSError, OverflowError):
        return "—"


def _format_hours_duration(seconds: Any) -> str:
    return format_hours_total(seconds)


def _named(torrent: dict[str, Any]) -> str:
    return escape_html(torrent.get("name", "Unknown"))


class NotifierMessagesMixin(NotifierContext):
    def _app_first(self, torrent: dict[str, Any], markup: dict[str, Any] | None) -> dict[str, Any] | None:
        """The button that opens this torrent in the Mini App, above the others."""
        full = str(torrent.get("hash") or "").strip()
        return nb.with_app(self._tr, f"tor-{full}" if full else "", markup)

    @per_recipient_language
    def _send_delete_proposal(self, torrent: dict[str, Any], delete_files: bool) -> None:
        """Seeding target reached and the category rule says delete: ask, never delete on our own."""
        short_hash = str(torrent.get("hash", "")).strip()[:12]
        text = self._tr.t(
            "cg_delete_ask",
            name=_named(torrent),
            category=escape_html(str(torrent.get("category") or "")),
            ratio=fmt_num(float(torrent.get("ratio", 0.0) or 0.0), 2),
            files=self._tr.t("cg_with_files" if delete_files else "cg_keep_files"),
        )
        markup = {"inline_keyboard": [
            [{"text": f"🗑 {self._tr.t('btn_cg_delete')}", "callback_data": f"cg:dl:{short_hash}:{1 if delete_files else 0}"}],
            [{"text": f"✋ {self._tr.t('btn_cg_keep')}", "callback_data": f"cg:kp:{short_hash}"}],
        ]}
        self._broadcast(text, reply_markup=self._app_first(torrent, markup), critical=False)

    @per_recipient_language
    def _send_completion_notification(self, torrent: dict, moved_to: str = "") -> None:
        short_hash = str(torrent.get("hash", "")).strip()[:12]
        text = self._tr.t(
            "notify_completed",
            name=_named(torrent),
            size=format_size(torrent.get("size", 0)),
            ratio=fmt_num(float(torrent.get('ratio', 0.0)), 2),
            save_path=escape_html(torrent.get("save_path", "")),
        )
        if moved_to:
            text += "\n" + self._tr.t("cg_moved", path=escape_html(moved_to))
        markup = None
        if short_hash:
            markup = {
                "inline_keyboard": [
                    [
                        {"text": f"📋 {self._tr.t('btn_detail')}", "callback_data": f"nf:dt:{short_hash}"},
                        {"text": f"🧰 {self._tr.t('btn_manage')}", "callback_data": f"nf:tm:{short_hash}"},
                    ],
                    [
                        {"text": f"⏸ {self._tr.t('btn_pause')}", "callback_data": f"nf:ps:{short_hash}"},
                        {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"nf:dl:{short_hash}"},
                    ],
                ]
            }
        self._broadcast(text, reply_markup=self._app_first(torrent, markup), critical=False)

    @per_recipient_language
    def _send_completions(self, torrents: list[dict[str, Any]]) -> None:
        rows = [f"• <b>{escape_html(truncate(str(t.get('name') or '?'), 90))}</b> ({format_size(t.get('size', 0))})" for t in torrents[:12]]
        if len(torrents) > len(rows):
            rows.append(f"+{len(torrents) - len(rows)}")
        self._broadcast(self._tr.t("notify_completed_many", count=len(torrents), list="\n".join(rows)),
                        reply_markup=nb.with_app(self._tr, "list-done"), critical=False)

    @per_recipient_language
    def _send_smart_rule_notification(
        self, torrent: dict, reason_key: str, reason_val: str, auto_paused: bool = False
    ) -> None:
        short_hash = str(torrent.get("hash", "")).strip()[:12]
        reason_txt = self._tr.t(reason_key, val=escape_html(reason_val))
        text = self._tr.t(
            "smart_rule_alert_msg",
            reason=reason_txt,
            name=_named(torrent),
            size=format_size(torrent.get("size", 0)),
            ratio=fmt_num(float(torrent.get('ratio', 0.0)), 2),
            action=self._tr.t("smart_rule_action_paused" if auto_paused else "smart_rule_action_notified"),
        )
        first_btn = (
            {"text": f"▶️ {self._tr.t('btn_resume')}", "callback_data": f"nf:rs:{short_hash}"}
            if auto_paused
            else {"text": f"⏸ {self._tr.t('btn_pause')}", "callback_data": f"nf:ps:{short_hash}"}
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": f"📋 {self._tr.t('btn_detail')}", "callback_data": f"nf:dt:{short_hash}"},
                    {"text": f"🧰 {self._tr.t('btn_manage')}", "callback_data": f"nf:tm:{short_hash}"},
                ],
                [
                    first_btn,
                    {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"nf:dl:{short_hash}"},
                ],
            ]
        }
        self._broadcast(text, reply_markup=self._app_first(torrent, markup), critical=False)

    @per_recipient_language
    def _send_seed_target_notification(
        self, torrent: dict, target_hours: float, auto_paused: bool = False
    ) -> None:
        short_hash = str(torrent.get("hash", "")).strip()[:12]
        time_active = int(torrent.get("time_active", 0) or 0)
        seeding_time = int(torrent.get("seeding_time", 0) or 0)
        leech_time = max(0, time_active - seeding_time)
        hours_lbl = (
            str(int(target_hours)) if target_hours.is_integer() else fmt_num(target_hours, 1)
        )

        text = self._tr.t(
            "notify_seed_target",
            hours=hours_lbl,
            name=_named(torrent),
            size=format_size(torrent.get("size", 0)),
            uploaded=format_size(torrent.get("uploaded", 0)),
            ratio=fmt_num(float(torrent.get('ratio', 0.0)), 2),
            category=safe_category(torrent.get("category")),
            save_path=escape_html(torrent.get("save_path", "")),
            added=_format_ts(torrent.get("added_on")),
            completed=_format_ts(torrent.get("completion_on")),
            leech=_format_hours_duration(leech_time),
            seed=_format_hours_duration(seeding_time),
        )
        if auto_paused:
            text += "\n" + self._tr.t("notify_seed_autopaused")

        first_btn = (
            {"text": f"▶️ {self._tr.t('btn_resume')}", "callback_data": f"nf:rs:{short_hash}"}
            if auto_paused
            else {"text": f"⏸ {self._tr.t('btn_pause')}", "callback_data": f"nf:ps:{short_hash}"}
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": f"📋 {self._tr.t('btn_detail')}", "callback_data": f"nf:dt:{short_hash}"},
                    {"text": f"🧰 {self._tr.t('btn_manage')}", "callback_data": f"nf:tm:{short_hash}"},
                ],
                [
                    first_btn,
                    {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"nf:dl:{short_hash}"},
                ],
            ]
        }
        self._broadcast(text, reply_markup=self._app_first(torrent, markup), critical=False)

    SUMMARY_ITEMS = 10

    def _summary_lines(self, lines: list[str]) -> str:
        shown = lines[: self.SUMMARY_ITEMS]
        text = "\n".join(shown)
        if len(lines) > len(shown):
            text += "\n" + self._tr.t("rq_list_more", count=len(lines) - len(shown))
        return text

    @per_recipient_language
    def _send_seed_summary(self, events: list[tuple[dict[str, Any], bool]], target_hours: float) -> None:
        hours_lbl = str(int(target_hours)) if float(target_hours).is_integer() else fmt_num(target_hours, 1)
        lines = [
            f"• <b>{escape_html(str(item.get('name') or '?')[:60])}</b> — 🌱 {_format_hours_duration(item.get('seeding_time', 0))}"
            + (" ⏸" if paused else "")
            for item, paused in events
        ]
        text = self._tr.t("seed_catchup_msg", count=len(events), hours=hours_lbl, items=self._summary_lines(lines))
        paused_count = sum(1 for _item, paused in events if paused)
        if paused_count:
            text += "\n\n" + self._tr.t("catchup_paused", count=paused_count)
        self._broadcast(text, reply_markup=nb.with_nav(self._tr, [nb.LIST_SEED, nb.LIST_PAUSED]), critical=False)

    @per_recipient_language
    def _send_smart_summary(self, events: list[tuple[dict[str, Any], str, str, bool]]) -> None:
        lines = [
            f"• <b>{escape_html(str(item.get('name') or '?')[:60])}</b> — "
            f"{self._tr.t(reason_key, val=escape_html(reason_val))}" + (" ⏸" if paused else "")
            for item, reason_key, reason_val, paused in events
        ]
        text = self._tr.t("smart_catchup_msg", count=len(events), items=self._summary_lines(lines))
        paused_count = sum(1 for *_rest, paused in events if paused)
        if paused_count:
            text += "\n\n" + self._tr.t("catchup_paused", count=paused_count)
        self._broadcast(text, reply_markup=nb.with_nav(self._tr, [nb.LIST_SEED, nb.LIST_PAUSED]), critical=False)
