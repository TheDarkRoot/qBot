"""qBot otonom kurulum sihirbazi (v2.19.0).

Kullanicidan istenen tek sey bot token'idir (ve gerekirse qBittorrent parolasi).
Geri kalan her sey algilanir:
  - Admin ID ve dil: Telegram'da baglantiya dokunup /start gonderilince yakalanir
  - qBittorrent: qBittorrent.conf'tan URL / kullanici / indirme klasoru; kayitli ya da eski varsayilan parola denenir
  - Watchdog: /opt/etc/init.d/S??qbittorrent ya da systemd servisi
  - Koruma paketi (tek soru): Watchdog, Otomatik Kurtarma, Disk Korumasi, RAM uyarisi,
    indirme diski ayri bir diskse qBittorrent icin "diskin baglanmasini bekle" yamasi

Ortam degiskenleri (tamamen gozetimsiz kurulum icin):
  QBOT_TOKEN, QBOT_QBT_PASS, QBOT_PROTECT (e/h), QBOT_ADMIN_ID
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
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import getpass
except ImportError:  # pragma: no cover
    getpass = None  # type: ignore[assignment]

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from api.qbittorrent import QBittorrentAuthError, QBittorrentClient, QBittorrentError  # noqa: E402
from core.config import DEFAULT_CONFIG, _deep_merge  # noqa: E402
from core.i18n import is_supported_language  # noqa: E402
from telegram.client import TelegramClient, TelegramError  # noqa: E402

VERSION = "2.19.0"
_PLACEHOLDER_TOKENS = ("YOUR_TELEGRAM_BOT_TOKEN", "PUT_YOUR_BOT_TOKEN")
_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_QBT_CONF_CANDIDATES = (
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
# Kucuk yardimcilar
# ---------------------------------------------------------------------------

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
        except Exception:  # noqa: S110 - gizli giris desteklenmiyorsa duz input()'a dusulur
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


def map_language(code: Optional[str]) -> str:
    """Telegram language_code (orn. 'tr', 'pt-br', 'en-US') -> desteklenen dil ya da ''."""
    base = str(code or "").strip().lower().replace("_", "-").split("-")[0]
    return base if base and is_supported_language(base) else ""


# ---------------------------------------------------------------------------
# qBittorrent algilama
# ---------------------------------------------------------------------------

def parse_qbt_conf(text: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {}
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


def discover_qbt(candidates: Sequence[Path] = _QBT_CONF_CANDIDATES) -> Dict[str, Any]:
    info: Dict[str, Any] = {"url": "", "username": "admin", "save_path": "", "conf": ""}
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


def find_qbt_init_script(init_dir: Path = _INIT_DIR) -> Optional[Path]:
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


def try_qbt_login(url: str, username: str, passwords: Sequence[str]) -> Tuple[str, Optional[str], str, str]:
    """(durum: ok|auth|down, calisan_parola, surum, kayit_klasoru)."""
    seen: List[str] = []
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
# Disk bekleme yamasi (indirme diski router acilisinda gec baglaniyorsa)
# ---------------------------------------------------------------------------

def _mount_points(mounts_text: str) -> List[Tuple[str, str]]:
    out = []
    for line in mounts_text.splitlines():
        cols = line.split()
        if len(cols) >= 2:
            out.append((cols[0], cols[1].replace("\\040", " ")))
    return out


def mount_for(path: str, mounts_text: str) -> Tuple[str, str]:
    """path'i iceren en uzun baglama noktasi: (aygit, baglama_noktasi)."""
    best = ("", "/")
    norm = os.path.normpath(path or "/")
    for dev, mnt in _mount_points(mounts_text):
        if norm == mnt or norm.startswith(mnt.rstrip("/") + "/"):
            if len(mnt) >= len(best[1]):
                best = (dev, mnt)
    return best


