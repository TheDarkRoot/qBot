"""Category rules: move a torrent when it completes, offer to delete it after the seeding target.

Deletion is never automatic: when a torrent of a category with "delete after the seeding target"
reaches the target, the admins get a message with Delete / Keep buttons (handled here as cg:dl / cg:kp).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core.notifier import MAX_CATEGORY_RULES, clean_category_rules
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class CategoryRulesMixin(FeatureBase):
    """Category rules: move on completion, delete after the seeding target (with confirmation)."""

    def _cg_cfg(self) -> dict[str, Any]:
        nf = self._notifier
        if nf is not None:
            return nf.get_category_rules_config()
        sec = self._cfg_section("category_rules")
        return {"enabled": bool(sec["enabled"]), "rules": clean_category_rules(sec["rules"])}

    def _cg_save_rules(self, rules: list[dict[str, Any]]) -> None:
        self._save_cfg({("category_rules", "rules"): clean_category_rules(rules)})

    def render_category_rules_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        cfg = self._cg_cfg()
        lines = []
        for rule in cfg["rules"]:
            parts = []
            if rule["move_to"]:
                parts.append(t("cg_sum_move", path=escape_html(rule["move_to"])))
            if rule["delete_after_seed"]:
                parts.append(t("cg_sum_delete_files" if rule["delete_files"] else "cg_sum_delete"))
            lines.append(f"🏷 <b>{escape_html(rule['category'])}</b>: {' · '.join(parts) or t('cg_sum_none')}")
        seed_hours = float(getattr(self, "_seed_target_hours", 0) or 0)
        text = t("cg_panel_msg", status=t("on_label" if cfg["enabled"] else "off_label"),
                 rules="\n".join(lines) or t("cg_no_rules"))
        if seed_hours <= 0 and any(r["delete_after_seed"] for r in cfg["rules"]):
            text += "\n\n" + t("cg_no_seed_target")
        if banner:
            text = f"{banner}\n\n{text}"
        on = bool(cfg["enabled"])
        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'🏷' if on else '⏸'} {t('btn_cg_toggle')}: {t('on_label' if on else 'off_label')}", "callback_data": "cg:tg"}],
        ]
        for idx, rule in enumerate(cfg["rules"]):
            rows.append([{"text": f"✏️ {rule['category'][:40]}", "callback_data": f"cg:ed:{idx}"}])
        if len(cfg["rules"]) < MAX_CATEGORY_RULES:
            rows.append([{"text": f"➕ {t('btn_cg_add')}", "callback_data": "cg:new"}])
        rows.append([self._btn_back("cf:c:aut"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def render_category_rule_editor(self, idx: int, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        rules = self._cg_cfg()["rules"]
        if not (0 <= idx < len(rules)):
            return self.render_category_rules_panel()
        rule = rules[idx]
        text = t(
            "cg_editor_msg",
            category=escape_html(rule["category"]),
            move=escape_html(rule["move_to"]) if rule["move_to"] else t("off_label"),
            delete=t("on_label" if rule["delete_after_seed"] else "off_label"),
            files=t("cg_with_files" if rule["delete_files"] else "cg_keep_files"),
        )
        if banner:
            text = f"{banner}\n\n{text}"
        rows: list[list[dict[str, str]]] = [[{"text": f"📦 {t('btn_cg_move')}", "callback_data": f"cg:mv:{idx}"}]]
        if rule["move_to"]:
            rows[0].append({"text": f"🚫 {t('btn_cg_move_off')}", "callback_data": f"cg:mc:{idx}"})
        rows.append([{"text": f"🗑 {t('btn_cg_delete_rule')}: {t('on_label' if rule['delete_after_seed'] else 'off_label')}", "callback_data": f"cg:dt:{idx}"}])
        if rule["delete_after_seed"]:
            rows.append([{"text": f"📁 {t('cg_with_files' if rule['delete_files'] else 'cg_keep_files')}", "callback_data": f"cg:df:{idx}"}])
        rows.append([{"text": f"❌ {t('btn_cg_remove')}", "callback_data": f"cg:rm:{idx}"}])
        rows.append([self._btn_back("cg:m"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _cg_category_picker(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        used = {r["category"] for r in self._cg_cfg()["rules"]}
        try:
            cats = sorted(c for c in (self._qbt.get_categories() or {}) if c not in used)
        except QBittorrentError:
            cats = []
        with self._lock:
            self._cg_cats_cache[chat_id] = cats[:30]
        rows = [[{"text": f"🏷 {c[:40]}", "callback_data": f"cg:pk:{i}"}] for i, c in enumerate(cats[:30])]
        rows.append([self._btn_back("cg:m")])
        return (t("cg_pick_msg") if cats else t("cg_pick_empty")), {"inline_keyboard": rows}

    def _cb_cg(self, ctx: CallbackCtx) -> None:
        t = self._tr.t
        sub, chat_id, msg_id = ctx.sub, ctx.chat_id, ctx.msg_id
        if sub in ("dl", "kp"):
            self._cg_answer_delete(ctx)
            return
        rules = self._cg_cfg()["rules"]
        idx = ctx.num(2, -1)
        banner, view = "", "panel"
        if sub == "tg":
            self._save_cfg({("category_rules", "enabled"): not self._cg_cfg()["enabled"]})
            banner = t("settings_saved")
        elif sub == "new":
            text, markup = self._cg_category_picker(chat_id)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(ctx.cb_id)
            return
        elif sub == "pk":
            with self._lock:
                cats = list(self._cg_cats_cache.get(chat_id, []))
            if 0 <= idx < len(cats):
                rules.append({"category": cats[idx], "move_to": "", "delete_after_seed": False, "delete_files": False})
                self._cg_save_rules(rules)
                idx, view = len(self._cg_cfg()["rules"]) - 1, "editor"
        elif 0 <= idx < len(rules) and sub in ("ed", "mc", "dt", "df", "rm", "mv"):
            view = "editor"
            if sub == "mv":
                self._set_pending(chat_id, ctx.user_id, "cg:path", msg_id, {"idx": idx})
                self._update_msg(chat_id, msg_id, t("cg_prompt_path", category=escape_html(rules[idx]["category"])),
                                 reply_markup={"inline_keyboard": [[self._btn_cancel(f"cg:ed:{idx}")]]})
                self._ack(ctx.cb_id)
                return
            if sub == "mc":
                rules[idx]["move_to"] = ""
            elif sub == "dt":
                rules[idx]["delete_after_seed"] = not rules[idx]["delete_after_seed"]
            elif sub == "df":
                rules[idx]["delete_files"] = not rules[idx]["delete_files"]
            elif sub == "rm":
                rules.pop(idx)
                view = "panel"
            if sub != "ed":
                self._cg_save_rules(rules)
                banner = t("settings_saved")
        text, markup = self.render_category_rule_editor(idx, banner) if view == "editor" else self.render_category_rules_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id)

    def _cg_answer_delete(self, ctx: CallbackCtx) -> None:
        """Delete / Keep answer to a seeding-target deletion proposal."""
        t = self._tr.t
        torrent = self._find_by_short_hash(ctx.arg(2))
        if not torrent:
            self._update_msg(ctx.chat_id, ctx.msg_id, t("torrent_not_found"))
            self._ack(ctx.cb_id)
            return
        name = escape_html(str(torrent.get("name", "")))
        if ctx.sub == "kp":
            self._update_msg(ctx.chat_id, ctx.msg_id, t("cg_kept", name=name))
            self._ack(ctx.cb_id)
            return
        with_files = ctx.arg(3) == "1"
        self._qbt.delete_torrents(str(torrent["hash"]), delete_files=with_files)
        self._audit.record(ctx.user_id, "cg:delete", "files" if with_files else "keep_files", str(torrent.get("name", ""))[:80])
        self._update_msg(ctx.chat_id, ctx.msg_id, t("cg_deleted_files" if with_files else "cg_deleted", name=name))
        self._ack(ctx.cb_id, t("deleted_files" if with_files else "deleted_keep"))

    def _input_cg(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        idx = int(meta.get("idx", -1))
        banner = ""
        if not cancelled:
            path = val.strip()
            if not path or len(path) > 250 or any(ord(c) < 32 for c in path):
                raise ValueError(self._tr.t("cg_bad_path"))
            rules = self._cg_cfg()["rules"]
            if 0 <= idx < len(rules):
                rules[idx]["move_to"] = path
                self._cg_save_rules(rules)
                banner = self._tr.t("settings_saved")
        text, markup = self.render_category_rule_editor(idx, banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
