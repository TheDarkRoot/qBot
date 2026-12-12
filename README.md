<p align="center"><a href="https://github.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Banner.png" width="250"></a></p>
<h2 align="center"><b>qBot v2.28.0</b></h2>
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
<p align="center"><a href="#description">Description</a> &bull; <a href="#features">Features</a> &bull; <a href="#commands">Commands</a> &bull; <a href="#requirements">Requirements</a> &bull; <a href="#installation">Installation</a> &bull; <a href="#first-steps">First Steps</a> &bull; <a href="#updating--rollback">Updating</a> &bull; <a href="#optional-features">Optional Features</a> &bull; <a href="#troubleshooting">Troubleshooting</a> &bull; <a href="#security">Security</a> &bull; <a href="#uninstall">Uninstall</a> &bull; <a href="#development">Development</a> &bull; <a href="#screenshot">Screenshot</a></p>
<hr>

# Description

- Lightweight, zero-dependency Telegram control bot for **qBittorrent** (WebUI API v2) and **Entware**, built for 24/7 operation on memory-constrained devices such as **Keenetic (Entware)**, **OpenWrt** and **Raspberry Pi**, as well as standard **Linux / Windows** hosts.
- Written with the **Python 3 standard library only** (no `pip` packages): low RAM use, thread-safe background workers, atomic persistence, an autonomous one-command installer, a live dashboard and in-bot `/settings`, so you never need to edit `config.json`. It is fully localized in **13 languages** (**915 synchronized keys per language**).
- Beyond torrents it can **wake, shut down, sleep and restart your Windows PCs** (also on a schedule), open a **PIN-protected shell on the router**, guard and forecast your disk, watch your internet connection and send you **weekly encrypted backups**. It also reports to an external **heartbeat monitor** and updates itself safely from GitHub, with automatic rollback.
- Developer of this software: **[@TheDarkRoot](https://github.com/TheDarkRoot)**
- Official social media accounts: [@Telegram](https://t.me/TheDarkRoot) &bull; [@Instagram](https://instagram.com/TheDarkRoot) &bull; [@Twitter](https://twitter.com/TDarkRoot) &bull; [@Github](https://github.com/TheDarkRoot)

> ***Warning: This project is created for personal automation and remote server administration purposes only. The author of this project is not responsible for any misuse or data loss caused by improper configuration.***

# Features

- [x] Runs on **Entware (Keenetic / MIPS / ARM)**, **OpenWrt**, **Linux (systemd)** and **Windows**; works with **qBittorrent v4.x and v5.x** (the WebAPI version is detected automatically).
- [x] **13 built-in languages** in native script, detected during setup and switchable live with `/lang`. **Everyone picks their own language**, and messages, notifications, numbers, units and the Telegram `/` menu follow it:
  `🇹🇷 Türkçe` &bull; `🇬🇧 English` &bull; `🇩🇪 Deutsch` &bull; `🇫🇷 Français` &bull; `🇮🇹 Italiano` &bull; `🇪🇸 Español` &bull; `🇵🇹 Português` &bull; `🇮🇩 Bahasa Indonesia` &bull; `🇷🇺 Русский` &bull; `🇺🇦 Українська` &bull; `🇮🇷 فارسی` &bull; `🇸🇦 العربية` &bull; `🇨🇳 简体中文`
- [x] **Three roles:** admins (everything), **operators** (full torrent control, no settings or system access) and read-only users.

### 📥 Torrents

| Feature | What it does |
|---|---|
| **Live dashboard** (`/menu`) | qBittorrent connection, speeds, torrent counts, disk space, computers and terminal status, qBot/Entware updates, plus only the protections that are on. |
| **Torrents hub** | Every torrent in your chosen sort order, with filters (all / downloading / seeding / done / paused / error), batch actions, search, categories and RSS. |
| **Add wizard** | Magnet links and `.torrent` files: category, sequential download, start paused, file & folder picker, "video only" / "skip sample & NFO" filters, free-space check, duplicate warning. |
| **Deep management** | Per-torrent seed-target auto-pause, move, rename, category & tags, queue priority, public tracker injection, live peers with 1-tap IP ban, 🧲 magnet copy, 📦 `.torrent` export. |
| **Search** (`/search`) | qBittorrent plugins + APIBay + Torrents-CSV + YTS + Nyaa + Knaben in parallel, de-duplicated by info hash and sorted by seeders. |
| **Category rules** | Move a torrent to a folder when it completes. When it reaches the seeding target, the bot can offer to delete it (with or without its files). Nothing is deleted without your tap. |
| **Speed** | Global limits, turtle mode and a day/night scheduler. Changes apply immediately. |

### 🛡️ Protection & automation (all off until you turn them on)

| Feature | What it does |
|---|---|
| **Disk Guard** + **forecast** | Pauses downloads on the same disk when free space drops below a threshold and resumes only the torrents it paused. The forecast learns the fill rate and warns you hours before the disk is full. |
| **Auto Recovery** | Torrents left in "Missing files" / "Error" after a router reboot are resumed, and rechecked only when their files are there. |
| **Watchdog & OOM Guardian** | Alerts you (and optionally restarts qBittorrent) when it stops responding or uses too much RAM / swap. |
| **Smart rules** | Seed ratio and stalled-torrent rules: notify or pause. |
| **Heartbeat** | Pings healthchecks.io / Uptime Kuma while everything is healthy, so a power cut or a hung router alerts you from outside. |
| **Weekly encrypted backup** | A full, password-encrypted backup lands in your chat every week. Only a derived key is kept on the router, never the password itself. |
| **Reports** | Daily/weekly digest, quiet hours (critical alerts still ring), a daily "new qBot version" alert, scheduled `opkg` check, monthly S.M.A.R.T. test, WAN IP watcher. |
| **Network** | WAN traffic meter (`/traffic`) with 32-bit wrap and PPPoE-reset handling, and an internet outage monitor (`/outages`) with history. |

### 🖥️ System & devices

| Feature | What it does |
|---|---|
| **💻 My Computer** (`/pc`, `/wake`) | Up to six Windows PCs: Wake-on-LAN, plus shutdown / sleep / restart over key-based SSH using four fixed commands. Includes **scheduled** wake / shutdown / sleep (every day, weekdays or weekends) and "turned on / off" notifications. |
| **⌨️ Terminal** | A PIN-protected Entware shell in the chat. It closes when idle, limits each command's time, asks before dangerous commands, blocks interactive programs and writes every command to the audit log. |
| **System & Entware** | `/sysinfo` (RAM, swap, zRAM, storage, S.M.A.R.T., temperatures), `/services`, `/opkg` with old → new version report, logs and orphan file cleanup. |
| **Backups** | Torrent list export, Safe Full Backup (no secrets) and Encrypted Full Backup (scrypt, HMAC-SHA512). Upload the `.json` file to restore. |

### 🔏 Security & reliability

| Feature | What it does |
|---|---|
| **Signed updates** (`/update`) | Release tags are Ed25519-signed and verified against the key trusted by the **installed** version. The update runs a pre-flight test and rolls back automatically if the new version fails; downgrades are blocked. |
| **PIN & audit log** | A PIN guards critical actions, with lockout after repeated wrong entries. The audit log (`/audit`) records them. Private chats only by default. |
| **Responsive** | Chats are handled in parallel (in order within each chat), so a slow action never blocks the others. Buttons answer at once, and the notifier reads qBittorrent's incremental `sync/maindata`. |
| **Quality gate** | 280 automated tests on Python 3.11 / 3.12 / 3.13. A crawler sends every command in all 13 languages, presses 1,300+ buttons and answers every prompt, checking every message against Telegram's rules. It runs once on a bare bot, once with every background service and optional feature on, and once as an operator. CI also enforces a coverage gate, shellcheck, ruff with a complexity ceiling and mypy, with SHA-pinned actions. |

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
/pc           — My Computer: wake, shut down, sleep, schedules              [/computer]
/wake [name]  — Wake a computer with Wake-on-LAN
/oom          — RAM & Swap OOM Guardian
/autotasks    — Daily qBot update alert, scheduled opkg check, monthly S.M.A.R.T. test, WAN IP monitor
/digest       — Daily / weekly summary report                               [/ozet]
/quiet        — Quiet hours (silent routine notifications)
/backup       — Torrent export, Safe, Encrypted or Weekly backups           [/import]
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
Read-only users get the viewing commands. **Operators** additionally get `/search`, `/speed`, `/turtle`, `/pauseall`, `/resumeall` and every torrent control button. Each person's Telegram `/` menu shows only what they can use. ⌨️ **Terminal** is opened from the main menu; inside a session, send `/exit` to close it.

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
4. asks **one** question: whether to enable the recommended protection pack. It contains Watchdog, Auto Recovery, Disk Guard, a RAM alert and a daily "new qBot version" alert. If downloads live on a separate disk, it also patches the qBittorrent init script to wait for that disk (a backup is kept as `*.qbot.bak`);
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
2. **Set a PIN:** Settings → Security & Access → PIN. It protects critical actions (updates, backups, services, deletions, credentials, operator changes, My Computer power actions) and the Terminal.
3. Review **Settings → Automations** and turn on what you need; everything new is OFF by default. Recommended: **Heartbeat** and the **Weekly Encrypted Backup** (Settings → Backup & Interface → Backup & Restore).
4. Give family or friends access: Settings → Security & Access → Users. Add their Telegram ID, then use ⬆️ to make them an **operator** if they should control torrents.
5. Optionally pin your favorite panels to the main menu: Settings → Backup & Interface → Menu Shortcuts (or `/pins`).

# Updating & Rollback

- **From Telegram:** `/update` (or System → Update) compares your version with the latest GitHub release and updates with one tap. The new version is test-imported first; if it fails to start, qBot **rolls back automatically** and tells you why. A manual **Roll Back** button is available too, and downgrades are blocked.
- **Signed releases:** release tags are signed with the maintainer's SSH key and shown as *Verified* on GitHub. Before switching versions, the updater checks the signature against `deploy/allowed_signers` from the version **already installed**. A tampered, unsigned or foreign-signed release is refused, even if the GitHub account were compromised. The Update panel shows whether verification is active and which key is trusted. See [SECURITY.md](SECURITY.md) for the key fingerprint and the recovery-key procedure.
- **From the router shell:** run the installation command again; your settings are kept.
- The dashboard shows whether qBot and Entware are up to date; press **🔄 Refresh** to check immediately.
- **New version alert:** Settings → Automations → Auto Tasks (`/autotasks`) → **qBot Update** checks GitHub once a day and sends one notification per new release.
- What changed in each version: [CHANGELOG.md](CHANGELOG.md).

# Optional Features

<details>
<summary><b>💻 My Computer — Wake-on-LAN, remote shutdown / sleep / restart and schedules (Windows 11)</b></summary>

1. On the router: `opkg update && opkg install openssh-client openssh-keygen`
2. With the PC switched on and connected **by cable**: My Computer → Setup → **Pick from Devices** and choose your PC (MAC and IP are filled in). Reserving a fixed IP for the PC in the router is recommended.
3. **SSH Key & Script**: download the `qbot_windows_setup.ps1` file the bot sends and run it once in **Terminal (Admin)**. The script:
   - installs the OpenSSH Server;
   - adds a firewall rule limited to the local network;
   - authorizes the bot's key;
   - turns off Fast Startup and enables Wake-on-Magic-Packet.

   Enter the user name it prints in green under **SSH User**, then run **Connection Test**.
4. In the BIOS/UEFI enable *Power On By PCI-E* / *Resume By PCI-E* / *Wake on LAN* and **disable ErP / EuP / Deep Sleep**. In Device Manager, open the network adapter and enable *Wake on Magic Packet* and *Shutdown Wake-On-LAN*. On Realtek cards, turning off *Energy-Efficient / Green Ethernet* also helps.
5. Test **Shut Down**, wait for the lights to go off, then press **Wake**.
6. **More computers:** ➕ *Add Computer* (up to six in total; all use the same key, so run the script on each). Switch between them with the buttons at the top.
7. **Schedules:** 🗓 *Schedules* → *Add for …*. Pick wake / shut down / sleep, then every day / weekdays / weekends, then a time. Each schedule runs at most once a day, and you get a short report.

Only four fixed commands can ever be sent to a PC (shutdown, restart, sleep, `whoami`); text from Telegram is never passed to the shell.
</details>

<details>
<summary><b>⌨️ Terminal — Entware shell from Telegram</b></summary>

1. Set a PIN first (Settings → Security & Access → PIN).
2. Main menu → **Terminal** → **Enable** → **Open Terminal** → enter your PIN.
3. Send commands as normal messages (`df -h`, `opkg list-upgradable`, `cd /opt`, …). Bot commands such as `/menu` keep working; send `/exit` or tap **Close** to leave.

The session closes after 5 idle minutes (5/10/15 selectable), each command is limited to 60 s (30–300 s selectable), dangerous commands need an extra confirmation and interactive programs are blocked.
</details>

<details>
<summary><b>💓 Heartbeat — get alerted when the router itself goes down</b></summary>

1. Create a check at [healthchecks.io](https://healthchecks.io) (free) or a *Push* monitor in Uptime Kuma, with a period of 5 minutes and a grace time of about 10 minutes.
2. Settings → Automations → **Heartbeat** → *Set Monitor Address* and paste the ping URL (your message is deleted; only the host name is shown afterwards). Tap *Send a Test Ping*.

The bot pings only while it is polling Telegram normally **and** qBittorrent answers. Power cuts, a frozen router or a dead qBittorrent all stop the pings, and your monitor notifies you by e-mail, app or Telegram.
</details>

<details>
<summary><b>🗓 Weekly encrypted backup</b></summary>

Settings → Backup & Interface → Backup & Restore → **Weekly Encrypted Backup** → *Set Backup Password*. Choose the day and time. Every week a `qbot_weekly_backup_….json` file arrives in each admin's chat.

The backup contains everything: settings, state, the bot token and passwords. It is encrypted with **scrypt** (up to 128 MiB, sized to the free RAM) and HMAC-SHA512 (see [SECURITY.md](SECURITY.md)). The router keeps only a key derived from your password. To restore, send the file to the bot and enter the password. **If you forget the password, these files cannot be opened.**
</details>

<details>
<summary><b>🏷 Category rules</b></summary>

Settings → Automations → **Category Rules** → *Add a Rule* and pick a qBittorrent category. Each rule can do two things:

- **Move on completion:** the torrent is moved to the folder you set (as qBittorrent sees it) as soon as its download finishes. The completion message says where it went.
- **Deletion offer after the seeding target:** when the torrent reaches the seeding target (Settings → Downloads & Speed → General Settings → Seed Target), you get a message with **Delete** and **Keep** buttons. Deleting requires the PIN if one is set.
</details>

<details>
<summary><b>👥 Roles — admins, operators and read-only users</b></summary>

| | Admin | Operator | Read-only user |
|---|:-:|:-:|:-:|
| Dashboard, torrent lists, details, files, trackers, magnet / .torrent export | ✅ | ✅ | ✅ |
| Add torrents (links, files, add wizard) | ✅ | ✅ | ✅ |
| Pause / resume / delete, priorities, limits, management, batch & global actions, search, speed | ✅ | ✅ | — |
| Settings, automations, system pages, terminal, computers, backups, updates, users | ✅ | — | — |

Admins are listed in `config.json` (`telegram.admin_ids`). Operators and users are managed in Settings → Security & Access → Users.
</details>

# Troubleshooting

<details>
<summary><b>The bot does not answer</b></summary>

- Check the service: `/opt/etc/init.d/S99qbot status` and the log: `tail -n 50 /tmp/qbot.log`.
- `Conflict (409): Another qbot instance is already running` means two copies are polling the same bot token (another router, a PC or an old process). Stop the other one, or reset the token with @BotFather (`/revoke`) and update it in `config.json`.
- Only IDs in `admin_ids`, `operator_ids` or `user_ids` are answered. Everyone else is refused and logged in `logs/audit.log`.
</details>

<details>
<summary><b>qBittorrent: "Forbidden" / 403 or "connection refused"</b></summary>

- **403 Forbidden** right after a wrong password usually means qBittorrent **banned the bot's IP** after too many failed logins. Restart qBittorrent (or wait for the ban to expire), fix the password in Settings → Security & Access → Security & Connection → Change Password (checked with a live login), and consider raising *Ban client after consecutive failures* in qBittorrent's WebUI options.
- On the router itself you can enable *Bypass authentication for clients on localhost* in qBittorrent's WebUI options.
- *Connection refused* means the WebUI is off or on another port: check `WebUI\Port` in `qBittorrent.conf` and the URL in the same settings page.
</details>

<details>
<summary><b>Wake-on-LAN does not wake the PC</b></summary>

- The PC must be connected **by cable**, and its MAC address must be the wired adapter's (use *Pick from Devices* while it is on).
- BIOS/UEFI: enable *Wake on LAN / Power On By PCI-E* and **disable ErP / EuP / Deep Sleep**. In Windows, turn off Fast Startup (the setup script does this) and enable *Wake on Magic Packet* on the adapter.
- If the PC is behind another switch or VLAN, set its **broadcast** address in `config.json` (`computer.broadcast`).
</details>

<details>
<summary><b>/update refuses a release: "unsigned" or "unknown key"</b></summary>

- **unsigned / not signed by a trusted key** — the release tag is not signed by a key in your **installed** `deploy/allowed_signers`. Do not override this for a release you did not expect.
- If the maintainer announced a key rotation and you skipped versions, update step by step, or re-run the installer, which fetches the latest release and keeps your settings.
- Emergency only, on the device: `touch /opt/share/qbot/.allow_unsigned_update` turns the signature error into a warning for the next update. Remove the file afterwards.
</details>

<details>
<summary><b>An encrypted backup says "needs more free memory"</b></summary>

The backup was made on a device with more free RAM (stronger scrypt setting) than the router has right now. Pause qBittorrent for a moment and send the password again; this does not count as a wrong attempt. You can also restore it on a qBot that runs on a PC.
</details>

# Security

- `config.json` (bot token, qBittorrent password, PIN hash, backup key, heartbeat URL) and `state.json` are created with `chmod 600` and are **never** committed; keep them private.
- Access is limited to the Telegram IDs in `admin_ids` (full access), `operator_ids` (torrent control) and `user_ids` (read-only). Everyone else is refused and logged. Group chats are ignored unless `telegram.allow_groups` is enabled.
- Messages that contain passwords, PINs, backup passwords or the heartbeat URL are deleted right after they are read. Tokens and passwords are masked in logs.
- Watchdog / OOM restart commands are allow-listed; custom commands are possible only by editing `config.json` on the device.
- Safe Full Backups contain no secrets. Encrypted backups use format v2:
  - **scrypt** (N=2¹⁷, r=8, p=1 — 128 MiB — sized down to the free RAM along the OWASP parameter sets) or PBKDF2-HMAC-SHA512 (600,000 iterations);
  - a random 32-byte salt and nonce, an HMAC-SHA512 counter-mode stream and encrypt-then-MAC over every header field.

  Older v1 backups still open.
- Updates are verified with an Ed25519 signature check of the release tag (pure Python, RFC 8032) against the keys trusted by the installed version. Downgrade protection and automatic rollback apply on top.
- CI actions are pinned by commit SHA and kept current by Dependabot.
- How to report a vulnerability, the release key fingerprint and the recovery-key procedure: [SECURITY.md](SECURITY.md).

# Uninstall

```sh
/opt/etc/init.d/S99qbot stop; rm -f /opt/etc/init.d/S99qbot; for f in /opt/etc/init.d/*.qbot.bak; do [ -f "$f" ] && mv "$f" "${f%.qbot.bak}"; done; rm -rf /opt/share/qbot
```
This stops the bot, removes the service, restores any qBittorrent init script patched by the installer and deletes the bot folder (including `config.json`). qBittorrent and your downloads are not touched.

# Development

```sh
python3 -m unittest discover -s tests -t . -v
```
GitHub Actions runs the tests on Python 3.11 / 3.12 / 3.13 for every push, pull request and tag. The same run produces a coverage report and runs **ruff** (bug, security and complexity rules) and **mypy** (type checking). A release is published only when all of them pass. [CONTRIBUTING.md](CONTRIBUTING.md) describes the project layout, the design rules and how to run the checks locally.

```
main.py            entry point          setup.py      autonomous setup wizard     install.sh   one-command installer
handlers/          router (router.py), routing table (routing.py), command registry (commands.py),
                   core screens (router_parts/) and one module per feature panel (features/)
core/              config & settings store, security, backup crypto, automations, notifier, dispatcher, heartbeat, i18n …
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
