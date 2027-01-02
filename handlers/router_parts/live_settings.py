"""Wiring between the central SettingsStore and the running components.

`_init_settings()` creates the router's SettingsStore and subscribes one live listener per config
section. Panels never call component setters and never write config.json themselves; they call
`self._settings.save({(section, field): value})` and the listener below applies the change to the
running scheduler / watcher / automation / notifier / terminal / computer at once.

Listeners look the component up at call time (`getattr(self, "_automation", None)`), so the order
in which BotRouter.__init__ builds them does not matter and tests can swap components freely.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from core import clock, push
from core.settings_store import SettingsStore
from handlers.router_parts.base import RouterContext

Changes = dict[str, Any]
Effective = Mapping[str, Any] | None

# section -> (router attribute holding the component, method taking **changes and returning the effective values)
_DELEGATED: dict[str, tuple[str, str]] = {
    "scheduler": ("_scheduler", "update_config"),
    "monitor": ("_watcher", "update_config"),
    "terminal": ("_terminal", "update_config"),
    "computer": ("_computer", "update"),
    "quiet_hours": ("_automation", "update_quiet_config"),
    "oom_guardian": ("_automation", "update_oom_config"),
    "digest": ("_automation", "update_digest_config"),
    "auto_tasks": ("_automation", "update_auto_tasks_config"),
    "disk_guard": ("_automation", "update_disk_guard_config"),
    "smart_rules": ("_notifier", "update_smart_rules_config"),
    "category_rules": ("_notifier", "update_category_rules_config"),
    "auto_backup": ("_automation", "update_auto_backup_config"),
    "disk_forecast": ("_automation", "update_disk_forecast_config"),
    "heartbeat": ("_heartbeat", "update_config"),
    "watchlist": ("_automation", "update_watchlist_config"),
    "media_server": ("_notifier", "update_media_config"),
    "flows": ("_flows", "update_config"),
}


class LiveSettingsMixin(RouterContext):
    def _init_settings(self) -> None:
        cfg = getattr(self, "_cfg", None)
        self._settings = SettingsStore(getattr(self, "_config_path", None), cfg if isinstance(cfg, dict) else None)
        self._cfg = self._settings.data
        for section, listener in self._settings_listeners().items():
            self._settings.subscribe(section, listener)

    def _settings_listeners(self) -> dict[str, Callable[[Changes], Effective]]:
        listeners: dict[str, Callable[[Changes], Effective]] = {
            section: self._delegate(section, attr, method) for section, (attr, method) in _DELEGATED.items()
        }
        listeners.update({
            "auto_recover": self._live_auto_recover,
            "wan_monitor": self._live_wan_monitor,
            "traffic": self._live_traffic,
            "bot": self._live_bot,
            "qbittorrent": self._live_qbittorrent,
            "security": self._live_security,
            "watchdog": self._live_watchdog,
            "computers": self._live_computers,
            "telegram": self._live_telegram,
            "search": self._live_search,
            "push": self._live_push,
        })
        return listeners

    def _delegate(self, section: str, attr: str, method: str) -> Callable[[Changes], Effective]:
        def _apply(changes: Changes) -> Effective:
            target = getattr(self, attr, None)
            fn = getattr(target, method, None) if target is not None else None
            if not callable(fn):
                return None
            result = fn(**changes)
            return result if isinstance(result, Mapping) else None
        return _apply

    def _live_auto_recover(self, changes: Changes) -> Effective:
        if "enabled" in changes and self._notifier is not None:
            self._notifier.set_recover_enabled(bool(changes["enabled"]))
        return None

    def _live_wan_monitor(self, changes: Changes) -> Effective:
        auto = self._automation
        if "enabled" in changes and auto is not None:
            auto.wan.set_enabled(bool(changes["enabled"]))
        return None

    def _live_traffic(self, changes: Changes) -> Effective:
        auto = self._automation
        if "enabled" in changes and auto is not None:
            auto.traffic.set_enabled(bool(changes["enabled"]))
        if "monthly_cap_gb" in changes and auto is not None:
            auto.traffic.set_cap(changes["monthly_cap_gb"])
        if "cap_reset_day" in changes and auto is not None:
            auto.traffic.set_reset_day(changes["cap_reset_day"])
        if "cap_action" in changes and auto is not None:
            auto.set_cap_action(str(changes["cap_action"]))
        return None

    def _live_push(self, changes: Changes) -> Effective:
        push.CHANNEL.update(**changes)
        return None

    def _live_search(self, changes: Changes) -> Effective:
        if self._automation is not None:
            if "engines" in changes:
                self._automation.set_search_engines(list(changes["engines"] or []))
            self._automation.update_search_config(**{k: v for k, v in changes.items() if k.startswith("indexer_")})
        return None

    def _live_telegram(self, changes: Changes) -> Effective:
        if "notify_adders" in changes and self._notifier is not None:
            self._notifier.set_notify_adders(bool(changes["notify_adders"]))
        return None

    def _live_bot(self, changes: Changes) -> Effective:
        if "timezone" in changes:
            clock.apply(str(changes["timezone"] or ""))
        if "update_channel" in changes and self._automation is not None:
            self._automation.set_update_channel(str(changes["update_channel"]))
        notifier = self._notifier
        if "auto_pause_on_seed_target" in changes and notifier is not None:
            notifier.set_global_auto_pause(bool(changes["auto_pause_on_seed_target"]))
        if "seed_target_hours" in changes:
            hours = max(0.0, float(changes["seed_target_hours"] or 0))
            self._seed_target_hours = hours
            if notifier is not None:
                notifier.set_seed_target_hours(hours)
        return None

    def _live_qbittorrent(self, changes: Changes) -> Effective:
        # url / username / password are applied (and verified) by test_and_update_credentials first
        if "default_save_path" in changes:
            path = str(changes["default_save_path"])
            self._default_save_path = path
            if self._automation is not None:
                self._automation.set_default_save_path(path)
        return None

    def _live_security(self, changes: Changes) -> Effective:
        if "pin_hash" in changes:
            self._pin.set_hash(str(changes["pin_hash"]))
        if "one_password" in changes:
            self._pin.set_one(changes["one_password"] is True)
        return None

    def _live_watchdog(self, changes: Changes) -> Effective:
        if "auto_restart_min" in changes and self._notifier is not None:
            self._notifier.set_watchdog_auto_restart(changes["auto_restart_min"])
        if "restart_command" in changes:
            cmd = str(changes["restart_command"])
            self._watchdog_restart_cmd = cmd
            for component in (self._notifier, self._automation):
                if component is not None:
                    component.set_watchdog_restart_cmd(cmd)
        return None
