# Contributing to qBot

Contributions, bug reports, and new locale translations are welcome.

## Design Principles

1. **Zero external Python dependencies:** runtime code stays strictly within the Python 3 standard library so qBot remains lightweight on Entware, OpenWrt, and SBCs.
2. **Python 3.11+ compatible syntax:** no backslashes or reused quotes inside f-string expressions (PEP 701 syntax is 3.12-only).
3. **Low RAM footprint:** avoid loading large modules or buffering big files in memory.
4. **Security hygiene:** never log bot tokens, WebUI passwords, or private tracker passkeys. Keep `config.json`, `state.json`, and `*.bak` out of commits.
5. **Opt-in automations:** new background features default to OFF.
6. **Navigable UI:** every panel has a back or menu button, and every notification carries buttons to the related menus (`core/notify_buttons.py`).
7. **Settings defaults** live in `core/config.py` (`DEFAULT_CONFIG`); `setup.py` creates `config.json` from them.

## Project Layout

- `main.py` — start-up in small steps: `build_services()` (connect, build and start the background services), `announce_startup()`, `poll_updates()`, `shutdown()`.
- `handlers/router.py` — `BotRouter`: constructor and the update / callback entry points. It must stay under 700 lines (`tests/test_structure.py`).
- `handlers/routing.py` — the **callback routing table**: every `kind` prefix of `callback_data` with its admin rule and minimum parts, the `CallbackCtx` passed to handlers and the text-input kinds.
- `handlers/commands.py` — the **command registry**: the single source for command handling, the Telegram `/` menu (per language and role) and `/help`.
- `handlers/features/` — one module per feature panel (RSS, services, OOM guardian, digest, quiet hours, backup, profiles, …). Shared helpers live in `_shared.py` (`FeatureBase`).
- `handlers/router_parts/` — the core screens (menus/dashboard, settings, torrents, add wizard, updates, security, monitoring, speed test, web links, exports, system, computer, terminal), `access.py` (who may see and add what: languages, own-only lists, daily limits, assigned categories), `command_handlers.py`, `core_callbacks.py` and `live_settings.py` (settings → running services).
- `core/settings_store.py` — the **only** code that writes `config.json` at run time.
- `core/dispatcher.py` — updates of one chat are handled in order on a worker, different chats in parallel; the poll loop never runs a handler.
- `core/`, `monitor/`, `api/`, `telegram/` — services, system helpers, and stdlib HTTP clients.
- `webapp/` — the Mini App page: `index.html` pulls in `style.css`, `icons.svg` and the scripts of `js/` (joined into one page by `handlers/miniapp/load_page`), `lang/*.json` holds its texts. The Turkish text is the key: write `T('Türkçe metin {0}', value)` and add it to all 16 dictionaries (`tests/test_miniapp.py` checks this).
- `handlers/miniapp/` — its API, one module per section. `ROUTES` names the minimum role of every call; critical ones ask for the PIN with `_need_pin`. `core/miniapp_auth.py` checks Telegram's signature.
- `webui/` and `handlers/webui/` — the WebUI. Its page takes the Mini App's scripts (`app:js/...` in `webui/index.html`) and adds its own; shared scripts ask `WEB` and call `HK.*` where the two differ. Its API is the Mini App's plus sign-in, accounts, sessions, the bell and looks. `core/webui_store.py` keeps accounts and sessions, `core/notices.py` the alerts. A text that must read differently goes into `SWAP` in `webui/js/boot.js`.
- `locales/*.json` — 17 synchronized languages (tr, en, de, fr, it, es, pt, id, ru, uk, fa, ar, zh, ja, ko, pl, vi).
- `core/automation_parts/` — the background automations (disk, backup, health, digest, tasks, watchlist), mixed into `core/automation.AutomationService`. Other parts can run periodic upkeep from its loop with `add_periodic(fn, every_sec)`.
- `core/notifier_parts/` — the watchdog (with the optional automatic qBittorrent restart), auto recovery and the messages of `core/notifier.CompletionNotifier`; `context.py` declares the attributes they share for mypy.
- **Restarts and power cuts**: anything the notifier remembers per torrent must survive a restart and an incomplete first list. Report "crossings" (seen below a limit, then past it), not states; keep reported hashes for `REMEMBER_REPORTED_SEC` and prune only after a settled list (`_listing_settled`). Never compare qBittorrent timestamps with a time taken at start-up: the router's clock may have been wrong then. Work that depends on the date waits for `core.clock.time_trusted()`.
- **Messages after a PIN**: an action confirmed with the PIN runs again on the prompt's message, with a callback id that starts with `pin:`. Give notices with `_ack` (after a PIN they are shown on the message) and change messages only through `_update_msg` / `_delete_or_clear` / `_clear_old_buttons`, which tell `PinReplays` that the action showed its own result; a message the action leaves untouched gets its last notice, so the prompt never stays. Background jobs started with `_run_bg` (anything wrapped by `_lang_bound`) are waited for. Notification buttons (`nw:`) use the same watch to remove their `⏳`.
- `core/divoom/` — the displays of Divoom. `loop.py` is the thread behind a device; `times_gate/` and `times_frame/` know their commands and draw their pictures (`paint.py`, `jpeg.py`, `gif.py`). The letters and shapes are masks in `art.bin`. A Times Gate fetches its moving picture from `shelf.py`; parts of a picture sent one by one would show its loading sign.
- `core/push.py` — the second notification channel (ntfy / Gotify). Alert services call `push.CHANNEL.mirror(text, critical)` from their `_broadcast()`; it sends once per alert (`localize.first_group()`).
- `core/user_prefs.py` — per-person settings in `state.json` (category, daily limits, finish notices).
- `core/fileio.py` — crash-safe writes (mode-600 temporary file, fsync, rename, directory fsync) and the `.bak` fallback for `config.json` / `state.json`. `StateStore` batches writes (`set(..., durable=True)` for values that must be on disk at once).
- `deploy/S99qbot` — the Entware service script and supervisor (restart with back-off, crash report in `.crash_report`, read by `core/crash.py` at the next start).

