from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import getpass
except ImportError:
    getpass = None  # type: ignore[assignment]

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from api.qbittorrent import QBittorrentAuthError, QBittorrentClient, QBittorrentError
from core.config import DEFAULT_CONFIG, _deep_merge
from telegram.client import TelegramClient, TelegramError

_PLACEHOLDER_TOKENS = ("YOUR_TELEGRAM_BOT_TOKEN", "PUT_YOUR_BOT_TOKEN")
_QBT_CONF_CANDIDATES = (
    Path("/opt/etc/qbittorrent/config/qBittorrent.conf"),
    Path("/opt/etc/qbittorrent/qBittorrent.conf"),
    Path("/opt/var/lib/qbittorrent/.config/qBittorrent/qBittorrent.conf"),
    Path("/root/.config/qBittorrent/qBittorrent.conf"),
    Path.home() / ".config/qBittorrent/qBittorrent.conf",
)


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    val = input(f"{label}{suffix}: ").strip()
    return val if val else default


def _prompt_secret(label: str, has_existing: bool = False) -> str:
    hint = " [mevcut korunur, degistirmek icin yazin]" if has_existing else ""
    prompt_str = f"{label}{hint}: "
    if getpass is not None:
        try:
            return getpass.getpass(prompt_str).strip()
        except Exception:
            pass
    return input(prompt_str).strip()


def _is_placeholder_token(token: str) -> bool:
    t = str(token or "").strip()
    return (not t) or (":" not in t) or any(p in t for p in _PLACEHOLDER_TOKENS)


def _tcp_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _discover_qbt_defaults() -> Dict[str, str]:
    """Auto-detect qBittorrent WebUI port, username, and save path from local config or ports."""
    info = {"url": "", "username": "admin", "save_path": ""}

    for conf in _QBT_CONF_CANDIDATES:
        if not conf.exists() or not conf.is_file():
            continue
        try:
            text = conf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        port_m = re.search(r"(?im)^WebUI\\Port\s*=\s*(\d+)", text)
        user_m = re.search(r"(?im)^WebUI\\Username\s*=\s*(.+)$", text)
        https_m = re.search(r"(?im)^WebUI\\HTTPS\\Enabled\s*=\s*(true|1)", text)
        save_m = re.search(
            r"(?im)^(?:Downloads\\SavePath|Session\\DefaultSavePath)\s*=\s*(.+)$", text
        )

        if port_m:
            scheme = "https" if https_m else "http"
            info["url"] = f"{scheme}://127.0.0.1:{port_m.group(1).strip()}"
        if user_m:
            info["username"] = user_m.group(1).strip()
        if save_m:
            info["save_path"] = save_m.group(1).strip()
        if info["url"]:
            break

    if not info["url"]:
        for port in (9080, 8080, 8081):
            if _tcp_open("127.0.0.1", port):
                info["url"] = f"http://127.0.0.1:{port}"
                break

    if not info["url"]:
        info["url"] = "http://127.0.0.1:9080"

    return info


