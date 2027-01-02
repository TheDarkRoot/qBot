#!/bin/sh
# qBot one-command installer / tek komutla kurulum
#   curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | sh
# Fully unattended / tamamen gozetimsiz:
#   curl -fsSL .../install.sh | QBOT_TOKEN="123456:ABC..." QBOT_QBT_PASS="password" sh
# The rest is done in the browser: the installer prints an address, a QR code and a one-time code.
# Gerisi tarayicida: kurulum bir adres, bir QR kod ve tek kullanimlik bir kod gosterir.
# With questions in the console instead / konsolda soru sorarak: curl -fsSL .../install.sh | QBOT_SETUP=console sh
# Installer language / kurulum dili: QBOT_LANG=en | tr
set -eu

REPO_URL="${QBOT_REPO_URL:-https://github.com/TheDarkRoot/qBot}"
BRANCH="${QBOT_BRANCH:-main}"

# 0) Language / Dil
QBOT_LANG="${QBOT_LANG:-}"
if [ -z "$QBOT_LANG" ]; then
    case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in
        tr*|TR*) QBOT_LANG="tr" ;;
    esac
fi
if [ -z "$QBOT_LANG" ] && [ -z "${QBOT_TOKEN:-}" ] && [ "${QBOT_SETUP:-}" = "console" ] && sh -c ': </dev/tty' 2>/dev/null; then
    printf '%s' "Language / Dil:  1) English   2) Türkçe  [1]: "
    _ans=""
    read -r _ans </dev/tty || _ans=""
    case "$_ans" in
        2|tr|TR|t|T) QBOT_LANG="tr" ;;
        *) QBOT_LANG="en" ;;
    esac
fi
[ "$QBOT_LANG" = "tr" ] || QBOT_LANG="en"
export QBOT_LANG

# msg "English text" "Turkce metin"
msg() {
    if [ "$QBOT_LANG" = "tr" ]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi
}

msg "=== qBot installer ===" "=== qBot otomatik kurulum ==="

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

# 2) Packages (Python, certificates, git: for the safe /update from Telegram)
msg "[2/4] Installing packages..." "[2/4] Paketler kuruluyor..."
case "$PLATFORM" in
    entware|openwrt)
        OPKG="$(command -v opkg)"
        "$OPKG" update >/dev/null
        # keep in step with deploy/entware-packages.txt (tests/test_update_flow.py checks it)
        "$OPKG" install python3-light python3-urllib python3-openssl python3-email python3-logging python3-codecs python3-uuid python3-xml ca-bundle
        "$OPKG" install smartmontools >/dev/null 2>&1 || true
        "$OPKG" install git git-http >/dev/null 2>&1 || msg "    (git could not be installed; installing from an archive, /update will not work)" "    (git kurulamadı; arşivden kurulacak, /update çalışmaz)"
        ;;
    systemd)
        if ! command -v python3 >/dev/null 2>&1 || ! command -v git >/dev/null 2>&1; then
            if command -v apt-get >/dev/null 2>&1; then
                sudo apt-get update && sudo apt-get install -y python3 ca-certificates git
            elif ! command -v python3 >/dev/null 2>&1; then
                msg "Install python3 manually and run this again." "python3'ü elle kurup tekrar çalıştırın."; exit 1
            fi
        fi
        ;;
esac

# 3) Source: via git (latest release tag), otherwise an archive
msg "[3/4] Downloading qBot..." "[3/4] qBot indiriliyor..."
mkdir -p "$INSTALL_DIR"
latest_tag() {
    # the newest stable release: test releases (vX.Y.Z-beta.N, -rc.N) are only for the beta channel
    git -C "$INSTALL_DIR" tag -l 'v*' --sort=-v:refname 2>/dev/null | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1
}
if command -v git >/dev/null 2>&1; then
    if [ ! -d "$INSTALL_DIR/.git" ]; then
        # Clone into an empty directory; convert a filled one (old archive install) to git in place: config.json/state.json are kept
        git -C "$INSTALL_DIR" init -q
        git -C "$INSTALL_DIR" remote add origin "$REPO_URL.git" 2>/dev/null || git -C "$INSTALL_DIR" remote set-url origin "$REPO_URL.git"
    fi
    git -C "$INSTALL_DIR" fetch -q --tags --force origin "$BRANCH"
    TAG="$(latest_tag)"
    if [ -n "$TAG" ]; then
        git -C "$INSTALL_DIR" checkout -q -f "$TAG"
        msg "    Version: $TAG" "    Sürüm: $TAG"
    else
        git -C "$INSTALL_DIR" checkout -q -f -B "$BRANCH" "origin/$BRANCH"
        msg "    Version: $BRANCH" "    Sürüm: $BRANCH"
    fi
