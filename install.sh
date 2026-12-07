#!/bin/sh
# qBot otomatik kurulum (v2.19.0)
#   curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | sh
# Tamamen gozetimsiz:
#   curl -fsSL .../install.sh | QBOT_TOKEN="123456:ABC..." QBOT_QBT_PASS="parola" sh
set -eu

REPO_URL="${QBOT_REPO_URL:-https://github.com/TheDarkRoot/qBot}"
BRANCH="${QBOT_BRANCH:-main}"

echo "=== qBot otomatik kurulum ==="

# 1) Platform
if [ -x /opt/bin/opkg ]; then
    PLATFORM="entware"; INSTALL_DIR="${QBOT_DIR:-/opt/share/qbot}"; PYTHON_BIN="/opt/bin/python3"
    export SSL_CERT_FILE="${SSL_CERT_FILE:-/opt/etc/ssl/certs/ca-certificates.crt}"
elif [ -x /sbin/opkg ] || [ -x /bin/opkg ]; then
    PLATFORM="openwrt"; INSTALL_DIR="${QBOT_DIR:-/opt/qbot}"; PYTHON_BIN="/usr/bin/python3"
elif command -v systemctl >/dev/null 2>&1; then
    PLATFORM="systemd"; INSTALL_DIR="${QBOT_DIR:-/opt/qbot}"; PYTHON_BIN="$(command -v python3 || echo /usr/bin/python3)"
else
    PLATFORM="generic"; INSTALL_DIR="${QBOT_DIR:-$HOME/qbot}"; PYTHON_BIN="$(command -v python3 || echo python3)"
fi
echo "[1/4] Platform: $PLATFORM -> $INSTALL_DIR"

# 2) Paketler (Python, sertifikalar, git: Telegram'dan guvenli /update icin)
echo "[2/4] Paketler kuruluyor..."
case "$PLATFORM" in
    entware|openwrt)
        OPKG="$(command -v opkg)"
        "$OPKG" update >/dev/null
        "$OPKG" install python3-light python3-urllib python3-openssl python3-logging python3-codecs python3-uuid ca-bundle
        "$OPKG" install python3-email smartmontools >/dev/null 2>&1 || true
        "$OPKG" install git git-http >/dev/null 2>&1 || echo "    (git kurulamadi; arsivden kurulacak, /update calismaz)"
        ;;
    systemd)
        if ! command -v python3 >/dev/null 2>&1 || ! command -v git >/dev/null 2>&1; then
            if command -v apt-get >/dev/null 2>&1; then
                sudo apt-get update && sudo apt-get install -y python3 ca-certificates git
            elif ! command -v python3 >/dev/null 2>&1; then
                echo "python3'u elle kurup tekrar calistirin."; exit 1
            fi
        fi
        ;;
esac

# 3) Kaynak: git ile (en son yayin etiketi), yoksa arsiv
echo "[3/4] qBot indiriliyor..."
mkdir -p "$INSTALL_DIR"
latest_tag() {
    git -C "$INSTALL_DIR" tag -l 'v*' --sort=-v:refname 2>/dev/null | head -n 1
}
if command -v git >/dev/null 2>&1; then
    if [ ! -d "$INSTALL_DIR/.git" ]; then
        # Bos dizine clone; dolu dizini (eski arsiv kurulumu) yerinde git'e cevir: config.json/state.json korunur
        git -C "$INSTALL_DIR" init -q
        git -C "$INSTALL_DIR" remote add origin "$REPO_URL.git" 2>/dev/null || git -C "$INSTALL_DIR" remote set-url origin "$REPO_URL.git"
    fi
    git -C "$INSTALL_DIR" fetch -q --tags --force origin "$BRANCH"
    TAG="$(latest_tag)"
    if [ -n "$TAG" ]; then
        git -C "$INSTALL_DIR" checkout -q -f "$TAG"
        echo "    Surum: $TAG"
    else
        git -C "$INSTALL_DIR" checkout -q -f -B "$BRANCH" "origin/$BRANCH"
        echo "    Surum: $BRANCH"
    fi
else
    TMP_TAR="/tmp/qbot_src.tar.gz"
    TAR_URL="$REPO_URL/archive/refs/heads/$BRANCH.tar.gz"
    if command -v curl >/dev/null 2>&1; then curl -fsSL "$TAR_URL" -o "$TMP_TAR"
    elif command -v wget >/dev/null 2>&1; then wget -qO "$TMP_TAR" "$TAR_URL"
    else echo "curl, wget ya da git gerekli."; exit 1
    fi
    tar -xzf "$TMP_TAR" --strip-components=1 -C "$INSTALL_DIR"
    rm -f "$TMP_TAR"
fi

# 4) Servis ve ayarlar
if [ "$PLATFORM" = "entware" ]; then
    cp "$INSTALL_DIR/deploy/S99qbot" /opt/etc/init.d/S99qbot
    chmod +x /opt/etc/init.d/S99qbot
fi
NEEDS_SETUP=1
if [ -f "$INSTALL_DIR/config.json" ]; then
    chmod 600 "$INSTALL_DIR/config.json"
    if "$PYTHON_BIN" - "$INSTALL_DIR/config.json" <<'PY' 2>/dev/null
import json, re, sys
c = json.load(open(sys.argv[1], encoding="utf-8"))
t = str(c.get("telegram", {}).get("bot_token") or "")
ok = re.match(r"^\d{5,}:[A-Za-z0-9_-]{30,}$", t) and c.get("telegram", {}).get("admin_ids")
sys.exit(0 if ok else 1)
PY
    then
        NEEDS_SETUP=0
    fi
fi

if [ "$NEEDS_SETUP" -eq 0 ]; then
    echo "[4/4] Mevcut ayarlar korundu."
    case "$PLATFORM" in
        entware) /opt/etc/init.d/S99qbot restart ;;
        systemd) echo "Yeniden baslatmak icin: sudo systemctl restart qbot" ;;
        *) echo "Baslatmak icin: $PYTHON_BIN $INSTALL_DIR/main.py" ;;
    esac
    exit 0
fi

echo "[4/4] Kurulum sihirbazi"
if [ -n "${QBOT_TOKEN:-}" ]; then
    if sh -c ': </dev/tty' 2>/dev/null; then
        "$PYTHON_BIN" "$INSTALL_DIR/setup.py" --config "$INSTALL_DIR/config.json" </dev/tty
    else
        "$PYTHON_BIN" "$INSTALL_DIR/setup.py" --config "$INSTALL_DIR/config.json" </dev/null
    fi
elif sh -c ': </dev/tty' 2>/dev/null; then
    "$PYTHON_BIN" "$INSTALL_DIR/setup.py" --config "$INSTALL_DIR/config.json" </dev/tty
else
    echo "Terminal bulunamadi. Su komutla devam edin:"
    echo "  QBOT_TOKEN=\"BOT_TOKEN\" $PYTHON_BIN $INSTALL_DIR/setup.py --config $INSTALL_DIR/config.json"
fi