def _discover_watchdog_command() -> str:
    """Auto-detect qBittorrent service restart command on Entware or systemd."""
    init_dir = Path("/opt/etc/init.d")
    if init_dir.is_dir():
        matches = sorted(
            p for p in init_dir.iterdir()
            if p.is_file() and "qbit" in p.name.lower()
        )
        if matches:
            return f"{matches[0]} restart"

    if shutil.which("systemctl"):
        for svc in ("qbittorrent-nox", "qbittorrent"):
            try:
                proc = subprocess.run(
                    ["systemctl", "list-unit-files", f"{svc}*.service"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                for line in proc.stdout.splitlines():
                    unit = line.split()[0] if line.split() else ""
                    if unit.endswith(".service"):
                        return f"systemctl restart {unit}"
            except OSError:
                pass
    return ""


def _load_existing_config(cfg_path: Path) -> Dict[str, Any]:
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return _deep_merge(DEFAULT_CONFIG, raw)
        except (OSError, json.JSONDecodeError):
            pass
    return _deep_merge(DEFAULT_CONFIG, {})


def _save_config_atomic(cfg_path: Path, cfg: Dict[str, Any]) -> None:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_name(cfg_path.name + ".tmp")
    payload = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    with tmp_path.open("w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    if os.name == "posix":
        os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, cfg_path)


def _auto_detect_admin_id(tg: TelegramClient, bot_username: str, timeout_sec: int = 60) -> Optional[int]:
    """Wait for the admin to tap Start in Telegram and capture their numeric user ID."""
    print(f"\n-> Simdi Telegram'da @{bot_username} sohbetini acip 'Baslat' (/start) tusuna basin.")
    print(f"   Telegram ID'niz otomatik algilanacak (bekleme suresi: {timeout_sec} sn)...")

    offset: Optional[int] = None
    try:
        old = tg.get_updates(timeout=1)
        if old:
            offset = int(old[-1]["update_id"]) + 1
    except TelegramError:
        pass

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            updates = tg.get_updates(offset=offset, timeout=5)
        except TelegramError:
            time.sleep(2)
            continue

        for upd in updates:
            offset = int(upd["update_id"]) + 1
            msg = upd.get("message") or {}
            frm = msg.get("from") or {}
            uid = frm.get("id")
            if isinstance(uid, int):
                name = str(frm.get("first_name") or frm.get("username") or uid)
                print(f"   [OK] Admin ID yakalandi: {uid} ({name})")
                return uid
    print("   [!] Sure doldu, elle girise geciliyor.")
    return None


def _configure_telegram(cfg: Dict[str, Any]) -> Tuple[str, List[int]]:
    print("\n=== [1/3] Telegram Bot Ayarlari ===")
    existing_token = str(cfg["telegram"].get("bot_token") or "").strip()
    has_valid_existing = not _is_placeholder_token(existing_token)

    tg: Optional[TelegramClient] = None
    bot_username = "qbot"
    token = ""

    while True:
        entered = _prompt_secret("Telegram Bot Token (@BotFather)", has_existing=has_valid_existing)
        candidate = entered if entered else (existing_token if has_valid_existing else "")
        if _is_placeholder_token(candidate):
            print("   [!] Gecerli bir BotFather token'i girin (orn: 123456:AAH...).")
            continue

        print("   Token dogrulaniyor...")
        client = TelegramClient(bot_token=candidate, request_timeout=15)
        try:
            me = client.get_me()
            bot_username = str(me.get("username") or "qbot")
            print(f"   [OK] Baglandi: @{bot_username}")
            tg = client
            token = candidate
            break
        except TelegramError as exc:
            print(f"   [HATA] Telegram baglantisi basarisiz: {exc}")
            has_valid_existing = False

    existing_admins = [
        int(x) for x in cfg["telegram"].get("admin_ids", [])
        if isinstance(x, int) and x != 123456789
    ]
    if existing_admins:
        keep = _prompt(
            f"Mevcut Admin ID listesi {existing_admins} korunsun mu? (E/h)", default="E"
        ).lower()
        if keep in ("e", "y", "yes", "evet"):
            return token, existing_admins

    mode = _prompt(
        "Admin Telegram ID'si otomatik algilansin mi? (E=Otomatik / h=Elle gir)", default="E"
    ).lower()
    detected_id: Optional[int] = None
    if mode in ("e", "y", "yes", "evet") and tg is not None:
        detected_id = _auto_detect_admin_id(tg, bot_username, timeout_sec=60)

    if detected_id is not None:
        return token, [detected_id]

    while True:
        raw_ids = _prompt("Admin Telegram ID (birden fazlaysa virgulle ayirin)")
        try:
            parsed = [int(x.strip()) for x in raw_ids.split(",") if x.strip()]
            if parsed:
                return token, parsed
        except ValueError:
            pass
        print("   [!] Lutfen sadece sayisal Telegram ID girin (orn: 512345678).")


def _configure_qbittorrent(cfg: Dict[str, Any]) -> Tuple[str, str, str, str]:
    print("\n=== [2/3] qBittorrent WebUI Ayarlari ===")
    detected = _discover_qbt_defaults()

    cur_url = str(cfg["qbittorrent"].get("url") or "").strip()
    default_url = cur_url if cur_url and cur_url != "http://127.0.0.1:9080" else detected["url"]
    cur_user = str(cfg["qbittorrent"].get("username") or "").strip() or detected["username"]
    cur_pass = str(cfg["qbittorrent"].get("password") or "").strip()
    has_existing_pass = bool(cur_pass) and cur_pass != "YOUR_QBITTORRENT_PASSWORD"
    cur_save = str(cfg["qbittorrent"].get("default_save_path") or "").strip() or detected["save_path"]

    print(f"   Otomatik tespit -> URL: {default_url} | Kullanici: {cur_user}")

    while True:
        url = _prompt("qBittorrent WebUI URL", default=default_url).rstrip("/")
        if not (url.startswith("http://") or url.startswith("https://")):
            print("   [!] URL http:// veya https:// ile baslamalidir.")
            continue

        username = _prompt("qBittorrent Kullanici Adi", default=cur_user)
        entered_pass = _prompt_secret("qBittorrent WebUI Parolasi", has_existing=has_existing_pass)
        password = entered_pass if entered_pass else (cur_pass if has_existing_pass else "")

        print("   qBittorrent baglantisi test ediliyor...")
        client = QBittorrentClient(
            base_url=url, username=username, password=password, verify_ssl=False, timeout=10
        )
        try:
            client.login()
            ver = client.get_app_version()
            print(f"   [OK] qBittorrent {ver} baglantisi dogrulandi!")
            try:
                pref_save = str(client.get_preferences().get("save_path") or "").strip()
                if pref_save:
                    cur_save = pref_save
            except QBittorrentError:
                pass
            break
        except QBittorrentAuthError as exc:
            print(f"   [HATA] Kullanici adi veya parola hatali: {exc}")
        except QBittorrentError as exc:
            print(f"   [HATA] qBittorrent'e ulasilamadi: {exc}")

        retry = _prompt("Tekrar denemek ister misiniz? (E=Tekrar dene / h=Bu haliyle kaydet)", default="E").lower()
        if retry not in ("e", "y", "yes", "evet"):
            break

    save_path = _prompt(
        "Varsayilan indirme klasoru (bos birakilabilir)", default=cur_save
    )
    return url, username, password, save_path


def _configure_extras(cfg: Dict[str, Any]) -> Tuple[int, str]:
    print("\n=== [3/3] Seed Hedefi ve Watchdog ===")
    cur_hours = int(cfg["bot"].get("seed_target_hours", 150))
    while True:
        raw_h = _prompt("Seed hedefi bildirim suresi (saat, 0=kapali)", default=str(cur_hours))
        try:
            hours = max(0, int(raw_h))
            break
        except ValueError:
            print("   [!] Lutfen tam sayi girin (orn: 150).")

    detected_wd = _discover_watchdog_command()
    cur_wd = str(cfg.get("watchdog", {}).get("restart_command") or "").strip() or detected_wd
    if detected_wd:
        print(f"   Otomatik tespit edilen servis komutu: {detected_wd}")
    wd_cmd = _prompt("Watchdog yeniden baslatma komutu (bos=kapali)", default=cur_wd)
    return hours, wd_cmd


def _start_entware_service() -> None:
    init_script = Path("/opt/etc/init.d/S99qbot")
    if not init_script.exists():
        return

    ans = _prompt("\nqBot servisi simdi baslatilsin mi? (E/h)", default="E").lower()
    if ans not in ("e", "y", "yes", "evet"):
        return

    print("   Servis baslatiliyor...")
    subprocess.run([str(init_script), "restart"], check=False)
    time.sleep(3)
    subprocess.run([str(init_script), "status"], check=False)


def run_wizard(config_path: Path) -> int:
    print("==========================================")
    print("   qBot v2.6.0 — Interaktif Kurulum")
    print("==========================================")
    print(f"Hedef yapilandirma: {config_path}")

    cfg = _load_existing_config(config_path)

    token, admin_ids = _configure_telegram(cfg)
    qbt_url, qbt_user, qbt_pass, save_path = _configure_qbittorrent(cfg)
    seed_hours, wd_cmd = _configure_extras(cfg)

    cfg["telegram"]["bot_token"] = token
    cfg["telegram"]["admin_ids"] = admin_ids
    cfg["qbittorrent"]["url"] = qbt_url
    cfg["qbittorrent"]["username"] = qbt_user
    cfg["qbittorrent"]["password"] = qbt_pass
    cfg["qbittorrent"]["default_save_path"] = save_path
    cfg["bot"]["seed_target_hours"] = seed_hours
    cfg["bot"]["notify_on_seed_target"] = seed_hours > 0
    cfg["watchdog"]["enabled"] = True
    cfg["watchdog"]["restart_command"] = wd_cmd

    _save_config_atomic(config_path, cfg)
    print(f"\n[OK] {config_path} guvenli sekilde kaydedildi (chmod 600).")

    _start_entware_service()
    print("\nKurulum tamamlandi! Telegram botunuzdan dilinizi secip /menu ile baslayabilirsiniz.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="qBot interactive setup wizard")
    parser.add_argument(
        "--config",
        default=str(BASE_DIR / "config.json"),
        help="Path to config.json",
    )
    args = parser.parse_args()
    try:
        return run_wizard(Path(args.config))
    except KeyboardInterrupt:
        print("\nKurulum iptal edildi.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())