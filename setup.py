"""qBot setup. With `--web` (what install.sh uses) it prints a link, a QR code and a one-time code: the rest
happens in the browser (handlers/webui/first.py). Without it, everything is asked for in the console.

The only thing asked from the user is the bot token (and the qBittorrent password if needed).
Everything else is detected:
  - Admin ID and language: captured when the link is tapped in Telegram and /start is sent
  - qBittorrent: URL / user / download folder from qBittorrent.conf; the saved or the old default password is tried
  - Watchdog: /opt/etc/init.d/S??qbittorrent or the systemd service
  - Protection pack (one question): Watchdog, Auto Recovery, Disk Guard, RAM alert and, when the
    download disk is a separate disk, a "wait for the disk to be mounted" patch for qBittorrent

Environment variables (for a fully unattended install):
  QBOT_TOKEN, QBOT_QBT_PASS, QBOT_PROTECT (y/n), QBOT_ADMIN_ID
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

try:
    import getpass
except ImportError:  # pragma: no cover
    getpass = None  # type: ignore[assignment]

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from api.qbittorrent import QBittorrentAuthError, QBittorrentClient, QBittorrentError  # noqa: E402
from core.config import DEFAULT_CONFIG, _deep_merge  # noqa: E402
from core.fileio import atomic_write_text, refresh_backup  # noqa: E402
from core.i18n import is_supported_language  # noqa: E402
from core.qbt_setup import installed as qbt_installed  # noqa: E402
from telegram.client import TelegramClient, TelegramError  # noqa: E402


def _app_version() -> str:
    """The version lives in one place (main.py APP_VERSION); the updater reads it from there too."""
    try:
        found = re.search(r'^APP_VERSION = "([0-9.]+)"', (BASE_DIR / "main.py").read_text(encoding="utf-8"), re.M)
    except OSError:
        return "?"
    return found.group(1) if found else "?"


VERSION = _app_version()
_PLACEHOLDER_TOKENS = ("YOUR_TELEGRAM_BOT_TOKEN", "PUT_YOUR_BOT_TOKEN")
_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_QBT_CONF_CANDIDATES = (
    Path("/opt/etc/qBittorrent_entware/config/qBittorrent.conf"),   # where Entware's own init script keeps it
    Path("/opt/etc/qbittorrent/config/qBittorrent.conf"),
    Path("/opt/etc/qbittorrent/qBittorrent.conf"),
    Path("/opt/etc/qBittorrent/config/qBittorrent.conf"),
    Path("/opt/var/lib/qbittorrent/.config/qBittorrent/qBittorrent.conf"),
    Path("/opt/root/.config/qBittorrent/qBittorrent.conf"),
    Path("/root/.config/qBittorrent/qBittorrent.conf"),
    Path.home() / ".config/qBittorrent/qBittorrent.conf",
)
_INIT_DIR = Path("/opt/etc/init.d")
WAIT_MARKER = "WAIT_MOUNT"
_EXTERNAL_MOUNT_PREFIXES = ("/tmp/mnt/", "/mnt/", "/media/", "/run/media/", "/srv/dev-disk")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

# Console texts of the setup wizard (English / Turkish). Language: QBOT_LANG=en|tr; otherwise
# Turkish when LANG/LC_ALL starts with "tr", else asked in an interactive session (default English).
_MSG: dict[str, tuple[str, str]] = {
    "title": ("qBot v{version} - Setup", "qBot v{version} - Otomatik Kurulum"),
    "s1": ("[1/4] Telegram", "[1/4] Telegram"),
    "s2": ("[2/4] Administrator", "[2/4] Yönetici"),
    "s3": ("[3/4] qBittorrent", "[3/4] qBittorrent"),
    "s4": ("[4/4] Protection pack", "[4/4] Koruma paketi"),
    "open_link": ("Open this link on your phone and tap START:", "Telefonunuzda şu bağlantıyı açın ve BAŞLAT'a dokunun:"),
    "or_start": ("(or open @{bot} in Telegram and send /start; waiting up to {mins} min)",
                 "(ya da Telegram'da @{bot} sohbetini açıp /start yazın; bekleme: {mins} dk)"),
    "no_token": ("No bot token. Run it like this: QBOT_TOKEN=123456:ABC... sh install.sh",
                 "Bot token yok. Şu şekilde çalıştırın: QBOT_TOKEN=123456:ABC... sh install.sh"),
    "ask_token": ("  Bot token (from @BotFather; hidden while typing)", "  Bot token (@BotFather'dan; yazarken görünmez)"),
    "bad_token": ("  [!] This does not look like a bot token (e.g. 123456789:AAH...).",
                  "  [!] Bu bir bot token'ı gibi görünmüyor (örn: 123456789:AAH...)."),
    "bot_ok": ("  [OK] Bot: @{bot}", "  [OK] Bot: @{bot}"),
    "token_err": ("  [ERROR] Token could not be verified: {err}", "  [HATA] Token doğrulanamadı: {err}"),
    "token_fail": ("Token could not be verified.", "Token doğrulanamadı."),
    "admin_kept": ("  [OK] Existing administrator kept: {ids}", "  [OK] Mevcut yönetici korundu: {ids}"),
    "admin_ok": ("  [OK] Administrator: {name} ({id})", "  [OK] Yönetici: {name} ({id})"),
    "admin_lang": (", language: {lang}", ", dil: {lang}"),
    "ask_id": ("  Time is up. Type your Telegram ID (@userinfobot shows it)",
               "  Süre doldu. Telegram ID'nizi yazın (@userinfobot gösterir)"),
    "no_admin": ("Could not get an administrator ID. Run again with QBOT_ADMIN_ID=...",
                 "Yönetici ID'si alınamadı. QBOT_ADMIN_ID=... ile tekrar çalıştırın."),
    "digits": ("  [!] Digits only.", "  [!] Yalnızca rakam girin."),
    "qbt_found": ("  Detected: {url} (user: {user})", "  Algılandı: {url} (kullanıcı: {user})"),
    "qbt_conf": (", settings file: {conf}", ", ayar dosyası: {conf}"),
    "qbt_down": ("  [!] qBittorrent is not reachable ({url}). Make sure it is running or fix the address.",
                 "  [!] qBittorrent'e ulaşılamadı ({url}). Çalıştığından emin olun ya da adresi düzeltin."),
    "ask_url": ("  WebUI address", "  WebUI adresi"),
    "ask_qbt_pw": ("  qBittorrent WebUI password (user: {user})", "  qBittorrent WebUI parolası (kullanıcı: {user})"),
    "qbt_auth": ("  [ERROR] Wrong user name or password.", "  [HATA] Kullanıcı adı ya da parola yanlış."),
    "ask_user": ("  User name", "  Kullanıcı adı"),
    "qbt_later": ("  [!] Could not sign in to qBittorrent; you can enter the details later in Telegram (Settings > Security).",
                  "  [!] qBittorrent'e giriş yapılamadı; bilgiler sonra Telegram'dan girilebilir (Ayarlar > Güvenlik)."),
    "qbt_absent": ("  [i] qBittorrent is not installed. The bot can install and connect it: open /setup in Telegram.",
                   "  [i] qBittorrent kurulu değil. Bot onu kurup bağlayabilir: Telegram'da /setup yazın."),
    "qbt_ok": ("  [OK] Connected to qBittorrent {ver}", "  [OK] qBittorrent {ver} bağlandı"),
    "qbt_temp_pw": ("  Found qBittorrent's temporary WebUI password in its log; trying it.",
                    "  qBittorrent'in günlüğünde geçici WebUI parolası bulundu; deneniyor."),
    "prot_desc": (
        "  Watchdog (restart qBittorrent if it crashes), Auto Recovery (fix errored torrents after a router\n"
        "  reboot), Disk Guard (pause when space runs low), RAM alert, a daily \"new qBot version\" alert and,\n"
        "  if needed, making qBittorrent wait for its download disk at boot.",
        "  Watchdog (qBittorrent çökerse yeniden başlat), Otomatik Kurtarma (yönlendirici yeniden başladıktan\n"
        "  sonra hatalı torrentleri düzelt), Disk Koruması (yer azalınca duraklat), RAM uyarısı, yeni qBot\n"
        "  sürümü çıkınca günlük bildirim ve gerekiyorsa qBittorrent'in indirme diskini beklemesi."),
    "ask_prot": ("  Enable the recommended protection pack? (Y/n)", "  Önerilen koruma paketi açılsın mı? (E/h)"),
    "prot_skip": ("  Skipped (everything can be enabled later in Telegram).", "  Atlandı (hepsi sonra Telegram'dan açılabilir)."),
    "prot_on": ("  [OK] Enabled: {items}", "  [OK] Açıldı: {items}"),
    "wait_ok": ("  [OK] qBittorrent will now wait for the {mount} disk at boot (backup: *.qbot.bak)",
                "  [OK] qBittorrent artık açılışta {mount} diskini bekleyecek (yedek: *.qbot.bak)"),
    "wait_already": ("  [OK] qBittorrent disk wait is already configured", "  [OK] qBittorrent disk bekleme ayarı zaten var"),
    "starting": ("Starting qBot...", "qBot başlatılıyor..."),
    "to_start": ("To start: {cmd}", "Başlatmak için: {cmd}"),
    "saved": ("[OK] Settings saved: {path} (chmod 600)", "[OK] Ayarlar kaydedildi: {path} (chmod 600)"),
    "done": ("Setup complete. @{bot} will send you a \"qBot is ready\" message in Telegram.",
             "Kurulum tamamlandı. Telegram'da @{bot} size bir 'qBot hazır' mesajı gönderecek."),
    "cancelled": ("Setup cancelled.", "Kurulum iptal edildi."),
    "web_open": ("Open this address in your browser, on a device in your home network:", "Tarayıcınızda bu adresi açın (ev ağınızdaki bir cihazdan):"),
    "web_scan": ("or scan this with your phone:", "ya da bunu telefonunuzla okutun:"),
    "web_code": ("One-time code: {code}   (valid for 1 hour, in the home network only)", "Tek kullanımlık kod: {code}   (1 saat, yalnızca ev ağında geçerli)"),
    "web_new": ("For a new code, or to see this again: {cmd}", "Yeni kod için ya da bunu yeniden görmek için: {cmd}"),
    "web_have": ("The WebUI already has an account. Sign in at: {url}", "WebUI'de zaten hesap var. Giriş adresi: {url}"),
    "web_no_ip": ("  [!] The address of this device in the home network was not found. Set it with QBOT_LAN_IP=192.168.1.1",
                  "  [!] Bu cihazın ev ağındaki adresi bulunamadı. QBOT_LAN_IP=192.168.1.1 ile belirtin."),
    "web_slow": ("  [!] qBot has not answered yet. If the page does not open, look at the log: {log}",
                 "  [!] qBot henüz yanıt vermedi. Sayfa açılmazsa günlüğe bakın: {log}"),
    "ask_lang": ("Language / Dil:  1) English   2) Türkçe  [1]", "Language / Dil:  1) English   2) Türkçe  [1]"),
}
_UI: dict[str, str] = {"lang": "en"}


def detect_console_language(env: dict[str, str] | None = None) -> str:
    """'tr' or 'en' from QBOT_LANG, else from LANG/LC_ALL/LC_MESSAGES; '' when undecided."""
    e = os.environ if env is None else env
    explicit = str(e.get("QBOT_LANG") or "").strip().lower()
    if explicit in ("tr", "en"):
        return explicit
    loc = str(e.get("LC_ALL") or e.get("LC_MESSAGES") or e.get("LANG") or "").lower()
    return "tr" if loc.startswith("tr") else ""


def _m(key: str, **kwargs: Any) -> str:
    en, tr = _MSG[key]
    text = tr if _UI["lang"] == "tr" else en
    return text.format(**kwargs) if kwargs else text


def choose_console_language() -> str:
    lang = detect_console_language()
    if not lang and _interactive():
        lang = "tr" if _prompt(_m("ask_lang")).strip().lower() in ("2", "tr", "t") else "en"
    _UI["lang"] = lang or "en"
    return _UI["lang"]


def _interactive() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _prompt(label: str, default: str = "") -> str:
    if not _interactive():
        return default
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{label}{suffix}: ").strip()
    except EOFError:
        return default
    return val if val else default


def _prompt_secret(label: str) -> str:
    if not _interactive():
        return ""
    if getpass is not None:
        try:
            return getpass.getpass(f"{label}: ").strip()
        except Exception:  # noqa: S110 - falls back to plain input() when hidden input is not supported
            pass
    try:
        return input(f"{label}: ").strip()
    except EOFError:
        return ""


def _yes(val: str) -> bool:
    return str(val).strip().lower() in ("e", "y", "yes", "evet", "1", "true", "on")


def is_placeholder_token(token: str) -> bool:
    t = str(token or "").strip()
    return (not t) or any(p in t for p in _PLACEHOLDER_TOKENS) or not _TOKEN_RE.match(t)


def _tcp_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def map_language(code: str | None) -> str:
    """Telegram language_code (e.g. 'tr', 'pt-br', 'en-US') -> a supported language or ''."""
    base = str(code or "").strip().lower().replace("_", "-").split("-")[0]
    return base if base and is_supported_language(base) else ""


# ---------------------------------------------------------------------------
# qBittorrent detection
# ---------------------------------------------------------------------------

def parse_qbt_conf(text: str) -> dict[str, Any]:
    info: dict[str, Any] = {}
    port_m = re.search(r"(?im)^WebUI\\Port\s*=\s*(\d+)", text)
    user_m = re.search(r"(?im)^WebUI\\Username\s*=\s*(.+)$", text)
    https_m = re.search(r"(?im)^WebUI\\HTTPS\\Enabled\s*=\s*(true|1)\s*$", text)
    save_m = re.search(r"(?im)^(?:Session\\DefaultSavePath|Downloads\\SavePath)\s*=\s*(.+)$", text)
    if port_m:
        info["url"] = f"{'https' if https_m else 'http'}://127.0.0.1:{port_m.group(1).strip()}"
    if user_m:
        info["username"] = user_m.group(1).strip()
    if save_m:
        info["save_path"] = save_m.group(1).strip().rstrip("/") or "/"
    return info


def discover_qbt(candidates: Sequence[Path] = _QBT_CONF_CANDIDATES) -> dict[str, Any]:
    info: dict[str, Any] = {"url": "", "username": "admin", "save_path": "", "conf": ""}
    for conf in candidates:
        try:
            if conf.is_file():
                parsed = parse_qbt_conf(conf.read_text(encoding="utf-8", errors="replace"))
                info.update({k: v for k, v in parsed.items() if v not in ("", None)})
                info["conf"] = str(conf)
                if info["url"]:
                    break
        except OSError:
            continue
    if not info["url"]:
        for port in (9080, 8080, 8081, 8090):
            if _tcp_open("127.0.0.1", port):
                info["url"] = f"http://127.0.0.1:{port}"
                break
    info["url"] = info["url"] or "http://127.0.0.1:9080"
    return info


def find_qbt_init_script(init_dir: Path = _INIT_DIR) -> Path | None:
    try:
        matches = sorted(p for p in init_dir.iterdir() if p.is_file() and "qbit" in p.name.lower())
    except OSError:
        return None
    return matches[0] if matches else None


def discover_watchdog_command() -> str:
    script = find_qbt_init_script()
    if script:
        return f"{script} restart"
    if shutil.which("systemctl"):
        for svc in ("qbittorrent-nox", "qbittorrent"):
            try:
                proc = subprocess.run(["systemctl", "list-unit-files", f"{svc}*.service"],
                                      capture_output=True, text=True, timeout=5, check=False)
            except (OSError, subprocess.SubprocessError):
                continue
            for line in proc.stdout.splitlines():
                unit = line.split()[0] if line.split() else ""
                if unit.endswith(".service"):
                    return f"systemctl restart {unit}"
    return ""


_QBT_LOG_CANDIDATES: tuple[Path, ...] = (
    Path("/opt/var/log/qbittorrent.log"),
    Path("/opt/var/log/qbittorrent-nox.log"),
    Path("/opt/var/lib/qbittorrent/qBittorrent.log"),
    Path("/opt/var/lib/qbittorrent/.local/share/qBittorrent/logs/qbittorrent.log"),
    Path("/root/.local/share/qBittorrent/logs/qbittorrent.log"),
    Path("/var/log/qbittorrent.log"),
)
# qBittorrent 4.x prints a one-time WebUI password to its log on first start when none is set, e.g.
#   "A temporary password is provided for this session: Ar3pK9..."
_QBT_TEMP_PW_RE = re.compile(r"temporary password is provided for this session:\s*(\S+)", re.IGNORECASE)


def capture_qbt_temp_password(log_text: str) -> str:
    """The most recent temporary WebUI password printed in a qBittorrent log, or '' if none (C.7, v2.40)."""
    matches = _QBT_TEMP_PW_RE.findall(log_text or "")
    return matches[-1].strip() if matches else ""


def discover_qbt_temp_password(candidates: Sequence[Path] = _QBT_LOG_CANDIDATES) -> str:
    """Scan the known qBittorrent log locations for a temporary password; newest file wins."""
    found = ""
    best_mtime = -1.0
    for log in candidates:
        try:
            if not log.is_file():
                continue
            mtime = log.stat().st_mtime
            pw = capture_qbt_temp_password(log.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if pw and mtime > best_mtime:
            found, best_mtime = pw, mtime
    return found


def try_qbt_login(url: str, username: str, passwords: Sequence[str]) -> tuple[str, str | None, str, str]:
    """(status: ok|auth|down, working_password, version, save_folder)."""
    seen: list[str] = []
    for pw in passwords:
        if pw in seen or pw is None:
            continue
        seen.append(pw)
        client = QBittorrentClient(base_url=url, username=username, password=pw, verify_ssl=False, timeout=8)
        try:
            client.login()
            ver = client.get_app_version()
            try:
                save = str(client.get_preferences().get("save_path") or "").strip()
            except QBittorrentError:
                save = ""
            return "ok", pw, ver, save
        except QBittorrentAuthError:
            continue
        except QBittorrentError:
            return "down", None, "", ""
    return "auth", None, "", ""


# ---------------------------------------------------------------------------
# Disk wait patch (when the download disk is mounted late while the router boots)
# ---------------------------------------------------------------------------

def _mount_points(mounts_text: str) -> list[tuple[str, str]]:
    out = []
    for line in mounts_text.splitlines():
        cols = line.split()
        if len(cols) >= 2:
            out.append((cols[0], cols[1].replace("\\040", " ")))
    return out


def mount_for(path: str, mounts_text: str) -> tuple[str, str]:
    """The longest mount point containing path: (device, mount_point)."""
    best = ("", "/")
    norm = os.path.normpath(path or "/")
    for dev, mnt in _mount_points(mounts_text):
        if norm == mnt or norm.startswith(mnt.rstrip("/") + "/"):
            if len(mnt) >= len(best[1]):
                best = (dev, mnt)
    return best


def plan_wait_mount(save_path: str, mounts_text: str) -> str:
    """The mount point to wait for when the patch is needed, otherwise ''."""
    if not save_path:
        return ""
    dev, mnt = mount_for(save_path, mounts_text)
    if not mnt.startswith(_EXTERNAL_MOUNT_PREFIXES):
        return ""
    opt_dev, _ = mount_for("/opt", mounts_text)
    if opt_dev and dev == opt_dev:
        return ""  # same disk as qBittorrent: it comes up together anyway
    return mnt


def patch_init_script(text: str, mount: str, max_wait: int = 120) -> str | None:
    """Add a wait block to the Entware init script; None when it is already there or not applicable."""
    if WAIT_MARKER in text or not mount:
        return None
    lines = text.splitlines(keepends=True)
    idx = next((i for i, ln in enumerate(lines) if re.match(r"^\s*\.\s+\S*rc\.func", ln)), None)
    if idx is None:
        return None
    block = (
        "# qBot: wait until the download disk is mounted (do not start before the disk at boot)\n"
        f'{WAIT_MARKER}="{mount}"\n'
        'case "$1" in start|restart)\n'
        "    i=0\n"
        f'    while [ "$i" -lt {int(max_wait)} ] && ! grep -q " $WAIT_MOUNT " /proc/mounts; do sleep 1; i=$((i+1)); done\n'
        "    ;;\n"
        "esac\n"
    )
    return "".join(lines[:idx]) + block + "".join(lines[idx:])


def apply_wait_mount(save_path: str) -> str:
    """Patch the qBittorrent init script if needed. Returns a short text describing the result."""
    try:
        mounts = Path("/proc/mounts").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "skip"
    mount = plan_wait_mount(save_path, mounts)
    script = find_qbt_init_script()
    if not mount or script is None:
        return "not_needed"
    text = script.read_text(encoding="utf-8", errors="replace")
    if WAIT_MARKER in text:
        return "already"
    new = patch_init_script(text, mount)
    if new is None:
        return "unsupported"
    backup = script.with_name(script.name + ".qbot.bak")
    if not backup.exists():
        shutil.copy2(script, backup)
    script.write_text(new, encoding="utf-8")
    os.chmod(script, 0o755)  # noqa: S103 - the init script must stay executable
    return f"patched:{mount}"


# ---------------------------------------------------------------------------
# Telegram: token and admin capture
# ---------------------------------------------------------------------------

def capture_admin(tg: TelegramClient, bot_username: str, code: str, timeout_sec: int = 300) -> dict[str, Any] | None:
    """Capture the /start sent through the setup link: {'id', 'name', 'lang'}."""
    print(f"\n  {_m('open_link')}\n\n      https://t.me/{bot_username}?start={code}\n")
    print("  " + _m("or_start", bot=bot_username, mins=timeout_sec // 60))
    offset: int | None = None
    try:
        old = tg.get_updates(timeout=0)
        if old:
            offset = int(old[-1]["update_id"]) + 1
    except TelegramError:
        pass
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            updates = tg.get_updates(offset=offset, timeout=10)
        except TelegramError:
            time.sleep(2)
            continue
        for upd in updates:
            offset = int(upd["update_id"]) + 1
            msg = upd.get("message") or {}
            frm = msg.get("from") or {}
            text = str(msg.get("text") or "").strip()
            chat_type = str((msg.get("chat") or {}).get("type") or "")
            if chat_type != "private" or not isinstance(frm.get("id"), int) or frm.get("is_bot"):
                continue
            if text in (f"/start {code}", "/start") or text.startswith(f"/start@{bot_username}"):
                name = str(frm.get("first_name") or frm.get("username") or frm["id"])
                return {"id": int(frm["id"]), "name": name, "lang": map_language(frm.get("language_code"))}
    # the captured updates must not be processed again when the bot starts
    if offset is not None:
        try:
            tg.get_updates(offset=offset, timeout=0)
        except TelegramError:
            pass
    return None


def step_telegram(cfg: dict[str, Any], token_arg: str) -> tuple[TelegramClient, str, str]:
    print("\n" + _m("s1"))
    existing = str(cfg["telegram"].get("bot_token") or "").strip()
    candidate = (token_arg or os.environ.get("QBOT_TOKEN", "")).strip()
    if is_placeholder_token(candidate) and not is_placeholder_token(existing):
        candidate = existing
    for _attempt in range(5):
        if is_placeholder_token(candidate):
            if not _interactive():
                raise SystemExit(_m("no_token"))
            candidate = _prompt_secret(_m("ask_token"))
            if is_placeholder_token(candidate):
                print(_m("bad_token"))
                candidate = ""
                continue
        client = TelegramClient(bot_token=candidate, request_timeout=15)
        try:
            me = client.get_me()
            username = str(me.get("username") or "qbot")
            print(_m("bot_ok", bot=username))
            return client, candidate, username
        except TelegramError as exc:
            print(_m("token_err", err=exc))
            candidate = ""
    raise SystemExit(_m("token_fail"))


def step_admin(cfg: dict[str, Any], tg: TelegramClient, username: str) -> tuple[list[int], str, str]:
    """(admin_ids, language, name)."""
    print("\n" + _m("s2"))
    existing = [int(x) for x in cfg["telegram"].get("admin_ids", []) if isinstance(x, int) and x != 123456789]
    if existing:
        print(_m("admin_kept", ids=existing))
        return existing, "", ""
    env_id = os.environ.get("QBOT_ADMIN_ID", "").strip()
    if env_id.isdigit():
        return [int(env_id)], "", ""
    found = capture_admin(tg, username, secrets.token_hex(4))
    if found:
        print(_m("admin_ok", name=found["name"], id=found["id"]) + (_m("admin_lang", lang=found["lang"]) if found["lang"] else ""))
        return [found["id"]], found["lang"], found["name"]
    while True:
        raw = _prompt(_m("ask_id"))
        if raw.isdigit():
            return [int(raw)], "", ""
        if not _interactive():
            raise SystemExit(_m("no_admin"))
        print(_m("digits"))


def step_qbittorrent(cfg: dict[str, Any]) -> dict[str, Any]:
    print("\n" + _m("s3"))
    q = cfg["qbittorrent"]
    det = discover_qbt()
    cur_url = str(q.get("url") or "").strip()
    url = cur_url if cur_url and cur_url != DEFAULT_CONFIG["qbittorrent"]["url"] else det["url"]
    user = str(q.get("username") or "").strip() if q.get("password") else det["username"]
    user = user or det["username"]
    print(_m("qbt_found", url=url, user=user) + (_m("qbt_conf", conf=det["conf"]) if det["conf"] else ""))
    # C.7 (v2.40): on a fresh qBittorrent with no password set, grab the temporary one it prints to its log,
    # so an unattended install connects without the user hunting for it.
    temp_pw = discover_qbt_temp_password()
    candidates = [p for p in (str(q.get("password") or ""), os.environ.get("QBOT_QBT_PASS", ""), temp_pw, "adminadmin") if p]
    if temp_pw:
        print(_m("qbt_temp_pw"))
    status, pw, ver, save = try_qbt_login(url, user, candidates) if candidates else ("auth", None, "", "")
    # Nothing to connect to yet: no questions here, the bot installs it from Telegram (/setup)
    absent = status == "down" and not det["conf"] and find_qbt_init_script() is None and not qbt_installed()
    tries = 0
    while status != "ok" and not absent and _interactive() and tries < 4:
        tries += 1
        if status == "down":
            print(_m("qbt_down", url=url))
            url = _prompt(_m("ask_url"), default=url).rstrip("/")
            status, pw, ver, save = try_qbt_login(url, user, candidates or ["-"])
            continue
        entered = _prompt_secret(_m("ask_qbt_pw", user=user))
        status, pw, ver, save = try_qbt_login(url, user, [entered])
        if status == "auth":
            print(_m("qbt_auth"))
            user = _prompt(_m("ask_user"), default=user)
    if status != "ok" or pw is None:
        print(_m("qbt_absent" if absent else "qbt_later"))
        pw = str(q.get("password") or "")
    else:
        print(_m("qbt_ok", ver=ver))
    return {"url": url, "username": user, "password": pw, "save_path": save or det["save_path"],
            "version": ver, "missing": absent, "verify_ssl": not url.startswith("https://127.0.0.1")}


def protection_pack(cfg: dict[str, Any], save_path: str, wd_cmd: str) -> list[str]:
    """Enable the recommended protections; return the list of what was enabled."""
    enabled = []
    if wd_cmd:
        cfg["watchdog"]["enabled"] = True
        cfg["watchdog"]["restart_command"] = wd_cmd
        enabled.append("watchdog")
    cfg["auto_recover"]["enabled"] = True
    enabled.append("auto_recover")
    if save_path:
        cfg["disk_guard"]["enabled"] = True
        cfg["disk_guard"]["path"] = save_path
        enabled.append("disk_guard")
    cfg["oom_guardian"]["enabled"] = True
    cfg["oom_guardian"]["auto_restart_qbt"] = False
    enabled.append("oom_guardian")
    cfg["auto_tasks"]["qbot_update_enabled"] = True
    enabled.append("update_notify")
    return enabled


def step_protection(cfg: dict[str, Any], save_path: str, wd_cmd: str) -> tuple[list[str], str]:
    print("\n" + _m("s4"))
    print(_m("prot_desc"))
    env = os.environ.get("QBOT_PROTECT", "")
    answer = env if env else _prompt(_m("ask_prot"), default="E" if _UI["lang"] == "tr" else "Y")
    if not _yes(answer):
        print(_m("prot_skip"))
        return [], "skipped"
    enabled = protection_pack(cfg, save_path, wd_cmd)
    try:
        wait = apply_wait_mount(save_path)
    except OSError as exc:
        wait = f"error:{exc}"
    print(_m("prot_on", items=", ".join(enabled)))
    if wait.startswith("patched:"):
        print(_m("wait_ok", mount=wait.split(":", 1)[1]))
    elif wait == "already":
        print(_m("wait_already"))
    return enabled, wait


# ---------------------------------------------------------------------------
# Save
# ---------------------------------------------------------------------------

def load_config(cfg_path: Path) -> dict[str, Any]:
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return _deep_merge(copy.deepcopy(DEFAULT_CONFIG), raw)
        except (OSError, json.JSONDecodeError):
            pass
    return copy.deepcopy(DEFAULT_CONFIG)


def save_json_atomic(path: Path, data: dict[str, Any]) -> None:
    """Write with mode 600 from the start, keeping the previous good file as <name>.bak."""
    refresh_backup(path)
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def write_state(state_path: Path, lang: str, report: dict[str, Any]) -> None:
    state: dict[str, Any] = {}
    if state_path.exists():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (OSError, json.JSONDecodeError):
            state = {}
    if lang:
        state["language"] = lang
        state["language_selected"] = True
    state["setup_report"] = report
    save_json_atomic(state_path, state)


def start_service() -> None:
    script = Path("/opt/etc/init.d/S99qbot")
    if script.exists():
        print("\n" + _m("starting"))
        subprocess.run([str(script), "restart"], check=False)
    elif shutil.which("systemctl") and Path("/etc/systemd/system/qbot.service").exists():
        subprocess.run(["systemctl", "restart", "qbot"], check=False)
    else:
        print("\n" + _m("to_start", cmd=f"{sys.executable} {BASE_DIR / 'main.py'}"))


def run_wizard(config_path: Path, token_arg: str = "", no_start: bool = False) -> int:
    choose_console_language()
    print("==========================================")
    print("   " + _m("title", version=VERSION))
    print("==========================================")
    cfg = load_config(config_path)
    tg, token, username = step_telegram(cfg, token_arg)
    admins, lang, _name = step_admin(cfg, tg, username)
    qbt = step_qbittorrent(cfg)
    save_path = qbt["save_path"]
    wd_cmd = discover_watchdog_command()
    enabled, wait = step_protection(cfg, save_path, wd_cmd)

    cfg["telegram"]["bot_token"] = token
    cfg["telegram"]["admin_ids"] = admins
    for k in ("url", "username", "password", "verify_ssl"):
        cfg["qbittorrent"][k] = qbt[k]
    if save_path:
        cfg["qbittorrent"]["default_save_path"] = save_path
    if lang:
        cfg["bot"]["language"] = lang
    if wd_cmd and not cfg["watchdog"].get("restart_command"):
        cfg["watchdog"]["restart_command"] = wd_cmd
    save_json_atomic(config_path, cfg)
    report = {"qbt_version": qbt["version"], "qbt_ok": bool(qbt["version"]), "qbt_missing": bool(qbt.get("missing")),
              "save_path": save_path, "protection": enabled, "wait_mount": wait, "at": int(time.time())}
    write_state(config_path.parent / "state.json", lang, report)
    print("\n" + _m("saved", path=config_path))
    if not no_start:
        start_service()
    print("\n" + _m("done", bot=username))
    return 0


def quiet_qbt(cfg: dict[str, Any]) -> None:
    """Connect to a qBittorrent that is there already, when a known password works; nothing is asked."""
    q, det = cfg["qbittorrent"], discover_qbt()
    if q.get("password"):
        return
    found = [p for p in (os.environ.get("QBOT_QBT_PASS", ""), discover_qbt_temp_password(), "adminadmin") if p]
    status, password, _ver, save = try_qbt_login(det["url"], det["username"], found)
    q["url"], q["username"], q["verify_ssl"] = det["url"], det["username"], not det["url"].startswith("https://127.0.0.1")
    if status == "ok" and password:
        q["password"], q["default_save_path"] = password, str(q.get("default_save_path") or save or det["save_path"])


def run_web(config_path: Path, no_start: bool = False) -> int:
    """Prepare the first visit in the browser: the settings it needs, the code, the start, and how to get there."""
    from core import first_run, qr
    from core.webui_store import FILE_NAME, WebUiStore
    from monitor.network_info import list_interfaces
    _UI["lang"] = detect_console_language() or "en"
    cfg = load_config(config_path)
    web = cfg["web"]
    ip = os.environ.get("QBOT_LAN_IP", "").strip() or first_run.home_address(list_interfaces(), first_run.ssh_connection())
    port = int(web.get("port") or 7268)
    if not web.get("lan_url") and ip:
        web["lan_url"] = f"http://{ip}:{port}"
    url = str(web.get("lan_url") or f"http://127.0.0.1:{port}").rstrip("/")
    accounts = not WebUiStore(config_path.with_name(FILE_NAME)).empty
    if is_placeholder_token(str(cfg["telegram"].get("bot_token") or "")):
        cfg["telegram"]["bot_token"], cfg["telegram"]["admin_ids"] = "", []
    if not accounts:
        quiet_qbt(cfg)
        command = discover_watchdog_command()
        if command and not cfg["watchdog"].get("restart_command"):
            cfg["watchdog"]["restart_command"] = command
    save_json_atomic(config_path, cfg)
    code = "" if accounts else first_run.begin(config_path)
    if not no_start:
        start_service()
        end = time.monotonic() + 90
        while not _tcp_open("127.0.0.1", port, 1.0) and time.monotonic() < end:
            time.sleep(1)
        if not _tcp_open("127.0.0.1", port, 1.0) and Path("/opt/etc/init.d/S99qbot").exists():
            print(_m("web_slow", log="/tmp/qbot.log"))
    if not ip and not os.environ.get("QBOT_LAN_IP"):
        print(_m("web_no_ip"))
    if accounts:
        print("\n" + _m("web_have", url=url) + "\n")
        return 0
    link, again = f"{url}/#k={code}", f"{sys.executable} {BASE_DIR / 'setup.py'} --web"
    print(f"\n  {_m('web_open')}\n\n      {link}\n\n  {_m('web_scan')}\n")
    print(qr.for_console(link))
    print(f"\n  {_m('web_code', code=code)}\n  {_m('web_new', cmd=again)}\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="qBot setup wizard")
    parser.add_argument("--config", default=str(BASE_DIR / "config.json"))
    parser.add_argument("--token", default="", help="Bot token (or the QBOT_TOKEN environment variable)")
    parser.add_argument("--no-start", action="store_true", help="Do not start the service at the end")
    parser.add_argument("--lang", choices=("en", "tr"), default="", help="Console language (or QBOT_LANG)")
    parser.add_argument("--web", action="store_true", help="Set up in the browser: print the address and a one-time code")
    args = parser.parse_args()
    if args.lang:
        os.environ["QBOT_LANG"] = args.lang
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    try:
        if args.web:
            return run_web(Path(args.config), args.no_start)
        return run_wizard(Path(args.config), args.token, args.no_start)
    except KeyboardInterrupt:
        print("\n" + _m("cancelled"))
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
