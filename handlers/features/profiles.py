"""Multi-server qBittorrent profiles."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentAuthError, QBittorrentError
from core.config import ConfigError
from core.formatters import truncate
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class ProfilesMixin(FeatureBase):
    """Multi-server qBittorrent profiles."""

    def _get_profiles(self) -> tuple[str, list[dict[str, Any]]]:
        sc = self._cfg_section("servers")
        active = str(sc.get("active") or "default").strip()
        raw_list = sc.get("profiles")
        profiles: list[dict[str, Any]] = [p for p in raw_list if isinstance(p, dict) and p.get("name") and p.get("url")] if isinstance(raw_list, list) else []
        if not profiles:
            info = self._qbt.get_connection_info()
            profiles = [
                {
                    "name": "default",
                    "url": info["url"],
                    "username": info["username"],
                    "password": str((self._cfg.get("qbittorrent") or {}).get("password", "")),
                    "save_path": self._default_save_path,
                    "verify_ssl": bool(info.get("verify_ssl", False)),
                }
            ]
        return active, profiles

    def render_profiles_panel(self) -> tuple[str, dict[str, Any]]:
        active, profiles = self._get_profiles()
        info = self._qbt.get_connection_info()
        lines = [self._tr.t("pf_panel_msg", active=escape_html(active), url=escape_html(info["url"])), ""]
        rows: list[list[dict[str, str]]] = []
        for idx, p in enumerate(profiles[:10]):
            is_cur = p["name"] == active and p["url"].rstrip("/") == info["url"].rstrip("/")
            ic = "🟢" if is_cur else "⚪"
            is_https = str(p["url"]).lower().startswith("https://")
            ssl_on = bool(p.get("verify_ssl", False))
            ssl_lbl = self._tr.t("pf_ssl_http") if not is_https else self._tr.t("pf_ssl_on" if ssl_on else "pf_ssl_off")
            lines.append(f"{ic} <b>{idx + 1}. {escape_html(p['name'])}</b> — <code>{escape_html(p['url'])}</code>\n     {ssl_lbl}")
            btn_row = [{"text": f"{ic} {truncate(p['name'], 18)}", "callback_data": f"pf:sw:{idx}"}]
            if is_https:
                btn_row.append({"text": f"{'🔐' if ssl_on else '⚠️'} {self._tr.t('btn_pf_ssl')}", "callback_data": f"pf:ssl:{idx}"})
            if len(profiles) > 1 and not is_cur:
                btn_row.append({"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"pf:dl:{idx}"})
            rows.append(btn_row)
        rows.append([{"text": f"➕ {self._tr.t('btn_pf_add')}", "callback_data": "pf:add"}])
        rows.append([self._btn_back("cf:c:sec"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _toggle_profile_ssl(self, cb_id: str, chat_id: int, msg_id: int, idx: int) -> None:
        """Toggle the profile's SSL certificate verification; applied live to the active profile."""
        active, profiles = self._get_profiles()
        if not (0 <= idx < len(profiles)):
            self._ack(cb_id)
            return
        target = profiles[idx]
        if not str(target["url"]).lower().startswith("https://"):
            self._ack(cb_id, self._tr.t("pf_ssl_http"), alert=True)
            return
        new_val = not bool(target.get("verify_ssl", False))
        info = self._qbt.get_connection_info()
        is_cur = target["name"] == active and target["url"].rstrip("/") == info["url"].rstrip("/")
        updates: dict[tuple[str, str], Any] = {}
        if is_cur:
            try:
                self._qbt.test_and_update_credentials(verify_ssl=new_val)
            except (QBittorrentAuthError, QBittorrentError) as exc:
                self._ack(cb_id, self._tr.t("pf_ssl_fail", error=str(exc)[:140]), alert=True)
                return
            updates[("qbittorrent", "verify_ssl")] = new_val
        target["verify_ssl"] = new_val
        updates[("servers", "profiles")] = profiles
        try:
            self._save_cfg(updates)
        except ConfigError as exc:
            self._ack(cb_id, str(exc)[:180], alert=True)
            return
        t, mk = self.render_profiles_panel()
        self._update_msg(chat_id, msg_id, t, reply_markup=mk)
        self._ack(cb_id, self._tr.t("pf_ssl_toggled", name=target["name"], status=self._tr.t("on_label" if new_val else "off_label")))

    def _cb_pf(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            t, mk = self.render_profiles_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "add":
            self._set_pending(chat_id, user_id, "pf:add", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("pf:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("pf_prompt_add"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "ssl" and len(parts) >= 3 and parts[2].isdigit():
            self._toggle_profile_ssl(cb_id, chat_id, msg_id, int(parts[2]))
        elif sub in ("sw", "dl") and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            active, profiles = self._get_profiles()
            if not (0 <= idx < len(profiles)):
                self._ack(cb_id)
                return
            target = profiles[idx]
            if sub == "dl":
                if len(profiles) > 1 and target["name"] != active:
                    profiles.pop(idx)
                    self._save_cfg({("servers", "profiles"): profiles})
                t, mk = self.render_profiles_panel()
                self._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._ack(cb_id, self._tr.t("pf_deleted", name=target["name"]))
            else:
                try:
                    ver = self._qbt.test_and_update_credentials(
                        base_url=target["url"],
                        username=target.get("username", "admin"),
                        password=target.get("password", ""),
                        verify_ssl=bool(target.get("verify_ssl", False)),
                    )
                    sp = str(target.get("save_path") or "").strip()
                    self._default_save_path = sp
                    if self._automation is not None:
                        self._automation.set_default_save_path(sp)
                    self._save_cfg(
                        {
                            ("servers", "active"): target["name"],
                            ("servers", "profiles"): profiles,
                            ("qbittorrent", "url"): target["url"],
                            ("qbittorrent", "username"): target.get("username", "admin"),
                            ("qbittorrent", "password"): target.get("password", ""),
                            ("qbittorrent", "verify_ssl"): bool(target.get("verify_ssl", False)),
                            ("qbittorrent", "default_save_path"): sp,
                        }
                    )
                    t, mk = self.render_profiles_panel()
                    self._update_msg(chat_id, msg_id, t, reply_markup=mk)
                    self._ack(cb_id, self._tr.t("pf_switched", name=target["name"], ver=ver))
                except (QBittorrentAuthError, QBittorrentError, ConfigError) as exc:
                    self._ack(cb_id, self._tr.t("pf_switch_fail", error=str(exc)[:140]), alert=True)

    def _input_pf(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "pf:add":
            banner = ""
            if not cancelled:
                pts = [p.strip() for p in val.split("|")]
                if len(pts) < 4 or not pts[0] or not pts[1].startswith(("http://", "https://")):
                    raise ValueError(self._tr.t("err_profile_format"))
                pname, purl, puser, ppass = pts[0], pts[1].rstrip("/"), pts[2], pts[3]
                psave = pts[4] if len(pts) >= 5 else ""
                if ppass and ppass not in self._secrets:
                    self._secrets.append(ppass)
                _act, profiles = self._get_profiles()
                profiles = [p for p in profiles if p["name"] != pname]
                profiles.append(
                    {
                        "name": pname,
                        "url": purl,
                        "username": puser,
                        "password": ppass,
                        "save_path": psave,
                        # certificate verification is on by default for https
                        "verify_ssl": purl.lower().startswith("https://"),
                    }
                )
                self._save_cfg({("servers", "profiles"): profiles})
                banner = self._tr.t("pf_added", name=escape_html(pname)) + "\n\n"
            t, mk = self.render_profiles_panel()
            self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
            return
