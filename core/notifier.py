from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core import adders, clock, push, user_prefs
from core import notify_buttons as nb
from core.formatters import fmt_num, format_size, is_paused_state
from core.i18n import Translator
from core.localize import recipients
from core.media_server import MediaRefresher
from core.notifier_parts.messages import NotifierMessagesMixin
from core.notifier_parts.recovery import RecoveryMixin
from core.notifier_parts.watchdog import WatchdogMixin
from core.pausing import HOLD
from core.state import StateStore
from core.torrent_sync import TorrentSync
from telegram.client import TelegramClient, TelegramError, escape_html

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
    seed_events: list[tuple[dict[str, Any], bool]] = field(default_factory=list)
    delete_offers: list[tuple[dict[str, Any], bool]] = field(default_factory=list)
    smart_events: list[tuple[dict[str, Any], str, str, bool]] = field(default_factory=list)

    def pace(self) -> None:
        """Leave a short gap between consecutive alerts (Telegram flood limits)."""
        if self.sent > 0:
            time.sleep(0.35)
        self.sent += 1


class CompletionNotifier(NotifierMessagesMixin, RecoveryMixin, WatchdogMixin):
    """Background watcher for completion, seed-time target (Auto-Pause), smart Ratio/Stalled rules, and watchdog."""

    # A torrent that stops being listed is forgotten only after this long (see _track_missing).
    FORGET_AFTER_SEC = 1800.0
    # What was already reported about a torrent (seeding target, smart rules, the auto-pause choice) is
    # kept much longer: a router restart, a qBittorrent that is still loading its torrents or a switch
    # to another server must never make old torrents look new.
    REMEMBER_REPORTED_SEC = 7 * 86400.0
    # More notifications of one kind than this in one check go out as one summary message.
    CATCHUP_LIMIT = 3
    # qBittorrent is still loading or moving the torrent: its statistics may not be filled in yet.
    _LOADING_STATES = frozenset({"checkingResumeData", "checkingUP", "checkingDL", "moving", "unknown", "allocating"})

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
        self._done: list[tuple[dict[str, Any], str]] = []   # finished, not told yet
        self._done_told = 0.0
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
        # Warm-up after qBot or qBittorrent (re)starts (bug L, v2.33.1): for a short window the seeding
        # statistics qBittorrent reports can be wrong (a reset last_activity, an inflated seeding_time,
        # momentary zero speeds), which used to fire "dead torrent" and "seed target reached" notices for
        # torrents that were fine. During warm-up these checks only record baselines and never notify.
        self._warmup_sec = max(180.0, self._interval * 3.0)
        self._warmup_until = time.monotonic() + self._warmup_sec
        # What qBot itself has seen, so one bad reading cannot flag a torrent as dead:
        #  _activity_obs: per torrent, the last progress/uploaded and when they last changed (monotonic).
        self._activity_obs: dict[str, dict[str, float]] = {}
        # v2.14.0: the "downloaded" notification is only sent for torrents that were REALLY seen
        # downloading in this process (or were added while the bot was running).
        # Torrents that reach 100% through a recheck produce no notification.
        self._seen_downloading: set[str] = set()
        self._known_hashes: set[str] = set()
        self._missing_since: dict[str, float] = {}   # hash -> when it stopped being listed (monotonic)
        self._last_adders_prune = float("-inf")

        self._category_rules: dict[str, Any] = {"enabled": False, "rules": []}
        self.update_category_rules_config(**(category_rules_cfg or {}))

        rc = auto_recover_cfg or {}
        self._recover_enabled = bool(rc.get("enabled", False))
        self._recover_wait = max(30, int(rc.get("resume_wait_sec", 90) or 90))
        self._recover: dict[str, dict[str, Any]] = {}

        # Seeding target (v2.32.0): a torrent is reported only when it was seen BELOW the target before
        # ("watched", kept in state.json) and is now at or past it. A torrent that is past the target the
        # first time qBot sees it (after a restart, while qBittorrent is still loading, on another server)
        # is recorded silently, so nothing that was reported before is ever reported again.
        self._seed_watch: set[str] = self._load_hash_set("seed_target_watch")
        self._seed_notified: set[str] = self._load_hash_set("seed_target_notified")

        self._smart_notified: set[str] = self._load_hash_set("smart_rule_notified")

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

        # Auto re-announce (enh N, v2.33.3): per torrent {interval_sec, until_ts (None = until cancelled),
        # next_ts}. The poll loop re-announces each due torrent and drops entries that are over or gone.
        raw_ra = self._state.get("auto_reannounce", {}) if self._state is not None else {}
        self._auto_reannounce: dict[str, dict[str, float | None]] = {}
        if isinstance(raw_ra, dict):
            for k, v in raw_ra.items():
                if k and isinstance(v, dict) and v.get("interval_sec"):
                    self._auto_reannounce[str(k)] = {
                        "interval_sec": float(v["interval_sec"]),
                        "until_ts": (float(v["until_ts"]) if v.get("until_ts") else None),
                        "next_ts": float(v.get("next_ts") or 0.0),
                    }

        # Torrents remembered in state.json count as known (and as missing until listed): a first list
        # that is still incomplete after a restart does not make qBot forget them.
        remembered = (self._seed_watch | self._seed_notified | set(self._auto_pause_map) | set(self._auto_reannounce)
                      | {k.split(":", 1)[1] for k in self._smart_notified if ":" in k})
        started = time.monotonic()
        self._known_hashes = set(remembered)
        self._missing_since = dict.fromkeys(remembered, started)

        wd = watchdog_cfg or {}
        self._wd_enabled = bool(wd.get("enabled", True))
        self._wd_threshold = max(1, int(wd.get("fail_threshold", 3)))
        self._wd_cooldown_sec = max(300, int(wd.get("alert_cooldown_min", 30)) * 60)
        self._wd_restart_cmd = str(wd.get("restart_command") or "").strip()
        self._wd_fail_count = 0
        self._wd_is_down = False
        self._wd_last_alert_at = 0.0
        self._wd_born = time.monotonic()
        self.set_watchdog_auto_restart(wd.get("auto_restart_min", 0))

        self._thread = threading.Thread(
            target=self._run, name="qbot-notifier", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    _loop_at: float | None = None
    on_torrents: Callable[[list[dict[str, Any]]], None] | None = None   # the automation engine listens to the list

    def stuck_for(self) -> float:
        """Seconds since the watcher loop last started a round, while its thread runs (else 0)."""
        if self._loop_at is None or not self._thread.is_alive():
            return 0.0
        return time.monotonic() - self._loop_at

    def join(self, timeout: float = 5.0) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _load_hash_set(self, key: str) -> set[str]:
        raw = self._state.get(key, []) if self._state is not None else []
        return {str(h) for h in raw if h} if isinstance(raw, list) else set()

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

    # ---- Auto re-announce (enh N, v2.33.3) ----
    _REANNOUNCE_MIN_INTERVAL = 600.0   # never faster than every 10 minutes (tracker-friendly)

    def set_auto_reannounce(self, torrent_hash: str, interval_sec: float, duration_sec: float | None) -> None:
        """Re-announce this torrent every interval_sec, until duration_sec has passed (None = until cancelled)."""
        interval = max(self._REANNOUNCE_MIN_INTERVAL, float(interval_sec))
        now = time.time()
        entry = {
            "interval_sec": interval,
            "until_ts": (now + float(duration_sec)) if duration_sec else None,
            "next_ts": now + interval,
        }
        with self._lock:
            self._auto_reannounce[str(torrent_hash)] = entry
        self._persist_reannounce()

    def cancel_auto_reannounce(self, torrent_hash: str) -> None:
        with self._lock:
            self._auto_reannounce.pop(str(torrent_hash), None)
        self._persist_reannounce()

    def get_auto_reannounce(self, torrent_hash: str) -> dict[str, float | None] | None:
        with self._lock:
            entry = self._auto_reannounce.get(str(torrent_hash))
            return dict(entry) if entry else None

    def _persist_reannounce(self) -> None:
        if self._state is None:
            return
        with self._lock:
            snapshot = {k: dict(v) for k, v in self._auto_reannounce.items()}
        self._state.set("auto_reannounce", snapshot)

    def _process_auto_reannounce(self, present: set[str]) -> None:
        """Re-announce due torrents; drop entries that are finished or whose torrent is gone."""
        if not self._auto_reannounce or not clock.time_trusted():
            return
        now = time.time()
        due: list[str] = []
        changed = False
        with self._lock:
            for h, e in list(self._auto_reannounce.items()):
                if h not in present:
                    continue   # not in this (possibly partial) listing: leave it, prune when truly gone
                until = e["until_ts"]
                if until is not None and now >= until:
                    del self._auto_reannounce[h]
                    changed = True
                    continue
                if now >= float(e["next_ts"] or 0.0):
                    due.append(h)
                    e["next_ts"] = now + float(e["interval_sec"] or 0.0)
                    changed = True
        for h in due:
            try:
                self._qbt.reannounce_torrents(h)
            except Exception as exc:
                self._logger.warning("Auto re-announce failed for %s: %s", h[:12], exc)
        if changed:
            self._persist_reannounce()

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
        push.CHANNEL.mirror(text, critical, reply_markup)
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
        if self.on_torrents is not None:
            self.on_torrents(torrents)
        with self._lock:
            notify_complete = self._notify_on_complete
            notify_seed = self._notify_on_seed_target
            seed_target = (self._seed_target_sec, self._seed_target_hours)
            smart_cfg = dict(self._smart_rules)

        run = _PollRun(now=time.time())
        if not notify_seed and self._seed_watch:
            # Seeding-target notices are off: forget what was being watched, so switching them on again
            # later does not report everything that passed the target in the meantime.
            self._seed_watch.clear()
            run.seed_dirty = True
        current_hashes: set[str] = set()
        for item in torrents:
            t_hash = str(item.get("hash", ""))
            if not t_hash:
                continue
            current_hashes.add(t_hash)
            completed = self._is_completed(item)
            self._track_completion(item, t_hash, completed, notify_complete, run.now)
            if str(item.get("state", "")) in self._LOADING_STATES:
                continue   # statistics may not be loaded yet: decide on the next check
            warming = self._in_warmup()
            if completed and notify_seed:
                self._check_seed_target(item, t_hash, seed_target, run, warming)
            if smart_cfg["enabled"] and not is_paused_state(str(item.get("state", ""))):
                self._check_smart_rules(item, t_hash, completed, smart_cfg, run, warming)
        self._tell_done(run.now)
        self._send_events(run, seed_target[1])
        self._process_auto_reannounce(current_hashes)
        self._finish_poll(torrents, current_hashes, run)

    def _new_window(self) -> float:
        """How recently a torrent must have been added (by qBittorrent's clock) to count as new."""
        return 2.0 * self._interval + 120.0

    def arm_warmup(self) -> None:
        """Start (or restart) the warm-up window; called at start-up and when qBittorrent reconnects."""
        self._warmup_until = time.monotonic() + self._warmup_sec

    def _in_warmup(self) -> bool:
        return time.monotonic() < self._warmup_until

    def _track_activity(self, item: dict[str, Any], t_hash: str, stall_sec: int) -> bool:
        """Record qBot's own view of a torrent's progress/upload and return True if it looks truly idle:
        no progress and no upload for the whole stall window as qBot observed it (not from qBittorrent's
        added_on/last_activity, which reset after a restart). Current speeds must also be zero."""
        progress = float(item.get("progress", 0.0) or 0.0)
        uploaded = float(item.get("uploaded", 0) or 0)
        now = time.monotonic()
        obs = self._activity_obs.get(t_hash)
        if obs is None or progress > obs["progress"] + 1e-9 or uploaded > obs["uploaded"]:
            self._activity_obs[t_hash] = {"progress": progress, "uploaded": uploaded, "since": now}
            return False
        obs["progress"] = progress
        obs["uploaded"] = uploaded
        speeds_zero = int(item.get("dlspeed", 0) or 0) == 0 and int(item.get("upspeed", 0) or 0) == 0
        return speeds_zero and (now - obs["since"]) >= stall_sec

    def _track_completion(self, item: dict[str, Any], t_hash: str, completed: bool, notify: bool,
                          now: float | None = None) -> None:
        """Notify once when a torrent that was seen downloading (or added since start-up) completes.

        "Added since start-up" compares qBittorrent's added_on with the current time of the same clock,
        so a router clock that was wrong when qBot started (no time sync yet after a reboot) cannot make
        old torrents look new.
        """
        ts = time.time() if now is None else now
        added_on = int(item.get("added_on", 0) or 0)
        is_new = (
            self._initialized
            and t_hash not in self._known_hashes
            and added_on > 0
            and abs(ts - added_on) <= self._new_window()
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
        moved_to = "" if HOLD.on else self._apply_move_rule(item)
        if notify:
            self._done.append((item, moved_to))
        self._notify_adder(item, moved_to)
        self.media.request_refresh(item)

    DONE_GAP_SEC = 90.0   # the first is told at once; what finishes soon after it comes in one message

    def _tell_done(self, now: float) -> None:
        """Several torrents that finish one after the other make one notification instead of a row of them."""
        if not self._done or 0 <= now - self._done_told < self.DONE_GAP_SEC:
            return
        done, self._done, self._done_told = self._done, [], now
        if len(done) == 1:
            self._send_completion_notification(done[0][0], moved_to=done[0][1])
        else:
            self._send_completions([item for item, _moved in done])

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
        if uid is None or not enabled or uid in self._chat_ids or not user_prefs.notify_done(self._state, uid):
            return
        with self._tr.for_user(uid):
            text = self._tr.t("adder_done", name=escape_html(str(item.get("name") or "")),
                              size=format_size(item.get("size", 0)))
            if moved_to:
                text += "\n" + self._tr.t("cg_moved", path=escape_html(moved_to))
            try:
                self._tg.send_message(uid, text, reply_markup=nb.with_app(self._tr, f"tor-{item.get('hash') or ''}"))
            except TelegramError as exc:
                self._logger.warning("Could not tell user %s that a torrent finished: %s", uid, exc)

    def _check_seed_target(self, item: dict[str, Any], t_hash: str, target: tuple[float, float], run: _PollRun, warming: bool = False) -> None:
        """Seeding target reached while qBot was watching: optionally pause, then report (once)."""
        target_sec, _target_hours = target
        seeding = int(item.get("seeding_time", 0) or 0)
        if seeding < target_sec:
            if t_hash in self._seed_notified:   # added again, or the target was raised
                if seeding <= 0:
                    return   # wait for real statistics before treating a reported torrent as new
                self._seed_notified.discard(t_hash)
                run.seed_dirty = True
            if t_hash not in self._seed_watch:
                self._seed_watch.add(t_hash)
                run.seed_dirty = True
            return
        if t_hash not in self._seed_watch:
            if t_hash not in self._seed_notified:   # already past the target when first seen: not reported
                self._seed_notified.add(t_hash)
                run.seed_dirty = True
            return
        if warming:
            return   # watched and past the target, but qBittorrent just (re)started: wait for warm-up to end
        self._seed_watch.discard(t_hash)
        self._seed_notified.add(t_hash)
        run.seed_dirty = True
        auto_paused = False
        if self.is_auto_pause_enabled(t_hash) and not HOLD.on and not is_paused_state(str(item.get("state", ""))):
            try:
                self._qbt.pause_torrents(t_hash)
                auto_paused = True
            except QBittorrentError as exc:
                self._logger.warning("Auto-pause failed for %s: %s", t_hash[:12], exc)
        run.seed_events.append((item, auto_paused))
        rule = self.category_rule(str(item.get("category") or ""))
        if rule and rule["delete_after_seed"]:
            run.delete_offers.append((item, bool(rule["delete_files"])))
        if self._on_seed_target_reached is not None:
            try:
                self._on_seed_target_reached(item)
            except Exception as exc:  # a failing statistics hook must not hide the notification
                self._logger.warning("Seed target callback failed: %s", exc)

    def _check_smart_rules(
        self, item: dict[str, Any], t_hash: str, completed: bool, cfg: dict[str, Any], run: _PollRun, warming: bool = False
    ) -> None:
        """Smart seeding rules: ratio limit reached, or a dead (stalled) torrent for N days."""
        ratio = float(item.get("ratio", 0.0) or 0.0)
        ratio_key = f"r:{t_hash}"
        if (not warming and completed and cfg["ratio_limit"] > 0.0 and ratio >= cfg["ratio_limit"]
                and ratio_key not in self._smart_notified):
            self._apply_smart_rule(
                item, t_hash, cfg, run, ratio_key, "smart_rule_reason_ratio",
                f"{fmt_num(ratio, 2)} ≥ {fmt_num(cfg['ratio_limit'], 2)}",
            )
        if cfg["stalled_days"] <= 0:
            return
        stall_sec = cfg["stalled_days"] * 86400
        stall_key = f"s:{t_hash}"
        # "Dead" is decided from qBot's own observation of progress/upload, not from qBittorrent's
        # added_on/last_activity, which can reset after a reboot and brand an active torrent as dead
        # (bug L.1, v2.33.1). During warm-up qBot only records the baseline and never flags.
        is_stalled_dead = self._track_activity(item, t_hash, stall_sec)
        if warming:
            return
        if is_stalled_dead and stall_key not in self._smart_notified:
            idle_days = int((time.monotonic() - self._activity_obs[t_hash]["since"]) // 86400)
            self._apply_smart_rule(item, t_hash, cfg, run, stall_key, "smart_rule_reason_stalled", f"{idle_days}d (0 B/s)")
        elif not is_stalled_dead and stall_key in self._smart_notified:
            self._smart_notified.discard(stall_key)
            run.smart_dirty = True

    def _apply_smart_rule(
        self, item: dict[str, Any], t_hash: str, cfg: dict[str, Any], run: _PollRun, key: str, reason_key: str, reason_val: str
    ) -> None:
        paused_now = False
        if cfg["action"] == "pause" and not HOLD.on:
            try:
                self._qbt.pause_torrents(t_hash)
                paused_now = True
            except QBittorrentError:
                pass
        run.smart_events.append((item, reason_key, reason_val, paused_now))
        self._smart_notified.add(key)
        run.smart_dirty = True

    def _send_events(self, run: _PollRun, target_hours: float) -> None:
        """Send what this check found: one message each, or one summary when there are many (after a
        restart, many torrents can reach the target or a rule at the same time)."""
        if len(run.seed_events) > self.CATCHUP_LIMIT:
            run.pace()
            self._send_seed_summary(run.seed_events, target_hours)
        else:
            for item, auto_paused in run.seed_events:
                run.pace()
                self._send_seed_target_notification(item, target_hours, auto_paused=auto_paused)
        for item, delete_files in run.delete_offers:
            run.pace()
            self._send_delete_proposal(item, delete_files)
        if len(run.smart_events) > self.CATCHUP_LIMIT:
            run.pace()
            self._send_smart_summary(run.smart_events)
        else:
            for item, reason_key, reason_val, paused_now in run.smart_events:
                run.pace()
                self._send_smart_rule_notification(item, reason_key=reason_key, reason_val=reason_val, auto_paused=paused_now)

    @staticmethod
    def _listing_settled(torrents: list[dict[str, Any]]) -> bool:
        """Is this a complete list? Empty, or still loading after a qBittorrent start: no."""
        return bool(torrents) and not any(str(t.get("state", "")) == "checkingResumeData" for t in torrents)

    def _track_missing(self, current_hashes: set[str], settled: bool) -> tuple[set[str], set[str]]:
        """(recently listed, remembered): torrents that are listed or missing for less than
        FORGET_AFTER_SEC, and those missing for less than REMEMBER_REPORTED_SEC.

        Missing torrents are only dropped for good after a complete list (`settled`): while qBittorrent
        restarts it can list no torrents, or only some, for a while.
        """
        now = time.monotonic()
        missing = self._missing_since
        for h in self._known_hashes - current_hashes:
            missing.setdefault(h, now)
        for h in current_hashes:
            missing.pop(h, None)
        if settled:
            for h in [h for h, since in missing.items() if now - since >= self.REMEMBER_REPORTED_SEC]:
                del missing[h]
        recent = current_hashes | {h for h, since in missing.items() if now - since < self.FORGET_AFTER_SEC}
        return recent, current_hashes | set(missing)

    def _finish_poll(self, torrents: list[dict[str, Any]], current_hashes: set[str], run: _PollRun) -> None:
        """Forget removed torrents (after a grace period), run auto-recovery and persist what changed."""
        settled = self._listing_settled(torrents)
        recent, remembered = self._track_missing(current_hashes, settled)
        if settled and time.monotonic() - self._last_adders_prune >= 3600:
            self._last_adders_prune = time.monotonic()
            adders.prune(self._state, current_hashes)   # "My torrents": forget the ones deleted from qBittorrent
        self._known_hashes = remembered
        try:
            self._auto_recover(torrents)
        except QBittorrentError as exc:
            self._logger.warning("Auto-recover step failed: %s", exc)

        ap_dirty = False
        ap_snapshot: dict[str, bool] = {}
        if settled:
            self._notified.intersection_update(recent)
            self._seen_downloading.intersection_update(recent)
            for name in ("_seed_watch", "_seed_notified"):
                kept = getattr(self, name) & remembered
                if len(kept) != len(getattr(self, name)):
                    setattr(self, name, kept)
                    run.seed_dirty = True
            kept_smart = {k for k in self._smart_notified if (k.split(":", 1)[1] if ":" in k else k) in remembered}
            if len(kept_smart) != len(self._smart_notified):
                self._smart_notified = kept_smart
                run.smart_dirty = True
            for h in [h for h in self._activity_obs if h not in remembered]:
                del self._activity_obs[h]
            with self._lock:
                ra_stale = [h for h in self._auto_reannounce if h not in remembered]
                for h in ra_stale:
                    del self._auto_reannounce[h]
            if ra_stale:
                self._persist_reannounce()
            with self._lock:
                stale = [h for h in self._auto_pause_map if h not in remembered]
                for h in stale:
                    del self._auto_pause_map[h]
                    ap_dirty = True
                ap_snapshot = dict(self._auto_pause_map)

        if self._state is not None:
            if run.seed_dirty:
                self._state.set("seed_target_watch", sorted(self._seed_watch))
                self._state.set("seed_target_notified", sorted(self._seed_notified))
                self._state.set("seed_target_baselined", True)   # read by v2.31 and older after a rollback
            if run.smart_dirty:
                self._state.set("smart_rule_notified", sorted(self._smart_notified))
            if ap_dirty:
                self._state.set("seed_autopause_map", ap_snapshot)

        self._initialized = True

    _ACTIVE_DL_STATES = ("downloading", "forcedDL", "stalledDL", "metaDL", "forcedMetaDL")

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
            self._loop_at = time.monotonic()
            try:
                self._poll_once()
                self._handle_poll_success()
            except QBittorrentError as exc:
                self._handle_poll_error(exc)
            except Exception as exc:
                self._logger.exception("Unexpected notifier error: %s", exc)

            self._stop_event.wait(self._interval)
        if self._done:   # what waited for its company is told before the bot goes
            self._done_told = 0.0
            with contextlib.suppress(Exception):
                self._tell_done(time.time())
        self._logger.info("Notifier stopped.")