def plan_wait_mount(save_path: str, mounts_text: str) -> str:
    """Yama gerekiyorsa beklenecek baglama noktasini, gerekmiyorsa '' dondur."""
    if not save_path:
        return ""
    dev, mnt = mount_for(save_path, mounts_text)
    if not mnt.startswith(_EXTERNAL_MOUNT_PREFIXES):
        return ""
    opt_dev, _ = mount_for("/opt", mounts_text)
    if opt_dev and dev == opt_dev:
        return ""  # qBittorrent ile ayni disk: zaten birlikte gelir
    return mnt


def patch_init_script(text: str, mount: str, max_wait: int = 120) -> Optional[str]:
    """Entware init betigine bekleme blogu ekle; zaten varsa ya da uygun degilse None."""
    if WAIT_MARKER in text or not mount:
        return None
    lines = text.splitlines(keepends=True)
    idx = next((i for i, ln in enumerate(lines) if re.match(r"^\s*\.\s+\S*rc\.func", ln)), None)
    if idx is None:
        return None
    block = (
        "# qBot: indirme diskinin baglanmasini bekle (router acilisinda diskten once baslamasin)\n"
        f'{WAIT_MARKER}="{mount}"\n'
        'case "$1" in start|restart)\n'
        "    i=0\n"
        f'    while [ "$i" -lt {int(max_wait)} ] && ! grep -q " $WAIT_MOUNT " /proc/mounts; do sleep 1; i=$((i+1)); done\n'
        "    ;;\n"
        "esac\n"
    )
    return "".join(lines[:idx]) + block + "".join(lines[idx:])


def apply_wait_mount(save_path: str) -> str:
    """Gerekirse qBittorrent init betigini yamala. Sonucu aciklayan kisa metin dondurur."""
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
    os.chmod(script, 0o755)  # noqa: S103 - init betigi calistirilabilir olmali
    return f"patched:{mount}"


# ---------------------------------------------------------------------------
# Telegram: token ve admin yakalama
# ---------------------------------------------------------------------------

def capture_admin(tg: TelegramClient, bot_username: str, code: str, timeout_sec: int = 300) -> Optional[Dict[str, Any]]:
    """Kurulum baglantisiyla gelen /start'i yakala: {'id', 'name', 'lang'}."""
    print(f"\n  Telefonunuzda su baglantiyi acin ve BASLAT'a dokunun:\n\n      https://t.me/{bot_username}?start={code}\n")
    print(f"  (ya da Telegram'da @{bot_username} sohbetini acip /start yazin; bekleme: {timeout_sec // 60} dk)")
    offset: Optional[int] = None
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
    # yakalanan guncellemeler bot acilinca tekrar islenmesin
    if offset is not None:
        try:
            tg.get_updates(offset=offset, timeout=0)
        except TelegramError:
            pass
    return None


def step_telegram(cfg: Dict[str, Any], token_arg: str) -> Tuple[TelegramClient, str, str]:
    print("\n[1/4] Telegram")
    existing = str(cfg["telegram"].get("bot_token") or "").strip()
    candidate = (token_arg or os.environ.get("QBOT_TOKEN", "")).strip()
    if is_placeholder_token(candidate) and not is_placeholder_token(existing):
        candidate = existing
    for _attempt in range(5):
        if is_placeholder_token(candidate):
            if not _interactive():
                raise SystemExit("Bot token yok. Su sekilde calistirin: QBOT_TOKEN=123456:ABC... sh install.sh")
            candidate = _prompt_secret("  Bot token (@BotFather'dan; yazarken gorunmez)")
            if is_placeholder_token(candidate):
                print("  [!] Bu bir bot token'i gibi gorunmuyor (orn: 123456789:AAH...).")
                candidate = ""
                continue
        client = TelegramClient(bot_token=candidate, request_timeout=15)
        try:
            me = client.get_me()
            username = str(me.get("username") or "qbot")
            print(f"  [OK] Bot: @{username}")
            return client, candidate, username
        except TelegramError as exc:
            print(f"  [HATA] Token dogrulanamadi: {exc}")
            candidate = ""
    raise SystemExit("Token dogrulanamadi.")


