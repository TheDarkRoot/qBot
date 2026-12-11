#!/bin/sh
# =============================================================================
# qBot guvenli guncelleyici (git kurulumlari icin)
#
#   sh qbot_update.sh update   <tag> <kurulum_dizini>
#   sh qbot_update.sh rollback -     <kurulum_dizini>
#
# update  : origin'den tag'leri ceker, YALNIZCA verilen tag'e (orn. v2.7.0)
#           gecer. Once gecici dizinde import + locale testi yapar; test
#           gecmezse hicbir dosyaya dokunmaz. Yeniden baslatmadan sonra bot
#           hazir isaretini (.qbot_ready) yazmazsa ve surec olmusse otomatik
#           olarak onceki commit'e geri doner.
# rollback: .update_prev icindeki commit'e (bir onceki surume) doner.
#
# Sonuc, botun okumasi icin <dizin>/.update_result.json dosyasina yazilir.
# Ayrintili kayit: <dizin>/logs/update.log
# =============================================================================
set -u

# Calisan betik git checkout sirasinda degisebilir; /tmp'deki kopyadan calis.
if [ "${QBOT_UPD_COPY:-0}" != "1" ]; then
    cp "$0" /tmp/qbot_update.run.sh 2>/dev/null || exit 1
    QBOT_UPD_COPY=1 exec sh /tmp/qbot_update.run.sh "$@"
fi

MODE="${1:-}"
TARGET="${2:-}"
DIR="${3:-/opt/share/qbot}"

export PATH="/opt/bin:/opt/sbin:/usr/sbin:/usr/bin:/sbin:/bin"
export SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt
export GIT_TERMINAL_PROMPT=0
umask 077

# Testlerde QBOT_INIT_SCRIPT ile degistirilebilir; router'da varsayilan kullanilir.
INIT="${QBOT_INIT_SCRIPT:-/opt/etc/init.d/S99qbot}"
PY=/opt/bin/python3
[ -x "$PY" ] || PY="$(command -v python3 2>/dev/null || echo python3)"
PREV_FILE="$DIR/.update_prev"
RESULT="$DIR/.update_result.json"
READY="$DIR/.qbot_ready"
LOCK=/tmp/qbot_update.lock
TMP=""

mkdir -p "$DIR/logs"
exec >>"$DIR/logs/update.log" 2>&1
echo ""
echo "===== $(date '+%Y-%m-%d %H:%M:%S') mode=$MODE target=$TARGET ====="

write_result() {
    # $1=status  $2=mesaj  (JSON icin tirnak, ters bolu ve satir sonlari temizlenir)
    _msg="$(printf '%s' "${2:-}" | tr -d '"\\\r' | tr '\n' ' ' | cut -c1-200)"
    printf '{"status": "%s", "error": "%s", "time": %s}\n' "$1" "$_msg" "$(date +%s)" > "$RESULT.tmp" \
        && mv -f "$RESULT.tmp" "$RESULT"
}

cleanup() {
    [ -n "$TMP" ] && rm -rf "$TMP"
    rmdir "$LOCK" 2>/dev/null
}

fail() {
    echo "ERROR: $1"
    write_result "failed" "$1"
    exit 1
}

clear_pycache() {
    find "$DIR" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null
}

install_init() {
    if [ -f "$DIR/deploy/S99qbot" ] && [ -d "$(dirname "$INIT")" ] && [ -z "${QBOT_SKIP_INIT_COPY:-}" ]; then
        cp -f "$DIR/deploy/S99qbot" "$INIT" && chmod 755 "$INIT"
    fi
}

restart_bot() {
    rm -f "$READY"
    "$INIT" restart
}

# 0 = hazir, 1 = surec oldu, 2 = calisiyor ama hazir degil (qBittorrent/Telegram erisilemiyor olabilir)
wait_ready() {
    i=0
    while [ "$i" -lt 60 ]; do
        sleep 2
        i=$((i + 1))
        [ -f "$READY" ] && return 0
        if [ "$i" -ge 5 ] && ! "$INIT" status >/dev/null 2>&1; then
            return 1
        fi
    done
    "$INIT" status >/dev/null 2>&1 && return 2
    return 1
}

checkout_commit() {
    git -C "$DIR" checkout -q -f --detach "$1" || return 1
    clear_pycache
    install_init
    return 0
}

# ---- Kilit: ayni anda tek guncelleme ----
if ! mkdir "$LOCK" 2>/dev/null; then
    echo "Another update is already running."
    write_result "failed" "Another update is already running"
    exit 1
fi
trap cleanup EXIT
trap 'exit 1' INT TERM

rm -f "$RESULT"
command -v git >/dev/null 2>&1 || fail "git not found"
[ -d "$DIR/.git" ] || fail "Not a git installation: $DIR"
[ -x "$INIT" ] || fail "Init script not found: $INIT"

CUR="$(git -C "$DIR" rev-parse HEAD 2>/dev/null)" || fail "Cannot read current commit"

