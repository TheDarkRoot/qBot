"""Mini App: security and connections: PIN, qBittorrent sign-in and server profiles, the watchdog, the web
server, the audit log; and the general settings: time zone, chat menu shortcuts, facts about the device."""

from __future__ import annotations

import socket
import time
from typing import Any
from urllib.parse import urlsplit

from api.qbittorrent import QBittorrentAuthError, QBittorrentError
from core import clock
from core.audit_names import audit_area
from core.auth import Role
from core.miniapp_auth import AppSession
from core.notifier_parts.watchdog import AUTO_RESTART_CHOICES
from core.security import list_init_services, safe_command_argv
from handlers.features._shared import _MAX_PINNED_SHORTCUTS, PINNABLE_SHORTCUTS
from handlers.features.timezone import _PANEL_ZONES
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int
from monitor.network_info import detect_default_route_interface, list_interfaces

AUDIT_ROWS = 100


class AccessSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "about"): (Role.ADMIN, "_about"),
        ("GET", "secure"): (Role.ADMIN, "_secure"),
        ("POST", "pinoff"): (Role.ADMIN, "_pin_off"),
        ("POST", "onepass"): (Role.ADMIN, "_one_password"),
        ("GET", "confirm"): (Role.USER, "_confirm_view"),
        ("POST", "confirm"): (Role.USER, "_confirm"),
        ("POST", "qbtconn"): (Role.ADMIN, "_qbt_connection"),
        ("POST", "qbtrestart"): (Role.ADMIN, "_qbt_restart"),
        ("POST", "watchdog"): (Role.ADMIN, "_watchdog"),
        ("POST", "webset"): (Role.ADMIN, "_web_set"),
        ("GET", "audit"): (Role.ADMIN, "_audit_view"),
        ("POST", "audit"): (Role.ADMIN, "_audit_file"),
        ("GET", "servers"): (Role.ADMIN, "_servers"),
        ("POST", "servers"): (Role.ADMIN, "_server_action"),
        ("GET", "general"): (Role.ADMIN, "_general"),
        ("POST", "general"): (Role.ADMIN, "_general_set"),
    }

    def _about(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r, wan = self._r, detect_default_route_interface()
        pc = getattr(r, "_computer", None)
        return {"version": r._app_version, "host": socket.gethostname(), "clock": clock.now_label(), "qbt": str(r._qbt.get_connection_info().get("url") or ""),
                "admins": len(r._auth.list_admins()), "operators": len(r._auth.list_operators()), "users": len(r._auth.list_users()),
                "ip": str(r._state.get("last_wan_ip") or "") if r._state is not None else "",
                "net": [{"n": i["name"], "ip": i["ip"], "mac": i["mac"], "wan": i["name"] == wan} for i in list_interfaces()[:6]],
                "pc": {k: str(pc.cfg.get(k) or "") for k in ("name", "ip", "mac")} if pc is not None and pc.configured() else None}

    # ---- security ----

    def _secure(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r = self._r
        info, web, control = r._qbt.get_connection_info(), r._cfg_section("web"), r._web_control
        state = r._state
        return {"pin": {"on": bool(r._pin.enabled), "grace": r._pin.grace_minutes, "short": bool(r._pin.enabled and state is not None and state.get("pin_is_short"))},
                "one": self._one_view(sess),
                "qbt": {"url": info["url"], "user": info["username"], "pass": bool(info["has_password"])},
                "dog": {"cmd": r._watchdog_restart_cmd or "", "min": int(r._settings.section("watchdog").get("auto_restart_min") or 0),
                        "steps": list(AUTO_RESTART_CHOICES), "services": list_init_services()},
                "web": {"wan": str(web.get("public_url") or ""), "lan": str(web.get("lan_url") or ""), "pass": bool(web.get("password")),
                        "port": int(web.get("port") or 7268), "ttl": int(web.get("link_ttl_min") or 60), "write": bool(web.get("allow_write", True)),
                        "lan_error": str(control.lan_error)[:160] if control is not None and control.running else ""}}

    def _pin_off(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_pin(sess)
        self._store({("security", "pin_hash"): ""})
        self._r._audit.record(sess.uid, "pin", "removed", "app")
        return {"ok": True}

    # ---- one password for everything ----

    def _one_view(self, sess: AppSession) -> dict[str, Any]:
        r = self._r
        owner = r._accounts.owner() if r._accounts is not None else None
        admins = r._auth.list_admins()
        return {"on": r._pin.one, "name": owner["name"] if owner else "", "mine": owner is not None and sess.uid in (owner["id"], owner.get("tg")),
                "tg": (owner or {}).get("tg") or 0, "people": [{"id": a, "name": self._person_label(str(a))} for a in admins] if owner else []}

    def _one_password(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """On: only with the password of the owner's account, so nobody can lock themselves out with one they do
        not know. Off again: only by the owner, because the others may have no PIN to fall back on."""
        r, on = self._r, args.get("on")
        owner = r._accounts.owner() if r._accounts is not None else None
        if not is_bool(on):
            raise ApiError(400, "bad_request")
        if owner is None:
            raise ApiError(409, "no_account")
        if on:
            person = sess.uid if sess.uid > 0 else args.get("tg") or 0
            if type(person) is not int or person and person not in r._auth.list_admins():
                raise ApiError(400, "bad_request")
            self._need_pin(sess)
            self._prove(sess, args.get("password"), "app one password", owner["hash"])
            if sess.uid < 0 or not owner.get("tg"):   # another admin who turns it on does not take the owner's place
                r._accounts.link(owner["id"], person)
        elif r._pin.one:
            if sess.uid not in (owner["id"], owner.get("tg")):
                raise ApiError(403, "forbidden")
            self._need_pin(sess)
        self._store({("security", "one_password"): on})
        if on:
            r._pin.grant(sess.uid)   # they have just typed it
        self._audit(sess, "one-password", detail="on" if on else "off")
        return {"pin": r._pin.asks(sess.uid), "pw": r._pin.by_password(sess.uid)}

    # ---- a critical button of the chat, confirmed here (handlers/router_parts/confirm.py) ----

    def _confirm_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        found = self._r._waiting_for(sess.uid, str(args.get("id") or ""))
        if found is None:
            raise ApiError(404, "confirm_gone")
        return {"what": found[1].what, "pw": self._r._pin.by_password(sess.uid)}

    def _confirm(self, sess: AppSession, role: Role, args: Args) -> Reply:
        token = str(args.get("id") or "")
        if self._r._waiting_for(sess.uid, token) is None:
            raise ApiError(404, "confirm_gone")
        self._check_pin(sess, args, "chat confirm")
        run = self._r._confirmed(sess.uid, token)
        if run is None:
            raise ApiError(404, "confirm_gone")
        self._thread(run)
        return {"ok": True}

    def _qbt_connection(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Try the new sign-in first; only one that works is saved. An empty password keeps the present one."""
        self._need_pin(sess)
        url, user, password = str(args.get("url") or "").strip().rstrip("/"), str(args.get("user") or "").strip(), str(args.get("password") or "")
        if not url.startswith(("http://", "https://")) or not urlsplit(url).hostname:
            raise ApiError(400, "field", field="url")
        if not user:
            raise ApiError(400, "field", field="user")
        self._mask(password)
        version = self._try_login(base_url=url, username=user, password=password or None)
        self._store({("qbittorrent", "url"): url, ("qbittorrent", "username"): user, **({("qbittorrent", "password"): password} if password else {})})
        self._audit(sess, "qbt-connection", detail=url)
        self._forget()
        return {"version": version}

    def _try_login(self, **values: Any) -> str:
        try:
            return str(self._r._qbt.test_and_update_credentials(**values))
        except QBittorrentAuthError as exc:
            raise ApiError(400, "qbt_login") from exc
        except QBittorrentError as exc:
            raise ApiError(502, "qbt_reach", msg=str(exc)[:160]) from exc

    def _mask(self, secret: str) -> None:
        if secret and secret not in self._r._secrets:
            self._r._secrets.append(secret)   # masked in logs from now on

    def _qbt_restart(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_pin(sess)
        ok, text = self._r._restart_qbt()
        self._audit(sess, "qbt-restart", ok)
        self._forget()
        if not ok:
            raise ApiError(409, "failed", msg=self._plain(text)[:220])
        return {"ok": True}

    def _watchdog(self, sess: AppSession, role: Role, args: Args) -> Reply:
        cmd, minutes = args.get("cmd"), args.get("min")
        if not isinstance(cmd, str) or minutes not in AUTO_RESTART_CHOICES:
            raise ApiError(400, "bad_request")
        cmd = cmd.strip()
        if cmd != (self._r._watchdog_restart_cmd or ""):   # what the bot may run is a critical change
            self._need_pin(sess)
            if cmd:
                try:
                    safe_command_argv(cmd)
                except ValueError as exc:
                    self._audit(sess, "watchdog-cmd", False, cmd)
                    raise ApiError(400, "field", field="cmd") from exc
        if minutes and not cmd:
            raise ApiError(400, "field", field="cmd")
        self._store({("watchdog", "restart_command"): cmd, ("watchdog", "auto_restart_min"): int(minutes)})
        self._audit(sess, "watchdog-cmd", detail=f"{cmd or '-'}, {minutes} min")
        return {"ok": True}

    # ---- the web server (it also serves this page) ----

    def _web_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Addresses, password and link time. The server restarts a moment after the answer, so the page only
        loses it for some seconds. Switching it off is left to the chat: it would end this page for good."""
        values: dict[tuple[str, str], Any] = {}
        try:
            wan = self._r._web_base_url(str(args.get("wan") or ""), "https")
        except ValueError as exc:
            raise ApiError(400, "field", field="wan") from exc
        if not wan.startswith("https://"):   # Telegram opens the Mini App only over https
            raise ApiError(400, "field", field="wan")
        lan = str(args.get("lan") or "").strip()
        if lan:
            try:
                lan = self._r._web_base_url(lan, "http")
            except ValueError as exc:
                raise ApiError(400, "field", field="lan") from exc
            if urlsplit(lan).port is None:
                lan += f":{int(self._r._cfg_section('web').get('port') or 7268)}"
        password = str(args.get("password") or "")
        if password and len(password) < 8:
            raise ApiError(400, "field", field="password")
        if not is_int(1, 43_200)(args.get("ttl")) or not is_bool(args.get("write")):
            raise ApiError(400, "field", field="ttl")
        values = {("web", "public_url"): wan, ("web", "lan_url"): lan, ("web", "link_ttl_min"): args["ttl"], ("web", "allow_write"): args["write"]}
        if password:
            self._need_pin(sess)
            self._mask(password)
            values["web", "password"] = password
        before = dict(self._r._cfg_section("web"))
        self._store(values)
        self._audit(sess, "web-set", detail=wan)
        restart = any(before.get(k[1]) != v for k, v in values.items() if k[1] != "link_ttl_min")
        if restart:
            self._thread(self._web_restart, before.get("public_url") != wan)
        return {"restart": restart}

    def _web_restart(self, moved: bool) -> None:
        from handlers.miniapp.menu import sync_menu_button
        time.sleep(0.7)   # the answer to this request goes out first
        self._r._web_apply()
        if moved:   # the button next to the message box holds the address too
            web = self._r._cfg_section("web")
            sync_menu_button(self._r, bool(web.get("mini_app")), str(web.get("public_url") or ""))

    # ---- audit log ----

    def _audit_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        rows = []
        for line in reversed(self._r._audit.tail(AUDIT_ROWS)):
            p = [x.strip() for x in line.split(" | ")]
            if len(p) >= 4:
                uid = p[1].removeprefix("uid=")
                rows.append({"t": p[0], "who": self._person_label(uid), "a": p[2], "n": audit_area(self._r._tr, p[2]), "r": p[3], "d": " | ".join(p[4:])})
        return {"list": rows}

    def _audit_file(self, sess: AppSession, role: Role, args: Args) -> Reply:
        return {"url": self._share(self._r._audit.everything() or "(empty)", f"qBot_audit_{time.strftime('%Y-%m-%d_%H-%M')}.log")}

    # ---- qBittorrent servers ----

    def _servers(self, sess: AppSession, role: Role, args: Args) -> Reply:
        active, profiles = self._r._get_profiles()
        url = str(self._r._qbt.get_connection_info()["url"]).rstrip("/")
        return {"list": [{"n": p["name"], "url": p["url"], "user": str(p.get("username") or ""), "path": str(p.get("save_path") or ""),
                          "ssl": bool(p.get("verify_ssl")), "on": p["name"] == active and str(p["url"]).rstrip("/") == url} for p in profiles]}

    def _server_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._need_pin(sess)
        act, name = args.get("a"), str(args.get("name") or "").strip()
        active, profiles = self._r._get_profiles()
        now = next((p for p in profiles if p["name"] == name), None)
        if act == "add":
            return self._server_add(sess, args, name, profiles)
        if now is None:
            raise ApiError(404, "no_record")
        if act == "delete":
            if name == active or len(profiles) < 2:
                raise ApiError(409, "server_active")
            self._store({("servers", "profiles"): [p for p in profiles if p is not now]})
        elif act == "ssl":
            on = args.get("on") is True   # a copy is changed: a failed sign-in must leave everything as it was
            values: dict[tuple[str, str], Any] = {("servers", "profiles"): [{**p, "verify_ssl": on} if p is now else p for p in profiles]}
            if name == active:
                self._try_login(verify_ssl=on)
                values["qbittorrent", "verify_ssl"] = on
            self._store(values)
        elif act == "switch":
            path = str(now.get("save_path") or "").strip()
            self._try_login(base_url=now["url"], username=now.get("username", "admin"), password=now.get("password", ""),
                            verify_ssl=bool(now.get("verify_ssl", False)))
            self._store({("servers", "active"): name, ("servers", "profiles"): profiles, ("qbittorrent", "url"): now["url"],
                         ("qbittorrent", "username"): now.get("username", "admin"), ("qbittorrent", "password"): now.get("password", ""),
                         ("qbittorrent", "verify_ssl"): bool(now.get("verify_ssl", False)), ("qbittorrent", "default_save_path"): path})
            self._forget()
        else:
            raise ApiError(400, "bad_request")
        self._audit(sess, f"server-{act}", detail=name)
        return {"ok": True}

    def _server_add(self, sess: AppSession, args: Args, name: str, profiles: list[dict[str, Any]]) -> Reply:
        url, user = str(args.get("url") or "").strip().rstrip("/"), str(args.get("user") or "").strip()
        password, path = str(args.get("password") or ""), str(args.get("path") or "").strip()
        if not name or len(name) > 40 or any(p["name"] == name for p in profiles):
            raise ApiError(400, "field", field="name")
        if not url.startswith(("http://", "https://")) or not urlsplit(url).hostname:
            raise ApiError(400, "field", field="url")
        if not user:
            raise ApiError(400, "field", field="user")
        if path and not path.startswith("/"):
            raise ApiError(400, "field", field="path")
        self._mask(password)
        self._store({("servers", "profiles"): [*profiles, {"name": name, "url": url, "username": user, "password": password, "save_path": path,
                                                           "verify_ssl": url.lower().startswith("https://")}]})
        self._audit(sess, "server-add", detail=name)
        return {"ok": True}

    # ---- general ----

    def _general(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r = self._r
        zones = list(dict.fromkeys((*clock.suggestions(r._tr.language), *_PANEL_ZONES)))
        return {"now": clock.now_label(), "zone": r._tz_setting(), "zones": zones, "can": clock.supported(), "utc": clock.system_clock_is_utc(),
                "pins": r.get_pinned_shortcuts(), "max": _MAX_PINNED_SHORTCUTS,
                "all": sorted(([code, r._tr.t(key)] for code, _emoji, key, _cb in PINNABLE_SHORTCUTS), key=lambda x: x[1].lower())}

    def _general_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if isinstance(args.get("zone"), str):
            try:
                zone = clock.normalize(args["zone"].strip()) if args["zone"].strip() else ""
            except ValueError as exc:
                raise ApiError(400, "field", field="zone") from exc
            self._store({("bot", "timezone"): zone})
            self._audit(sess, "timezone", detail=zone or "system")
            return {"now": clock.now_label()}
        pins, known = args.get("pins"), {code for code, *_rest in PINNABLE_SHORTCUTS}
        if not isinstance(pins, list) or len(pins) > _MAX_PINNED_SHORTCUTS or not all(p in known for p in pins):
            raise ApiError(400, "bad_request")
        self._store({("menu", "pinned"): list(dict.fromkeys(pins))})
        return {"ok": True}