def step_admin(cfg: Dict[str, Any], tg: TelegramClient, username: str) -> Tuple[List[int], str, str]:
    """(admin_ids, dil, ad)."""
    print("\n[2/4] Yonetici")
    existing = [int(x) for x in cfg["telegram"].get("admin_ids", []) if isinstance(x, int) and x != 123456789]
    if existing:
        print(f"  [OK] Mevcut yonetici korundu: {existing}")
        return existing, "", ""
    env_id = os.environ.get("QBOT_ADMIN_ID", "").strip()
    if env_id.isdigit():
        return [int(env_id)], "", ""
    found = capture_admin(tg, username, secrets.token_hex(4))
    if found:
        print(f"  [OK] Yonetici: {found['name']} ({found['id']})" + (f", dil: {found['lang']}" if found["lang"] else ""))
        return [found["id"]], found["lang"], found["name"]
    while True:
        raw = _prompt("  Sure doldu. Telegram ID'nizi yazin (@userinfobot gosterir)")
        if raw.isdigit():
            return [int(raw)], "", ""
        if not _interactive():
            raise SystemExit("Yonetici ID'si alinamadi. QBOT_ADMIN_ID=... ile tekrar calistirin.")
        print("  [!] Yalnizca rakam girin.")


def step_qbittorrent(cfg: Dict[str, Any]) -> Dict[str, Any]:
    print("\n[3/4] qBittorrent")
    q = cfg["qbittorrent"]
    det = discover_qbt()
    cur_url = str(q.get("url") or "").strip()
    url = cur_url if cur_url and cur_url != DEFAULT_CONFIG["qbittorrent"]["url"] else det["url"]
    user = str(q.get("username") or "").strip() if q.get("password") else det["username"]
    user = user or det["username"]
    print(f"  Algilandi: {url} (kullanici: {user})" + (f", ayar dosyasi: {det['conf']}" if det["conf"] else ""))
    candidates = [p for p in (str(q.get("password") or ""), os.environ.get("QBOT_QBT_PASS", ""), "adminadmin") if p]
    status, pw, ver, save = try_qbt_login(url, user, candidates) if candidates else ("auth", None, "", "")
    tries = 0
    while status != "ok" and _interactive() and tries < 4:
        tries += 1
        if status == "down":
            print(f"  [!] qBittorrent'e ulasilamadi ({url}). Calistigindan emin olun ya da adresi duzeltin.")
            url = _prompt("  WebUI adresi", default=url).rstrip("/")
            status, pw, ver, save = try_qbt_login(url, user, candidates or ["-"])
            continue
        entered = _prompt_secret(f"  qBittorrent WebUI parolasi (kullanici: {user})")
        status, pw, ver, save = try_qbt_login(url, user, [entered])
        if status == "auth":
            print("  [HATA] Kullanici adi ya da parola yanlis.")
            user = _prompt("  Kullanici adi", default=user)
    if status != "ok" or pw is None:
        print("  [!] qBittorrent'e giris yapilamadi; bilgiler sonra Telegram'dan girilebilir (Ayarlar > Guvenlik).")
        pw = str(q.get("password") or "")
    else:
        print(f"  [OK] qBittorrent {ver} baglandi")
    return {"url": url, "username": user, "password": pw, "save_path": save or det["save_path"],
            "version": ver, "verify_ssl": not url.startswith("https://127.0.0.1")}


def protection_pack(cfg: Dict[str, Any], save_path: str, wd_cmd: str) -> List[str]:
    """Onerilen korumalari ac; acilanlarin listesini dondur."""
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


