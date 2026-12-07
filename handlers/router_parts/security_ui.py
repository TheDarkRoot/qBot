"""Guvenlik arayuzu: ozel sohbet filtresi, PIN kapisi ve denetim kaydi panelleri."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Tuple

from core.config import ConfigError, update_config_values
from core.security import hash_pin, is_valid_pin_format
from handlers.router_parts.base import RouterContext
from telegram.client import escape_html


class SecurityUIMixin(RouterContext):
    """Guvenlik arayuzu: ozel sohbet filtresi, PIN kapisi ve denetim kaydi panelleri."""


    def _chat_allowed(self, chat: Any) -> bool:
        """Varsayilan: sadece ozel sohbet. Gruplar config'de telegram.allow_groups ile acilir."""
        if self._allow_groups:
            return True
        chat_type = str((chat or {}).get("type") or "private") if isinstance(chat, dict) else "private"
        return chat_type == "private"

    # ---- PIN ve denetim kaydi (v2.8.0) ----

    def _arm_input(self, chat_id: int, user_id: int, field: str, msg_id: int, meta: Dict[str, Any]) -> None:
        with self._lock:
            self._pending_inputs[chat_id] = {
                "user_id": user_id,
                "field": field,
                "msg_id": msg_id,
                "meta": meta,
                "created_at": time.monotonic(),
            }

    def _ask_pin(self, cb: Dict[str, Any], cb_id: str, chat_id: int, msg_id: int, user_id: int) -> None:
        locked = self._pin.locked_remaining_min(user_id)
        if locked:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("pin_locked", minutes=locked), show_alert=True)
            return
        self._arm_input(chat_id, user_id, "pin", msg_id, {"cb": cb})
        markup = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "mn:home"}]]}
        self._update_msg(chat_id, msg_id, self._tr.t("pin_prompt"), reply_markup=markup)
        self._tg.answer_callback_query(cb_id)

    def _consume_pin_input(
        self, chat_id: int, user_id: int, field: str, panel_msg_id: int, val: str, meta: Dict[str, Any]
    ) -> bool:
        cancel_mk = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "mn:home" if field == "pin" else "cf:pin"}]]}
        if val.lower() in ("/cancel", "/iptal", "-"):
            if field == "pin":
                text, markup = self._render_menu(is_admin=True)
            else:
                text, markup = self._render_pin_panel()
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True

        if field == "pinset":
            if not is_valid_pin_format(val):
                self._arm_input(chat_id, user_id, "pinset", panel_msg_id, meta)
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('pin_invalid_format')}\n\n{self._tr.t('pin_set_prompt')}", reply_markup=cancel_mk)
                return True
            new_hash = hash_pin(val)
            try:
                if self._config_path is not None:
                    update_config_values(self._config_path, {("security", "pin_hash"): new_hash})
            except ConfigError as exc:
                self._send_msg(chat_id, self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180])))
                return True
            self._cfg.setdefault("security", {})["pin_hash"] = new_hash
            self._pin.set_hash(new_hash)
            self._pin.check(user_id, val)  # PIN'i belirleyen admin hemen kilitsiz kalsin
            self._audit.record(user_id, "pin", "set")
            text, markup = self._render_pin_panel(self._tr.t("pin_set_ok"))
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True

        status, num = self._pin.check(user_id, val)
        if status == "ok":
            self._audit.record(user_id, "pin", "ok")
            cb = meta.get("cb")
            if isinstance(cb, dict):
                self._handle_callback(cb)
            return True
        if status == "wrong":
            self._audit.record(user_id, "pin", "wrong", f"left={num}")
            self._arm_input(chat_id, user_id, "pin", panel_msg_id, meta)
            self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('pin_wrong', left=num)}\n\n{self._tr.t('pin_prompt')}", reply_markup=cancel_mk)
            return True
        self._audit.record(user_id, "pin", "locked", f"min={num}")
        mk = {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}
        self._update_msg(chat_id, panel_msg_id, self._tr.t("pin_locked", minutes=num), reply_markup=mk)
        return True

    def _render_pin_panel(self, banner: str = "") -> Tuple[str, Dict[str, Any]]:
        text = self._tr.t(
            "pin_panel_msg",
            status=self._tr.t("on_label" if self._pin.enabled else "off_label"),
            grace=self._pin.grace_minutes,
        )
        if banner:
            text = f"{banner}\n\n{text}"
        rows: List[List[Dict[str, str]]] = [[{"text": f"🔐 {self._tr.t('btn_pin_set')}", "callback_data": "cf:pin:set"}]]
        if self._pin.enabled:
            rows.append([{"text": f"🗑 {self._tr.t('btn_pin_remove')}", "callback_data": "cf:pin:rm"}])
        rows.append([{"text": f"📜 {self._tr.t('btn_audit')}", "callback_data": "cf:aud"}])
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:sec"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return text, {"inline_keyboard": rows}

    def _render_audit_panel(self) -> Tuple[str, Dict[str, Any]]:
        lines = self._audit.tail(15)
        if lines:
            compact = []
            for ln in reversed(lines):
                parts = [x.strip() for x in ln.split("|")]
                if len(parts) >= 4:
                    ts = parts[0][5:16] if len(parts[0]) >= 16 else parts[0]
                    compact.append(" ".join([ts] + parts[1:]))
                else:
                    compact.append(ln)
            body = "<pre>" + escape_html("\n".join(compact))[:3500] + "</pre>"
            text = f"{self._tr.t('audit_title', count=len(lines))}\n\n{body}"
        else:
            text = f"{self._tr.t('audit_title', count=0)}\n\n{self._tr.t('audit_empty')}"
        rows = [[
            {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:sec"},
            {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "cf:aud:r"},
            {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
        ]]
        return text, {"inline_keyboard": rows}