else
    TMP_TAR="/tmp/qbot_src.tar.gz"
    TAR_URL="$REPO_URL/archive/refs/heads/$BRANCH.tar.gz"
    if command -v curl >/dev/null 2>&1; then curl -fsSL "$TAR_URL" -o "$TMP_TAR"
    elif command -v wget >/dev/null 2>&1; then wget -qO "$TMP_TAR" "$TAR_URL"
    else msg "curl, wget or git is required." "curl, wget ya da git gerekli."; exit 1
    fi
    tar -xzf "$TMP_TAR" --strip-components=1 -C "$INSTALL_DIR"
    rm -f "$TMP_TAR"
fi

# 4) Service and settings
if [ "$PLATFORM" = "entware" ]; then
    # The service starts the bot from this install directory (also when QBOT_DIR chose another one).
    sed "s|:-/opt/share/qbot}|:-$INSTALL_DIR}|" "$INSTALL_DIR/deploy/S99qbot" > /opt/etc/init.d/.qbot_init.tmp
    chmod 755 /opt/etc/init.d/.qbot_init.tmp
    mv -f /opt/etc/init.d/.qbot_init.tmp /opt/etc/init.d/S99qbot   # a running supervisor keeps the old file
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
    elif grep -q '"hash"' "$INSTALL_DIR/webui.json" 2>/dev/null; then
        NEEDS_SETUP=0   # used with the WebUI only
    fi
fi

if [ "$NEEDS_SETUP" -eq 0 ]; then
    msg "[4/4] Existing settings kept." "[4/4] Mevcut ayarlar korundu."
    case "$PLATFORM" in
        entware) /opt/etc/init.d/S99qbot restart ;;
        systemd) msg "To restart: sudo systemctl restart qbot" "Yeniden başlatmak için: sudo systemctl restart qbot" ;;
        *) msg "To start: $PYTHON_BIN $INSTALL_DIR/main.py" "Başlatmak için: $PYTHON_BIN $INSTALL_DIR/main.py" ;;
    esac
    exit 0
fi

if [ -z "${QBOT_TOKEN:-}" ] && [ "${QBOT_SETUP:-web}" = "web" ]; then
    msg "[4/4] Starting, then on in your browser" "[4/4] Başlatılıyor, gerisi tarayıcınızda"
    exec "$PYTHON_BIN" "$INSTALL_DIR/setup.py" --web --config "$INSTALL_DIR/config.json" </dev/null
fi
msg "[4/4] Setup wizard" "[4/4] Kurulum sihirbazı"
if [ -n "${QBOT_TOKEN:-}" ]; then
    if sh -c ': </dev/tty' 2>/dev/null; then
        "$PYTHON_BIN" "$INSTALL_DIR/setup.py" --config "$INSTALL_DIR/config.json" </dev/tty
    else
        "$PYTHON_BIN" "$INSTALL_DIR/setup.py" --config "$INSTALL_DIR/config.json" </dev/null
    fi
elif sh -c ': </dev/tty' 2>/dev/null; then
    "$PYTHON_BIN" "$INSTALL_DIR/setup.py" --config "$INSTALL_DIR/config.json" </dev/tty
else
    msg "No terminal found. Continue with:" "Terminal bulunamadı. Şu komutla devam edin:"
    echo "  QBOT_TOKEN=\"BOT_TOKEN\" $PYTHON_BIN $INSTALL_DIR/setup.py --config $INSTALL_DIR/config.json"
fi
