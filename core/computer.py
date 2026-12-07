"""Bilgisayarim: Wake-on-LAN ve SSH ile kapat / uyku / yeniden baslat (v2.17.0).

- Uyandirma: yerel aga "magic packet" (UDP 9 ve 7, yayin adresleri).
- Durum: kisa TCP denemesi (22 / 445 / 3389).
- Guc islemleri: Windows OpenSSH sunucusuna anahtarla baglanip YALNIZCA sabit komutlar.
  Router'da OpenSSH istemcisi (ssh + ssh-keygen) ya da Dropbear (dbclient + dropbearkey) kullanilir.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_MAC_RE = re.compile(r"^[0-9a-f]{12}$")
_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._@\\-]{0,63}$")
_WAN_IFACES = ("ppp", "tun", "tap", "wg", "nwg", "ovpn", "ipsec", "l2tp", "pptp", "sstp")
_SEARCH_PATH = os.pathsep.join(["/opt/bin", "/opt/sbin", "/usr/bin", "/bin", "/usr/sbin", "/sbin", os.environ.get("PATH", "")])

# Bilgisayarda calistirilabilecek TEK komutlar (kullanici girdisi asla eklenmez)
WINDOWS_COMMANDS: Dict[str, str] = {
    "off": "shutdown /s /t 0",
    "rb": "shutdown /r /t 0",
    "sl": "powershell -NoProfile -Command \"Add-Type -AssemblyName System.Windows.Forms; "
          "[void][System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)\"",
    "test": "whoami",
}
PROBE_PORTS = (22, 445, 3389)


# ---------------------------------------------------------------------------
# Dogrulama ve Wake-on-LAN
# ---------------------------------------------------------------------------

def normalize_mac(raw: str) -> str:
    """AA:BB:CC:DD:EE:FF / aa-bb-.. / aabb.ccdd.eeff -> AA:BB:CC:DD:EE:FF (gecersizse ValueError)."""
    hexs = re.sub(r"[^0-9a-fA-F]", "", str(raw or "")).lower()
    if not _MAC_RE.match(hexs) or hexs in ("000000000000", "ffffffffffff"):
        raise ValueError("Invalid MAC address")
    return ":".join(hexs[i:i + 2] for i in range(0, 12, 2)).upper()


def validate_ip(raw: str) -> str:
    try:
        ip = ipaddress.ip_address(str(raw or "").strip())
    except ValueError:
        raise ValueError("Invalid IP address") from None
    if ip.version != 4 or not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        raise ValueError("Only private IPv4 addresses are allowed")
    return str(ip)


def validate_user(raw: str) -> str:
    user = str(raw or "").strip()
    if not _USER_RE.match(user):
        raise ValueError("Invalid user name")
    return user


def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + bytes.fromhex(normalize_mac(mac).replace(":", "")) * 16


def broadcast_for(ip: str, explicit: str = "") -> str:
    if explicit:
        return str(ipaddress.ip_address(explicit))
    return str(ipaddress.ip_network(f"{validate_ip(ip)}/24", strict=False).broadcast_address)


def send_wol(mac: str, ip: str = "", broadcast: str = "") -> int:
    """Magic packet'i yerel yayin adreslerine gonder; gonderilen paket sayisini dondur."""
    packet = magic_packet(mac)
    targets = ["255.255.255.255"]
    if ip or broadcast:
        targets.insert(0, broadcast_for(ip, broadcast))
    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for addr in dict.fromkeys(targets):
            for port in (9, 7):
                try:
                    sock.sendto(packet, (addr, port))
                    sent += 1
                except OSError:
                    continue
    return sent


def probe_online(ip: str, ports=PROBE_PORTS, timeout: float = 0.5) -> bool:
    if not ip:
        return False
    for port in ports:
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def read_arp_table(path: str = "/proc/net/arp") -> List[Dict[str, str]]:
    """Router'in gordugu yerel cihazlar: [{'ip', 'mac', 'iface'}] (tamamlanmis kayitlar)."""
    out: List[Dict[str, str]] = []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()[1:]
    except OSError:
        return out
    for line in lines:
        cols = line.split()
        if len(cols) < 6 or cols[2] == "0x0" or cols[5].lower().startswith(_WAN_IFACES):
            continue
        try:
            mac = normalize_mac(cols[3])
            ip = validate_ip(cols[0])
        except ValueError:
            continue
        out.append({"ip": ip, "mac": mac, "iface": cols[5]})
    out.sort(key=lambda d: tuple(int(x) for x in d["ip"].split(".")))
    return out