case "$MODE" in
update)
    printf '%s' "$TARGET" | grep -Eq '^v?[0-9]+\.[0-9]+\.[0-9]+$' || fail "Invalid tag: $TARGET"

    REMOTE="$(git -C "$DIR" config --get remote.origin.url 2>/dev/null)"
    printf '%s' "$REMOTE" | grep -Eq '^https://github\.com/' || fail "Remote is not an https://github.com URL: $REMOTE"

    echo "Fetching tags ($REMOTE)..."
    git -C "$DIR" fetch -q --tags --force --prune origin || fail "git fetch failed"

    NEW="$(git -C "$DIR" rev-parse -q --verify "refs/tags/$TARGET^{commit}")" || fail "Tag not found on remote: $TARGET"

    # ---- Imza dogrulamasi (v2.23.0) ----
    # Guven kaynagi KURULU (guvenilen) surumdeki deploy/allowed_signers dosyasidir: yeni surume
    # gecmeden once, mevcut kodla dogrulanir. Anahtar yoksa dogrulama yapilandirilmamis sayilir.
    # Anahtar kaybedilirse: cihazda "touch $DIR/.allow_unsigned_update" imza hatasini uyariya cevirir.
    if [ -f "$DIR/core/release_verify.py" ]; then
        SIGMSG="$(cd "$DIR" && "$PY" -B -m core.release_verify "$DIR" "$TARGET" "$DIR/deploy/allowed_signers" 2>&1)"
        SIGRC=$?
        echo "Signature: $SIGMSG"
        case "$SIGRC" in
        0) ;;
        3) echo "Warning: release signature verification is not configured; continuing." ;;
        *)
            if [ -f "$DIR/.allow_unsigned_update" ]; then
                echo "Warning: .allow_unsigned_update exists; continuing despite the signature error."
            else
                fail "Signature check failed: $SIGMSG"
            fi
            ;;
        esac
    fi
    # Surum dusurme korumasi (botta da var; burada ikinci savunma hatti)
    CURVER="$(sed -n 's/^APP_VERSION = "\([0-9.]*\)".*/\1/p' "$DIR/main.py" | head -n 1)"
    if [ -n "$CURVER" ] && ! "$PY" -c "import sys; p = lambda v: tuple(int(x) for x in v.lstrip('vV').split('.')); sys.exit(0 if p(sys.argv[1]) >= p(sys.argv[2]) else 1)" "$TARGET" "$CURVER"; then
        fail "Downgrade blocked: $TARGET is older than installed v$CURVER"
    fi
    echo "Current: $CUR (v${CURVER:-?})"
    echo "Target : $NEW ($TARGET)"

    # ---- On test: yeni surumu gecici dizinde dene, kurulu dosyalara dokunma ----
    TMP="$(mktemp -d /tmp/qbot_new.XXXXXX)" || fail "mktemp failed"
    git -C "$DIR" archive "$NEW" | tar -x -C "$TMP" || fail "git archive/tar failed"
    (cd "$TMP" && "$PY" -B -c "import main" ) || fail "Import test failed for $TARGET (see logs/update.log)"
    (cd "$TMP" && "$PY" -B -c "import glob, json; [json.load(open(f, encoding='utf-8')) for f in glob.glob('locales/*.json')]" ) \
        || fail "Locale JSON test failed for $TARGET"
    [ -f "$TMP/deploy/S99qbot" ] || fail "deploy/S99qbot missing in $TARGET"
    echo "Pre-flight test passed."

    # ---- Uygula ----
    OLD_PREV=""
    [ -f "$PREV_FILE" ] && OLD_PREV="$(tr -d ' \r\n' < "$PREV_FILE")"
    echo "$CUR" > "$PREV_FILE"
    if ! checkout_commit "$NEW"; then
        checkout_commit "$CUR"
        fail "git checkout failed"
    fi
    restart_bot
    wait_ready
    rc=$?
    if [ "$rc" -eq 0 ]; then
        echo "Success: the bot is ready on $TARGET."
        exit 0
    elif [ "$rc" -eq 2 ]; then
        echo "Warning: the bot is running but was not ready within 120 s (qBittorrent/Telegram reachable?). Not rolled back."
        exit 0
    fi

    echo "The new version failed to start; rolling back to commit $CUR..."
    checkout_commit "$CUR" || { echo "CRITICAL: rollback checkout failed"; exit 1; }
    # "Onceki surum" kaydini guncelleme oncesindeki haline getir.
    if [ -n "$OLD_PREV" ]; then echo "$OLD_PREV" > "$PREV_FILE"; else rm -f "$PREV_FILE"; fi
    write_result "rolled_back" "New version $TARGET failed to start"
    restart_bot
    wait_ready
    exit 1
    ;;

rollback)
    [ -f "$PREV_FILE" ] || fail "No previous version recorded"
    PREV="$(tr -d ' \r\n' < "$PREV_FILE")"
    printf '%s' "$PREV" | grep -Eq '^[0-9a-f]{40}$' || fail "Invalid previous commit"
    git -C "$DIR" cat-file -e "$PREV^{commit}" 2>/dev/null || fail "Previous commit not found locally"
    [ "$PREV" = "$CUR" ] && fail "Already on the previous commit"

    echo "Rollback: $CUR -> $PREV"
    echo "$CUR" > "$PREV_FILE"
    checkout_commit "$PREV" || fail "git checkout failed"
    write_result "manual_rollback" ""
    restart_bot
    wait_ready
    exit 0
    ;;

*)
    fail "Unknown mode: $MODE"
    ;;
esac