## Entware Packages

Entware and OpenWrt split Python's standard library into packages (`python3-urllib`, `python3-xml`, …). If you import a module that lives in one of them:

1. add the package to `deploy/entware-packages.txt` **and** to the `opkg install` line of `install.sh` (`tests/test_update_flow.py` checks that they match), and the module to `core/deps.ENTWARE_MODULES` so a missing package is reported to the admins at start-up;
2. import it lazily inside the feature that needs it (see `core/search_engines.parse_xml`), so a missing package breaks only that feature and never the start-up.

The updater (`deploy/qbot_update.sh`) installs packages from the new version's list before switching.

## Running the Tests and Checks

```bash
python3 -m unittest discover -s tests -t . -v
```

GitHub Actions runs, for every push, pull request and tag:

| Check | What it catches | Config |
|---|---|---|
| **Tests** on Python 3.11 / 3.12 / 3.13 / 3.14 / 3.15 | behavior regressions | `tests/` |
| **Coverage** (Python 3.13) | untested code; fails below `fail_under` | `[tool.coverage]` in `pyproject.toml` |
| **Ruff** | bugs and security issues (pyflakes, bugbear, bandit, pylint errors), modern typing, import order and a complexity ceiling (`C901`, a ratchet: lower it, never raise it) | `[tool.ruff]` |
| **Mypy** | type mismatches, `None` handling | `[tool.mypy]` |
| **Live check**, weekly and when `api/` changes | changes in the WebAPI of the newest qBittorrent and of 4.6.7 (Entware) | `tests/live_qbt.py`, `.github/workflows/qbittorrent.yml` |
| **Android app**, when `android/` changes | whether it still compiles | `android/build.sh`, `.github/workflows/android.yml` |
| **Shellcheck** | errors in `install.sh` and `deploy/*` | `.github/workflows/tests.yml` |

To run the checks locally (these tools are for development only; the bot itself needs no packages):

```bash
pip install ruff mypy coverage
ruff check .
mypy .
coverage run -m unittest discover -s tests -t . && coverage report
```

Rules: new features come with tests; never lower `fail_under`, raise it as coverage grows. Router mixins inherit `RouterContext` (`handlers/router_parts/base.py`), which declares the shared attributes for mypy — add new shared attributes there. If a security rule fires on intentional code, fix it or add `# noqa: <rule> - <reason>` with a reason. Code comments, docstrings and log messages are written in English; user-facing text always comes from `locales/`.

## Roles

`core.auth.Role` has ADMIN, OPERATOR, USER. `Route(operator=True)` and `Command(operator=True)` open an admin route or command to operators; `ctx.can_control` (admins and operators) decides whether torrent control buttons are shown. Settings, system, terminal, computers, backups, updates and users stay admin-only. Torrent lists shown to people go through `self._visible()` and lookups by hash through `self._may_see()`, so *Users see only their own torrents* is respected everywhere; new ways of adding torrents go through `self._gate_add()` (permission, requests and the daily limit).

## Release Signing (maintainers)

Release tags are signed with an SSH Ed25519 key; `deploy/qbot_update.sh` refuses a release whose tag is not signed by a key in `deploy/allowed_signers` **of the installed version** (`core/release_verify.py`, stdlib only).

One-time setup (Windows PowerShell, inside the repository):

