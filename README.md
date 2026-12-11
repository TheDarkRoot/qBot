<p align="center"><a href="https://turkhackteam.org"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Banner.png" width="250"></a></p>
<h2 align="center"><b>qBot v2.27.0</b></h2>
<p align="center">
  <a href="https://github.com/TheDarkRoot/qBot/actions/workflows/tests.yml"><img src="https://github.com/TheDarkRoot/qBot/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/TheDarkRoot/qBot/releases/latest"><img src="https://img.shields.io/github/v/release/TheDarkRoot/qBot?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue" alt="python">
  <img src="https://img.shields.io/badge/dependencies-0-brightgreen" alt="zero dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/TheDarkRoot/qBot" alt="license"></a>
</p>
<h4 align="center">Zero-dependency Telegram Bot for qBittorrent WebUI API v2 &amp; Entware — engineered for routers, NAS &amp; Linux servers.</h4>
<p align="center">
  <a href="https://t.me/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Telegram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://instagram.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Instagram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://twitter.com/TDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Twitter.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://github.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Github.png" width="30"></a>
</p>
<hr>
<p align="center"><a href="#description">Description</a> &bull; <a href="#features">Features</a> &bull; <a href="#commands">Commands</a> &bull; <a href="#requirements">Requirements</a> &bull; <a href="#installation">Installation</a> &bull; <a href="#first-steps">First Steps</a> &bull; <a href="#updating--rollback">Updating</a> &bull; <a href="#optional-features">Optional Features</a> &bull; <a href="#security">Security</a> &bull; <a href="#uninstall">Uninstall</a> &bull; <a href="#development">Development</a> &bull; <a href="#screenshot">Screenshot</a></p>
<hr>

# Description

