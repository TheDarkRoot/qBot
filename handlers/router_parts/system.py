"""System: logs, orphan file cleanup, sysinfo, the RSS command and the scheduler."""

from __future__ import annotations

import math
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from api.qbittorrent import QBittorrentError
from core.formatters import (
    fmt_num,
    fmt_pct_sign,
    format_duration,
    format_limit,
    format_size,
    format_speed,
    truncate,
)
from core.security import safe_command_argv
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import (
    _format_timestamp,
)
from monitor.maintenance import read_bot_log_tail, safe_delete_orphan, scan_orphans
from monitor.network_info import collect_network_snapshot
from monitor.system_info import collect_system_snapshot
from telegram.client import escape_html, truncate_html

_ORPHANS_PER_PAGE = 6


def _qbt_log_icon(log_type: int) -> str:
    return "🔴" if log_type == 8 else ("⚠️" if log_type == 4 else "ℹ️")


def _storage_usage_bar(used_pct: float, width: int = 8) -> str:
    pct = max(0.0, min(100.0, float(used_pct or 0.0)))
    filled = int(round((pct / 100.0) * width))
    # Four steps by fill (enh H, v2.33.2): green < 60 %, yellow < 80 %, orange < 90 %, red otherwise.
    ch = "🟥" if pct >= 90.0 else ("🟧" if pct >= 80.0 else ("🟨" if pct >= 60.0 else "🟩"))
    return ch * filled + "⬜" * (width - filled)


def _temp_indicator(temp_c: int | None) -> str:
    if temp_c is None:
        return "⚪"
    return "🔴" if temp_c >= 49 else ("🟡" if temp_c >= 40 else "🟢")


def _format_duration(seconds: Any) -> str:
    return format_duration(seconds, 2)