```powershell
ssh-keygen -t ed25519 -C "qBot release signing" -f "$HOME\.ssh\qbot_release"
git config gpg.format ssh
git config user.signingkey (($HOME -replace '\\','/') + "/.ssh/qbot_release")
git config gpg.ssh.allowedSignersFile deploy/allowed_signers
Add-Content deploy\allowed_signers ("{0} namespaces=`"git`" {1}" -f (git config user.email), (Get-Content "$HOME\.ssh\qbot_release.pub" -Raw).Trim()) -Encoding ascii
gh auth refresh -h github.com -s admin:ssh_signing_key
gh ssh-key add "$HOME\.ssh\qbot_release.pub" --type signing --title "qBot release signing"
```

For every release: add the changes to `CHANGELOG.md`, then `git tag -s vX.Y.Z -m "qBot vX.Y.Z"`, check with `git tag -v vX.Y.Z`, then push.

**Test releases (beta channel):** tag them `vX.Y.Z-beta.N` (or `-rc.N`, `-alpha.N`), sign them the same way and publish them with `gh release create vX.Y.Z-beta.N --prerelease --verify-tag`. Only bots set to the beta channel (Update panel → Channel) offer them; `vX.Y.Z` is newer than every `vX.Y.Z-beta.N`, so beta users move on to the final release. Set `APP_VERSION` in `main.py` to the same string (without the `v`). Keep a backup of the private key. **Key rotation:** add the new key to `deploy/allowed_signers`, release a version signed with the old key, then remove the old key in a later release. An offline **recovery key** (see [SECURITY.md](SECURITY.md)) avoids the lost-key case. **Lost key:** devices can be updated only after `touch <install dir>/.allow_unsigned_update` on the device (or by re-running the installer); then ship a release with the new key.

## Adding a Feature Panel

1. Create `handlers/features/<name>.py` with a mixin that inherits `FeatureBase`: a `render_<name>_panel()` method, a button handler `_cb_<kind>(self, ctx)` and, when the panel asks for text, `_input_<kind>(self, chat_id, field, panel_msg_id, val, meta, cancelled)`. Pending text inputs are named `"<kind>:<field>"`.
2. Register the mixin in `FEATURE_MIXINS` and its route in `FEATURE_ROUTES` (`handlers/features/__init__.py`): `kind -> (minimum callback parts, takes text input)`, and add the mixin to the base classes of `BotRouter` (`handlers/router.py`); `tests/test_structure.py` checks all three. Feature routes are admin-only unless the kind is listed in `OPERATOR_FEATURES` (torrent control only) or `PUBLIC_FEATURES` (everyone the bot knows, such as `/me`; such a handler must only ever act on the caller's own data).
3. Build the UI with the shared helpers: `self._ack()`, `self._deny()`, `self._btn_back()`, `self._btn_home()`, `self._btn_cancel()`, `self._btn_refresh()`; keep `callback_data` within 64 bytes.
4. Add the entry screen to the seeds of `tests/test_panels.py`; the crawler then presses every reachable button and answers every text prompt.

## Changing Settings at Run Time

Read a section with `self._cfg_section(name)` (defaults merged with the live values). Write **only** with `self._settings.save({(section, field): value})`. The store checks every key and value type against `DEFAULT_CONFIG` (an unknown key or a wrong type raises `ConfigError` before anything changes), hands the change to the running component, persists it atomically to `config.json` (chmod 600) and mirrors it in memory. A component that must follow a section live exposes `update_config(**changes)` returning the effective (clamped) values, mapped in `handlers/router_parts/live_settings.py`. `tests/test_settings_and_startup.py` fails if a handler writes `config.json` directly.

## Adding a Command

1. Add a `Command(...)` entry to `handlers/commands.py` (name, help group, `admin=`, `operator=` for torrent-control commands operators may use, and aliases).
2. Add the `_cmd_<name>` method to `handlers/router_parts/command_handlers.py`.
3. Add `cmd_<name>` (its one-line description) to all 17 `locales/*.json` files.
4. Add the command to the list in `README.md` — `tests/test_commands_and_language.py` checks that README and registry match.

The Telegram `/` menu and `/help` are generated from the registry; nothing else needs to change.

## Adding or Changing Text

Every key must exist in **all** `locales/*.json` files with the same `{placeholders}`; `tests/test_locales.py` enforces this. Texts are sent with Telegram's HTML parse mode: escape `&`, `<` and `>` as `&amp;`, `&lt;` and `&gt;` (button labels and command descriptions are plain text). The crawler test checks every message against Telegram's HTML and length rules.

**Plural forms:** a text with a `{count}` can get variants in `locales/plural/<lang>.json` (`{"key": {"one": "…", "few": "…", "many": "…"}}`); `t(key, count=n)` picks the variant of the language's category for `n` (`core/plural.py`) and falls back to the normal text, which serves as "other". Languages without plural forms after numbers need no file. `tests/test_commands_and_language.py` checks the files (known keys, valid categories, same placeholders and tags), and every translation must keep the HTML tags of the English text.

Numbers, sizes, speeds and durations go through `core/formatters.py` (`format_size`, `format_speed`, `format_duration`, `fmt_num`, `fmt_pct_sign`) so that they follow the reader's language. Background notifications are sent with `@per_recipient_language` (`core/localize.py`) so each admin receives them in their own language; such methods must only build and send the message (no other side effects).

## Adding a New Language

1. Copy `locales/en.json` to `locales/<lang_code>.json`.
2. Translate all values while keeping `{placeholders}` and HTML tags intact.
3. Register the language in `core/i18n.py` (`SUPPORTED_LANGUAGES`), optionally suggest its time zones in `core/clock.py` (`SUGGESTED_BY_LANGUAGE`), update the language count in `tests/test_locales.py` and `tests/test_commands_and_language.py`, and run the tests.
4. Open a Pull Request describing your changes.