- Lightweight, zero-dependency Telegram control bot for managing **qBittorrent** and **Entware** remotely via WebUI API v2, optimized for 24/7 operation on memory-constrained devices such as **Keenetic (Entware)**, **OpenWrt**, **Raspberry Pi**, and standard **Linux / Windows** hosts.
- Built using the **Python 3 standard library only** (no `pip` packages) with a very low RAM footprint, thread-safe background workers, atomic persistence, an autonomous one-command installer, a live status dashboard, categorized in-bot `/settings` (no `config.json` editing needed) and full **13-language** localization (**760 synchronized keys per language**).
- Beyond torrents it can **wake, shut down, sleep and restart your Windows PC**, open a **PIN-protected shell on the router**, guard your disk, watch your internet connection and update itself safely from GitHub with automatic rollback.
- Developer of this software: **[@TheDarkRoot](https://github.com/TheDarkRoot)**
- Official social media accounts: [@Telegram](https://t.me/TheDarkRoot) &bull; [@Instagram](https://instagram.com/TheDarkRoot) &bull; [@Twitter](https://twitter.com/TDarkRoot) &bull; [@Github](https://github.com/TheDarkRoot)

> ***Warning: This project is created for personal automation and remote server administration purposes only. The author of this project is not responsible for any misuse or data loss caused by improper configuration.***

# Features

- [x] Supports **Entware (Keenetic / MIPS / ARM)**, **OpenWrt**, **Linux (systemd)**, and **Windows**.
- [x] Full compatibility with **qBittorrent v4.x** and **v5.x** (automatic WebAPI v2 version detection).
- [x] **13 built-in languages** in native script (endonyms), detected automatically during setup and switchable live with `/lang` — **everyone picks their own language**: messages, notifications, numbers, units and the Telegram `/` command menu follow it:
  `🇹🇷 Türkçe` &bull; `🇬🇧 English` &bull; `🇩🇪 Deutsch` &bull; `🇫🇷 Français` &bull; `🇮🇹 Italiano` &bull; `🇪🇸 Español` &bull; `🇵🇹 Português` &bull; `🇮🇩 Bahasa Indonesia` &bull; `🇷🇺 Русский` &bull; `🇺🇦 Українська` &bull; `🇮🇷 فارسی` &bull; `🇸🇦 العربية` &bull; `🇨🇳 简体中文`
- [x] Current capabilities:
```
[01] > Zero third-party dependencies — runs purely on the Python 3 standard library with minimal RAM usage.
[02] > Live dashboard (/menu): qBittorrent version & connection, speeds, torrent counts, disk space, My Computer & Terminal status,
       qBot & Entware update status (🔄 Refresh checks GitHub/opkg instantly) and only the protections/automations that are ON, with details.
[03] > Clean navigation: main menu = My Computer · System · Terminal · Torrents · Settings, up to 6 pinned shortcuts out of 27 panels,
       Back / Menu / Refresh / Prev / Next buttons on every panel and related-menu buttons on every notification.
[04] > Torrents hub: every torrent name listed in your last chosen sort order, filters (All / DL / Seed / Done / Paused / Error),
       sorting, batch actions, search, categories, RSS and Downloads & Speed (limits, turtle mode, day/night scheduler, default folder, seed target).
[05] > Multi-Engine Parallel Torrent Search (/search): qBittorrent plugins + APIBay + Torrents-CSV + YTS + Nyaa + Knaben in parallel,
       deduplicated by info_hash, sorted by seeders, opens the pre-add wizard in 1 tap.
[06] > Pre-add wizard for magnet links & .torrent files: category, sequential download, start paused, file & folder picker,
       "video only" / "skip sample & NFO" filters, free-space check and duplicate warning.
[07] > Deep Torrent Management: per-torrent Seed Target Auto-Pause, Move Location, Rename, Category/Tag editor, queue priority,
       1-tap public tracker injection, live peer list with 1-tap IP ban, files & trackers, 🧲 magnet copy and 📦 .torrent export.
[08] > Categorized /settings (zero config.json editing, all new automations default to OFF):
       • Security & Access — PIN, audit log, qBittorrent credentials (auto-deleted messages, verified by live login), Terminal,
         read-only users and multi-server profiles (/profiles) with per-profile SSL verification.
       • Automations — Disk Guard, Auto Recovery, Smart Seed/Stalled rules, RAM/Swap OOM Guardian, health thresholds, scheduled tasks.
       • Notifications — Digest reports and Quiet Hours.  • Backup & Interface — backup/restore, menu shortcuts, language.
       The Settings page also shows your Telegram user, access list, router interfaces (IP + MAC), public IP and qBittorrent URL.
[09] > 💻 My Computer: wake a wired Windows 11 PC with Wake-on-LAN and shut it down / sleep / restart it over key-based OpenSSH
       (only 4 fixed commands, local network only, PIN-protected); pick the PC from the router's ARP table, one-time PowerShell
       setup script sent by the bot, connection test, on/off line on the dashboard and "turned on / off" notifications.
[10] > ⌨️ PIN-protected Telegram Terminal for Entware: off by default, PIN required for every session, admin & private chat only,
       auto-close when idle, per-command time limit with process-group kill, Stop button, `cd` support, long output sent as .txt,
       command messages deleted, every command in the audit log, extra confirmation for dangerous commands (rm -rf, reboot,
       opkg remove…) and interactive programs blocked with suggestions (top → top -bn1, ping → ping -c 4).
[11] > Safe 1-Click GitHub /update (git installs): signed release tags verified before install (Ed25519, trust anchored in the
       installed version), tag-pinned checkout, pre-flight import test, automatic rollback if the new version fails to start,
       downgrade protection, 1-tap manual rollback and a post-restart report.
[12] > Security layer (/audit): optional PIN for critical actions with brute-force lockout, allow-listed Watchdog/OOM restart
       commands, private-chat-only mode, masked logs and an audit log of critical actions.
[13] > Full Backup & 1-Tap Restore (/backup, /import): torrent list export, Safe Full Backup (token/passwords/PIN masked and kept
       from the device on restore) or password-Encrypted Full Backup (PBKDF2 + encrypt-then-MAC); upload the .json to restore.
[14] > Disk Guard: pauses downloads on the same disk when free space drops below a threshold (default 5 GB) and resumes only the
       torrents it paused once space is back (hysteresis margin, survives restarts).
[15] > Auto Recovery: torrents left in "Missing files" / "Error" after a router reboot are resumed, and rechecked only when their
       files are present; no false "downloaded" notifications after rechecks.
[16] > Watchdog & OOM Guardian: alert (and optional restart) when qBittorrent stops responding or uses too much RAM / Swap.
[17] > WAN Traffic Meter (/traffic): /proc counters with 32-bit wrap & PPPoE-reset handling, daily / monthly totals,
       qBittorrent share, 7-day chart and a weekly line in the Digest report (flash-friendly writes every 5 min).
[18] > WAN Outage Monitor (/outages): DNS-free TCP probes to 1.1.1.1 / 8.8.8.8 / 9.9.9.9, outage recorded after 3 failures,
       "connection restored" report with start–end & duration, 30-day statistics.
[19] > System & Entware: live system info (/sysinfo: RAM/Swap/zRAM, storage, S.M.A.R.T. health & temperatures, short self-test,
       disk standby), service manager (/services), package updater (/opkg) with old → new version report, logs, orphan file cleanup.
[20] > Reports & quiet time: Digest reports (/digest), Quiet Hours (/quiet) that keep critical alerts audible, scheduled
       tasks (/autotasks: daily "new qBot version" alert, opkg check, monthly S.M.A.R.T. test, WAN IP change monitor).
[21] > Autonomous installer: one command + bot token. Admin ID & language captured from a /start deep link, qBittorrent
       auto-detected, one-question protection pack incl. a "wait for the download disk" boot patch, git-based install pinned to
       the latest release, fully unattended mode and a localized "qBot is ready" report in Telegram.
[22] > Quality gate on every push: 199 automated tests on Python 3.11 / 3.12 / 3.13 (incl. end-to-end updater & signature tests,
       a crawler that sends every command in all 13 languages, presses 1,300+ reachable buttons and answers every text prompt
       while checking every message against Telegram's HTML and length rules, simulated router /proc & /sys, opkg and smartctl,
       .torrent fuzzing), coverage report with a minimum threshold, shellcheck, ruff (incl. a complexity ceiling) and mypy.
```

# Commands

Most features are reachable from the buttons of `/menu`; the commands below are shortcuts. Aliases are shown in brackets.

```
/start        — Bot info, your role and Telegram ID
/menu         — Live dashboard & main menu
/status       — Same as /menu
/help         — Command reference
/list         — Paginated torrent list with filters, sorting & batch actions  [/all]
/downloading  — Active downloads                                              [/dl]
/seeding      — Seeding torrents                                              [/up]
/completed    — Completed torrents                                            [/done]
/paused       — Paused / stopped torrents                                     [/stopped]
/errored      — Torrents with errors                                          [/errors]
/find <word>  — Search your torrents by name, category or tag
/search <q>   — Multi-engine torrent search (6 engines)
/add <link>   — Add a magnet link or .torrent URL (or just paste / send it)
/categories   — Create, edit or delete qBittorrent categories                 [/cats]
/speed        — Global speed limits & turtle mode, e.g. /speed dl 2.5
/turtle       — Toggle alternative speed limits (turtle mode)
/schedule     — Day / night speed profiles
/rules        — Smart seed ratio & stalled torrent rules
/pauseall     — Pause all torrents
/resumeall    — Resume all torrents
/rss          — RSS feeds & auto-download rules (with live match preview)
/sysinfo      — System, network, RAM/Swap, disks & S.M.A.R.T.
/traffic      — WAN traffic: today / yesterday / 7 days / month             [/trafik]
/outages      — Internet outage history                                     [/kesinti]
/services     — Entware service manager (/opt/etc/init.d/S*)                [/servisler]
/opkg         — Check & upgrade Entware packages
/oom          — RAM & Swap OOM Guardian
/autotasks    — Daily qBot update alert, scheduled opkg check, monthly S.M.A.R.T. test, WAN IP monitor
/digest       — Daily / weekly summary report                               [/ozet]
/quiet        — Quiet hours (silent routine notifications)
/backup       — Torrent export, Safe or Encrypted Full Backup               [/import]
/export       — Quick JSON export of active torrents
/logs         — qBot & qBittorrent logs
/cleanup      — Find & safely remove orphan files and .!qB leftovers
/profiles     — Multi-server qBittorrent profiles                           [/servers]
/pins         — Pin up to 6 shortcuts to the main menu
/settings     — In-bot configuration hub                                    [/ayarlar]
/lang         — Choose your own language (13 languages)                     [/language]
/audit        — Audit log of critical actions                               [/denetim]
/update       — Check GitHub, update safely or roll back
```
💻 **My Computer** and ⌨️ **Terminal** are opened from the main menu. Inside an open terminal session, send `/exit` to close it.

# Requirements

- **Python 3.11+** (tested on 3.11, 3.12 and 3.13). On Entware the installer installs `python3-light` and the few stdlib modules it needs.
- A running **qBittorrent** (v4.x or v5.x) with **WebUI enabled**.
- A Telegram **bot token** from [@BotFather](https://t.me/BotFather).
- Optional: `git` (installed automatically on Entware/OpenWrt) for one-click `/update`; `openssh-client` for My Computer power control; `smartmontools` for S.M.A.R.T. data.

# Installation

> ***Entware (Keenetic) / OpenWrt / Linux — one command. The only thing you need is your bot token:***
```sh
(command -v curl >/dev/null 2>&1 || (opkg update && opkg install curl ca-bundle)) && SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | sh
```
The installer then:
1. asks for the installer language (English / Türkçe — or set `QBOT_LANG=en|tr`), installs Python, certificates and `git` (so the bot can update itself safely with `/update`) and checks out the latest release;
2. asks for the **bot token** (hidden input) and shows a `t.me/<your_bot>?start=…` link — tap it and press **Start**: your admin ID **and language** are detected automatically;
3. finds qBittorrent by itself (`qBittorrent.conf`: WebUI port, user name, download folder, init script) and asks for the WebUI password only if the saved / default one does not work;
4. asks **one** question — the recommended protection pack: Watchdog, Auto Recovery, Disk Guard, RAM alert, a daily "new qBot version" alert and, if downloads live on a separate disk, a "wait for the disk" patch for the qBittorrent init script (backup kept as `*.qbot.bak`);
5. starts the service; the bot greets you in Telegram with a "qBot is ready" summary.

> ***Fully unattended (no questions at all):***
```sh
SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | QBOT_TOKEN="123456789:AA..." QBOT_QBT_PASS="webui_password" QBOT_PROTECT=e sh
```
Optional: `QBOT_ADMIN_ID=<your Telegram ID>` skips the `/start` step. Running the installer again on an existing install keeps `config.json` / `state.json`, converts an old archive install to `git`, updates to the latest release and restarts the bot.

> ***Manual installation via Git (Linux / Windows / Termux):***
```sh
git clone https://github.com/TheDarkRoot/qBot.git
cd qBot && python3 setup.py
python3 main.py
```
On systemd hosts a ready unit file is included: copy `deploy/qbot.service` to `/etc/systemd/system/`, adjust the paths if you did not install to `/opt/qbot`, then run `sudo systemctl enable --now qbot`.

> ***Entware service control (Keenetic routers):***
```sh
/opt/etc/init.d/S99qbot start
/opt/etc/init.d/S99qbot stop
/opt/etc/init.d/S99qbot restart
/opt/etc/init.d/S99qbot status
```
The service log is written to `/tmp/qbot.log`.

# First Steps

1. Send `/menu` to your bot and check the dashboard: qBittorrent should show **🟢 Connected**.
2. **Set a PIN:** Settings → Security & Access → PIN. Critical actions (updates, backups, services, deletions, credentials, My Computer power actions) and the Terminal are protected by it.
3. Review **Settings → Automations** and turn on what you need; everything new is OFF by default.
4. Optionally pin your favorite panels to the main menu: Settings → Backup & Interface → Menu Shortcuts (or `/pins`).

# Updating & Rollback

- **From Telegram:** `/update` (or System → Update) compares your version with the latest GitHub release and updates with one tap. The new version is test-imported first; if it fails to start, qBot **rolls back automatically** and tells you why. A manual **Roll Back** button is available too, and downgrades are blocked.
- **Signed releases:** release tags are signed with the maintainer's SSH key (shown as *Verified* on GitHub). Before switching versions, the updater checks the signature against `deploy/allowed_signers` from the version **already installed** — a tampered, unsigned or foreign-signed release is refused even if the GitHub account were compromised. The Update panel shows whether verification is active and which key is trusted. Emergency override on the device only: `touch /opt/share/qbot/.allow_unsigned_update`.
- **From the router shell:** run the installation command again; your settings are kept.
- The dashboard shows whether qBot and Entware are up to date; press **🔄 Refresh** to check immediately.
- **New version alert:** Settings → Automations → Auto Tasks (`/autotasks`) → **qBot Update** checks GitHub once a day at the time you choose and sends a single notification per new release (turned on by the installer's protection pack).

# Optional Features

<details>
<summary><b>💻 My Computer — Wake-on-LAN & remote shutdown / sleep / restart (Windows 11)</b></summary>

1. On the router: `opkg update && opkg install openssh-client openssh-keygen`
2. With the PC switched on and connected **by cable**: My Computer → Setup → **Pick from Devices** and choose your PC (MAC and IP are filled in). Reserving a fixed IP for the PC in the router is recommended.
3. **SSH Key & Script**: download the `qbot_windows_kurulum.ps1` file the bot sends and run it once in **Terminal (Admin)**. It installs the OpenSSH Server, adds a firewall rule limited to the local network, authorizes the bot's key, turns off Fast Startup and enables Wake-on-Magic-Packet. Enter the user name it prints in green under **SSH User**, then run **Connection Test**.
4. In the BIOS/UEFI enable *Power On By PCI-E* / *Resume By PCI-E* / *Wake on LAN* and **disable ErP / EuP / Deep Sleep**. In Device Manager → network adapter enable *Wake on Magic Packet* and *Shutdown Wake-On-LAN*; turning off *Energy-Efficient / Green Ethernet* helps on Realtek cards.
5. Test **Shut Down**, wait for the lights to go off, then press **Wake**.

Only four fixed commands can ever be sent to the PC (shutdown, restart, sleep, `whoami`); text from Telegram is never passed to the shell.
</details>

<details>
<summary><b>⌨️ Terminal — Entware shell from Telegram</b></summary>

1. Set a PIN first (Settings → Security & Access → PIN).
2. Main menu → **Terminal** → **Enable** → **Open Terminal** → enter your PIN.
3. Send commands as normal messages (`df -h`, `opkg list-upgradable`, `cd /opt`, …). Bot commands such as `/menu` keep working; send `/exit` or tap **Close** to leave.

The session closes after 5 idle minutes (5/10/15 selectable), each command is limited to 60 s (30–300 s selectable), dangerous commands need an extra confirmation and interactive programs are blocked.
</details>

# Security

- `config.json` (bot token, qBittorrent password, PIN hash) and `state.json` are created with `chmod 600` and are **never** committed; keep them private.
- Only the Telegram IDs in `admin_ids` (full access) and `user_ids` (read-only) can use the bot; everyone else is refused and logged. Group chats are ignored unless `telegram.allow_groups` is enabled.
- Messages that contain passwords, PINs or backup passwords are deleted right after they are read. Tokens and passwords are masked in logs.
- Watchdog / OOM restart commands are allow-listed; custom commands are possible only by editing `config.json` on the device.
- Safe Full Backups contain no secrets; Encrypted Full Backups are protected with your password (PBKDF2 + HMAC-SHA256, encrypt-then-MAC).
- Updates are verified: Ed25519 signature check of the release tag (pure-Python, RFC 8032) against the keys trusted by the installed version, plus downgrade protection and automatic rollback.

# Uninstall

```sh
/opt/etc/init.d/S99qbot stop; rm -f /opt/etc/init.d/S99qbot; for f in /opt/etc/init.d/*.qbot.bak; do [ -f "$f" ] && mv "$f" "${f%.qbot.bak}"; done; rm -rf /opt/share/qbot
```
This stops the bot, removes the service, restores any qBittorrent init script patched by the installer and deletes the bot folder (including `config.json`). qBittorrent and your downloads are not touched.

# Development

```sh
python3 -m unittest discover -s tests -t . -v
```
GitHub Actions runs the tests on Python 3.11 / 3.12 / 3.13 together with a coverage report, **ruff** (bug & security rules) and **mypy** (type checking) for every push, pull request and tag; a release is published only when all of them pass. Project layout, design rules and how to run the checks locally are described in [CONTRIBUTING.md](CONTRIBUTING.md).

```
main.py            entry point          setup.py      autonomous setup wizard     install.sh   one-command installer
handlers/          Telegram router & panels (handlers/router_parts/: dashboard, torrents, settings, admin & tool panels, computer, terminal, …)
core/              config, security, automations, notifier, Wake-on-LAN/SSH, terminal, traffic, WAN monitor, i18n
monitor/           system info, network, Entware operations, backups, health watcher
api/, telegram/    stdlib HTTP clients for qBittorrent WebUI API v2 and the Telegram Bot API
locales/           13 language files      deploy/   S99qbot, systemd unit, safe updater      tests/   automated tests
```

# License

Released under the [MIT License](LICENSE) © 2026 TheDarkRoot.

# Screenshot

[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2001.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2001.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2002.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2002.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2003.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2003.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2004.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2004.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2005.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2005.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2006.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2006.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2007.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2007.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2008.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2008.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2009.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2009.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2010.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2010.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2011.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2011.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2012.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2012.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2013.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2013.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2014.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2014.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2015.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2015.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2016.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2016.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2017.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2017.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2018.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2018.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2019.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2019.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2020.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2020.png)
