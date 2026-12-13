#!/bin/sh
# =============================================================================
# qBot safe updater (for git installs)
#
#   sh qbot_update.sh update   <tag> <install_dir>
#   sh qbot_update.sh rollback -     <install_dir>
#
# update  : fetches the tags from origin and switches ONLY to the given tag
#           (e.g. v2.7.0). It first runs an import + locale test in a temporary
#           directory; if that fails, no file is touched. If after the restart
#           the bot does not write its ready marker (.qbot_ready) and the
#           process died, it automatically rolls back to the previous commit.
# rollback: returns to the commit in .update_prev (the previous version).
#
# The result is written to <dir>/.update_result.json for the bot to read.
# Detailed log: <dir>/logs/update.log
#
# While files are being switched, <dir>/.update_journal holds "<old commit> <new commit> <mode>".
# If the router loses power in that moment, deploy/S99qbot finds the journal at the next start and
# returns to the old commit before starting the bot (v2.32.0).
# =============================================================================
set -u

# The running script may change during git checkout; run from a copy in /tmp.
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

# Tests override it with QBOT_INIT_SCRIPT; the router uses the default.
INIT="${QBOT_INIT_SCRIPT:-/opt/etc/init.d/S99qbot}"
PY=/opt/bin/python3
[ -x "$PY" ] || PY="$(command -v python3 2>/dev/null || echo python3)"
PREV_FILE="$DIR/.update_prev"
RESULT="$DIR/.update_result.json"
READY="$DIR/.qbot_ready"
JOURNAL="$DIR/.update_journal"
LOCK="${QBOT_UPDATE_LOCK:-/tmp/qbot_update.lock}"
TMP=""

mkdir -p "$DIR/logs"
exec >>"$DIR/logs/update.log" 2>&1
echo ""
echo "===== $(date '+%Y-%m-%d %H:%M:%S') mode=$MODE target=$TARGET ====="

write_result() {
    # $1=status  $2=message  (quotes, backslashes and line breaks are cleaned for JSON)
    _msg="$(printf '%s' "${2:-}" | tr -d '"\\\r' | tr '\n' ' ' | cut -c1-200)"
    printf '{"status": "%s", "error": "%s", "time": %s}\n' "$1" "$_msg" "$(date +%s)" > "$RESULT.tmp" \
        && mv -f "$RESULT.tmp" "$RESULT"
}

cleanup() {
    [ -n "$TMP" ] && rm -rf "$TMP"
    if [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ]; then
        rm -f "$LOCK/pid"
        rmdir "$LOCK" 2>/dev/null
    fi
}

# The journal is written (and flushed to disk) before any file is switched, and removed once the
# outcome is final.
journal_begin() {
    printf '%s %s %s\n' "$1" "$2" "$3" > "$JOURNAL.tmp" && mv -f "$JOURNAL.tmp" "$JOURNAL"
    sync
}

journal_end() {
    rm -f "$JOURNAL" "$JOURNAL.tmp"
    sync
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
        # Written next to it and renamed: the running supervisor keeps reading the old file, and the
        # temporary name does not start with "S", so the boot scripts never run it.
        _tmp_init="$(dirname "$INIT")/.qbot_init.tmp"
        sed "s|:-/opt/share/qbot}|:-$DIR}|" "$DIR/deploy/S99qbot" > "$_tmp_init" && chmod 755 "$_tmp_init" && mv -f "$_tmp_init" "$INIT"
    fi
}

# Install the Entware packages a new version needs, from its own (already signature-checked)
# deploy/entware-packages.txt, before it is tried. Nothing happens without opkg (tests, other systems).
ensure_packages() {
    [ -f "$1" ] || return 0
    command -v opkg >/dev/null 2>&1 || return 0
    [ -n "${QBOT_SKIP_OPKG:-}" ] && return 0
    _installed="$(opkg list-installed 2>/dev/null | cut -d' ' -f1)"
    _need=""
    for _p in $(sed 's/#.*//' "$1"); do
        printf '%s' "$_p" | grep -Eq '^[a-z0-9][a-z0-9+._-]*$' || continue
        printf '%s\n' "$_installed" | grep -qx "$_p" || _need="$_need $_p"
    done
    [ -z "$_need" ] && return 0
    echo "Installing missing packages:$_need"
    # shellcheck disable=SC2086
    opkg install $_need || { opkg update && opkg install $_need; } || echo "Warning: could not install:$_need"
}

restart_bot() {
    rm -f "$READY"
    "$INIT" restart
}

# 0 = ready, 1 = process died, 2 = running but not ready (qBittorrent/Telegram may be unreachable)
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
    # A power cut during an earlier git command can leave this lock behind; no other git command
    # runs in this directory while the update lock is held.
    rm -f "$DIR/.git/index.lock"
    git -C "$DIR" checkout -q -f --detach "$1" || return 1
    clear_pycache
    install_init
    return 0
}

