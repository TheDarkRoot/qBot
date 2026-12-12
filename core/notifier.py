from __future__ import annotations

import logging
import os
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core import adders
from core import notify_buttons as nb
from core.formatters import fmt_num, format_hours_total, format_size, is_paused_state, safe_category
from core.i18n import Translator
from core.localize import per_recipient_language, recipients
from core.media_server import MediaRefresher
from core.state import StateStore
from core.torrent_sync import TorrentSync
from telegram.client import TelegramClient, TelegramError, escape_html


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


MAX_CATEGORY_RULES = 20


def clean_category_rules(raw: Any) -> list[dict[str, Any]]:
    """Validated rule list: one rule per category, at most MAX_CATEGORY_RULES."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        cat = str(item.get("category") or "").strip()[:100]
        if not cat or cat in seen:
            continue
        seen.add(cat)
        move_to = str(item.get("move_to") or "").strip()[:250]
        if any(ord(c) < 32 for c in move_to):
            move_to = ""
        out.append({
            "category": cat,
            "move_to": move_to,
            "delete_after_seed": bool(item.get("delete_after_seed", False)),
            "delete_files": bool(item.get("delete_files", False)),
        })
        if len(out) >= MAX_CATEGORY_RULES:
            break
    return out


@dataclass
class _PollRun:
    """Per-poll bookkeeping: what changed, and how many messages went out (for pacing)."""

    now: float
    sent: int = 0
    seed_dirty: bool = False
    smart_dirty: bool = False

    def pace(self) -> None:
        """Leave a short gap between consecutive alerts (Telegram flood limits)."""
        if self.sent > 0:
            time.sleep(0.35)
        self.sent += 1


class CompletionNotifier:
    """Background watcher for completion, seed-time target (Auto-Pause), smart Ratio/Stalled rules, and watchdog."""

    # A torrent that stops being listed is forgotten only after this long (see _hashes_to_keep).
    FORGET_AFTER_SEC = 1800.0

    def __init__(
        self,
        qbt: QBittorrentClient,
        tg: TelegramClient,
        translator: Translator,
        notify_chat_ids: Iterable[int],
        stop_event: threading.Event,
        interval_sec: int = 30,
        notify_on_complete: bool = True,
        notify_on_seed_target: bool = True,
        seed_target_hours: float = 150,
        auto_pause_on_seed_target: bool = False,
        state: StateStore | None = None,
        watchdog_cfg: dict[str, Any] | None = None,
        smart_rules_cfg: dict[str, Any] | None = None,
        quiet_check: Callable[[], bool] | None = None,
        on_seed_target_reached: Callable[[dict], None] | None = None,
        auto_recover_cfg: dict[str, Any] | None = None,
        category_rules_cfg: dict[str, Any] | None = None,
        notify_adders: bool = True,
        media_server_cfg: dict[str, Any] | None = None,
    ) -> None:
        self._qbt = qbt
        self._sync = TorrentSync(qbt)  # incremental sync/maindata instead of the full list every poll
        self._tg = tg
        self._tr = translator
        self._chat_ids = list(notify_chat_ids)
        self._stop_event = stop_event
        self._interval = max(10, int(interval_sec))
        self._lock = threading.RLock()
        self._notify_adders = bool(notify_adders)
        self.media = MediaRefresher(media_server_cfg)
        self._notify_on_complete = bool(notify_on_complete)
        self._seed_target_hours = max(0.0, float(seed_target_hours or 0.0))
        self._seed_target_sec = int(round(self._seed_target_hours * 3600))
        self._notify_on_seed_target = bool(notify_on_seed_target) and self._seed_target_sec > 0
        self._auto_pause_default = bool(auto_pause_on_seed_target)
        self._state = state
        self._quiet_check = quiet_check
        self._on_seed_target_reached = on_seed_target_reached
        self._logger = logging.getLogger("qbot.notifier")

        sr = smart_rules_cfg or {}
        act = str(sr.get("action") or "notify").strip().lower()
        self._smart_rules: dict[str, Any] = {
            "enabled": bool(sr.get("enabled", False)),
            "ratio_limit": max(0.0, float(sr.get("ratio_limit", 0.0) or 0.0)),
            "stalled_days": max(0, int(sr.get("stalled_days", 0) or 0)),
            "action": act if act in ("notify", "pause") else "notify",
        }

        self._notified: set[str] = set()
        self._initialized = False
        # v2.14.0: the "downloaded" notification is only sent for torrents that were REALLY seen
        # downloading in this process (or were added while the bot was running).
        # Torrents that reach 100% through a recheck produce no notification.
        self._seen_downloading: set[str] = set()
        self._known_hashes: set[str] = set()
        self._missing_since: dict[str, float] = {}   # hash -> when it stopped being listed (monotonic)
        self._last_adders_prune = float("-inf")
        self._started_at = time.time()

        self._category_rules: dict[str, Any] = {"enabled": False, "rules": []}
        self.update_category_rules_config(**(category_rules_cfg or {}))

        rc = auto_recover_cfg or {}
        self._recover_enabled = bool(rc.get("enabled", False))
        self._recover_wait = max(30, int(rc.get("resume_wait_sec", 90) or 90))
        self._recover: dict[str, dict[str, Any]] = {}

        saved_seed = (
            self._state.get("seed_target_notified", [])
            if self._state is not None
            else []
        )
        self._seed_notified: set[str] = (
            {str(h) for h in saved_seed if h} if isinstance(saved_seed, list) else set()
        )
        # Torrents already past the seeding target when this baseline is first taken (fresh install, or
        # the v2.27.0 upgrade that made the target check work again) are recorded silently: no burst of
        # notifications and no mass auto-pause. Every torrent that reaches the target later is handled.
        self._seed_baselined = self._state.get_bool("seed_target_baselined", False) if self._state is not None else False

        saved_smart = (
            self._state.get("smart_rule_notified", [])
            if self._state is not None
            else []
        )
        self._smart_notified: set[str] = (
            {str(h) for h in saved_smart if h} if isinstance(saved_smart, list) else set()
        )

        raw_ap = (
            self._state.get("seed_autopause_map", {})
            if self._state is not None
            else {}
        )
        self._auto_pause_map: dict[str, bool] = (
            {str(k): bool(v) for k, v in raw_ap.items() if k}
            if isinstance(raw_ap, dict)
            else {}
        )

        wd = watchdog_cfg or {}
        self._wd_enabled = bool(wd.get("enabled", True))
        self._wd_threshold = max(1, int(wd.get("fail_threshold", 3)))
        self._wd_cooldown_sec = max(300, int(wd.get("alert_cooldown_min", 30)) * 60)
        self._wd_restart_cmd = str(wd.get("restart_command") or "").strip()
        self._wd_fail_count = 0
        self._wd_is_down = False
        self._wd_last_alert_at = 0.0

        self._thread = threading.Thread(
            target=self._run, name="qbot-notifier", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float = 5.0) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _is_quiet(self) -> bool:
        if self._quiet_check is None:
            return False
        try:
            return bool(self._quiet_check())
        except Exception:
            return False

    # ---- Smart seeding / dead torrent rules ----

    def get_smart_rules_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._smart_rules)

    def update_smart_rules_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._smart_rules["enabled"] = bool(kwargs["enabled"])
            if "ratio_limit" in kwargs:
                self._smart_rules["ratio_limit"] = max(0.0, round(float(kwargs["ratio_limit"] or 0.0), 2))
            if "stalled_days" in kwargs:
                self._smart_rules["stalled_days"] = max(0, int(kwargs["stalled_days"] or 0))
            if "action" in kwargs and kwargs["action"] in ("notify", "pause"):
                self._smart_rules["action"] = kwargs["action"]
            return dict(self._smart_rules)

    # ---- Category rules (move on completion / delete after the seeding target, with confirmation) ----

    def get_category_rules_config(self) -> dict[str, Any]:
        with self._lock:
            return {"enabled": self._category_rules["enabled"], "rules": [dict(r) for r in self._category_rules["rules"]]}

    def update_category_rules_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._category_rules["enabled"] = bool(kwargs["enabled"])
            if "rules" in kwargs:
                self._category_rules["rules"] = clean_category_rules(kwargs["rules"])
        return self.get_category_rules_config()

    def category_rule(self, category: str) -> dict[str, Any] | None:
        """The rule for a torrent's category, or None (rules off, no category or no rule)."""
        cat = str(category or "")
        with self._lock:
            if not (self._category_rules["enabled"] and cat):
                return None
            for rule in self._category_rules["rules"]:
                if rule["category"] == cat:
                    return dict(rule)
        return None

    def _apply_move_rule(self, item: dict[str, Any]) -> str:
        """Move a completed torrent as its category rule says; returns the new path or ""."""
        rule = self.category_rule(str(item.get("category") or ""))
        target = rule["move_to"] if rule else ""
        if not target or target.rstrip("/\\") == str(item.get("save_path") or "").rstrip("/\\"):
            return ""
        try:
            self._qbt.set_location(str(item["hash"]), target)
        except QBittorrentError as exc:
            self._logger.warning("Category rule move failed for %s: %s", str(item.get("hash", ""))[:12], exc)
            return ""
        self._logger.info("Category rule: moved %s to %s", str(item.get("hash", ""))[:12], target)
        return target

    @per_recipient_language
    def _send_delete_proposal(self, torrent: dict[str, Any], delete_files: bool) -> None:
        """Seeding target reached and the category rule says delete: ask, never delete on our own."""
        short_hash = str(torrent.get("hash", "")).strip()[:12]
        text = self._tr.t(
            "cg_delete_ask",
            name=escape_html(torrent.get("name", "Unknown")),
            category=escape_html(str(torrent.get("category") or "")),
            ratio=fmt_num(float(torrent.get("ratio", 0.0) or 0.0), 2),
            files=self._tr.t("cg_with_files" if delete_files else "cg_keep_files"),
        )
        markup = {"inline_keyboard": [
            [{"text": f"🗑 {self._tr.t('btn_cg_delete')}", "callback_data": f"cg:dl:{short_hash}:{1 if delete_files else 0}"}],
            [{"text": f"✋ {self._tr.t('btn_cg_keep')}", "callback_data": f"cg:kp:{short_hash}"}],
        ]}
        self._broadcast(text, reply_markup=markup, critical=False)

    @property
    def global_auto_pause(self) -> bool:
        with self._lock:
            return self._auto_pause_default

    def set_global_auto_pause(self, enabled: bool) -> None:
        with self._lock:
            self._auto_pause_default = bool(enabled)

    def is_auto_pause_enabled(self, torrent_hash: str) -> bool:
        with self._lock:
            if torrent_hash in self._auto_pause_map:
                return self._auto_pause_map[torrent_hash]
            return self._auto_pause_default

    def set_torrent_auto_pause(self, torrent_hash: str, enabled: bool) -> bool:
        with self._lock:
            self._auto_pause_map[str(torrent_hash)] = bool(enabled)
            snapshot = dict(self._auto_pause_map)
        if self._state is not None:
            self._state.set("seed_autopause_map", snapshot)
        return bool(enabled)

    def toggle_torrent_auto_pause(self, torrent_hash: str) -> bool:
        cur = self.is_auto_pause_enabled(torrent_hash)
        return self.set_torrent_auto_pause(torrent_hash, not cur)

    def set_seed_target_hours(self, hours: float) -> None:
        with self._lock:
            self._seed_target_hours = max(0.0, float(hours or 0.0))
            self._seed_target_sec = int(round(self._seed_target_hours * 3600))
            self._notify_on_seed_target = self._seed_target_sec > 0

    def set_watchdog_restart_cmd(self, cmd: str) -> None:
        with self._lock:
            self._wd_restart_cmd = str(cmd or "").strip()

    @staticmethod
    def _is_completed(torrent: dict) -> bool:
        size = int(torrent.get("size", 0) or 0)
        progress = float(torrent.get("progress", 0.0) or 0.0)
        amount_left = int(torrent.get("amount_left", 1) or 0)
        return size > 0 and (progress >= 0.9999 or amount_left == 0)

    def _broadcast(
        self,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        critical: bool = False,
    ) -> None:
        silent = False if critical else self._is_quiet()
        for chat_id in recipients(self):
            try:
                self._tg.send_message(
                    chat_id,
                    text,
                    reply_markup=reply_markup,
                    disable_notification=silent,
                )
            except TelegramError as exc:
                self._logger.warning("Failed to send alert to %s: %s", chat_id, exc)

    def _poll_once(self) -> None:
        torrents = self._sync.torrents()
        with self._lock:
            notify_complete = self._notify_on_complete
            notify_seed = self._notify_on_seed_target
            seed_target = (self._seed_target_sec, self._seed_target_hours)
            smart_cfg = dict(self._smart_rules)

        run = _PollRun(now=time.time())
        if notify_seed and not self._seed_baselined:
            self._take_seed_baseline(torrents, seed_target[0], run)
        current_hashes: set[str] = set()
        for item in torrents:
            t_hash = str(item.get("hash", ""))
            if not t_hash:
                continue
            current_hashes.add(t_hash)
            completed = self._is_completed(item)
            self._track_completion(item, t_hash, completed, notify_complete)
            if completed and notify_seed:
                self._check_seed_target(item, t_hash, seed_target, run)
            if smart_cfg["enabled"] and not is_paused_state(str(item.get("state", ""))):
                self._check_smart_rules(item, t_hash, completed, smart_cfg, run)
        self._finish_poll(torrents, current_hashes, run)

    def _track_completion(self, item: dict[str, Any], t_hash: str, completed: bool, notify: bool) -> None:
        """Notify once when a torrent that was seen downloading (or added since start-up) completes."""
        is_new = (
            self._initialized
            and t_hash not in self._known_hashes
            and int(item.get("added_on", 0) or 0) >= int(self._started_at) - 60
        )
        if not completed:
            if str(item.get("state", "")) in self._ACTIVE_DL_STATES or is_new:
                self._seen_downloading.add(t_hash)
            self._notified.discard(t_hash)
            return
        eligible = t_hash in self._seen_downloading or is_new
        self._seen_downloading.discard(t_hash)
        first_time = t_hash not in self._notified
        self._notified.add(t_hash)
        if not (eligible and first_time):
            return
        moved_to = self._apply_move_rule(item)
        if notify:
            self._send_completion_notification(item, moved_to=moved_to)
        self._notify_adder(item, moved_to)
        self.media.request_refresh(item)

    def update_media_config(self, **kwargs: Any) -> dict[str, Any]:
        return self.media.update_config(**kwargs)

    def set_notify_adders(self, enabled: bool) -> None:
        with self._lock:
            self._notify_adders = bool(enabled)

    def _notify_adder(self, item: dict[str, Any], moved_to: str = "") -> None:
        """Tell the person who added the torrent through the bot (operators and users do not get the
        admins' notifications), in that person's language."""
        uid = adders.take_notice(self._state, str(item.get("hash") or ""))
        with self._lock:
            enabled = self._notify_adders
        if uid is None or not enabled or uid in self._chat_ids:
            return
        with self._tr.for_user(uid):
            text = self._tr.t("adder_done", name=escape_html(str(item.get("name") or "")),
                              size=format_size(item.get("size", 0)))
            if moved_to:
                text += "\n" + self._tr.t("cg_moved", path=escape_html(moved_to))
            try:
                self._tg.send_message(uid, text)
            except TelegramError as exc:
                self._logger.warning("Could not tell user %s that a torrent finished: %s", uid, exc)

    def _take_seed_baseline(self, torrents: list[dict[str, Any]], target_sec: float, run: _PollRun) -> None:
        """Mark torrents that are already past the target as handled, once, without notifying."""
        for item in torrents:
            t_hash = str(item.get("hash", ""))
            if t_hash and self._is_completed(item) and int(item.get("seeding_time", 0) or 0) >= target_sec:
                self._seed_notified.add(t_hash)
        self._seed_baselined = True
        run.seed_dirty = True
        if self._state is not None:
            self._state.set("seed_target_baselined", True)
        self._logger.info("Seeding target baseline taken: %d torrent(s) already past the target.", len(self._seed_notified))

    def _check_seed_target(self, item: dict[str, Any], t_hash: str, target: tuple[float, float], run: _PollRun) -> None:
        """Seeding target reached: optionally pause the torrent, then notify (once per torrent)."""
        target_sec, target_hours = target
        if t_hash in self._seed_notified or int(item.get("seeding_time", 0) or 0) < target_sec:
            return
        auto_paused = False
        if self.is_auto_pause_enabled(t_hash) and not is_paused_state(str(item.get("state", ""))):
            try:
                self._qbt.pause_torrents(t_hash)
                auto_paused = True
            except QBittorrentError as exc:
                self._logger.warning("Auto-pause failed for %s: %s", t_hash[:12], exc)
        run.pace()
        self._send_seed_target_notification(item, target_hours, auto_paused=auto_paused)
        self._seed_notified.add(t_hash)
        run.seed_dirty = True
        rule = self.category_rule(str(item.get("category") or ""))
        if rule and rule["delete_after_seed"]:
            run.pace()
            self._send_delete_proposal(item, bool(rule["delete_files"]))
        if self._on_seed_target_reached is not None:
            try:
                self._on_seed_target_reached(item)
            except Exception as exc:  # a failing statistics hook must not hide the notification
                self._logger.warning("Seed target callback failed: %s", exc)

    def _check_smart_rules(
        self, item: dict[str, Any], t_hash: str, completed: bool, cfg: dict[str, Any], run: _PollRun
    ) -> None:
        """Smart seeding rules: ratio limit reached, or a dead (stalled) torrent for N days."""
        ratio = float(item.get("ratio", 0.0) or 0.0)
        ratio_key = f"r:{t_hash}"
        if completed and cfg["ratio_limit"] > 0.0 and ratio >= cfg["ratio_limit"] and ratio_key not in self._smart_notified:
            self._apply_smart_rule(
                item, t_hash, cfg, run, ratio_key, "smart_rule_reason_ratio",
                f"{fmt_num(ratio, 2)} ≥ {fmt_num(cfg['ratio_limit'], 2)}",
            )
        if cfg["stalled_days"] <= 0:
            return
        stall_sec = cfg["stalled_days"] * 86400
        added_on = int(item.get("added_on", 0) or 0)
        last_act = int(item.get("last_activity", 0) or 0) or added_on
        stall_key = f"s:{t_hash}"
        is_stalled_dead = (
            int(item.get("dlspeed", 0) or 0) == 0
            and int(item.get("upspeed", 0) or 0) == 0
            and added_on > 0
            and (run.now - added_on) >= stall_sec
            and (run.now - last_act) >= stall_sec
        )
        if is_stalled_dead and stall_key not in self._smart_notified:
            idle_days = int((run.now - last_act) // 86400)
            self._apply_smart_rule(item, t_hash, cfg, run, stall_key, "smart_rule_reason_stalled", f"{idle_days}d (0 B/s)")
        elif not is_stalled_dead and stall_key in self._smart_notified:
            self._smart_notified.discard(stall_key)
            run.smart_dirty = True

    def _apply_smart_rule(
        self, item: dict[str, Any], t_hash: str, cfg: dict[str, Any], run: _PollRun, key: str, reason_key: str, reason_val: str
    ) -> None:
        paused_now = False
        if cfg["action"] == "pause":
            try:
                self._qbt.pause_torrents(t_hash)
                paused_now = True
            except QBittorrentError:
                pass
        run.pace()
        self._send_smart_rule_notification(item, reason_key=reason_key, reason_val=reason_val, auto_paused=paused_now)
        self._smart_notified.add(key)
        run.smart_dirty = True

    def _hashes_to_keep(self, current_hashes: set[str]) -> set[str]:
        """Current torrents plus those missing for less than FORGET_AFTER_SEC.

        While qBittorrent restarts it can list no torrents, or only some, for a while. Forgetting them at
        once would repeat their seed-target and rule notifications (and auto-pauses) when they come back.
        """
        now = time.monotonic()
        missing = self._missing_since
        for h in self._known_hashes - current_hashes:
            missing.setdefault(h, now)
        for h in current_hashes:
            missing.pop(h, None)
        for h in [h for h, since in missing.items() if now - since >= self.FORGET_AFTER_SEC]:
            del missing[h]
        return current_hashes | set(missing)

    def _finish_poll(self, torrents: list[dict[str, Any]], current_hashes: set[str], run: _PollRun) -> None:
        """Forget removed torrents (after a grace period), run auto-recovery and persist what changed."""
        keep = self._hashes_to_keep(current_hashes)
        if current_hashes and time.monotonic() - self._last_adders_prune >= 3600:
            self._last_adders_prune = time.monotonic()
            adders.prune(self._state, current_hashes)   # "My torrents": forget the ones deleted from qBittorrent
        self._notified.intersection_update(keep)
        self._seen_downloading.intersection_update(keep)
        self._known_hashes = keep
        try:
            self._auto_recover(torrents)
        except QBittorrentError as exc:
            self._logger.warning("Auto-recover step failed: %s", exc)
        before_seed_len = len(self._seed_notified)
        self._seed_notified.intersection_update(keep)

        before_smart_len = len(self._smart_notified)
        self._smart_notified = {
            k for k in self._smart_notified
            if (k.split(":", 1)[1] if ":" in k else k) in keep
        }

        ap_dirty = False
        with self._lock:
            stale = [h for h in self._auto_pause_map if h not in keep]
            for h in stale:
                del self._auto_pause_map[h]
                ap_dirty = True
            ap_snapshot = dict(self._auto_pause_map)

        if self._state is not None:
            if run.seed_dirty or len(self._seed_notified) != before_seed_len:
                self._state.set("seed_target_notified", sorted(self._seed_notified))
            if run.smart_dirty or len(self._smart_notified) != before_smart_len:
                self._state.set("smart_rule_notified", sorted(self._smart_notified))
            if ap_dirty:
                self._state.set("seed_autopause_map", ap_snapshot)

        self._initialized = True

    _ACTIVE_DL_STATES = ("downloading", "forcedDL", "stalledDL", "metaDL", "forcedMetaDL")
    _ERROR_STATES = ("missingFiles", "error")

    # ---- Auto recovery (torrents in error after a restart) ----

    @property
    def recover_enabled(self) -> bool:
        with self._lock:
            return self._recover_enabled

    def set_recover_enabled(self, value: bool) -> None:
        with self._lock:
            self._recover_enabled = bool(value)
            if not value:
                self._recover.clear()

    def qbt_is_local(self) -> bool:
        try:
            host = urllib.parse.urlparse(str(self._qbt.get_connection_info().get("url") or "")).hostname or ""
        except Exception:
            return False
        return host in ("127.0.0.1", "localhost", "::1") or host.startswith("127.")

    @staticmethod
    def _torrent_path(item: dict) -> str:
        return str(item.get("content_path") or item.get("save_path") or "").strip()

    def recover_now(self) -> int:
        """Try to resume errored torrents right away (those whose files are in place)."""
        if not self.qbt_is_local():
            return 0
        torrents = self._qbt.get_torrents()
        targets = [
            str(t["hash"]) for t in torrents
            if str(t.get("state", "")) in self._ERROR_STATES and os.path.exists(self._torrent_path(t))
        ]
        if targets:
            self._qbt.resume_torrents(targets)
            now = time.monotonic()
            with self._lock:
                for h in targets:
                    self._recover[h] = {"step": 1, "ts": now, "name": "", "missing_since": None, "missing_sent": False}
        return len(targets)

    def _auto_recover(self, torrents: list) -> None:
        if not self.recover_enabled or not self.qbt_is_local():
            return
        now = time.monotonic()
        errored = {str(t["hash"]): t for t in torrents if t.get("hash") and str(t.get("state", "")) in self._ERROR_STATES}
        recovered: list = []
        to_resume: list = []
        to_recheck: list = []
        failed: list = []
        missing: list = []
        with self._lock:
            for h in list(self._recover):
                if h not in errored:
                    if self._recover[h]["step"] >= 1:
                        recovered.append(self._recover[h]["name"] or h[:10])
                    del self._recover[h]
            for h, t in errored.items():
                name = str(t.get("name") or h[:10])
                e = self._recover.setdefault(h, {"step": 0, "ts": now, "name": name, "missing_since": None, "missing_sent": False})
                e["name"] = name
                if not os.path.exists(self._torrent_path(t)):
                    # The disk may not be mounted yet: NEVER recheck while the files are missing
                    # (a recheck would drop the torrent to 0% and download it again).
                    e["missing_since"] = e["missing_since"] or now
                    if not e["missing_sent"] and now - e["missing_since"] >= 600:
                        e["missing_sent"] = True
                        missing.append(name)
                    continue
                e["missing_since"] = None
                if e["step"] == 0:
                    to_resume.append(h)
                    e.update(step=1, ts=now)
                elif e["step"] == 1 and now - e["ts"] >= self._recover_wait:
                    to_recheck.append(h)
                    e.update(step=2, ts=now)
                elif e["step"] == 2 and now - e["ts"] >= 1800:
                    e["step"] = 3
                    failed.append(name)
        if to_resume:
            self._logger.info("Auto-recover: resuming %d errored torrent(s)", len(to_resume))
            self._qbt.resume_torrents(to_resume)
        if to_recheck:
            self._logger.info("Auto-recover: rechecking %d torrent(s)", len(to_recheck))
            self._qbt.recheck_torrents(to_recheck)

        self._send_recover_report(recovered, failed, missing)

    @per_recipient_language
    def _send_recover_report(self, recovered: list, failed: list, missing: list) -> None:
        def _names(items: list) -> str:
            shown = "\n".join(f"• {escape_html(n[:60])}" for n in items[:10])
            return shown + (f"\n<i>… +{len(items) - 10}</i>" if len(items) > 10 else "")

        if recovered:
            self._broadcast(
                self._tr.t("rc_recovered_msg", count=len(recovered), names=_names(recovered)),
                reply_markup=nb.with_nav(self._tr, [nb.LIST_ALL, nb.RECOVER]),
            )
        if failed:
            self._broadcast(
                self._tr.t("rc_failed_msg", count=len(failed), names=_names(failed)),
                reply_markup=nb.with_nav(self._tr, [nb.LIST_ERR, nb.LOGS_QBT]),
                critical=True,
            )
        if missing:
            self._broadcast(
                self._tr.t("rc_missing_msg", count=len(missing), names=_names(missing)),
                reply_markup=nb.with_nav(self._tr, [nb.LIST_ERR, nb.DISKS]),
                critical=True,
            )

    @per_recipient_language
    def _send_completion_notification(self, torrent: dict, moved_to: str = "") -> None:
        short_hash = str(torrent.get("hash", "")).strip()[:12]
        text = self._tr.t(
            "notify_completed",
            name=escape_html(torrent.get("name", "Unknown")),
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
        self._broadcast(text, reply_markup=markup, critical=False)

    @per_recipient_language
    def _send_smart_rule_notification(
        self, torrent: dict, reason_key: str, reason_val: str, auto_paused: bool = False
    ) -> None:
        short_hash = str(torrent.get("hash", "")).strip()[:12]
        reason_txt = self._tr.t(reason_key, val=escape_html(reason_val))
        text = self._tr.t(
            "smart_rule_alert_msg",
            reason=reason_txt,
            name=escape_html(torrent.get("name", "Unknown")),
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
        self._broadcast(text, reply_markup=markup, critical=False)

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
            name=escape_html(torrent.get("name", "Unknown")),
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
        self._broadcast(text, reply_markup=markup, critical=False)

    def _handle_poll_error(self, exc: Exception) -> None:
        self._wd_fail_count += 1
        self._logger.debug(
            "Notifier poll failed (%s/%s): %s",
            self._wd_fail_count,
            self._wd_threshold,
            exc,
        )
        if not self._wd_enabled or self._wd_fail_count < self._wd_threshold:
            return

        now = time.monotonic()
        if self._wd_is_down and (now - self._wd_last_alert_at) < self._wd_cooldown_sec:
            return

        self._wd_is_down = True
        self._wd_last_alert_at = now
        with self._lock:
            has_cmd = bool(self._wd_restart_cmd)
        self._send_watchdog_down(self._wd_fail_count, str(exc), has_cmd)

    @per_recipient_language
    def _send_watchdog_down(self, fails: int, error: str, has_cmd: bool) -> None:
        text = self._tr.t(
            "watchdog_down",
            fails=fails,
            error=escape_html(error[:180]),
        )
        markup: dict[str, Any] | None = None
        if has_cmd:
            markup = {
                "inline_keyboard": [
                    [
                        {
                            "text": f"🔄 {self._tr.t('btn_watchdog_restart')}",
                            "callback_data": "wd:rs",
                        }
                    ]
                ]
            }
        markup = nb.with_nav(self._tr, [nb.LOGS_QBT, nb.SERVICES], markup)
        self._broadcast(text, reply_markup=markup, critical=True)

    def _handle_poll_success(self) -> None:
        was_down = self._wd_is_down
        self._wd_fail_count = 0
        self._wd_is_down = False
        if was_down and self._wd_enabled:
            self._send_watchdog_recovered()

    @per_recipient_language
    def _send_watchdog_recovered(self) -> None:
        self._broadcast(
            self._tr.t("watchdog_recovered"),
            reply_markup=nb.with_nav(self._tr, [nb.STATUS, nb.LIST_ERR]),
            critical=True,
        )

    def _run(self) -> None:
        self._logger.info(
            "Notifier started (interval: %ss, complete: %s, seed_target: %sh [%s], smart_rules: %s, watchdog: %s).",
            self._interval,
            self._notify_on_complete,
            self._seed_target_hours,
            self._notify_on_seed_target,
            self._smart_rules["enabled"],
            self._wd_enabled,
        )
        while not self._stop_event.is_set():
            try:
                self._poll_once()
                self._handle_poll_success()
            except QBittorrentError as exc:
                self._handle_poll_error(exc)
            except Exception as exc:
                self._logger.exception("Unexpected notifier error: %s", exc)

            self._stop_event.wait(self._interval)
        self._logger.info("Notifier stopped.")