def step_protection(cfg: Dict[str, Any], save_path: str, wd_cmd: str) -> Tuple[List[str], str]:
    print("\n[4/4] Koruma paketi")
    print("  Watchdog (qBittorrent coker ise yeniden baslat), Otomatik Kurtarma (router yeniden basladiktan sonra")
    print("  hatali torrentleri duzelt), Disk Korumasi (yer azalinca duraklat), RAM uyarisi ve gerekiyorsa")
    print("  qBittorrent'in indirme diskini beklemesi, yeni qBot surumu cikinca gunluk bildirim.")
    env = os.environ.get("QBOT_PROTECT", "")
    answer = env if env else _prompt("  Onerilen koruma paketi acilsin mi? (E/h)", default="E")
    if not _yes(answer):
        print("  Atlandi (hepsi sonra Telegram'dan acilabilir).")
        return [], "skipped"
    enabled = protection_pack(cfg, save_path, wd_cmd)
    try:
        wait = apply_wait_mount(save_path)
    except OSError as exc:
        wait = f"error:{exc}"
    print(f"  [OK] Acildi: {', '.join(enabled)}")
    if wait.startswith("patched:"):
        print(f"  [OK] qBittorrent artik acilista {wait.split(':', 1)[1]} diskini bekleyecek (yedek: *.qbot.bak)")
    elif wait == "already":
        print("  [OK] qBittorrent disk bekleme ayari zaten var")
    return enabled, wait


# ---------------------------------------------------------------------------
# Kayit
# ---------------------------------------------------------------------------

def load_config(cfg_path: Path) -> Dict[str, Any]:
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return _deep_merge(copy.deepcopy(DEFAULT_CONFIG), raw)
        except (OSError, json.JSONDecodeError):
            pass
    return copy.deepcopy(DEFAULT_CONFIG)


def save_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    if os.name == "posix":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def write_state(state_path: Path, lang: str, report: Dict[str, Any]) -> None:
    state: Dict[str, Any] = {}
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
        print("\nqBot baslatiliyor...")
        subprocess.run([str(script), "restart"], check=False)
    elif shutil.which("systemctl") and Path("/etc/systemd/system/qbot.service").exists():
        subprocess.run(["systemctl", "restart", "qbot"], check=False)
    else:
        print(f"\nBaslatmak icin: {sys.executable} {BASE_DIR / 'main.py'}")


def run_wizard(config_path: Path, token_arg: str = "", no_start: bool = False) -> int:
    print("==========================================")
    print(f"   qBot v{VERSION} - Otomatik Kurulum")
    print("==========================================")
    cfg = load_config(config_path)
    tg, token, username = step_telegram(cfg, token_arg)
    admins, lang, _name = step_admin(cfg, tg, username)
    qbt = step_qbittorrent(cfg)
    wd_cmd = discover_watchdog_command()
    enabled, wait = step_protection(cfg, qbt["save_path"], wd_cmd)

    cfg["telegram"]["bot_token"] = token
    cfg["telegram"]["admin_ids"] = admins
    for k in ("url", "username", "password", "verify_ssl"):
        cfg["qbittorrent"][k] = qbt[k]
    if qbt["save_path"]:
        cfg["qbittorrent"]["default_save_path"] = qbt["save_path"]
    if lang:
        cfg["bot"]["language"] = lang
    if wd_cmd and not cfg["watchdog"].get("restart_command"):
        cfg["watchdog"]["restart_command"] = wd_cmd
    save_json_atomic(config_path, cfg)
    report = {"qbt_version": qbt["version"], "qbt_ok": bool(qbt["version"]), "save_path": qbt["save_path"],
              "protection": enabled, "wait_mount": wait, "at": int(time.time())}
    write_state(config_path.parent / "state.json", lang, report)
    print(f"\n[OK] Ayarlar kaydedildi: {config_path} (chmod 600)")
    if not no_start:
        start_service()
    print(f"\nKurulum tamamlandi. Telegram'da @{username} size bir 'qBot hazir' mesaji gonderecek.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="qBot otomatik kurulum")
    parser.add_argument("--config", default=str(BASE_DIR / "config.json"))
    parser.add_argument("--token", default="", help="Bot token (ya da QBOT_TOKEN ortam degiskeni)")
    parser.add_argument("--no-start", action="store_true", help="Sonunda servisi baslatma")
    args = parser.parse_args()
    try:
        return run_wizard(Path(args.config), args.token, args.no_start)
    except KeyboardInterrupt:
        print("\nKurulum iptal edildi.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
