"""RSS feeds and auto-download rules with a live match preview."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core.formatters import truncate
from core.rss_match import collect_article_titles, preview_rule
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class RssMixin(FeatureBase):
    """RSS feeds and auto-download rules with a live match preview."""

    def render_rss_panel(self, chat_id: int, tab: str = "feeds") -> tuple[str, dict[str, Any]]:
        rows: list[list[dict[str, str]]] = [
            [
                {"text": f"{'• ' if tab == 'feeds' else ''}📡 {self._tr.t('rss_tab_feeds')}", "callback_data": "rs:fd"},
                {"text": f"{'• ' if tab == 'rules' else ''}🤖 {self._tr.t('rss_tab_rules')}", "callback_data": "rs:rl"},
            ]
        ]

        if tab == "rules":
            rules = self._qbt.get_rss_rules()
            names = sorted(rules.keys())[:14]
            with self._lock:
                self._rss_rules_cache[chat_id] = names
            if not names:
                text = self._tr.t("rss_rules_empty")
            else:
                lines = [self._tr.t("rss_rules_header", count=len(rules)), ""]
                for idx, rname in enumerate(names):
                    rd = rules.get(rname) or {}
                    en = bool(rd.get("enabled", True))
                    ic = "🟢" if en else "⚪"
                    must = escape_html(str(rd.get("mustContain") or "*"))
                    mnot = str(rd.get("mustNotContain") or "").strip()
                    cat = str(rd.get("assignedCategory") or "").strip()
                    extra = []
                    if mnot:
                        extra.append(f"🚫 <code>{escape_html(mnot)}</code>")
                    if cat:
                        extra.append(f"🏷 <code>{escape_html(cat)}</code>")
                    suffix = f"\n   {' | '.join(extra)}" if extra else ""
                    lines.append(f"{ic} <b>{idx + 1}. {escape_html(truncate(rname, 30))}</b> — <code>{must}</code>{suffix}")
                    rows.append(
                        [
                            {"text": f"{ic} {idx + 1}. {truncate(rname, 16)}", "callback_data": f"rs:rt:{idx}"},
                            {"text": f"👁 {self._tr.t('btn_rss_preview')}", "callback_data": f"rs:pv:{idx}"},
                            {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"rs:rd:{idx}"},
                        ]
                    )
                text = "\n".join(lines)
            rows.append([{"text": f"➕ {self._tr.t('btn_rss_add_rule')}", "callback_data": "rs:ra"}])
        else:
            items = self._qbt.get_rss_items(with_data=False)
            feed_names = sorted(items.keys())[:14]
            with self._lock:
                self._rss_feeds_cache[chat_id] = feed_names
            if not feed_names:
                text = self._tr.t("rss_empty")
            else:
                lines = [self._tr.t("rss_header", count=len(items)), ""]
                for idx, fname in enumerate(feed_names):
                    info = items[fname]
                    if isinstance(info, dict) and "url" in info:
                        lines.append(f"• <b>{idx + 1}. {escape_html(truncate(fname, 34))}</b>\n  <code>{escape_html(truncate(str(info['url']), 46))}</code>")
                    else:
                        lines.append(f"📁 <b>{idx + 1}. {escape_html(truncate(fname, 34))}</b>")
                    rows.append(
                        [{"text": f"🗑 {idx + 1}. {truncate(fname, 26)}", "callback_data": f"rs:fdl:{idx}"}]
                    )
                text = "\n".join(lines)
            rows.append([{"text": f"➕ {self._tr.t('btn_rss_add_feed')}", "callback_data": "rs:fa"}])

        rows.append(
            [
                self._btn_back("hb:tr"),
                self._btn_refresh("rs:rl" if tab == "rules" else "rs:fd"),
                self._btn_home(),
            ]
        )
        return text, {"inline_keyboard": rows}

    def _collect_feed_urls(self) -> list[str]:
        urls: list[str] = []

        def _walk(node: Any) -> None:
            if not isinstance(node, dict):
                return
            if "url" in node and isinstance(node["url"], str):
                urls.append(node["url"])
            else:
                for v in node.values():
                    _walk(v)

        _walk(self._qbt.get_rss_items(with_data=False))
        return urls

    def parse_rss_rule_line(self, raw: str) -> tuple[str, dict[str, Any]]:
        """Turn a 'RuleName | must contain [| must not contain | category]' line into a rule definition."""
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise ValueError(self._tr.t("err_rss_format"))
        rname = parts[0]
        rule_def = {
            "enabled": True,
            "mustContain": parts[1],
            "mustNotContain": parts[2] if len(parts) >= 3 else "",
            "useRegex": False,
            "affectedFeeds": self._collect_feed_urls(),
            "assignedCategory": parts[3] if len(parts) >= 4 else "",
            "savePath": "",
            "smartFilter": False,
        }
        return rname, rule_def

    def create_rss_rule_from_line(self, raw: str) -> str:
        rname, rule_def = self.parse_rss_rule_line(raw)
        self._qbt.set_rss_rule(rname, rule_def)
        return rname

    def render_rss_rule_preview(
        self, rname: str, rule_def: dict[str, Any], pending_id: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        """Show which of the latest RSS titles the rule matches."""
        try:
            titles = collect_article_titles(self._qbt.get_rss_items(with_data=True), limit=300)
        except QBittorrentError:
            titles = []
        matched, total = preview_rule(titles, rule_def)
        lines = [
            self._tr.t(
                "rss_preview_msg",
                name=escape_html(rname),
                must=escape_html(str(rule_def.get("mustContain") or "*")),
                mnot=escape_html(str(rule_def.get("mustNotContain") or "—")),
                category=escape_html(str(rule_def.get("assignedCategory") or "—")),
                matched=len(matched),
                total=total,
            )
        ]
        if total == 0:
            lines.append("")
            lines.append(self._tr.t("rss_preview_no_articles"))
        else:
            for title in matched[:10]:
                lines.append(f"• {escape_html(truncate(title, 70))}")
            if len(matched) > 10:
                lines.append(self._tr.t("rss_preview_more", count=len(matched) - 10))
            if not matched:
                lines.append("")
                lines.append(self._tr.t("rss_preview_none"))
            elif total >= 10 and len(matched) * 2 >= total:
                lines.append("")
                lines.append(self._tr.t("rss_preview_broad", pct=int(round(len(matched) * 100 / total))))
        rows: list[list[dict[str, str]]] = []
        if pending_id:
            rows.append(
                [
                    {"text": f"✅ {self._tr.t('btn_rss_save')}", "callback_data": f"rs:ok:{pending_id}"},
                    {"text": f"✏️ {self._tr.t('btn_rss_edit')}", "callback_data": "rs:ra"},
                ]
            )
            rows.append([self._btn_cancel("rs:rl")])
        else:
            rows.append([self._btn_back("rs:rl")])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _store_rss_pending(self, user_id: int, rname: str, rule_def: dict[str, Any]) -> str:
        pid = uuid.uuid4().hex[:6]
        now = time.monotonic()
        with self._lock:
            for key in [k for k, v in self._rss_pending.items() if now - v["created_at"] > 900]:
                self._rss_pending.pop(key, None)
            if len(self._rss_pending) >= 10:
                oldest = min(self._rss_pending, key=lambda k: self._rss_pending[k]["created_at"])
                self._rss_pending.pop(oldest, None)
            self._rss_pending[pid] = {"user_id": user_id, "name": rname, "rule": rule_def, "created_at": now}
        return pid

    def _handle_rss_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]
    ) -> None:
        sub = parts[1]
        if sub == "fd":
            text, markup = self.render_rss_panel(chat_id, tab="feeds")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "rl":
            text, markup = self.render_rss_panel(chat_id, tab="rules")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "fa":
            self._set_pending(chat_id, user_id, "rs:feed", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("rs:fd")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("rss_prompt_feed"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "ra":
            self._set_pending(chat_id, user_id, "rs:rule", msg_id, {"uid": user_id})
            mk = {"inline_keyboard": [[self._btn_cancel("rs:rl")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("rss_prompt_rule"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "fdl" and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                feeds = list(self._rss_feeds_cache.get(chat_id, []))
            if 0 <= idx < len(feeds):
                self._qbt.remove_rss_item(feeds[idx])
            text, markup = self.render_rss_panel(chat_id, tab="feeds")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("rss_removed", name=feeds[idx] if 0 <= idx < len(feeds) else ""))
        elif sub == "ok" and len(parts) >= 3:
            with self._lock:
                entry = self._rss_pending.pop(parts[2], None)
            if not entry:
                self._ack(cb_id, self._tr.t("rss_preview_expired"), alert=True)
                return
            self._qbt.set_rss_rule(entry["name"], entry["rule"])
            text, markup = self.render_rss_panel(chat_id, tab="rules")
            banner = self._tr.t("rss_rule_added", name=escape_html(entry["name"]))
            self._update_msg(chat_id, msg_id, f"{banner}\n\n{text}", reply_markup=markup)
            self._ack(cb_id)
        elif sub == "pv" and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                names = list(self._rss_rules_cache.get(chat_id, []))
            if not (0 <= idx < len(names)):
                self._ack(cb_id)
                return
            rd = self._qbt.get_rss_rules().get(names[idx]) or {}
            text, markup = self.render_rss_rule_preview(names[idx], rd)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub in ("rt", "rd") and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                names = list(self._rss_rules_cache.get(chat_id, []))
            if 0 <= idx < len(names):
                rname = names[idx]
                if sub == "rd":
                    self._qbt.remove_rss_rule(rname)
                    toast = self._tr.t("rss_rule_deleted", name=rname)
                else:
                    rules = self._qbt.get_rss_rules()
                    rd = dict(rules.get(rname) or {})
                    rd["enabled"] = not bool(rd.get("enabled", True))
                    self._qbt.set_rss_rule(rname, rd)
                    toast = self._tr.t("rss_rule_toggled", name=rname)
            else:
                toast = ""
            text, markup = self.render_rss_panel(chat_id, tab="rules")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, toast)
        else:
            self._ack(cb_id)

    def _cb_rs(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        self._handle_rss_callback(cb_id, chat_id, msg_id, user_id, parts)

    def _input_rs(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "rs:feed":
            banner = ""
            if not cancelled:
                toks = val.split(maxsplit=1)
                if not toks[0].startswith(("http://", "https://")):
                    raise ValueError(self._tr.t("err_url_scheme"))
                self._qbt.add_rss_feed(url=toks[0], path=toks[1].strip() if len(toks) > 1 else "")
                banner = self._tr.t("rss_added", name=escape_html(toks[1].strip() if len(toks) > 1 else toks[0])) + "\n\n"
            text, mk = self.render_rss_panel(chat_id, tab="feeds")
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return

        if field == "rs:rule":
            if cancelled:
                text, mk = self.render_rss_panel(chat_id, tab="rules")
                self._update_msg(chat_id, panel_msg_id, text, reply_markup=mk)
                return
            # Preview before saving: which of the latest titles match?
            rname, rule_def = self.parse_rss_rule_line(val)
            pid = self._store_rss_pending(int(meta.get("uid") or 0), rname, rule_def)
            text, mk = self.render_rss_rule_preview(rname, rule_def, pending_id=pid)
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=mk)
            return