# ---------------------------------------------------------------------------
# SSH
# ---------------------------------------------------------------------------

class SSHRunner:
    """Router'daki SSH istemcisini (OpenSSH ya da Dropbear) sabit komutlar icin kullanir."""

    def __init__(self, base_dir: Path) -> None:
        self.dir = Path(base_dir) / ".ssh"
        self.key = self.dir / "qbot_ed25519"
        self.known_hosts = self.dir / "known_hosts"

    @staticmethod
    def _which(name: str) -> Optional[str]:
        return shutil.which(name, path=_SEARCH_PATH)

    def backend(self) -> str:
        if self._which("ssh") and self._which("ssh-keygen"):
            return "openssh"
        if self._which("dbclient") and self._which("dropbearkey"):
            return "dropbear"
        return ""

    def has_key(self) -> bool:
        return self.key.is_file()

    def _tool(self, name: str) -> str:
        """Gerekli istemci programinin tam yolu; yoksa acik bir hata."""
        path = self._which(name)
        if not path:
            raise RuntimeError(f"{name} not found (opkg install openssh-client openssh-keygen)")
        return path

    def generate_key(self) -> str:
        be = self.backend()
        if not be:
            raise RuntimeError("No SSH client (install: opkg install openssh-client openssh-keygen)")
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        for p in (self.key, self.key.with_suffix(".pub")):
            if p.exists():
                p.unlink()
        if be == "openssh":
            cmd = [self._tool("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-C", "qbot@router", "-f", str(self.key)]
        else:
            cmd = [self._tool("dropbearkey"), "-t", "ed25519", "-f", str(self.key)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if proc.returncode != 0 or not self.key.is_file():
            raise RuntimeError((proc.stderr or proc.stdout or "key generation failed").strip()[:200])
        os.chmod(self.key, 0o600)
        return self.public_key()

    def public_key(self) -> str:
        if not self.key.is_file():
            return ""
        pub = self.key.with_suffix(".pub")
        if pub.is_file():
            return pub.read_text(encoding="utf-8").strip()
        if self.backend() == "dropbear":
            proc = subprocess.run([self._tool("dropbearkey"), "-y", "-f", str(self.key)], capture_output=True, text=True, timeout=15, check=False)
            for line in proc.stdout.splitlines():
                if line.startswith("ssh-"):
                    return line.strip()
        return ""

    def build_argv(self, user: str, ip: str, port: int, action: str) -> List[str]:
        if action not in WINDOWS_COMMANDS:
            raise ValueError("Action not allowed")
        remote = WINDOWS_COMMANDS[action]
        user, ip, port = validate_user(user), validate_ip(ip), int(port)
        if not 0 < port < 65536:
            raise ValueError("Invalid port")
        be = self.backend()
        if be == "openssh":
            return [self._tool("ssh"), "-i", str(self.key), "-p", str(port),
                    "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new",
                    "-o", f"UserKnownHostsFile={self.known_hosts}", f"{user}@{ip}", remote]
        if be == "dropbear":
            return [self._tool("dbclient"), "-y", "-i", str(self.key), "-p", str(port), f"{user}@{ip}", remote]
        raise RuntimeError("No SSH client")

    def run(self, user: str, ip: str, port: int, action: str, timeout: int = 20) -> Tuple[bool, str]:
        argv = self.build_argv(user, ip, port, action)
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            # Kapatma/uyku komutlarinda baglanti kopabilir: bu basari sayilir
            return action in ("off", "rb", "sl"), "timeout"
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 and action in ("off", "rb", "sl") and "closed" in out.lower():
            return True, out
        return proc.returncode == 0, out[:300]


def windows_setup_script(public_key: str, user_hint: str = "") -> str:
    """Windows 11'de Yonetici PowerShell'inde bir kez calistirilacak kurulum betigi."""
    return f'''# qBot - Windows 11 tek seferlik kurulum (Yonetici olarak PowerShell)
# 1) OpenSSH Sunucusu
Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd
# 2) Guvenlik duvari: yalnizca yerel ag (LocalSubnet)
if (-not (Get-NetFirewallRule -Name "qBot-SSH-In" -ErrorAction SilentlyContinue)) {{
    New-NetFirewallRule -Name "qBot-SSH-In" -DisplayName "qBot SSH (yerel ag)" -Enabled True -Direction Inbound `
        -Protocol TCP -LocalPort 22 -Action Allow -Profile Any -RemoteAddress LocalSubnet | Out-Null
}}
# 3) qBot anahtari (yonetici hesaplari icin administrators_authorized_keys)
$key = "{public_key}"
$f = "$env:ProgramData\\ssh\\administrators_authorized_keys"
if (-not (Test-Path $f)) {{ New-Item -ItemType File -Path $f -Force | Out-Null }}
if (-not (Select-String -Path $f -SimpleMatch $key -Quiet)) {{ Add-Content -Path $f -Value $key -Encoding ascii }}
icacls.exe $f /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F" | Out-Null
# 4) Wake-on-LAN: Hizli Baslatma / hazirda bekletme kapali, ag kartinda Magic Packet acik
powercfg /h off
Get-NetAdapter -Physical | Where-Object {{ $_.MediaType -eq "802.3" }} | ForEach-Object {{
    Set-NetAdapterPowerManagement -Name $_.Name -WakeOnMagicPacket Enabled -ErrorAction SilentlyContinue
    powercfg /deviceenablewake "$($_.InterfaceDescription)" 2>$null
}}
Write-Host "qBot kurulumu tamam. SSH kullanici adiniz:" (whoami).Split("\\")[-1] -ForegroundColor Green
'''


class ComputerManager:
    """Yapilandirma + kisa sureli durum onbellegi."""

    FIELDS = ("name", "mac", "ip", "broadcast", "ssh_user", "ssh_port")

    def __init__(self, cfg: Optional[Dict[str, Any]], base_dir: Path) -> None:
        c = cfg or {}
        self._lock = threading.RLock()
        self.cfg: Dict[str, Any] = {
            "name": str(c.get("name") or ""),
            "mac": str(c.get("mac") or ""),
            "ip": str(c.get("ip") or ""),
            "broadcast": str(c.get("broadcast") or ""),
            "ssh_user": str(c.get("ssh_user") or ""),
            "ssh_port": int(c.get("ssh_port") or 22),
        }
        self.ssh = SSHRunner(base_dir)
        self._status: Tuple[float, Optional[bool]] = (0.0, None)

    def configured(self) -> bool:
        with self._lock:
            return bool(self.cfg["mac"])

    def power_ready(self) -> bool:
        with self._lock:
            return bool(self.cfg["ip"] and self.cfg["ssh_user"]) and self.ssh.has_key()

    def update(self, **kwargs: Any) -> Dict[str, Any]:
        with self._lock:
            for k, v in kwargs.items():
                if k in self.FIELDS:
                    self.cfg[k] = v
            self._status = (0.0, None)
            return dict(self.cfg)

    def is_online(self, max_age: float = 30.0) -> Optional[bool]:
        with self._lock:
            ip = self.cfg["ip"]
            ts, val = self._status
        if not ip:
            return None
        if time.monotonic() - ts < max_age and val is not None:
            return val
        val = probe_online(ip, timeout=0.4)
        with self._lock:
            self._status = (time.monotonic(), val)
        return val

    def wake(self) -> int:
        with self._lock:
            mac, ip, bc = self.cfg["mac"], self.cfg["ip"], self.cfg["broadcast"]
        return send_wol(mac, ip, bc)

    def power(self, action: str) -> Tuple[bool, str]:
        if not self.power_ready():
            raise RuntimeError("Computer power control is not set up (IP, SSH user, key)")
        with self._lock:
            user, ip, port = self.cfg["ssh_user"], self.cfg["ip"], self.cfg["ssh_port"]
            self._status = (0.0, None)
        return self.ssh.run(user, ip, port, action)

    def wait_for(self, online: bool, timeout: float = 120.0, interval: float = 5.0, stop: Optional[threading.Event] = None) -> Optional[float]:
        """Hedef duruma gelene kadar bekle; gecen saniyeyi (ya da None) dondur."""
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            if stop is not None and stop.is_set():
                return None
            with self._lock:
                ip = self.cfg["ip"]
            if probe_online(ip, timeout=1.0) == online:
                with self._lock:
                    self._status = (time.monotonic(), online)
                return time.monotonic() - start
            time.sleep(interval)
        return None
