# Changelog

All notable changes to qBot. Versions follow [semantic versioning](https://semver.org/); every release tag is signed (see [SECURITY.md](SECURITY.md)).

## [2.35.0] — 2026-12

Enhancement B: a **File Manager**, in Telegram and on the web, built on one shared, security-hardened core.

### Added
- **Shared filesystem core (`core/filemanager.py`).** Every path-touching action lives in one tested place: listing, download, rename, move, delete and mkdir. Each path is resolved (symlinks included) and confined to the configured roots, so a crafted name or a symlink cannot escape them; writes refuse to overwrite and refuse to touch a root; errors come back as stable codes, never tracebacks.
- **Telegram File Manager.** System → 📁 File Manager. Browse the filesystem, open folders, download files to Telegram (up to 50 MB), and — admin-only — rename, move (mark then paste), create folders and delete (with confirmation; deleting a folder removes its contents). Buttons carry an entry's index, not its path, so deep paths never overflow Telegram's callback limit.
- **Web File Manager (`core/webserver.py`), reachable through KeenDNS.** A zero-dependency HTTP server with a browser UI: list, navigate, download, upload, rename, move, delete and mkdir. Security is built in: it refuses to start without a password; access needs a session cookie issued only after login (HttpOnly, SameSite=Strict); every write carries a CSRF token embedded only in the authed page; failed logins are rate-limited with a lockout; and all file work goes through the same confined core. It binds to `127.0.0.1` by default so the box is not exposed on the LAN — KeenDNS proxies the public HTTPS domain to it.
- **Config:** a `filemanager` section (`enabled`, `roots` — `["/"]` for the whole filesystem —, `allow_write`) and a `web` section (`enabled`, `host`, `port` 7268, `password`, `session_ttl_min`, `allow_write`, `max_login_attempts`). The web manager is **off by default** and starts only when `web.enabled` is true and a `web.password` is set.

### Enabling the web manager (KeenDNS)
1. In `config.json`, set `web.enabled = true` and a strong `web.password`; restart qBot.
2. In KeenDNS, forward your domain (e.g. `qbot.thedarkroot.keenetic.pro`) to **this Keenetic device**, port **7268**. Prefer the HTTPS option KeenDNS offers — it terminates TLS at the edge, so the local server stays HTTP on 127.0.0.1.

### Notes
- Everything is admin-only (Telegram) or password-gated (web). With `allow_write=false` both front-ends become read-only (browse + download only).
- This package also contains the v2.32.1 … v2.34.4 changes, so it upgrades cleanly from any v2.32.x–v2.34.x.
- 632 tests (34 new: core path-safety, the web security gates, and the Telegram UI).
- New UI strings are complete in English and Turkish; other languages fall back to English for these strings and will be translated next.

## [2.34.4] — 2026-12

Fifth step of Transmission support: the **installer and setup wizard** can set up both clients.

### Added
- **Transmission in the setup wizard.** After the qBittorrent step, setup asks whether to also manage Transmission. If you say yes, it discovers Transmission's RPC settings (reads `settings.json`, or probes port 9091), signs in to verify, and writes `torrent.backends = ["qbittorrent", "transmission"]` with qBittorrent as primary plus the `transmission` connection details. Saying no (the default) leaves the single-client setup exactly as before.
- **Optional Transmission install.** With `QBOT_TRANSMISSION=1`, `install.sh` installs `transmission-daemon` on Entware/OpenWrt before the wizard runs, so one command can set up a dual-client box unattended: `curl -fsSL …/install.sh | QBOT_TOKEN=… QBOT_TRANSMISSION=1 QBOT_TR_PASS=… sh`.
- **Transmission discovery/login helpers** (`parse_transmission_settings`, `discover_transmission`, `try_transmission_login`) mirroring the qBittorrent ones, and a setup report that records whether Transmission was enabled and its version.

### Notes
- The core required-package list is unchanged; Transmission installs on a separate optional line (like smartmontools), so default installs are untouched.
- This package also contains the v2.32.1 … v2.34.3 changes, so it upgrades cleanly from any v2.32.x–v2.34.x.
- 598 tests (8 new for the installer's Transmission support).

## [2.34.3] — 2026-12

Fourth step of Transmission support: the dual-client **interface** — picking where a torrent goes, per-client settings, and a capability-aware UI.

### Added
- **Source picker when adding.** With two clients running, the add dialog shows a Source button (🔵 qBittorrent / 🟠 Transmission) so each torrent goes to the client you choose; the default is the primary. Single-client setups show no picker.
- **Per-source speed settings.** The speed panel gains a scope row (All / per client). Download/upload presets and turtle mode act on the selected scope, so each client can have its own global limits. "All" keeps the old combined behavior.
- **Transmission in the services panel.** Recognized torrent-client services are marked with their icon, and the client qBot is actually driving gets a ⭐ and a note in its detail.
- **Source labels in notifications.** Completion, seeding-target, smart-rule and adder notifications prefix the torrent name with its client icon when more than one client runs.

### Changed
- **Capability-aware buttons.** Buttons for features a client lacks are now hidden for that client's torrents: Transmission torrents no longer show .torrent export, peer list or tracker-inject, while qBittorrent torrents are unchanged. Gating is per torrent (by its source), so a mixed list shows the right buttons for each row.

### Notes
- **Single-client setups are unchanged**, buttons and panels included — all gating and per-source UI only appear when two or more clients are enabled.
- Global search and RSS continue to run through the primary client.
- This package also contains the v2.32.1 … v2.34.2 changes, so it upgrades cleanly from any v2.32.x–v2.34.x.
- 590 tests (15 new for the dual-client interface); 6 UI strings added in 17 languages.

## [2.34.2] — 2026-12

Third step of Transmission support: qBittorrent and Transmission running **at the same time**.

### Added
- **Multi-source core (`core/multi_backend.py`).** When two or more clients are enabled, qBot drives them together through one `MultiBackend` object. It merges the torrent lists from every client, tags each torrent with its `source`, and routes every per-torrent operation (start/stop, remove, verify, rename, set-location, labels, queue priority, per-file priority, trackers, export, per-torrent limits) to the client that actually holds it. Global actions (transfer totals, turtle mode, global speed limits, categories, tags) are aggregated across clients; `login` connects them all.
- **Source labels in the torrent list and detail.** Each torrent now shows a small marker for its client (🔵 qBittorrent, 🟠 Transmission) whenever more than one client is running, so it is obvious where each torrent lives.
- **Config: `torrent.backends` (list) and `torrent.primary`.** Set `backends` to e.g. `["qbittorrent", "transmission"]` to run both; `primary` picks the default source for new torrents. The old single `torrent.backend` still works.

### Notes
- **Nothing changes for single-client setups.** With one backend enabled, qBot uses that client directly — the `MultiBackend` wrapper is never constructed, so behavior and performance are identical to before.
- Incremental sync (`sync_maindata`) is used only in single-client mode; with two clients qBot does a merged full refresh, which keeps both lists correct.
- The add-source picker, split per-source settings, a Transmission entry in the services panel, and source-labelled notifications land next (v2.34.3).
- This package also contains the v2.32.1 … v2.34.1 changes, so it upgrades cleanly from any v2.32.x–v2.34.x.
- 575 tests (28 new for the multi-source core).

## [2.34.1] — 2026-12

Second step of Transmission support: the Transmission RPC client.

### Added
- **Transmission RPC client (`api/transmission.py`).** A zero-dependency client that speaks Transmission's JSON-RPC (session-id handshake, basic auth) and returns data shaped exactly like the qBittorrent client's, so the handlers do not care which client runs. It maps Transmission's fields and status codes to qBot's (state, progress, ratio, seeding time, labels → category/tags, files, trackers, session stats) and covers the core operations: list/detail, add (magnet & file), start/stop, remove, verify, reannounce, start-now, rename, set-location, labels, queue priority, per-file wanted/priority, and global/per-torrent speed limits. Features Transmission lacks (categories as such, native RSS/search, .torrent export, peer listing) are reported through its capability set and are not faked.
- The factory now builds Transmission when `torrent.backend` is `transmission` (new `transmission` config section with the RPC URL, credentials and timeout).

### Notes
- qBittorrent stays the default and is untouched. Transmission can already run the core flows via config, but the interface is not capability-aware yet, so a few qBittorrent-only buttons may be absent or error under Transmission until the next step.
- This package also contains the v2.32.1 … v2.34.0 changes, so it upgrades cleanly from any v2.32.x–v2.34.x.
- 547 tests (19 new for the Transmission client). Next (v2.34.2): wiring polish + the multi-source interface (source labels, a client picker on add, split settings, services).

## [2.34.0] — 2026-12

First step of Transmission support: the internal torrent-backend layer. No visible change yet — this is the foundation the Transmission client will slot into.

### Added
- **Torrent-backend abstraction.** qBot now talks to its torrent client through one contract (`core/backends.py`) and builds it with a factory chosen by `torrent.backend` in the config (default `qbittorrent`). Each backend declares a `Capabilities` set, so the UI can later hide what a client cannot do instead of faking it. qBittorrent is unchanged and declares full capabilities; the Transmission capabilities are defined ready for the client.

### Notes
- Nothing changes for existing users: the default backend is qBittorrent and every flow behaves exactly as before (all 528 tests pass, behaviour-preserving).
- This package also contains the v2.32.1 … v2.33.3 changes, so it upgrades cleanly from any v2.32.x or v2.33.x.
- Next (v2.34.1): the Transmission RPC client; then wiring + multi-source UI; then the automated installer.

## [2.33.3] — 2026-12

Interface and navigation step, final part: automatic re-announce and the Active Tasks screen. This completes the v2.33 round.

### Added
- **Automatic re-announce (enh N).** Under a torrent's Manage menu, 📡 Auto re-announce lets you re-announce a torrent on a schedule: every 30 min for 24 h, every 10 min for 12 h, or every 30 min until you cancel. The interval is capped at 10 minutes to stay tracker-friendly, the state survives restarts, and the entry is dropped when the duration ends or the torrent is removed. A note warns that re-announcing too often can get you warned or blocked on some (especially private) trackers.
- **Active Tasks screen (enh I).** The Protection & Automation overview moved off the main panel into its own ⚡ Active Tasks screen (disk guard, auto recovery, watchdog, OOM, scheduler, smart rules, seed target, quiet hours, digest, auto tasks, monitor, traffic, outages, PIN). The main panel is shorter as a result.

### Notes
- This package also contains the v2.32.1 … v2.33.2 changes, so it upgrades cleanly from any v2.32.x or v2.33.x.
- 518 tests, 17 languages with 1,181 keys each.
- This finishes the v2.33 round (fixes + interface + disk). Next is the big one: v2.34, Transmission support.

## [2.33.2] — 2026-12

Interface and navigation step, part three: the S.M.A.R.T. report is translated, there is a per-disk panel with more tests, re-announce is on the detail, and the System panel shows a short summary.

### Fixed
- **S.M.A.R.T. test report was in English (bug C).** The health, test type and status values that come from smartctl are now translated (health PASSED/FAILED, test type short/long/conveyance, status completed/in progress/interrupted/aborted/failed), with the raw text kept as a fallback for anything unexpected.

### Added
- **Disk panel with more tests (enh G/H).** Each disk in System & Disk now opens a panel showing a colored capacity bar (green/yellow/orange/red by fill), identity and S.M.A.R.T. health, and the test choices: Short, Long (extended) and Conveyance, plus Standby. Long and conveyance tests are started in the background without holding a worker, since they can run for hours.
- **Re-announce on the torrent detail (enh N).** The 📡 Re-announce button is now on the detail view itself, next to Recheck, not only on the Trackers page.
- **System panel summary (enh J).** The System panel now shows a short line for today's traffic, the WAN/outage state and the number of services, above the updates section.

### Notes
- This package also contains the v2.32.1, v2.33.0 and v2.33.1 changes, so it upgrades cleanly from any v2.32.x or v2.33.x.
- 508 tests, 17 languages with 1,167 keys each.

## [2.33.1] — 2026-12

Interface and navigation step, part two: the reboot false-notification fixes, the delete-list refill, downloadable logs and the real-folders view.

### Fixed
- **No more wrong notifications after a reboot (bug L).** After qBot or qBittorrent (re)starts, the seeding statistics qBittorrent reports can be briefly wrong. A warm-up window now suppresses the seeding-target and smart-rule notifications while recording baselines, so the "≈600 h seed target reached" and "dead/stalled torrent" messages for torrents that were fine no longer appear. "Dead torrent" is decided from qBot's own observation of progress and upload, not from qBittorrent's added_on/last_activity, which reset after a reboot. The warm-up is re-armed whenever qBittorrent reconnects.
- **Deleting a torrent and the page count (bug D).** The list is now refreshed only after qBittorrent has actually dropped the torrent, so a later page refills from the following torrents instead of briefly showing the old entry.
- **Download folder settings (bug F).** The example path is now a generic default, the `default` keyword was removed, and a "Folders" section shows the folders qBittorrent actually uses (download, incomplete, .torrent copy and finished, watched), read live from qBittorrent.

### Added
- **Download the logs as a file (enh K):** a Download button on the Logs page sends the full log named by app and time, e.g. `qBot_2026-12-19_01-55.log` or `qBittorrent_2026-12-19_01-55.log`.

### Notes
- This package also contains the v2.32.1 and v2.33.0 changes, so it upgrades cleanly from any of v2.32.0, v2.32.1 or v2.33.0.
- 503 tests, 17 languages with 1,153 keys each.

## [2.33.0] — 2026-12

Interface and navigation step (first of two). Navigation buttons are now icon-only, the torrent-list paging was fixed, and several duplicated or hard-to-reach menu buttons were cleaned up.

### Changed
- **Navigation buttons are icon-only** everywhere: ↩️ back · ⬅️ previous · 🔄 refresh · ➡️ next · 🏠 menu. They need no translation and fit one row on a phone (enh M).
- "Protection and Automations" is now written "Protection & Automations" (enh I).

### Fixed
- **Torrent list paging (bug G):** on pages after the first, Back (↩️) used to page backwards instead of leaving the list. The row is now ↩️ (to Torrents) · ⬅️ previous page · 🔄 · ➡️ next page · 🏠, with no ⬅️ on the first page and no ➡️ on the last; Back always returns to the Torrents menu.
- **Service status (bug A):** S99qbot showed red although the bot was running. qBot read only the first 4 KB of each init script to pick its status command, missing S99qbot's own status handler near the end; it now reads the whole script.
- **"qBittorrent back online" (bug B):** the notice offered an "Errored" button; it now offers "All" and lists every torrent.
- **System & Disk (bug E):** the Short test and Standby buttons appeared only on the Disks tab, and the page had no Back button. Both buttons now show on the Summary tab too, and the page returns to the System hub.
- **Security & Access (bug I):** removed the duplicated PIN and Terminal buttons (PIN stays in Security & Connection, Terminal on the main menu).
- **Download & Speed (bug K):** removed the duplicated Scheduler-settings button; it opens from the ⚙️ button inside the Scheduler panel.
- **Menu shortcuts (bug J):** the list is now built from the shortcut registry, sorted alphabetically by name, with a 🔄 Rescan button that refreshes it and drops shortcuts whose menu no longer exists.

## [2.32.1] — 2026-12

### Fixed
- **The PIN prompt stayed on the screen** after a correct PIN (for example when deleting a torrent with its files), although the action was done. The action now runs on the prompt's own message: its result replaces the prompt, also when the prompt had to be sent as a new message below a newer notification.
- Errors after a PIN were invisible: the button had already been answered, so a qBittorrent error (a timeout while deleting files, for example) or a refusal (an expired cleanup scan, a missing restart command, a failed full restore) was lost and the prompt stayed. They are now shown in the message, and unexpected errors are written to the log.
- A notification button that opens a panel in a new message no longer leaves a lone **⏳** when the panel cannot be opened (qBittorrent down, the feature switched off).
- A reply that came after a question's 3-minute limit was silently ignored and the question stayed; **a late PIN, password or token stayed readable in the chat**. The question now says that the answer was not used, and a late secret is deleted like one sent in time. Commands and torrent links sent after the limit are handled as usual.
- A rejected answer to a feature question (an invalid time, address or number) ended the question while it was still on the screen; it now waits for a corrected answer.
- Terminal: the PIN is asked on the message that shows the question, and a terminal switched off while the question was open shows its panel instead of a question that no longer listens.
- A live torrent view (📡) that was refreshing at the moment a button was pressed could paint the old view over the new screen (for example over the delete question).

### Changed
- After a correct PIN the prompt changes at once to "🔓 PIN accepted. Working on it…"; the short-PIN reminder comes after the action's result.

## [2.32.0] — 2026-12

### Added
- **Automatic qBittorrent restart** (Settings → Security & Access → Security & Connection → 🔁): after 5, 10 or 30 minutes without an answer, qBittorrent is restarted with the configured restart command, at most once an hour, and the admins are told. Off by default.
- **qBot restarts itself when it is stuck:** if the Telegram loop, a chat's update or the notifier / automation loop stops moving for several minutes, the stack of every thread is written to `logs/crash.log` and qBot exits so the supervisor starts it again; the next start says so.
- **Interrupted updates are undone:** while files are being switched the updater keeps `.update_journal`; if the router loses power in that moment, `S99qbot` returns to the previous version before starting the bot, and the update report says why.
- **Summaries:** when more than three torrents reach the seeding target or a smart rule in the same check (after a restart, for example), one summary message is sent instead of one message each.
- **Clock check:** until the router's clock is set after a power cut, schedules, daily tasks (backup, digest, opkg check, S.M.A.R.T. test), the watchlist and the traffic meter wait (at most 15 minutes after the router started); protection keeps running. The start-up message says so.

### Changed
- **Seeding target:** a torrent is reported only when qBot saw it below the target and then at or past it. Torrents that are past the target the first time qBot sees them (after a restart, while qBittorrent is still loading, on another server) are recorded silently. Raising the target reports torrents again when they reach the new one.
- What was reported (seeding target, smart rules) and the per-torrent auto-pause choices are kept for a week after a torrent disappears, and forgotten only after complete lists (never while qBittorrent lists nothing or is still loading its torrents).
- **Start-up:** how the last run ended, restored files and an unset clock come in one message. The router restart is told by the kernel's boot id instead of the clock; during a start without qBittorrent the watchdog no longer sends a second "qBittorrent is down".
- **Updates:** a second tap on Update (or a second admin) is told that an update is already running; the updater reports "busy" instead of "failed", takes over a lock left by a killed updater, and removes a git `index.lock` left by a power cut. A manual rollback is reported as a rollback. An update report that could not be sent at start-up is tried again for 20 minutes.
- **Stopping:** a stop request closes the Telegram long poll at once, so qBot stops within seconds; `S99qbot` and the systemd unit wait up to 40 s.
- The init script is installed for the actual install directory (also when `QBOT_DIR` chose another one) and replaced atomically during updates.
- Commands that waited in Telegram while qBot was offline are not run when the router's clock is not set (their age is unknown).
- `core/notifier.py` split further (`notifier_parts/messages.py`).

### Fixed
- **Seeding-target notifications for old torrents after a router restart** (all torrents reported again with hundreds of hours of seeding, and paused when auto-pause was on), and the same for smart rules; per-torrent auto-pause choices were lost. Switching to another server and back did the same.
- **"Update not done: Another update is already running"** after a double tap, although the update went ahead, and no report after it.
- **"qBot stopped unexpectedly"** after updates and restarts: the stop could take longer than the init script waited (the Telegram long poll was not interrupted), so qBot was killed.
- "Download finished" notifications for old torrents when the router's clock was wrong at start-up (category move rules could move them).
- After a power cut with the clock not yet set, a router restart could be reported as "stopped unexpectedly, maybe out of memory".

## [2.31.0] — 2026-12

### Added
- **/me — my settings:** everyone sees their role, language, today's additions against their limits, the category assigned to them and their waiting requests (which they can withdraw), and can switch their finish notices on or off.
- **Per-person settings** (Settings → Users → ⚙️ next to a person): a **category** (everything they add goes to that qBittorrent category and its folder; they cannot change it in the add dialog) and their own daily limits, which replace the global ones.
- **Daily GB limit** for users and operators (5–100 GB a day, globally or per person), next to the daily number of torrents.
- **/requests:** the waiting torrent requests with Approve / Reject buttons, also linked from Settings → Users. Once one admin decides, every admin's copy shows the outcome.
- **Second notification channel:** important alerts are also sent to **ntfy** or **Gotify** (Settings → Notifications → 📣), so they arrive when Telegram cannot be reached. Address and token are deleted from the chat, masked in logs and left out of safe backups.
- **Traffic plan reset day** (`/traffic` → 📅): the limit can follow your plan's period (for example the 15th to the 14th) instead of the calendar month, and **turtle mode at 100 %** switches qBittorrent's alternative speed limits on at the limit and off when the next period starts.
- **Prowlarr / Jackett categories** (`/search` → Engines → 🔌 → 🗂): search only movies, TV, music, books, PC software, consoles or other.
- **Install missing Entware packages from Telegram:** the start-up notice about missing packages (for example `python3-xml`) has an **📦 Install Now** button (PIN-protected, written to the audit log).
- **Plural forms:** texts with a number use the right form in Russian, Ukrainian, Polish, Arabic, French, Portuguese and the other languages with plurals (`locales/plural/`).

### Changed
- **Requests:** the person hears "approved" only once the torrent was really added (or that it could not be added, or that the admin cancelled), can withdraw a waiting request in `/me`, and is told when nobody answered within a week.
- **Daily limit:** every link of a message counts, and the limit is checked again when the add dialog is confirmed, so several open dialogs can no longer go past it.
- **What's new** lists the highlights of every release since the installed one, not only the newest; when GitHub cannot be reached it is not asked again for an hour.
- **Users who see only their own torrents** also see only their own counts on the dashboard and on `/start`.
- Who added which torrent is forgotten only after the torrent has been missing from qBittorrent for a whole day, so a restart of qBittorrent no longer loses it.
- Missing Entware packages are detected without importing the modules.
- `handlers/router.py` and `core/notifier.py` were split (`router_parts/access.py`, `notifier_parts/`); coverage gate raised to 84 %.

### Fixed
- **Jackett** rejected the API key in a header: it is now sent as the `apikey` parameter Jackett expects (masked in logs), and leechers are no longer counted twice (Jackett's peers include the seeders). Prowlarr is asked for torrent indexers only.
- **qBittorrent 5.2** answers a successful add with JSON instead of `Ok.`; such adds were reported as failed.
- The dashboard compared beta and release versions as text and could offer an "update" to an older version.
- A background error was reported twice in the message it belonged to.
- Several German, Spanish, French, Indonesian, Italian, Portuguese and Russian texts lacked the `/cancel` hint, examples or explanations that the English text has; they are complete again.
- Turtle mode switched on by hand is no longer reported as switched on by the traffic limit (and is not switched off by qBot later).

## [2.30.0] — 2026-12

### Added
- **Requests:** when read-only users may not add torrents, their links and files go to the admins with **Approve / Reject** buttons (Settings → Users, *Users may request torrents*, on by default; at most five open requests per user, kept for seven days). Approving opens the usual add dialog for the admin; the user hears the decision in their own language and later when the torrent finishes.
- **My torrents:** a 👤 **Mine** filter in the torrent list, and a switch that lets read-only users see only the torrents they added through the bot (lists, searches and direct links by hash).
- **Daily limit** for torrents added by users and operators (off, 3, 5, 10 or 20 per day).
- **Language from Telegram:** operators and users who have not chosen a language get the bot in their Telegram app's language (when it is one of the 17).
- **Prowlarr / Jackett** as a search engine (`/search` → Engines → 🔌, admins): address, API key and a test search. Results appear next to the other engines and in the watchlist; private-tracker download links, which carry the API key, are never shown. The key is deleted from the chat, masked in logs and left out of safe backups.
- **What's new** on the Update panel: the highlights of the next release from its `CHANGELOG.md`, with a link to all changes.
- **Monthly traffic limit** (`/traffic` → 📏): the admins are told once at 80 % and once at 100 % of the limit each month.
- **Speed profile per weekday** (Scheduler → 📅 Days): each day follows the night window, or uses the day or the night limits all day.
- **Disk Guard cleanup offers:** when Disk Guard pauses downloads it suggests finished torrents on the same disk to delete with their files (those that seeded enough first, oldest first). Deleting needs the PIN and is written to the audit log; offers are single-use and valid for 24 hours.

### Changed
- **Entware packages:** `python3-xml` is installed (the Nyaa search engine needs it), the list lives in `deploy/entware-packages.txt`, and the updater installs packages a new version needs before switching (`QBOT_SKIP_OPKG=1` turns that off). At start-up the admins are told which packages are missing; the XML module is loaded only when it is used, so a missing package no longer stops qBot from starting.
- **No unverified updates:** without git, `/update` asks you to install git and re-run the installer instead of downloading an unsigned archive.
- The installer checks out the newest **stable** release (beta tags are only for the beta channel).
- Only the backlog of updates that piled up while qBot was offline is treated as stale; a wrong router clock no longer drops live commands.
- **Shutdown** finishes within 15 s (state saved first and last); `S99qbot` and the systemd unit wait 25 s before killing it. The systemd unit is hardened (`UMask=0077`, `ProtectKernelTunables`, `RestrictSUIDSGID`, …) with an optional block to run as its own user.
- **Crash log:** tokens and passwords are masked in `logs/crash.log`, which is written with mode 600.
- Background errors are reported in the message they belonged to even when the cause is unexpected, and loops log the full traceback.
- Translations that nobody uses are released from memory (about 5 MB with all 17 languages loaded).
- PINs shorter than 6 digits (from older versions) keep working, but the admin is reminded once a week to set a longer one and the PIN panel shows a warning.
- The old `state.json` copies of the scheduler and alert switches are moved into `config.json` once; `config.json` is again the only place for them.
- Coverage gate raised to 82 %.

### Removed
- Dead code: the old tag parser in the update panel, an unused PIN helper and the v1 backup encryption (v1 backups still open).

### Fixed
- Format hints in Japanese, Korean, Polish and Vietnamese named the fields in English; the Turkish download folder example used a personal path.

## [2.29.0] — 2026-12

### Added
- **Time zone** (Settings → Backup & Interface → Time Zone, `bot.timezone`, `QBOT_TIMEZONE`): a zone name or a UTC offset, with suggestions for your language. Quiet hours, digests, backups, speed and computer schedules and every time the bot shows follow it. The dashboard warns while the router's clock runs on UTC and no zone is set.
- **Watchlist** (Settings → Automations): up to ten saved searches checked every 1–24 hours, with an optional minimum number of seeders. New results arrive with an ➕ button that opens the add dialog.
- **Send files:** finished files of up to 50 MB are sent to the chat from the torrent details (admins and operators), streamed from disk. Paths must stay inside the torrent's save folder.
- **Finish notices for whoever added a torrent** through the bot, in their own language (Settings → Users, on by default), and a switch to stop read-only users from adding torrents.
- **Media server rescan:** Jellyfin, Emby or Plex is asked to rescan its libraries when torrents finish (one rescan for torrents finishing close together). The token is sent in a header and masked in logs.
- **Router profile** (Settings → Downloads & Speed): qBittorrent connection, queue and cache limits sized for the router's RAM, with the exact changes shown before applying and one-tap undo.
- **24-hour speed chart** on the dashboard (download and upload, hourly averages with peaks).
- **One-tap magnet copy** in the torrent details.
- **Beta update channel:** the Update panel can also offer signed test releases (`vX.Y.Z-beta.N`, `-rc.N`). The updater and the downgrade check understand them.
- **Four new languages:** 🇯🇵 日本語, 🇰🇷 한국어, 🇵🇱 Polski and 🇻🇳 Tiếng Việt (17 languages, 1,007 keys each).

### Changed
- **The bot starts even when qBittorrent cannot be used.** A rejected password, an IP ban or a qBittorrent that does not answer within 90 s no longer stops qBot: the admins get a message with **Try Again** and a link to the connection settings. After a rejected password qBot stops logging in for an hour (five minutes after a ban), so it never keeps qBittorrent's ban going.
- **Supervisor on Entware:** `S99qbot` restarts qBot after a crash (10 s, 20 s, … later; it gives up after six quick failures in a row) and keeps `/tmp/qbot.log` under 512 KB. At the next start the admins learn why it stopped (exit code and the last log lines), or that the router rebooted. Uncaught exceptions of every thread go to `logs/crash.log`.
- **Updates that piled up while qBot was offline** are not replayed: old button presses are ignored and commands sent more than a minute before start-up are not run (the sender is told once). Links and files still open the add dialog.
- **Crash-safe settings:** `config.json` and `state.json` are written through a mode-600 temporary file, flushed and renamed, and the folder is synced. A `.bak` copy of the last good version is used automatically when a power cut damages a file, and the admins are told.
- **Fewer writes to the USB stick:** `state.json` changes are batched (written at most every 5 s, compactly) except for values that must survive a power cut at once.
- **PIN:** new PINs have 6–12 digits (older PINs keep working). Each further lock-out doubles the lock time up to 24 hours; lock-outs are kept across restarts and the other admins are told. Power schedules that shut down or suspend a PC need the PIN.
- **Restricted Windows key:** the key qBot installs on a PC may only run qBot's four power commands, through `C:\ProgramData\qBot\qbot-power.ps1`, and only from the router. **Run the setup script again on each PC** (My Computer → Setup → SSH Key & Script).
- **Background tasks report failures** in the message they were working on instead of leaving "please wait…" behind.
- **Quieter logs:** a line repeated within five minutes is written once with a count, and only warnings go to the console when the log file is on.
- **Missed weekly backups** (router off on the day) are sent at the next check instead of a week later.
- The notifier remembers torrents that briefly disappear while qBittorrent restarts (30 minutes), so their notices and auto-pauses are not repeated.
- Each automation step runs on its own: one failing check no longer skips the others in the same round.
- `core/automation.py` split into `core/automation_parts/`. Stricter type checking (`disallow_untyped_defs`), CI also runs on Python 3.14, and public tracker lists and GitHub answers are read with a size limit.

### Fixed
- The Windows key message named `qbot_windows_kurulum.ps1` instead of `qbot_windows_setup.ps1` in every language.
- Texts: the PIN panel now lists everything the PIN protects; settings paths in several messages; operator counts in Settings; `&` in Telegram HTML messages.

## [2.28.0] — 2026-12

### Added
- **Operator role:** between admin and read-only user, operators get full torrent control (add, pause / resume, delete, priorities, limits, management, batch and global actions, search, speed). They have no access to settings, system pages, terminal, computers or updates. Managed in Settings → Users; each role gets its own Telegram `/` menu.
- **Several computers** (up to six) in My Computer, plus **scheduled wake / shutdown / sleep** (every day, weekdays or weekends) and the `/pc` and `/wake [name]` commands.
- **Category rules:** move a torrent to a folder when it completes. When it reaches the seeding target, the bot offers to delete it with Delete / Keep buttons; nothing is deleted without confirmation.
- **Heartbeat:** pings healthchecks.io / Uptime Kuma while the bot and qBittorrent are healthy, so an outside service alerts you when the router or the bot goes down.
- **Weekly encrypted backup:** sent to the admins' chats. Only a key derived from the password is kept on the router.
- **Disk-full forecast** in Disk Guard, with an optional early warning (12 h – 7 days ahead).

### Changed
- **Encrypted backups use format v2:**
  - key derivation with **scrypt** (N=2¹⁷, r=8, p=1, 128 MiB), stepping down along the OWASP parameter sets to fit the free RAM, or PBKDF2-HMAC-SHA512 with 600,000 iterations;
  - a random 32-byte salt and nonce, HMAC-SHA512 and encrypt-then-MAC over every header field.

  The parameters are bounded on decryption. v1 backups still open.
- **Responsiveness:**
  - chats are handled in parallel (in order within each chat), so the Telegram poll loop never waits for a handler;
  - qBittorrent requests no longer wait for each other: a slow call does not hold up the rest of the bot;
  - buttons that wait for qBittorrent answer immediately;
  - the notifier reads qBittorrent's incremental `/sync/maindata` instead of the full torrent list.
- README restructured into feature tables, with a **Troubleshooting** section; added `SECURITY.md`, this changelog, issue and pull request templates.
- CI actions are pinned by commit SHA and updated by Dependabot. The README banner links to the GitHub profile.

### Fixed
- After a router boot, the OOM Guardian stayed silent for up to 30 minutes (its cooldown was counted from boot time), and the first WAN IP check waited one interval.

### Tests
- 280 tests (was 199); the coverage gate is raised from 68 % to 78 %.
- The whole-bot crawl now also runs with every background service and optional feature on, and as an operator: an operator must be able to control torrents and must not be able to change any setting.
- New tests cover:
  - the qBittorrent and Telegram clients (every endpoint, re-login, retries, rate limits, token redaction);
  - the six search engines;
  - the health watcher, the scheduled automations and the update panel.

## [2.27.0] — 2026-12

### Fixed
- The **seeding target notification and auto-pause** never fired: the check only looked at unfinished torrents. Torrents already past the target when the fix first runs are recorded silently, to avoid a burst of messages.
- Speed schedule: a new night start / end showed an error. New limits only applied after a restart.
- Health monitor thresholds only applied after a restart; the allowed ranges now match the monitor.
- Add wizard ignored invalid file indexes; system info pages are shortened without breaking HTML; the terminal no longer leaks a file descriptor per command.

### Changed
- One module per feature panel, a callback routing table and a central settings store. All settings now go through one path: validated, applied live and persisted atomically.
- `main()` split into steps; message tracking through a Telegram client hook.
- Modern typing, sorted imports and a complexity ceiling in CI; comments, scripts and CI messages in English.

## [2.26.0] — 2026-12

### Added
- **Personal language** for every user: messages, notifications, numbers, units and the Telegram `/` menu all follow it.
- Command registry: `/help`, the command menu and command handling come from one list.

### Changed
- Telegram limits are handled centrally (safe truncation, 429 back-off, retries).
- Corrupt `.torrent` files are rejected clearly.
- The installer and the setup wizard work in English or Turkish.

## [2.25.0]

- Daily "new qBot version" alert (Auto Tasks).
- Whole-bot button crawler and router-simulation tests; coverage gate raised to 60 %.

## [2.24.0]

- Repository recreated; documentation and release notes refreshed.

## [2.23.0]

- **Signed releases:** `/update` verifies Ed25519 / SSH-signed tags (pure Python, RFC 8032) against the keys trusted by the installed version.

## Earlier releases

- **2.19:** autonomous one-command installer and setup wizard.
- **2.18:** PIN-protected Telegram terminal.
- **2.17:** My Computer (Wake-on-LAN, shutdown / sleep / restart over SSH).
- **2.16:** live dashboard and hub pages.
- **2.15:** router split into topic modules.
- **2.14:** notification buttons, auto recovery, magnet / `.torrent` export.
- **2.13:** WAN outage monitor.
- **2.12:** WAN traffic meter.
- **2.10:** Disk Guard.
- **2.8:** security layer (PIN, audit log, command policy).