class SystemMixin(RouterContext):
    """System: logs, orphan file cleanup, sysinfo, the RSS command and the scheduler."""


    def _render_logs(self, src: str = "qbot") -> tuple[str, dict[str, Any]]:
        if src == "qbt":
            recent = self._qbt.get_main_log()[-20:]
            if not recent:
                body = self._tr.t("logs_empty")
            else:
                lines = []
                for it in recent:
                    ts = it.get("timestamp", 0)
                    if isinstance(ts, (int, float)) and ts > 10_000_000_000:
                        ts = int(ts // 1000)
                    lines.append(f"{_qbt_log_icon(int(it.get('type', 1)))} [{_format_timestamp(ts)}] {truncate(str(it.get('message', '')).strip(), 120)}")
                raw_txt = "\n".join(lines)
                shown = ("…\n" + raw_txt[-3390:]) if len(raw_txt) > 3400 else raw_txt
                body = f"<pre>{escape_html(shown)}</pre>"
            text = self._tr.t("logs_header_qbt", count=len(recent)) + "\n\n" + body
        else:
            cands = ([self._log_file] if self._log_file is not None else []) + [Path("/tmp/qbot.log"), Path("logs/qbot.log")]
            lp, tail = read_bot_log_tail(cands, max_lines=30, secrets=self._secrets)
            shown = ("…\n" + tail[-3390:]) if len(tail) > 3400 else tail
            body = self._tr.t("logs_empty") if not tail else f"<pre>{escape_html(shown)}</pre>"
            text = self._tr.t("logs_header_qbot", path=escape_html(lp or "—")) + "\n\n" + body
        markup = {"inline_keyboard": [
            [{"text": f"{'• ' if src == 'qbot' else ''}🤖 qBot", "callback_data": "lg:qbot"},
             {"text": f"{'• ' if src == 'qbt' else ''}🌀 qBittorrent", "callback_data": "lg:qbt"}],
            [{"text": f"⬇️ {self._tr.t('btn_log_download')}", "callback_data": f"lg:dl:{src}"}],
            [self._btn_back("hb:sy"), {"text": "🔄", "callback_data": f"lg:{src}"}, self._btn_home()],
        ]}
        return text, markup

    def _send_log_file(self, chat_id: int, src: str) -> None:
        """Send the full log as a file named by app and time, e.g. qBot_2026-12-19_01-55.log (enh K)."""
        stamp = time.strftime("%Y-%m-%d_%H-%M", time.localtime())
        if src == "qbt":
            lines = []
            for it in self._qbt.get_main_log(last_known_id=-1):
                ts = it.get("timestamp", 0)
                if isinstance(ts, (int, float)) and ts > 10_000_000_000:
                    ts = int(ts // 1000)
                lines.append(f"[{_format_timestamp(ts)}] {str(it.get('message', '')).strip()}")
            content = ("\n".join(lines) or "(empty)").encode("utf-8", "replace")
            name = f"qBittorrent_{stamp}.log"
        else:
            cands = ([self._log_file] if self._log_file is not None else []) + [Path("/tmp/qbot.log"), Path("logs/qbot.log")]
            _lp, text = read_bot_log_tail(cands, max_lines=5000, secrets=self._secrets)
            content = (text or "(empty)").encode("utf-8", "replace")
            name = f"qBot_{stamp}.log"
        self._tg.send_document(chat_id, name, content, caption=f"📜 {escape_html(name)}")

    def _resolve_cleanup_root(self) -> str:
        if self._default_save_path and Path(self._default_save_path).exists():
            return self._default_save_path
        try:
            pp = str(self._qbt.get_preferences().get("save_path", "")).strip()
            if pp and Path(pp).exists():
                return pp
        except QBittorrentError:
            pass
        return self._default_save_path

    def _create_orphan_scan(self) -> str:
        res = scan_orphans(self._resolve_cleanup_root(), self._qbt.get_torrents())
        sid = uuid.uuid4().hex[:6]
        with self._lock:
            if len(self._orphan_scans) >= 6:
                del self._orphan_scans[min(self._orphan_scans, key=lambda k: self._orphan_scans[k]["created_at"])]
            self._orphan_scans[sid] = {**res, "created_at": time.monotonic()}
        return sid

    def _render_cleanup_list(self, sid: str, page: int) -> tuple[str, dict[str, Any]]:
        with self._lock:
            scan = self._orphan_scans.get(sid)
        if not scan:
            return self._tr.t("cleanup_expired"), {"inline_keyboard": [[{"text": f"🔍 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"}]]}
        rl = escape_html(truncate(str(scan["root"] or "—"), 42))
        if not scan["exists"]:
            return self._tr.t("cleanup_no_path", path=rl), {"inline_keyboard": [[self._btn_back("hb:sy"), self._btn_home()]]}
        items = scan["items"]
        if not items:
            return self._tr.t("cleanup_empty", path=rl), {"inline_keyboard": [[self._btn_back("hb:sy"), {"text": f"🔄 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"}, self._btn_home()]]}
        tp = max(1, math.ceil(len(items) / _ORPHANS_PER_PAGE))
        page = max(0, min(page, tp - 1))
        st = page * _ORPHANS_PER_PAGE
        lines = [self._tr.t("cleanup_header", path=rl, count=len(items), total_size=format_size(scan["total_size"]), page=page + 1, pages=tp), ""]
        rows: list[list[dict[str, str]]] = []
        for idx, e in enumerate(items[st : st + _ORPHANS_PER_PAGE], start=st):
            ic = "📁" if e["is_dir"] else ("🧩" if e["is_partial"] else "📄")
            sz = format_size(e["size"])
            lines.append(f"{ic} <b>{idx + 1}.</b> {escape_html(truncate(e['name'], 38))} (<b>{sz}</b>)")
            rows.append([{"text": f"🗑 {idx + 1}. {truncate(e['name'], 24)} ({sz})", "callback_data": f"cl:cf:{sid}:{idx}:{page}"}])
        nav: list[dict[str, str]] = []
        if page > 0:
            nav.append({"text": "⬅️", "callback_data": f"cl:ls:{sid}:{page - 1}"})
        nav.append({"text": f"🔄 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"})
        if page + 1 < tp:
            nav.append({"text": "➡️", "callback_data": f"cl:ls:{sid}:{page + 1}"})
        rows.extend([nav, [self._btn_back("hb:sy"), self._btn_home()]])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _send_cleanup_scan(self, chat_id: int, msg_id: int | None, cb_id: str | None = None) -> None:
        text, markup = self._render_cleanup_list(self._create_orphan_scan(), 0)
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_panel(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._ack(cb_id, self._tr.t("callback_refreshed"))

    def _handle_cleanup_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str]) -> None:
        sub = parts[1]
        if sub == "sc":
            self._run_bg(self._send_cleanup_scan, chat_id, msg_id, cb_id)
        elif sub == "ls" and len(parts) >= 4:
            text, markup = self._render_cleanup_list(parts[2], int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub in ("cf", "ok") and len(parts) >= 5:
            sid, idx, page = parts[2], (int(parts[3]) if parts[3].isdigit() else -1), (int(parts[4]) if parts[4].isdigit() else 0)
            with self._lock:
                scan = self._orphan_scans.get(sid)
            if not scan or not (0 <= idx < len(scan["items"])):
                self._ack(cb_id, self._tr.t("cleanup_expired"), alert=True)
                return
            entry = scan["items"][idx]
            if sub == "cf":
                text = self._tr.t("cleanup_confirm", name=escape_html(entry["name"]), size=format_size(entry["size"]))
                mk = {"inline_keyboard": [[{"text": f"🔥 {self._tr.t('btn_cleanup_confirm')}", "callback_data": f"cl:ok:{sid}:{idx}:{page}"}], [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"cl:ls:{sid}:{page}"}]]}
                self._update_msg(chat_id, msg_id, text, reply_markup=mk)
                self._ack(cb_id)
            else:
                ok, err = safe_delete_orphan(scan["root"], entry["path"])
                if not ok:
                    self._ack(cb_id, f"Error: {err[:160]}", alert=True)
                    return
                text, markup = self._render_cleanup_list(self._create_orphan_scan(), 0)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._ack(cb_id, self._tr.t("cleanup_deleted", name=truncate(entry["name"], 28)))
        else:
            self._ack(cb_id)

    def _render_sysinfo(self, tab: str = "sum", chat_id: int = 0) -> tuple[str, dict[str, Any]]:
        snap = collect_system_snapshot(disk_paths=self._disk_paths, smart_devices=self._smart_devices, preferred_save_path=self._default_save_path, skip_standby=False)
        if tab == "dsk":
            lines = self._sysinfo_disk_lines(snap)
        else:
            lines = self._sysinfo_summary_lines(snap) + self._sysinfo_network_lines() + self._sysinfo_storage_lines(snap)
        t = self._tr.t
        rows: list[list[dict[str, str]]] = [[
            {"text": f"{'• ' if tab == 'sum' else ''}📊 {t('sysinfo_tab_summary')}", "callback_data": "sy:sum"},
            {"text": f"{'• ' if tab == 'dsk' else ''}🩺 {t('sysinfo_tab_disks')}", "callback_data": "sy:dsk"},
        ]]
        # bug E (v2.33): the Short test / Standby buttons show on BOTH tabs, not only on Disks.
        rows.extend(self._disk_action_rows(snap, chat_id))
        if self._watcher is not None:
            on = self._watcher.enabled
            rows.append([{"text": f"{'🔔' if on else '🔕'} {t('btn_alerts')}: {t('on_label' if on else 'off_label')}", "callback_data": f"sy:tg:{tab}"}])
        # bug E: this page had no Back button; it now returns to the System hub.
        rows.append(self._nav_row(back="hb:sy", refresh=f"sy:{tab}"))
        return truncate_html("\n".join(lines)), {"inline_keyboard": rows}

    def _disk_action_rows(self, snap: dict[str, Any], chat_id: int) -> list[list[dict[str, str]]]:
        """One button per disk that opens its panel (capacity + tests), and the device cache the sm:*
        callbacks index into. Built the same way on both sysinfo tabs (bug E), and the panel adds the
        extra tests and the colored capacity bar (enh G/H, v2.33.2)."""
        disks = snap.get("smart") or []
        rows: list[list[dict[str, str]]] = []
        devs: list[str] = []
        for idx, disk in enumerate(disks):
            dev_path = str(disk.get("device") or "")
            devs.append(dev_path)
            if disk.get("smart_supported") and idx < 6 and dev_path:
                short = dev_path.split("/")[-1]
                rows.append([{"text": f"💿 {short}", "callback_data": f"sm:d:{idx}"}])
        if chat_id:
            self.set_smart_devices_cache(chat_id, devs)
        return rows

    def _disk_capacity_for(self, snap: dict[str, Any], dev_path: str) -> dict[str, Any] | None:
        """Match a S.M.A.R.T. device (e.g. /dev/sdb) to a mounted filesystem for the capacity bar."""
        base = dev_path.split("/")[-1]
        if not base:
            return None
        for d in snap.get("disks") or []:
            dd = str(d.get("device") or "")
            if d.get("exists") and (dd == dev_path or dd.split("/")[-1].startswith(base)):
                return d
        return None

    def render_disk_panel(self, chat_id: int, idx: int) -> tuple[str, dict[str, Any]]:
        """Disk detail panel (enh H): colored capacity bar, identity and health, then the test buttons."""
        snap = collect_system_snapshot(disk_paths=self._disk_paths, smart_devices=self._smart_devices,
                                       preferred_save_path=self._default_save_path, skip_standby=True)
        disks = snap.get("smart") or []
        self._disk_action_rows(snap, chat_id)   # refresh the device cache so sm:* indexes stay valid
        if not (0 <= idx < len(disks)):
            return self._render_sysinfo("dsk", chat_id)
        t = self._tr.t
        disk = disks[idx]
        dev_path = str(disk.get("device") or "")
        short = dev_path.split("/")[-1] or "?"
        lines = [t("disk_panel_title", device=escape_html(short))]
        cap = self._disk_capacity_for(snap, dev_path)
        if cap is not None:
            lines.append(f"{_storage_usage_bar(float(cap['used_pct']), 10)} <b>{fmt_pct_sign(cap['used_pct'], 1)}</b>")
            lines.append(t("sysinfo_usage_line", used=format_size(cap["used"]), used_pct=fmt_num(cap["used_pct"], 1),
                          free=format_size(cap["free"]), free_pct=fmt_num(cap["free_pct"], 1)))
        lines.extend(self._sysinfo_disk_identity(disk, dev_path))
        supported = bool(disk.get("smart_supported"))
        if supported:
            lines.extend(self._sysinfo_disk_health(disk))
        else:
            lines.append(f"   • {t('sysinfo_smart_unsupported')}")
        rows: list[list[dict[str, str]]] = []
        if supported:
            rows = [
                [{"text": f"🩺 {t('btn_smart_test')}", "callback_data": f"sm:st:{idx}"},
                 {"text": f"🔬 {t('btn_smart_long')}", "callback_data": f"sm:lt:{idx}"}],
                [{"text": f"🚚 {t('btn_smart_conveyance')}", "callback_data": f"sm:ct:{idx}"},
                 {"text": f"💤 {t('btn_disk_standby')}", "callback_data": f"sm:sp:{idx}"}],
            ]
        rows.append(self._nav_row(back="sy:dsk", refresh=f"sm:d:{idx}"))
        return "\n".join(lines), {"inline_keyboard": rows}

    def _sysinfo_summary_lines(self, snap: dict[str, Any]) -> list[str]:
        t = self._tr.t
        lines = [t("sysinfo_header", os_name=escape_html(snap["os_name"]), uptime=_format_duration(snap["uptime_sec"]), load=escape_html(snap["load"])), ""]
        if snap.get("thermals"):
            lines.append(t("sysinfo_soc_temp", temps=" | ".join(f"{escape_html(z['name'])}: <b>{fmt_num(z['temp_c'], 1)}°C</b>" for z in snap["thermals"][:3])))
        if snap["mem_total"] > 0:
            lines.append(t("sysinfo_mem", used=format_size(snap["mem_used"]), total=format_size(snap["mem_total"]), pct=fmt_num(snap["mem_used"] / snap["mem_total"] * 100.0, 1)))
        if snap["swap_total"] > 0:
            lines.append(t("sysinfo_swap", used=format_size(snap["swap_used"]), total=format_size(snap["swap_total"]), pct=fmt_num(snap["swap_used"] / snap["swap_total"] * 100.0, 1)))
            for sw in snap.get("swaps") or []:
                lines.append(f"   • <code>{escape_html(sw['name'])}</code>: {format_size(sw['used'])} / {format_size(sw['total'])} (<b>{fmt_pct_sign(sw['used_pct'], 1)}</b>)")
        if snap["bot_rss"] > 0:
            lines.append(t("sysinfo_bot_rss", rss=format_size(snap["bot_rss"])))
        if snap.get("qbt_rss", 0) > 0:
            lines.append(t("sysinfo_qbt_rss", rss=format_size(snap["qbt_rss"])))
        return lines

    def _sysinfo_network_lines(self) -> list[str]:
        net_snap = collect_network_snapshot(sample_sec=0.35)
        if not (net_snap.get("supported") and net_snap.get("interfaces")):
            return []
        lines = ["", self._tr.t("sysinfo_net_title")]
        for nic in net_snap["interfaces"][:3]:
            tag = "🌐" if nic["is_default"] else "•"
            lines.append(
                f"{tag} <code>{escape_html(nic['name'])}</code>: "
                f"⬇️ {format_speed(nic['rx_bps'])} ({format_size(nic['rx_bytes'])}) • "
                f"⬆️ {format_speed(nic['tx_bps'])} ({format_size(nic['tx_bytes'])})"
            )
        wan_ip = str(self._state.get("last_wan_ip") or "").strip() if self._state is not None else ""
        if wan_ip:
            lines.append(f"🌍 WAN IP: <code>{escape_html(wan_ip)}</code>")
        return lines

    def _sysinfo_storage_lines(self, snap: dict[str, Any]) -> list[str]:
        if not snap.get("disks"):
            return []
        t = self._tr.t
        lines = ["", t("sysinfo_storage_title")]
        for d in snap["disks"]:
            lbl = escape_html(str(d.get("label") or (t(d["label_key"]) if d.get("label_key") else d["path"])))
            dp = escape_html(truncate(str(d.get("display_path") or d["path"]), 32))
            if not d.get("exists"):
                lines.append(f"• <b>{lbl}</b> (<code>{dp}</code>): —")
                continue
            lines.append(f"\n📁 <b>{lbl}</b> (<code>{dp}</code>)\n   {_storage_usage_bar(float(d['used_pct']), 8)} <b>{fmt_pct_sign(d['used_pct'], 1)}</b>")
            lines.append(t("sysinfo_dev_line", dev=escape_html(str(d.get("device") or "—")), fs=escape_html(str(d.get("fstype") or "—")), total=format_size(d["total"])))
            lines.append(t("sysinfo_usage_line", used=format_size(d["used"]), used_pct=fmt_num(d["used_pct"], 1), free=format_size(d["free"]), free_pct=fmt_num(d["free_pct"], 1)))
        return lines

    def _sysinfo_disk_lines(self, snap: dict[str, Any]) -> list[str]:
        """Disks tab text: one block per disk (identity, S.M.A.R.T. health). The test/standby buttons and
        the device cache are built by _disk_action_rows so both tabs share one source of truth."""
        lines = [self._tr.t("sysinfo_disks_title")]
        disks = snap.get("smart") or []
        if not disks:
            return lines + ["", self._tr.t("sysinfo_no_disks")]
        for disk in disks:
            dev_path = str(disk.get("device") or "")
            lines.extend(self._sysinfo_disk_identity(disk, dev_path))
            if not disk.get("smart_supported"):
                lines.append(f"   • {self._tr.t('sysinfo_smart_unsupported')}")
                continue
            lines.extend(self._sysinfo_disk_health(disk))
        return lines

    def _sysinfo_disk_identity(self, s: dict[str, Any], dev_path: str) -> list[str]:
        t = self._tr.t
        mt = s.get("media_type") or ""
        icon = {"HDD": "💿", "SSD": "💽"}.get(mt, "🔌")
        media = {"HDD": "HDD", "SSD": "SSD", "USB_FLASH": t("sysinfo_media_usb")}.get(mt, "")
        model = str(s.get("model") or "").strip()
        name_parts = [p for p in (str(s.get("vendor") or "").strip(), model) if p and (not model or p.lower() not in model.lower() or p == model)]
        badges = [b for b in (media, f"{s['rpm']} RPM" if s.get("rpm") else "") if b]
        media_lbl = f" ({' • '.join(badges)})" if badges else ""
        lines = [f"\n{icon} <code>{escape_html(dev_path)}</code> — <b>{escape_html(truncate(' '.join(name_parts) if name_parts else 'Disk', 28))}</b>{escape_html(media_lbl)}"]
        fw = f" | FW: <code>{escape_html(s['firmware'])}</code>" if s.get("firmware") else ""
        lines.append(f"   • {t('sysinfo_serial')}: <code>{escape_html(s['serial']) if s.get('serial') else '—'}</code>{fw}")
        extra = [x for x in (
            f"{t('sysinfo_conn')}: {escape_html(s['usb_speed'])}" if s.get("usb_speed") else "",
            f"{t('sysinfo_cap')}: <b>{format_size(s['physical_bytes'])}</b>" if s.get("physical_bytes", 0) > 0 else "",
        ) if x]
        if extra:
            lines.append("   • " + " | ".join(extra))
        return lines

    def _sysinfo_disk_health(self, s: dict[str, Any]) -> list[str]:
        t = self._tr.t
        passed = s.get("passed")
        health = "🟢 OK" if passed is True else ("🔴 FAIL" if passed is False else "⚪ —")
        temp, power = s.get("temp_c"), s.get("power_state")
        power_lbl = {"active": f" | ⚡ {t('sysinfo_power_active')}", "standby": f" | 💤 {t('sysinfo_power_standby')}"}.get(str(power), "")
        lines = [f"   • {t('sysinfo_health')}: {health} | {_temp_indicator(temp)} <b>{f'{temp}°C' if temp is not None else '—'}</b>{power_lbl}"]
        usage = []
        if s.get("power_on_hours") is not None:
            hours = int(s["power_on_hours"])
            usage.append(t("sysinfo_poh", hours=f"{hours:,}", days=hours // 24))
        if s.get("power_cycles") is not None:
            usage.append(t("sysinfo_cycles", cycles=f"{int(s['power_cycles']):,}"))
        if usage:
            lines.append("   • " + " | ".join(usage))
        if any(s.get(k) is not None for k in ("reallocated", "pending", "uncorrectable", "crc_errors")):
            lines.append("   • " + t("sysinfo_sectors", reall=s.get("reallocated", 0), pend=s.get("pending", 0), uncorr=s.get("uncorrectable", 0), crc=s.get("crc_errors", 0)))
        return lines

    def _handle_sysinfo_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str]) -> None:
        toast, tab = self._tr.t("callback_refreshed"), "sum"
        if parts[1] == "tg":
            tab = parts[2] if len(parts) >= 3 and parts[2] in ("sum", "dsk") else "sum"
            if self._watcher is not None:
                ns = not self._watcher.enabled
                self._settings.save({("monitor", "enabled"): ns})
                toast = self._tr.t("alerts_toggled_on" if ns else "alerts_toggled_off")
        elif parts[1] in ("sum", "dsk"):
            tab = parts[1]
        text, markup = self._render_sysinfo(tab=tab, chat_id=chat_id)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _send_sysinfo_bg(self, chat_id: int, tab: str) -> None:
        text, markup = self._render_sysinfo(tab=tab, chat_id=chat_id)
        self._send_panel(chat_id, text, reply_markup=markup)

    def _handle_rss_command(self, chat_id: int, arg: str) -> None:
        if not arg:
            text, markup = self.render_rss_panel(chat_id, tab="feeds")
            self._send_panel(chat_id, text, reply_markup=markup)
            return
        pts = arg.split(maxsplit=1)
        sub, rest = pts[0].lower(), (pts[1].strip() if len(pts) > 1 else "")
        if sub == "rules":
            text, markup = self.render_rss_panel(chat_id, tab="rules")
            self._send_panel(chat_id, text, reply_markup=markup)
        elif sub == "add" and rest:
            ap = rest.split()
            if not (ap[0].startswith("http://") or ap[0].startswith("https://")):
                self._send_msg(chat_id, self._tr.t("rss_usage"))
                return
            self._qbt.add_rss_feed(url=ap[0], path=ap[1] if len(ap) > 1 else "")
            self._send_msg(chat_id, self._tr.t("rss_added", name=escape_html(ap[1] if len(ap) > 1 else ap[0])))
        elif sub in ("del", "remove") and rest:
            self._qbt.remove_rss_item(rest)
            self._send_msg(chat_id, self._tr.t("rss_removed", name=escape_html(rest)))
        elif sub == "rule" and rest:
            try:
                rname = self.create_rss_rule_from_line(rest)
                self._send_msg(chat_id, self._tr.t("rss_rule_added", name=escape_html(rname)))
            except ValueError as exc:
                self._send_msg(chat_id, self._tr.t("settings_save_fail", error=escape_html(str(exc))))
        else:
            self._send_msg(chat_id, self._tr.t("rss_usage"))

    def _render_schedule_panel(self) -> tuple[str, dict[str, Any]]:
        if self._scheduler is None:
            return self._tr.t("sched_unavailable"), {"inline_keyboard": []}
        info, u = self._scheduler.get_summary(), self._tr.t("unlimited")
        sl = self._tr.t("on_label" if info["enabled"] else "off_label")
        text = self._tr.t(
            "sched_msg", state=sl, current=self._tr.t("sched_profile_night" if info["current_profile"] == "night" else "sched_profile_day"),
            night_start=info["night_start"], night_end=info["night_end"], night_dl=format_limit(info["night_dl_bytes"], u), night_ul=format_limit(info["night_ul_bytes"], u),
            day_dl=format_limit(info["day_dl_bytes"], u), day_ul=format_limit(info["day_ul_bytes"], u),
        )
        rows = [
            [{"text": f"{'⏸' if info['enabled'] else '▶️'} {self._tr.t('btn_sched_toggle')}: {sl}", "callback_data": "sc:tg"}],
            [{"text": f"⚡ {self._tr.t('btn_sched_apply')}", "callback_data": "sc:ap"}, {"text": f"⚙️ {self._tr.t('menu_btn_settings')}", "callback_data": "ss:m"}],
            [self._btn_back("cf:c:dl"), self._btn_refresh("sc:rf"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_schedule_command(self, chat_id: int, arg: str) -> None:
        if self._scheduler is None:
            self._send_msg(chat_id, self._tr.t("sched_unavailable"))
            return
        sub = arg.strip().lower()
        if sub in ("on", "enable", "1"):
            self._settings.save({("scheduler", "enabled"): True})
        elif sub in ("off", "disable", "0"):
            self._settings.save({("scheduler", "enabled"): False})
        elif sub == "apply":
            self._scheduler.apply_now(notify=False)
        text, markup = self._render_schedule_panel()
        self._send_panel(chat_id, text, reply_markup=markup)

    def _handle_schedule_callback(self, cb_id: str, chat_id: int, msg_id: int, action: str) -> None:
        if self._scheduler is None:
            self._ack(cb_id, self._tr.t("sched_unavailable"), alert=True)
            return
        toast = self._tr.t("callback_refreshed")
        if action == "tg":
            ns = not self._scheduler.enabled
            self._settings.save({("scheduler", "enabled"): ns})
            toast = self._tr.t("sched_toggled_on" if ns else "sched_toggled_off")
        elif action == "ap":
            self._scheduler.apply_now(notify=False)
            toast = self._tr.t("sched_applied")
        text, markup = self._render_schedule_panel()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)
    def _restart_qbt_bg(self, chat_id: int) -> None:
        cmd = self._watchdog_restart_cmd
        if not cmd:
            self._send_msg(chat_id, self._tr.t("watchdog_no_cmd"))
            return
        try:
            argv = safe_command_argv(cmd)
        except ValueError as exc:
            self._audit.record("-", "watchdog_exec", "blocked", cmd)
            self._send_msg(chat_id, self._tr.t("wd_cmd_blocked", error=escape_html(f"{cmd} → {exc}"[:200])))
            return
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
            if proc.returncode != 0:
                err_out = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                self._send_msg(chat_id, self._tr.t("watchdog_restart_fail", error=escape_html(err_out[:200])))
                return
            time.sleep(3.5)
            self._qbt.login()
            self._send_msg(chat_id, self._tr.t("watchdog_restart_ok", version=escape_html(self._qbt.get_app_version())))
        except (OSError, ValueError, subprocess.TimeoutExpired, QBittorrentError) as exc:
            self._send_msg(chat_id, self._tr.t("watchdog_restart_fail", error=escape_html(str(exc)[:200])))