# ---- Lock: one update at a time ----
# The lock directory holds the updater's PID; a lock left behind by an updater that was killed is taken over.
if ! mkdir "$LOCK" 2>/dev/null; then
    OTHER="$(cat "$LOCK/pid" 2>/dev/null)"
    if [ -n "$OTHER" ] && ! kill -0 "$OTHER" 2>/dev/null; then
        echo "Removing a stale update lock (PID $OTHER is gone)."
        rm -f "$LOCK/pid"
        rmdir "$LOCK" 2>/dev/null
    fi
    if ! mkdir "$LOCK" 2>/dev/null; then
        echo "Another update is already running."
        write_result "busy" "Another update is already running"
        exit 1
    fi
fi
echo "$$" > "$LOCK/pid"
trap cleanup EXIT
trap 'exit 1' INT TERM

rm -f "$RESULT"
command -v git >/dev/null 2>&1 || fail "git not found"
[ -d "$DIR/.git" ] || fail "Not a git installation: $DIR"
[ -x "$INIT" ] || fail "Init script not found: $INIT"

CUR="$(git -C "$DIR" rev-parse HEAD 2>/dev/null)" || fail "Cannot read current commit"

case "$MODE" in
update)
    printf '%s' "$TARGET" | grep -Eq '^v?[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.?[0-9]+)?$' || fail "Invalid tag: $TARGET"

    REMOTE="$(git -C "$DIR" config --get remote.origin.url 2>/dev/null)"
    printf '%s' "$REMOTE" | grep -Eq '^https://github\.com/' || fail "Remote is not an https://github.com URL: $REMOTE"

    echo "Fetching tags ($REMOTE)..."
    git -C "$DIR" fetch -q --tags --force --prune origin || fail "git fetch failed"

    NEW="$(git -C "$DIR" rev-parse -q --verify "refs/tags/$TARGET^{commit}")" || fail "Tag not found on remote: $TARGET"

    # ---- Signature verification (v2.23.0) ----
    # The root of trust is deploy/allowed_signers of the INSTALLED (trusted) version: the new version
    # is verified with the current code before switching. Without a key, verification counts as not configured.
    # If the key is lost: "touch $DIR/.allow_unsigned_update" on the device turns the signature error into a warning.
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
    # Downgrade protection (the bot has it too; this is the second line of defence)
    CURVER="$(sed -n 's/^APP_VERSION = "\([0-9A-Za-z.-]*\)".*/\1/p' "$DIR/main.py" | head -n 1)"
    if [ -n "$CURVER" ] && ! (cd "$DIR" && "$PY" -B -c "import sys; from core.release_check import version_key as k; sys.exit(0 if k(sys.argv[1]) >= k(sys.argv[2]) else 1)" "$TARGET" "$CURVER"); then
        fail "Downgrade blocked: $TARGET is older than installed v$CURVER"
    fi
    echo "Current: $CUR (v${CURVER:-?})"
    echo "Target : $NEW ($TARGET)"

    # ---- Pre-flight: try the new version in a temporary directory, do not touch the installed files ----
    TMP="$(mktemp -d /tmp/qbot_new.XXXXXX)" || fail "mktemp failed"
    git -C "$DIR" archive "$NEW" | tar -x -C "$TMP" || fail "git archive/tar failed"
    ensure_packages "$TMP/deploy/entware-packages.txt"
    (cd "$TMP" && "$PY" -B -c "import main" ) || fail "Import test failed for $TARGET (see logs/update.log)"
    (cd "$TMP" && "$PY" -B -c "import glob, json; [json.load(open(f, encoding='utf-8')) for f in glob.glob('locales/*.json') + glob.glob('locales/plural/*.json')]" ) \
        || fail "Locale JSON test failed for $TARGET"
    [ -f "$TMP/deploy/S99qbot" ] || fail "deploy/S99qbot missing in $TARGET"
    echo "Pre-flight test passed."

    # ---- Apply ----
    OLD_PREV=""
    [ -f "$PREV_FILE" ] && OLD_PREV="$(tr -d ' \r\n' < "$PREV_FILE")"
    echo "$CUR" > "$PREV_FILE"
    journal_begin "$CUR" "$NEW" update
    if ! checkout_commit "$NEW"; then
        checkout_commit "$CUR"
        journal_end
        fail "git checkout failed"
    fi
    restart_bot
    wait_ready
    rc=$?
    if [ "$rc" -eq 0 ]; then
        journal_end
        echo "Success: the bot is ready on $TARGET."
        exit 0
    elif [ "$rc" -eq 2 ]; then
        journal_end
        echo "Warning: the bot is running but was not ready within 120 s (qBittorrent/Telegram reachable?). Not rolled back."
        exit 0
    fi

    echo "The new version failed to start; rolling back to commit $CUR..."
    checkout_commit "$CUR" || { echo "CRITICAL: rollback checkout failed"; exit 1; }
    journal_end
    # Restore the "previous version" record to what it was before the update.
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
    journal_begin "$CUR" "$PREV" rollback
    if ! checkout_commit "$PREV"; then
        checkout_commit "$CUR"
        journal_end
        fail "git checkout failed"
    fi
    echo "$CUR" > "$PREV_FILE"
    write_result "manual_rollback" ""
    restart_bot
    wait_ready
    journal_end
    exit 0
    ;;

*)
    fail "Unknown mode: $MODE"
    ;;
esac
