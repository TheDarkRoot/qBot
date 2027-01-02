<p align="center"><a href="https://github.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Banner.png" width="250"></a></p>
<h2 align="center"><b>qBot v2.49.0</b></h2>
<p align="center">
  <a href="https://github.com/TheDarkRoot/qBot/actions/workflows/tests.yml"><img src="https://github.com/TheDarkRoot/qBot/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/TheDarkRoot/qBot/releases/latest"><img src="https://img.shields.io/github/v/release/TheDarkRoot/qBot?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue" alt="python">
  <img src="https://img.shields.io/badge/dependencies-0-brightgreen" alt="zero dependencies">
  <a href="#android"><img src="https://img.shields.io/badge/android-8%2B-3ddc84" alt="android 8 and newer"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/TheDarkRoot/qBot" alt="license"></a>
</p>
<h4 align="center">Zero-dependency Telegram Bot, WebUI &amp; Android app for qBittorrent WebUI API v2 &amp; Entware — engineered for routers, NAS &amp; Linux servers.</h4>
<p align="center">
  <a href="https://t.me/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Telegram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://instagram.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Instagram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://twitter.com/TDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Twitter.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://github.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Github.png" width="30"></a>
</p>
<hr>
<p align="center"><a href="#description">Description</a> &bull; <a href="#features">Features</a> &bull; <a href="#commands">Commands</a> &bull; <a href="#requirements">Requirements</a> &bull; <a href="#installation">Installation</a> &bull; <a href="#first-steps">First Steps</a> &bull; <a href="#updating--rollback">Updating</a> &bull; <a href="#optional-features">Optional Features</a> &bull; <a href="#troubleshooting">Troubleshooting</a> &bull; <a href="#security">Security</a> &bull; <a href="#uninstall">Uninstall</a> &bull; <a href="#development">Development</a> &bull; <a href="#screenshots">Screenshots</a></p>
<p align="center"><b>🌐 English</b> &bull; <a href="README.tr.md">Türkçe</a></p>
<hr>

# Description

- Lightweight, zero-dependency Telegram control bot for **qBittorrent** (WebUI API v2) and **Entware**, built for 24/7 operation on memory-constrained devices such as **Keenetic (Entware)**, **OpenWrt** and **Raspberry Pi**, as well as standard **Linux / Windows** hosts.
- Written with the **Python 3 standard library only** (no `pip` packages): low RAM use, thread-safe background workers, atomic persistence, an autonomous one-command installer, a live dashboard and in-bot `/settings`, so you never need to edit `config.json`. It is fully localized in **17 languages** (**1,516 chat texts and 2,421 texts of the Mini App and the WebUI per language**, with real plural forms where the language has them).
- Beyond torrents it can **wake, shut down, sleep and restart your Windows PCs** (also on a schedule), open a **PIN-protected shell on the router**, **browse and manage files** from Telegram or your browser, guard and forecast your disk, read the **S.M.A.R.T.** health of your disks, watch your internet connection, run **speed tests** on demand or on a schedule, **send you finished files**, **watch for new releases** of your saved searches, search your own **Prowlarr / Jackett**, tell **Jellyfin / Emby / Plex** to rescan, copy important alerts to **ntfy / Gotify** and send you **weekly encrypted backups**. It also reports to an external **heartbeat monitor**, survives power cuts and crashes, and updates itself safely from GitHub, with automatic rollback.
- **New in v2.49: [Divoom Times Gate and Times Frame](#times-gate).** Torrents, disks, system and speed on your desk, in the colour of your desktop.
- **New in v2.48: the [WebUI](#webui).** qBot in your browser with its own accounts, for the big screen and the phone. It does not need Telegram: if Telegram is blocked or down, everything goes on there.
- **New in v2.48: the [Android app](#android).** The WebUI in a window of its own, with alerts while it is closed, an app lock and magnet links that open in it.
- **New in v2.48: [goals and rules](#optional-features).** Tell qBot what you want (follow my series, keep the disk from filling up) or write rules of your own from *when*, *if* and *then*.
- **New in v2.47: [setup from Telegram](#installation).** Send `/setup` and the bot installs qBittorrent, gives it a password, starts it and connects, step by step.
- **New in v2.46: the [Mini App](#mini-app).** Everything the bot can do, as an app inside Telegram: a live home page, torrents, files with a photo gallery, disk health, terminal and all settings. It is served by your own device and is off until you turn it on.
- Developer of this software: **[@TheDarkRoot](https://github.com/TheDarkRoot)**
- Official social media accounts: [@Telegram](https://t.me/TheDarkRoot) &bull; [@Instagram](https://instagram.com/TheDarkRoot) &bull; [@Twitter](https://twitter.com/TDarkRoot) &bull; [@Github](https://github.com/TheDarkRoot)

> ***Warning: This project is created for personal automation and remote server administration purposes only. The author of this project is not responsible for any misuse or data loss caused by improper configuration.***

# Features

- [x] Runs on **Entware (Keenetic / MIPS / ARM)**, **OpenWrt**, **Linux (systemd)** and **Windows**; works with **qBittorrent v4.x and v5.x** (the WebAPI version is detected automatically).
- [x] **17 built-in languages** in native script, detected during setup and switchable live with `/lang`. **Everyone picks their own language**, and messages, notifications, numbers, units and the Telegram `/` menu follow it:
  `🇹🇷 Türkçe` &bull; `🇬🇧 English` &bull; `🇩🇪 Deutsch` &bull; `🇫🇷 Français` &bull; `🇮🇹 Italiano` &bull; `🇪🇸 Español` &bull; `🇵🇹 Português` &bull; `🇮🇩 Bahasa Indonesia` &bull; `🇷🇺 Русский` &bull; `🇺🇦 Українська` &bull; `🇮🇷 فارسی` &bull; `🇸🇦 العربية` &bull; `🇨🇳 简体中文` &bull; `🇯🇵 日本語` &bull; `🇰🇷 한국어` &bull; `🇵🇱 Polski` &bull; `🇻🇳 Tiếng Việt`
- [x] **Three roles:** admins (everything), **operators** (full torrent control, no settings or system access) and read-only users. Users add torrents directly or **ask the admins for approval**, can be limited to a **daily number of torrents or gigabytes** (for everyone or **per person**), can be given **their own category and folder** and can be limited to **seeing only their own torrents**. Whoever adds a torrent through the bot is told when it finishes (switchable in `/me`), and new users get the bot in their **Telegram app language**.
- [x] **Your time zone** for every schedule and time the bot shows, even when the router's clock runs on UTC.

<a id="webui"></a>
### 🖥️ WebUI — qBot in your browser

| Feature | What it does |
|---|---|
| **Independent of Telegram** | Own accounts with a user name and a password. If Telegram is blocked or down, qBot starts without it and everything keeps working from the browser: torrents, automations, settings, alerts and even a new bot token. |
| **Everything in one place** | All the bot and the Mini App can do, laid out for a big screen: a home page with cards side by side, a sortable torrent table with details in a panel on the right, files, system, terminal and settings. On a phone the menu moves to the bottom. |
| **Quick to use** | **Drag and drop** (.torrent files, uploads into the open folder), **right-click menus**, selection with Ctrl and Shift, and shortcuts: Ctrl+K finds any page, setting or torrent, Space pauses, Delete asks first, `?` lists the rest. |
| **Your look** | Light, dark or as your computer; six accent colours; wide table, compact table or cards; progress bars as a light beam, wave, colour flow or stripes; a details circle that fills with water. Things move only while they work, and you can reduce or switch off the motion. Saved with your account. |
| **Notifications** | A bell with the last 100 alerts, a box on the screen while you use the page, and a desktop notification while you do something else (https only). Each has its own switch. |
| **Accounts & sessions** | The owner adds accounts and chooses what each may open; the server enforces it. A list shows where you are signed in; closing a session asks for the PIN or the password, a new password ends the others, and a sign-in from a new browser is reported. |
| **An app on your phone** | Install the page as an app from the browser. Notifications then arrive even when it is closed: they go through your browser's own push service, which learns only that there is something new, never what (needs an `https` address). Share a link or a magnet from another app to add it. |
| **Extras** | Six things you can switch on one by one, all off at first so that small devices stay light: **my series** with the dates of new episodes, a **film library** of your disks with covers, **opening archives** (zip, tar, gz; rar and 7z with a package from Entware), **making videos playable** with ffmpeg and two displays, [Divoom Times Gate and Times Frame](#times-gate). |
| **Safe sign-in** | A second step after the password: a code of your authenticator app, a fingerprint, a face or a security key, with backup codes. With **one password** on, critical actions ask for your own password instead of the PIN. |
| **Files of a torrent** | Download them over the internet or the home network, play them in the page with their subtitles, open them in VLC, or rename them, from the torrent's own page. |
| **What is happening now?** | A card with the running jobs, the questions that wait for your answer and what comes next. One switch pauses everything automatic for a while. |
| **Memory page** | Shows which program uses the memory. One button moves idle programs to a compressed swap earlier, and it can be undone. |
| **Arrange the home page** | Press *Edit the home page*: the cards wobble, drag them where you want, and a dashed box shows where they will land. Change their width or hide them. |

How to open it: [Optional Features](#optional-features) → **WebUI**.

<a id="android"></a>
### 🤖 Android app — the WebUI in a window of its own

| Feature | What it does |
|---|---|
| **At home and away** | Uses the home address on your home Wi-Fi and the outside address elsewhere, and switches by itself. At home it can find your qBot without an address. |
| **Alerts while it is closed** | Looks every 15 minutes, or tells you at once over a standing connection. No push service in between. Important alerts, torrents and reports are separate channels, so each has its own sound. |
| **Opens links** | Magnet links, `.torrent` files and links shared from other apps go straight to the add page. |
| **Films in VLC** | Opens videos from your disk in VLC or another player on the phone, and saves files to Downloads. |
| **App lock** | Asks for the fingerprint, the face or the screen lock when it is opened. Critical actions can be confirmed with the fingerprint too. |
| **Shortcuts** | Press and hold the icon: add a torrent, files, terminal, computer. |
| **Stays current** | qBot tells you when a new version of the app is out. Android installs it only when it is signed with the same key. |

For Android 8 and newer, in 17 languages, about 130 KB, without ads or foreign code. The file is attached to the [latest release](https://github.com/TheDarkRoot/qBot/releases/latest). How to install it: [Optional Features](#optional-features) → **Android app**.

<a id="mini-app"></a>
### 📱 Mini App (off until you turn it on)

| Feature | What it does |
|---|---|
| **Home page** | Live speeds with a chart (live or 24 hours), torrents, disks, memory and temperature, PCs and terminal. An **alerts card** appears only when something needs you: a faulty torrent, a filling disk, a waiting request, an update. Everyone orders and hides their own cards. |
| **Torrents** | List with filters, search and batch actions; files, trackers, peers and limits of each torrent; adding with file selection; search engines, RSS and categories. |
| **Files** | Copy, move, rename, upload, trash and share links. A **photo gallery** with thumbnails, a **full-screen viewer** (swipe, pinch, double tap), HEIC photos, video and music, and **folder sizes** that show what fills the disk, sorted the way you choose. |
| **System** | S.M.A.R.T. and self-tests, speed test, traffic, services, packages, logs and updates, and a **24-hour chart** of memory and temperature. |
| **Computer & terminal** | Wake, sleep, restart and shut down your PCs, also on a schedule, and the PIN-protected shell with ready commands. |
| **Fingerprint** | Confirm critical actions with your fingerprint or face instead of the PIN or password, and open the terminal with it. The PIN or password stays as a backup, and changing it switches every fingerprint off. |
| **From a notification to the page** | An **Open in the app** button under notifications opens the torrent or page they are about. |
| **Find anything** | One search box for pages, settings and torrents. Full screen and a home screen shortcut are optional (Telegram 8.0+). |
| **Same rules** | The roles, PIN, limits and activity log of the chat apply. Operators and read-only users see only what they may use. All 17 languages, light and dark. |

How to turn it on: [Optional Features](#optional-features) → **Mini App**.

<a id="divoom"></a>
### 🕒 Divoom displays — qBot on your desk (off until you turn them on)

| Feature | What it does |
|---|---|
| **Times Gate** | The five small screens show what you choose, out of 17: the busiest torrent, all that are downloading, the last finished ones, speed, the last event with the speed of 12 hours, new episodes, system, disks, internet, traffic, computers, calendar and time. qBot draws everything itself; no computer has to be on and nothing leaves your home network. |
| **Wolf and time** | The wolf or the time in rings that turn, both at once, or both in turns. With or without seconds, in five digit styles. The display keeps the picture in motion by itself and shows the time of qBot, which you can correct to the second. |
| **One colour** | Eight ready ones or your own, for the screens and for the lights. With [TDRainmeter](https://github.com/TheDarkRoot/TDRainmeter) on your PC they follow the theme of your desktop. |
| **Lights that tell** | Green for a finished download, red for an important alert or when the internet is cut. |
| **Night mode and power** | Darker or off at the hours you choose, switched on and off from the page, and a choice whether the screen may stay on after a power cut. |
| **Times Frame** | Everything on one page of 800×1280. Written after Divoom's own description and **not yet tried on a real device**. |

How to connect them: [Optional Features](#times-gate) → **Divoom Times Gate and Times Frame**.

### 📥 Torrents

| Feature | What it does |
|---|---|
| **Live dashboard** (`/menu`) | qBittorrent connection, speeds with a **24-hour speed chart**, torrent counts, disk space, computers and terminal status, qBot/Entware updates. Below it: My Computer, System, Terminal, Torrents, File Manager, up to six shortcuts you pin yourself, and ⚙️ Settings. |
| **Torrents hub** | Every torrent in your chosen sort order, with filters (all / downloading / seeding / done / paused / error / 👤 **mine**), batch actions, search, categories and RSS. |
| **Add wizard** | Magnet links and `.torrent` files: category, sequential download, start paused, file & folder picker, "video only" / "skip sample & NFO" filters, free-space check, duplicate warning. |
| **Deep management** | Per-torrent seed-target auto-pause, move, rename, category & tags, queue priority, public tracker injection, **automatic re-announce** at an interval you set, live peers with 1-tap IP ban, 📋 one-tap magnet copy, 📦 `.torrent` export. |
| **📤 Send files** | Finished files smaller than 50 MB (subtitles, e-books, small videos) are sent straight to your chat, streamed from disk. |
| **👁 Watchlist** | Up to ten saved searches checked every 1–24 hours. New results arrive with an ➕ **Add** button; an optional minimum number of seeders filters out fakes. |
| **Search** (`/search`) | qBittorrent plugins + APIBay + Torrents-CSV + YTS + Nyaa + Knaben in parallel, plus your own **🔌 Prowlarr / Jackett** (private trackers too, limited to the **categories** you pick), de-duplicated by info hash and sorted by seeders. |
| **📨 Requests** (`/requests`) | When read-only users may not add torrents themselves, their links and files go to the admins with **Approve / Reject** buttons. Once one admin decides, every admin's copy shows the outcome; `/requests` lists what is waiting. The person hears "approved" only once the torrent was really added, can withdraw a request in `/me`, and is told if nobody answered within a week. |
| **👤 My settings** (`/me`) | Everyone sees their role, language, today's additions against their limits, the category an admin assigned to them and their waiting requests, and can switch their finish notices on or off. |
| **Category rules** | Move a torrent to a folder when it completes. When it reaches the seeding target, the bot can offer to delete it (with or without its files). Nothing is deleted without your tap. |
| **Speed** | Global limits, slow mode and a day/night scheduler with **per-weekday modes** (for example the weekend on night limits all day). Changes apply immediately. |

### 🛡️ Protection & automation (all off until you turn them on)

| Feature | What it does |
|---|---|
| **Goals and rules** (`/flows`) | Four ready goals: follow my series, keep the disk from filling up, look after stuck downloads, upkeep at night. And rules of your own: *when* (a torrent finishes, space runs low, a time of day, the internet returns…), *if* (category, name, size, hours…), *then* (move, pause, slow mode, message…). Each has a level: only tell me, ask me, or do it yourself. |
| **Disk Guard** + **forecast** | Pauses downloads on the same disk when free space drops below a threshold and resumes only the torrents it paused, and **offers finished torrents to delete** (those that seeded enough first; nothing is deleted without your tap and the PIN). The forecast learns the fill rate and warns you hours before the disk is full. |
| **Auto Recovery** | Torrents left in "Missing files" / "Error" after a router reboot are resumed, and rechecked only when their files are there. |
| **Crash Recovery & Memory Protection** | Alerts you when qBittorrent stops responding or uses too much RAM / swap. A restart button is offered, and **automatic restart** after 5, 10 or 30 minutes without an answer can be switched on (at most once an hour, and only with a restart command set; Settings → Security & Access → Security & Connection). |
| **Smart rules** | Seed ratio and stalled-torrent rules: notify or pause. |
| **Heartbeat** | Pings healthchecks.io / Uptime Kuma while everything is healthy, so a power cut or a hung router alerts you from outside. |
| **🎬 Media server** | When torrents finish, Jellyfin, Emby or Plex is asked to rescan its libraries (once for torrents finishing close together). |
| **🧰 Router profile** | qBittorrent connection, queue and cache limits sized for the router's RAM (low / medium / high), applied in one tap and undoable. |
| **Weekly encrypted backup** | A full, password-encrypted backup lands in your chat every week, and the last four stay on the device. Only a derived key is kept on the router, never the password itself. |
| **Reports** | Daily/weekly digest, quiet hours (critical alerts still ring), a daily "new qBot version" alert, scheduled `opkg` check, monthly S.M.A.R.T. test, WAN IP watcher. |
| **Network** | WAN traffic meter (`/traffic`) with 32-bit wrap and PPPoE-reset handling and a **plan limit** alert at 80 % and 100 % (calendar month or your plan's **reset day**, optional **slow mode at 100 %**), and an internet outage monitor (`/outages`) with history. |
| **📣 Second channel** | Important alerts (watchdog, RAM, disk, health, traffic limit) are also sent to **ntfy** or **Gotify**, so they reach you when Telegram cannot. |

### 🖥️ System & devices

| Feature | What it does |
|---|---|
| **💻 My Computer** (`/pc`, `/wake`) | Up to six Windows PCs: Wake-on-LAN, plus shutdown / sleep / restart over key-based SSH using four fixed commands. Includes an **advanced scheduler** — wake / shutdown / sleep **one-time** (on a date), **weekly** (chosen weekdays), **monthly** (a day of the month) or the every-day / weekdays / weekends presets, each able to run a set number of times or indefinitely (deleting a schedule asks for the PIN) — and "turned on / off" notifications. |
| **⌨️ Terminal** | A PIN-protected Entware shell in the chat. It closes when idle, limits each command's time, asks before dangerous commands, blocks interactive programs and writes every command to the activity log. |
| **🩺 Disks & S.M.A.R.T.** | Health, temperature, power-on hours and error counters of every disk, short / long / conveyance self-tests with a report at the end, standby, a **history** and an **automatic test** (daily, weekly or monthly). Each disk shows only the actions it really supports; disks without S.M.A.R.T. (most USB sticks) are listed first and marked as such. |
| **⚡ Speed test** | Download, upload and latency against **Cloudflare, Speedtest.net, CacheFly and OVH** (one or all in turn), ratings for browsing, streaming, gaming and video calls, saved records you can download, and an automatic test. |
| **System & Entware** | `/sysinfo` (RAM, swap, zRAM, storage, S.M.A.R.T., temperatures), `/services`, `/opkg` with old → new version report and logs. |
| **📁 File Manager** (Main Menu → 📁) | Browse the filesystem from the chat: open folders, download files to Telegram (files of **50 MB and more** are offered as a download link instead), share a file or a whole folder (as `.zip`) with a **passwordless, time-limited download link** (🔗, LAN/WAN), see its **properties** (size, dates, folder contents, image resolution, full **EXIF** including HEIC), rename, copy, move, create files and folders, and delete to a **trash** you can restore from. Admins only. The Mini App and the WebUI have it with upload too. Paths are confined to the configured roots and symlink escapes are blocked; read-only mode leaves only browse + download. |
| **Backups** | Torrent list export, Safe Full Backup (no secrets) and Encrypted Full Backup (scrypt, HMAC-SHA512). Upload the `.json` file to restore. |

### 🔏 Security & reliability

| Feature | What it does |
|---|---|
| **Setup from Telegram** (`/setup`) | A checklist in the chat and in the Mini App. On Entware the bot installs **qBittorrent**, sets a strong password before its first start, starts it and signs in. Download folder, SSH packages for My Computer and the protection pack take one tap each. A qBittorrent that already has a password is left alone. |
| **Signed updates** (`/update`) | Release tags are Ed25519-signed and verified against the key trusted by the **installed** version. The update runs a pre-flight test and rolls back automatically if the new version fails; downgrades are blocked. The panel shows **what's new** in the next release, and a **beta channel** offers test releases. Missing Entware packages are installed during the update, or with one tap from the start-up notice. |
| **PIN & activity log** | A 6–12 digit PIN guards critical actions. Five wrong entries lock the user out for 15 minutes, doubling each time (kept across restarts), and the other admins are told. After the PIN, the action's result (or its error) takes the prompt's place, so the prompt never stays on the screen. The activity log (`/audit`) records every critical action. Private chats only by default. |
| **Survives power cuts, crashes and hangs** | On Entware a supervisor restarts qBot after a crash, and qBot restarts itself if it ever stops responding; the next start tells you why in **one message** (with the last log lines) or that the router rebooted (told by the kernel's boot id, so a wrong clock cannot fool it). `config.json` and `state.json` are written atomically and keep a `.bak` copy that is used automatically if a power cut damages them. If qBittorrent rejects the password or is down, qBot still starts so you can fix it from Telegram. Buttons pressed and commands sent while it was offline are not replayed. After a reboot, torrents that were already reported are **never reported again**, even while qBittorrent is still loading them; when the router's clock is not set yet, schedules and daily tasks wait for it. An update interrupted by a power cut is undone at the next start, and stopping takes seconds (the Telegram wait is cut short). |
| **Responsive** | Chats are handled in parallel (in order within each chat), so a slow action never blocks the others. Buttons answer at once, and the notifier reads qBittorrent's incremental `sync/maindata`. |
| **Quality gate** | 1,146 automated tests on Python 3.11 / 3.12 / 3.13 / 3.14 / 3.15. A crawler sends every command in all 17 languages, presses more than 4,000 buttons and answers every prompt, checking every message against Telegram's rules. It runs once on a bare bot, once with every background service and optional feature on, and once as an operator. CI also enforces a coverage gate, shellcheck, ruff with a complexity ceiling and mypy, with SHA-pinned actions. |

# Commands

Most features are reachable from the buttons of `/menu`; the commands below are shortcuts. Aliases are shown in brackets.

```
/start        — Bot info, your role and Telegram ID
/me           — My settings: language, today's limits, requests, finish notices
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
/search <q>   — Multi-engine torrent search (6 engines + Prowlarr / Jackett)
/add <link>   — Add a magnet link or .torrent URL (or just paste / send it)
/categories   — Create, edit or delete qBittorrent categories                 [/cats]
/speed        — Global speed limits & slow mode, e.g. /speed dl 2.5
/turtle       — Toggle alternative speed limits (slow mode)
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
/oom          — Memory protection (RAM and swap)
/autotasks    — Daily qBot update alert, scheduled opkg check, monthly S.M.A.R.T. test, WAN IP monitor
/digest       — Daily / weekly summary report                               [/ozet]
/quiet        — Quiet hours (silent routine notifications)
/flows        — Goals and rules that work by themselves                  [/otomasyon /otomasyonlar]
/hold         — Pause everything automatic for a while                     [/durdur]
/backup       — Torrent export, Safe, Encrypted or Weekly backups           [/import]
/export       — Quick JSON export of active torrents
/logs         — qBot & qBittorrent logs
/profiles     — Multi-server qBittorrent profiles                           [/servers]
/pins         — Pin up to 6 shortcuts to the main menu
/settings     — In-bot configuration hub                                    [/ayarlar]
/setup        — Install and connect qBittorrent, step by step                [/kurulum]
/requests     — Torrent requests waiting for approval                       [/istekler]
/lang         — Choose your own language (17 languages)                     [/language]
/webui        — WebUI address and accounts
/audit        — Activity log of critical actions                               [/denetim]
/update       — Check GitHub, update safely or roll back
```
Read-only users get the viewing commands and `/me`. **Operators** additionally get `/search`, `/speed`, `/turtle`, `/pauseall`, `/resumeall` and every torrent control button. Each person's Telegram `/` menu shows only what they can use. ⌨️ **Terminal** is opened from the main menu; inside a session, send `/exit` to close it.

# Requirements

- **Python 3.11+** (tested on 3.11 to 3.15). On Entware the installer installs `python3-light` and the standard-library packages listed in [`deploy/entware-packages.txt`](deploy/entware-packages.txt); the updater adds packages that new versions need.
- **qBittorrent** (v4.x or v5.x) with **WebUI enabled**. From 5.2 on an API key can be entered instead of the password. On Entware the bot can install it for you (`/setup`).
- Optional: a Telegram **bot token** from [@BotFather](https://t.me/BotFather). Without one qBot is used through the WebUI.
- `git` (installed automatically on Entware/OpenWrt) for one-tap `/update`: updates are installed only when their signature can be checked, which needs git; `openssh-client` for My Computer power control; `smartmontools` for S.M.A.R.T. data.

# Installation

> ***Entware (Keenetic) / OpenWrt / Linux — one command, the rest is done in your browser:***
```sh
(command -v curl >/dev/null 2>&1 || (opkg update && opkg install curl ca-bundle)) && SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | sh
```
1. The installer asks nothing. It installs Python, certificates and `git`, checks out the latest release, starts qBot and shows an **address, a QR code and a one-time code** (valid for one hour, in your home network only).
2. Open the address or scan the code, and choose a **user name and a password**. The language and the time zone come from your browser.
3. qBot looks at the device and proposes one plan: install and connect qBittorrent, the download folder on the disk with the most room, the protections (restart after a crash, recovery, Disk Guard, memory alert), a weekly summary, and a swap file on devices with little memory and none yet. Untick what you do not want and press **Set it all up**. You can close the page meanwhile; after a power cut it goes on by itself.
4. If you like, the same page connects your **KeenDNS address** (and checks that it leads to this qBot) and your **Telegram bot**: paste the token from [@BotFather](https://t.me/BotFather), scan, press Start. Moving from an older qBot? Restore its backup there.

A new code: `python3 /opt/share/qbot/setup.py --web`.

> ***From Windows (PowerShell), without opening a separate SSH program:***
```powershell
ssh -t -p 222 root@192.168.1.1 "(command -v curl >/dev/null 2>&1 || (opkg update && opkg install curl ca-bundle)) && SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | sh"
```
Port 222 is Entware's usual SSH port on Keenetic; change it and the address if yours differ.

> ***With questions in the console instead (Telegram first):*** add `QBOT_SETUP=console` before `sh` at the end of the command: `… | QBOT_SETUP=console sh`. It asks for the bot token, shows a `t.me/<your_bot>?start=…` link that makes you the administrator, finds qBittorrent and asks one question about the protections.

**qBittorrent later, from Telegram:** send `/setup`. On devices with Entware the bot shows the free space and memory, lets you choose the download folder and installs qBittorrent. It sets a strong password (or the one you type) before the first start, because qBittorrent's own temporary password is never shown when it runs as a service. Write the password down: it is removed from the message after five minutes. The same page is in the Mini App under Settings → **Setup**.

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
On systemd hosts a ready unit file is included: copy `deploy/qbot.service` to `/etc/systemd/system/`, adjust the paths if you did not install to `/opt/qbot`, then run `sudo systemctl enable --now qbot`. The unit is hardened (`NoNewPrivileges`, private `/tmp`, `UMask=0077`, …); a commented block shows how to run qBot as its own user with a read-only system.

> ***Entware service control (Keenetic routers):***
```sh
/opt/etc/init.d/S99qbot start
/opt/etc/init.d/S99qbot stop
/opt/etc/init.d/S99qbot restart
/opt/etc/init.d/S99qbot status
```
The service log is written to `/tmp/qbot.log` (kept under 512 KB). `S99qbot` supervises the bot: after a crash it is started again (10 s, 20 s, … later) and stops trying only after six quick failures in a row. A clean stop is never restarted.

# First Steps

1. Open the WebUI, or send `/menu` to your bot, and check the dashboard: qBittorrent should show **🟢 Connected**.
2. **Set your time zone:** Settings → Backup & Interface → Time Zone. Many routers run on UTC; the dashboard reminds you while the clock is on UTC and no zone is set.
3. **Set a PIN** (6–12 digits): Settings → Security & Access → Security & Connection → **PIN Protection**. It protects critical actions (updates, backups, services, deletions, credentials, operator changes, My Computer power actions) and the Terminal.
4. Review **Settings → Automations** and turn on what you need; everything new is OFF by default. Recommended: **Heartbeat** and the **Weekly Encrypted Backup** (Settings → Backup & Interface → Backup & Restore).
5. Give family or friends access: Settings → Security & Access → Users. Add their Telegram ID, then use ⬆️ to make them an **operator** if they should control torrents.
6. Optionally pin up to six favorite panels to the main menu: Settings → Backup & Interface → Menu Shortcuts (or `/pins`).

# Updating & Rollback

- **From Telegram:** `/update` (or System → Update) compares your version with the latest GitHub release and updates with one tap. The new version is test-imported first; if it fails to start, qBot **rolls back automatically** and tells you why. A manual **Roll Back to Previous Version** button is available too, and downgrades are blocked. Only one update runs at a time: a second tap (or a second admin) is told that one is already running, and the report still comes after the restart. If the router loses power while files are being switched, the next start returns to the previous version and tells you.
- **Signed releases:** release tags are signed with the maintainer's SSH key and shown as *Verified* on GitHub. Before switching versions, the updater checks the signature against `deploy/allowed_signers` from the version **already installed**. A tampered, unsigned or foreign-signed release is refused, even if the GitHub account were compromised. The Update panel shows whether verification is active and which key is trusted. See [SECURITY.md](SECURITY.md) for the key fingerprint and the recovery-key procedure.
- **From the router shell:** run the installation command again; your settings are kept.
- The dashboard shows whether qBot and Entware are up to date; press **🔄 Refresh** to check immediately.
- **New version alert:** Settings → Automations → Scheduled Tasks (`/autotasks`) → **qBot Update** checks GitHub once a day and sends one notification per new release.
- **What's new:** when an update is available, the Update panel lists the highlights of every release since yours (from the new release's `CHANGELOG.md`) with a link to all changes.
- **New packages:** if a release needs another Entware package, the updater installs it before switching (set `QBOT_SKIP_OPKG=1` to manage packages yourself). If one is still missing at start-up, qBot names it and offers an **📦 Install Now** button (PIN-protected).
- **Beta channel:** in the Update panel, **Channel: Beta** also offers test releases (`vX.Y.Z-beta.N`, signed like every release). Switch back to **Stable** at any time; you then stay on the beta until the next stable release is newer.
- What changed in each version: [CHANGELOG.md](CHANGELOG.md).

# Optional Features

<details>
<summary><b>🖥️ WebUI — qBot in your browser, with or without Telegram</b></summary>

**If the web server is already on** (you use the Mini App or download links): open your address without `/app`, e.g. `https://qbot.yourname.keenetic.pro`. The page asks once for the present **web password** and lets you choose a user name and a password of your own. From then on only that account opens the page.

**If it is off**, make the first account on the device and restart the bot:

```sh
cd /opt/share/qbot && python3 webui.py && /opt/etc/init.d/S99qbot restart
```

- **Address:** the WebUI listens on `127.0.0.1:7268`. On Keenetic, forward a KeenDNS name to **this Keenetic device**, protocol **HTTP**, port **7268**; visitors still get HTTPS. For the home network, set a local address (e.g. `http://192.168.1.1:7268`) under Settings → Web Access.
- **Forgot the password?** The same command `python3 webui.py` sets a new one and closes the open sessions. `python3 webui.py off` switches the WebUI off, `on` switches it back on.
- **Two-step sign-in:** top right → My account → Two-step sign-in. After the password a code of your authenticator app is asked for, or a fingerprint or face on an `https` address. Keep the backup codes; without them `python3 webui.py` on the device also lets you in again.
- **Other people:** Settings → WebUI Accounts. They reach the storage disks or the folders you choose, never the system, qBot's own files or the terminal. These accounts are separate from the Telegram users.
- **PIN:** set one under Settings → Security. Critical actions, the terminal and closing sessions ask for it.
- **One password:** the switch on the same page. While it is on, everybody is asked for their own WebUI password instead of the PIN; in the Android app and the Mini App the fingerprint comes first. In the Telegram chat a **Confirm** button opens the Mini App, so the password is never written there. People without a WebUI account go on with the PIN. Switching it off brings the PIN back.
- **Telegram** cannot see or change the WebUI's accounts. The other way round, Settings → Telegram Connection holds the bot token, the Telegram users and the Mini App switch.
- **Desktop notifications** work only over `https://` and after your browser asked you for permission.

The accounts are in `webui.json` (mode 600, passwords only as salted hashes). It is not part of the backups unless you switch that on (**Settings → Backups → Back up the WebUI accounts too**): then the names, permissions, password hashes and two-step keys are in the encrypted backups, never in those without a password. Restoring them is a choice of its own; they replace the accounts on the device and end every other session.
</details>

<details>
<summary><b>🤖 Android app — install, addresses and notifications</b></summary>

You need a running WebUI with an account of your own (see above).

1. **Download** `qBot-….apk` from the [latest release](https://github.com/TheDarkRoot/qBot/releases/latest) on your phone, and compare its SHA-256 with the one in the release notes.
2. **Install** it. Android asks once whether your browser or file manager may install apps. Google Play Protect may warn of it, because it does not come from the Play Store and Google does not know it yet. Leave Play Protect on.
3. **Connect:** press *Look for it at home* on your home Wi-Fi, or enter the home address (e.g. `http://192.168.1.1:7268`) and the outside one (e.g. `https://qbot.yourname.keenetic.pro`). *Try and save* checks that your qBot answers there. The outside address must be `https://`.
4. **Sign in** with your WebUI user name and password.
5. **Notifications:** top right → My account → App settings. *Look every 15 minutes* uses the least battery; *Tell me at once* keeps a connection and shows a small icon in the status bar. For that one, also choose Battery → Unrestricted on the page the app opens.
6. **App lock** is on the same page. The phone needs a screen lock.

A new version is installed over the old one and keeps your settings. The home address is plain HTTP, so before it is opened the device has to prove with the app's own key that it is your qBot. The source is in [`android/`](android/).
</details>

<details>
<summary><b>📱 Mini App — qBot as an app inside Telegram</b></summary>

Telegram opens Mini Apps only over **HTTPS**, so your device needs an address that starts with `https://`. On Keenetic, KeenDNS gives you one for free.

1. **Address:** in KeenDNS, forward a name (e.g. `qbot.yourname.keenetic.pro`) to **this Keenetic device**, protocol **HTTP**, port **7268**. Visitors still get HTTPS. On other systems use a reverse proxy with a certificate that forwards to `127.0.0.1:7268`.
2. **Bot:** Settings → Security & Access → Security & Connection → **🔗 Download links**. Set a strong web password and the external address (`https://qbot.yourname.keenetic.pro`), turn the server on, then tap **Mini App**.
3. Leave the chat and open it again: the **qBot** button next to the message box opens the app.

**Signing in** needs no password: Telegram signs who you are, qBot checks that signature with its own bot token and then applies your role. Knowing the address alone is not enough to get in.

**Fingerprint:** Settings → Security in the app. It asks for the PIN or password once. **Appearance:** order of the home cards, full screen and the home screen shortcut. If the shortcut opens the chat instead of the app, set the same address (with `/app` at the end) as the bot's Main App in [@BotFather](https://t.me/BotFather).

The page loads nothing from other servers and needs no extra package. HEIC photos are opened by your phone; if its browser cannot, the photo can still be downloaded.
</details>

<details>
<summary><b>💻 My Computer — Wake-on-LAN, remote shutdown / sleep / restart and schedules (Windows 11)</b></summary>

1. `/setup` → **My Computer** installs the SSH client (or on the router: `opkg update && opkg install openssh-client openssh-keygen`)
2. With the PC switched on and connected **by cable**: My Computer → Setup → **Pick from Devices** and choose your PC (MAC and IP are filled in). Reserving a fixed IP for the PC in the router is recommended.
3. **SSH Key & Script**: download the `qbot_windows_setup.ps1` file the bot sends and run it once in **Terminal (Admin)**. The script:
   - installs the OpenSSH Server;
   - adds a firewall rule limited to the local network;
   - authorizes the bot's key **restricted** to qBot's four power commands and to the router's address (`restrict,from=…,command=…`), so even a copied key can do nothing else;
   - turns off Fast Startup and enables Wake-on-Magic-Packet.

   Enter the user name it prints in green under **SSH User**, then run **Connection Test**.
4. In the BIOS/UEFI enable *Power On By PCI-E* / *Resume By PCI-E* / *Wake on LAN* and **disable ErP / EuP / Deep Sleep**. In Device Manager, open the network adapter and enable *Wake on Magic Packet* and *Shutdown Wake-On-LAN*. On Realtek cards, turning off *Energy-Efficient / Green Ethernet* also helps.
5. Test **Shut Down**, wait for the lights to go off, then press **Wake**.
6. **More computers:** ➕ *Add Computer* (up to six in total; all use the same key, so run the script on each). Switch between them with the buttons at the top.
7. **Schedules:** 🗓 *Schedules* → *Add for …*. Pick wake / shut down / sleep, then every day / weekdays / weekends, then a time. Each schedule runs at most once a day, and you get a short report.

Only four fixed commands can ever be sent to a PC (shutdown, restart, sleep, `whoami`); text from Telegram is never passed to the shell. On the PC, `C:\ProgramData\qBot\qbot-power.ps1` refuses anything else.
</details>

<details>
<summary><b>⌨️ Terminal — Entware shell from Telegram</b></summary>

1. Set a PIN first (Settings → Security & Access → Security & Connection → PIN Protection).
2. Main menu → **Terminal** → **Enable** → **Open Terminal** → enter your PIN.
3. Send commands as normal messages (`df -h`, `opkg list-upgradable`, `cd /opt`, …). Bot commands such as `/menu` keep working; send `/exit` or tap **Close** to leave.

The session closes after 5 idle minutes (5/10/15 selectable), each command is limited to 60 s (30–300 s selectable), dangerous commands need an extra confirmation and interactive programs are blocked.
</details>

<details>
<summary><b>📁 File Manager — browse, download and manage files</b></summary>

**In Telegram** (always on, admin-only): **Main Menu → 📁 File Manager**. Open folders, download a file to your chat (smaller than 50 MB; larger ones get a download link), rename, copy or move (mark an item, open the target folder, **Paste here**), and create files and folders. **Delete** moves the item to the trash of the same disk; from 🗑 you can restore it or empty the trash. **Properties** shows size, dates and, for images, the resolution and an **EXIF** button. By default it can reach the whole filesystem (`filemanager.roots = ["/"]`); narrow it to your download folders by listing them there, or set `filemanager.allow_write = false` for browse + download only.

**In the Mini App and the WebUI:** the same actions plus **upload**, a photo gallery and folder sizes. Set `web.allow_write = false` to make them read-only (browse + download) while the chat stays full.

**Download links** (off by default):

1. **Settings → Security & Access → Security & Connection → 🔗 Download links**: set a strong password, then the external address (e.g. `https://qbot.yourname.keenetic.pro`) and/or the local one (e.g. `http://192.168.1.1:7268`), and turn the server on. It starts at once. It listens on `127.0.0.1:7268`; only when a private local address is set does it also listen on that one LAN address (plain HTTP, home network only).
2. In KeenDNS, forward your domain to **this Keenetic device**, protocol **HTTP**, port **7268** — the protocol there is the one the application itself speaks. Visitors still get HTTPS: the router terminates TLS.
3. 🔗 **Share link** in the file manager now gives a link for the Internet and/or the home network. It needs no password and expires after 60 minutes (`web.link_ttl_min`); a folder is downloaded as a `.zip`. Anyone who has the link can use it until it expires.

Every front-end shares one core that confines paths to the roots, blocks symlink escapes, refuses to overwrite and refuses to delete a root.
</details>

<details>
<summary><b>⚡ Speed test — sources, records and automatic tests</b></summary>

System → **Speed test** → *Run test*, then pick a source or **All (in turn)**. The result shows download, upload and latency with a rating for browsing, streaming, gaming and video calls. CacheFly and OVH have no upload endpoint, so their upload is shown as "—" and video calls are not rated.

- **Records:** the last 20 results are kept (you choose how many); each can be downloaded.
- **Auto test:** daily, weekly (Mondays) or monthly (on the 1st) at the hour you set, with the sources you pick. A test uses your internet quota.
</details>

<details>
<summary><b>🩺 Disks and S.M.A.R.T. — health, self-tests and history</b></summary>

Needs `opkg install smartmontools`. System → System & Disks → the 🩺 tab lists disks without S.M.A.R.T. first, then the supported ones. Tap a disk for its values and for the actions it supports: *Short Test*, *Long Test*, *Conveyance* and *Standby*. The report arrives when the test ends.

**Records** keeps past reports; **Auto test** runs a short or long test daily, weekly or monthly. A disk that is asleep is not woken up just to show the page.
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
<summary><b>🪄 Goals and rules — let qBot do the work</b></summary>

Settings → Automations → **Goals and Rules** (`/flows`). Turn on a ready goal or write your own rule in the WebUI or the Mini App.

| Goal | What it does |
|---|---|
| **Follow my series** | Searches for the next episode every few hours, takes the one with the right quality and size and the most seeds, and can offer old episodes for deletion. |
| **Keep the disk from filling up** | When space runs low or the disk would be full within a day: old trash first, then torrents that were shared enough. Categories can be left alone. |
| **Look after stuck downloads** | Asks the trackers again after some hours without data, offers to delete the download after some days. |
| **Upkeep at night** | Updates the Entware packages and clears old trash. |

A rule has three parts: **when** something happens, **if** the conditions hold, **then** up to four steps. *Which torrents fit?* shows the torrents it would be about, and *Trial* only notes what it would do.

How much each may do is yours to choose: **only tell me**, **ask me** (a message with ✅ and ✋, also on the home page) or **do it yourself**. To be safe:

- Deleting files, updating packages and turning a computer off are asked about, with the PIN, until you have approved them three times for that goal or rule.
- The same thing is not done twice a day, and all together at most 40 actions a day. A rule that runs in circles is turned off.
- No rule can run a command of its own. The history says what was done and why. `/hold` pauses everything.
</details>

<a id="times-gate"></a>
<details>
<summary><b>🕹 Divoom Times Gate and Times Frame — qBot on your desk</b></summary>

qBot can show its figures on two displays of [Divoom](https://divoom.com/) in your home network. The device that runs qBot draws the pictures; nothing goes over the internet and no computer has to be on. Each display has its own switch, IP address and Local Token.

1. Settings → **Extras** → **Divoom**: switch your display on and open its settings.
2. In the Divoom app open the display → Settings → **Device Information**. Enter the IP address and the Local Token from there. Give the device a fixed address in your router.
3. Choose a colour.

**Times Gate** has five small screens. At first they show torrents, disks, the wolf, the system, and the last event with the speed of the last 12 hours. Touch a screen on the page to choose something else:

- **Wolf and time:** only the wolf in its turning rings, only the time, both in turns for as long as you choose, or both at once. The time stands in the wolf's place, with or without seconds. The display fetches the moving picture from qBot once and writes the time over it by qBot's clock. For this it must reach the device that runs qBot; if it cannot, qBot sends pictures at rest. There is a calendar too.
- **Downloads:** the busiest torrent, all that are downloading, the last finished ones, the speed, the last event with the speed of 12 hours, and the next episodes of your series.
- **Device:** system, disks, internet, traffic and computers. **Leave alone** means that qBot sends nothing to that screen.

**Clock and last event** is drawn by qBot and sent early enough to stand there when the minute begins. All times come from the device that runs qBot. If they are slow or fast, put them right under **Time correction**; one touch matches them with the clock of the phone or computer in your hand. The lights around the device can take the colour too. They flash green for a finished download, and red for an important alert or when the internet is cut.

**Times Frame** shows everything on one page, which is renewed every half minute. This part follows Divoom's own description and **has not been tried on a real device yet**.

Each display can be switched on and off on its page, and **Night mode** makes it darker or switches it off at the hours you choose. Divoom displays always start when the power comes back. With **Turn on when power returns** off, qBot turns the screen off again as soon as the display is back on the network; until then, usually half a minute, it is lit. After a power cut in the whole house this takes until your router and qBot have started.

With [TDRainmeter](https://github.com/TheDarkRoot/TDRainmeter) on your PC and **Follow TDRainmeter** on, screens and lights change together with the colour of your desktop. Switching the extra off gives the device its own clock face back. Times Gate takes about one picture a second, so a new colour needs some seconds to reach all five screens.

</details>

<details>
<summary><b>🏷 Category rules</b></summary>

Settings → Automations → **Category Rules** → *Add a Rule* and pick a qBittorrent category. Each rule can do two things:

- **Move on completion:** the torrent is moved to the folder you set (as qBittorrent sees it) as soon as its download finishes. The completion message says where it went.
- **Deletion offer after the seeding target:** when the torrent reaches the seeding target (Torrents → Downloads & Speed → General Settings → Seed Target), you get a message with **Delete** and **Keep** buttons. Deleting requires the PIN if one is set.
</details>

<details>
<summary><b>👁 Watchlist — be told about new releases</b></summary>

Settings → Automations → **Watchlist** → *Add a Search*. Send a search term, optionally with a minimum number of seeders after `|` (for example `ubuntu 24.04 | 20`). The first check only notes what already exists; after that every new result is sent to the admins with an ➕ button that opens the normal add dialog. The interval is 1, 3, 6, 12 or 24 hours, and the same engines as `/search` are used.
</details>

<details>
<summary><b>🔌 Prowlarr / Jackett — search your own indexers</b></summary>

`/search` → Search Engines → **🔌 Prowlarr / Jackett** (admins). Pick the server type, send its address as the router reaches it (for example `http://192.168.1.20:9696` for Prowlarr or `http://192.168.1.20:9117` for Jackett) and its API key (Prowlarr: Settings → General → API Key; Jackett: at the top of the dashboard). The key message is deleted, never shown again and masked in logs. Once both are set the engine is switched on; *Test Search* checks it. **🗂 Categories** limits the search to movies, TV, music, books, PC software, consoles or other (all when none is picked); only torrent indexers are asked. Results also feed the watchlist. Results without a magnet link are added through the indexer's download link, which is never displayed because it contains the key. Jackett accepts the key only in the address, so it is masked in every log line.
</details>

<details>
<summary><b>📶 Traffic limit of your internet plan</b></summary>

`/traffic` → **📏 Monthly Limit**: send the limit of your internet plan in GB (download + upload, all WAN traffic), `0` turns it off. Traffic metering must be on. The panel shows how much of the limit is used, and the admins are told once at 80 % and once at 100 % each period.

- **📅 Resets on day …:** if your plan starts again on, say, the 15th, send `15` (1–28; 1 = calendar month). The period is shown in the panel.
- **🐢 Slow Mode at 100%:** qBittorrent's alternative speed limits are switched on when the limit is reached and off again when the next period starts (only if qBot switched them on).
</details>

<details>
<summary><b>📅 Speed profile per weekday</b></summary>

Torrents → Downloads & Speed → Schedule → **📅 Days**. Each weekday cycles through 🔁 *Night window* (the normal day/night switch), ☀️ *Always day* and 🌙 *Always night*. A night window that crosses midnight follows the calendar day: after midnight the next day's setting applies.
</details>

<details>
<summary><b>🧹 Disk Guard cleanup offers</b></summary>

When Disk Guard pauses downloads, it also suggests finished torrents on the same disk whose deletion would free enough space (ratio ≥ 1 or three days of seeding first, oldest first, at most eight). The message lists them with size and ratio; **Delete These … with Files** needs the PIN and is written to the activity log, **Keep Them** dismisses the offer. An offer is valid for 24 hours and at most one is sent every 12 hours. Switch it off with **🧹 Cleanup Suggestion** in the Disk Guard panel.
</details>

<details>
<summary><b>📣 Second notification channel — ntfy or Gotify</b></summary>

Settings → Notifications → **📣 Second Channel**. Pick **ntfy** and send your topic address (for example `https://ntfy.sh/a-long-secret-topic`; on the public server anyone who knows the topic can read it, so make it long and unguessable, or use an access token), or pick **Gotify** and send your server address and an application token. Messages with the address or token are deleted at once and both are masked in logs; only the host name is shown afterwards. By default only important alerts (watchdog, RAM, health, disk, traffic limit at 100 %) are copied; switch to *All alerts* if you like. *Test* sends a test message.
</details>

<details>
<summary><b>🎬 Media server — Jellyfin, Emby or Plex rescan</b></summary>

Settings → Automations → **Media Server**: pick the server type, set its address as the router reaches it (for example `http://192.168.1.20:8096`) and the token (Jellyfin/Emby: Dashboard → API Keys; Plex: your `X-Plex-Token`). The token message is deleted, never shown again and masked in logs. *Rescan Now* tests it.
</details>

<details>
<summary><b>🧰 Router profile — qBittorrent limits for small routers</b></summary>

Torrents → Downloads & Speed → **Router Profile** shows the router's RAM, a recommended profile (⭐) and exactly which qBittorrent settings would change. *Apply* sends only the values that differ; *Undo the Last Change* restores the previous ones.
</details>

<details>
<summary><b>👥 Roles — admins, operators and read-only users</b></summary>

| | Admin | Operator | Read-only user |
|---|:-:|:-:|:-:|
| Dashboard, torrent lists, details, files, trackers, magnet / .torrent export | ✅ | ✅ | ✅ |
| Add torrents (links, files, add wizard) | ✅ | ✅ | ✅ ¹ |
| Send finished files to the chat | ✅ | ✅ | — |
| Pause / resume / delete, priorities, limits, management, batch & global actions, search, speed | ✅ | ✅ | — |
| Settings, automations, system pages, terminal, computers, backups, updates, users | ✅ | — | — |

Admins are listed in `config.json` (`telegram.admin_ids`). Operators and users are managed in Settings → Security & Access → Users.

¹ Unless *Users may add torrents* is switched off in the same panel: their links and files then go to the admins as requests (*Users may request torrents*, on by default; `/requests` lists them). A **daily limit** (3, 5, 10 or 20 torrents, and 5–100 GB) can cap what a user adds; every link counts, and the limit is checked again when the add dialog is confirmed. *Users see only their own torrents* hides everyone else's, the dashboard counts included. *Tell people when their torrents finish* (on by default) notifies whoever added a torrent through the bot; each person can switch it off in `/me`. The 👤 **Mine** filter shows what you added through the bot.

**Per person** (⚙️ next to a person in the Users panel): a **category** — everything they add goes to that qBittorrent category and its folder, and they cannot change it in the add dialog — and their own daily limits in torrents and GB, which replace the global ones.
</details>

# Troubleshooting

<details>
<summary><b>The bot does not answer</b></summary>

- Check the service: `/opt/etc/init.d/S99qbot status` and the log: `tail -n 50 /tmp/qbot.log`.
- `Conflict (409): Another qbot instance is already running` means two copies are polling the same bot token (another router, a PC or an old process). Stop the other one, or reset the token with @BotFather (`/revoke`) and update it in `config.json`.
- Only IDs in `admin_ids`, `operator_ids` or `user_ids` are answered. Everyone else is refused and logged in `logs/audit.log`.
</details>

<details>
<summary><b>"Some Python packages are missing on the router"</b></summary>

Entware ships parts of Python's standard library as separate packages. qBot checks them at start-up and tells the admins which ones are missing; only the features that need them stop working (for example the Nyaa search engine needs `python3-xml`). Install them with `opkg install <names>` or re-run the installer. Updates install new packages automatically.
</details>

<details>
<summary><b>/update says it needs git</b></summary>

Updates are installed only after their signature is checked, which needs a git checkout. Run `opkg update && opkg install git git-http`, then the installation command once more; it converts the folder to git and keeps your settings.
</details>

<details>
<summary><b>qBittorrent: "Forbidden" / 403 or "connection refused"</b></summary>

- **403 Forbidden** right after a wrong password usually means qBittorrent **banned the bot's IP** after too many failed logins. qBot does not prolong the ban: after a rejected password it stops logging in for an hour, after a ban for five minutes, and tells the admins at start-up with a **Try Again** button. Restart qBittorrent (or wait for the ban to expire), fix the password in Settings → Security & Access → Security & Connection → Change Password (checked with a live login), and consider raising *Ban client after consecutive failures* in qBittorrent's WebUI options.
- *Bypass authentication for clients on localhost* in qBittorrent's WebUI options lets qBot in without a password. **Do not use it if the WebUI is reachable from the internet** (for example through KeenDNS): the proxy runs on the router too, so visitors may be let in without a password as well.
- *Connection refused* means the WebUI is off or on another port: check `WebUI\Port` in `qBittorrent.conf` and the URL in the same settings page.
</details>

<details>
<summary><b>"qBot stopped unexpectedly and was started again"</b></summary>

- The supervisor restarted the bot after a crash. The message includes the last log lines; the full traceback is in `logs/crash.log` in the qBot folder, and the service log in `/tmp/qbot.log`.
- "qBot stopped responding and restarted itself": a part of the bot had not moved for several minutes, so it restarted (the supervisor starts it again). What every part was doing is in `logs/crash.log`; please attach it to an issue.
- "No error was recorded" usually means the system stopped qBot when memory ran out: check Memory Protection and consider a lower **Router Profile**.
- After six quick failures in a row the supervisor gives up (`S99qbot status` says so); fix the cause, then `/opt/etc/init.d/S99qbot restart`.
</details>

<details>
<summary><b>Times and schedules are off by a few hours</b></summary>

The router's clock probably runs on UTC. Set your zone in Settings → Backup & Interface → **Time Zone** (or `bot.timezone` in `config.json`, e.g. `Europe/Istanbul` or `+03:00`). Quiet hours, digests, backups, speed and computer schedules follow it. On Windows qBot uses the Windows time zone.
</details>

<details>
<summary><b>"The router's clock is not set yet" after a power cut</b></summary>

Routers without a battery-backed clock start with an old time and get the right one from a time server a little later. Until the clock shows a plausible date, qBot's schedules, daily tasks (backup, digest, opkg check) and the traffic meter wait; protection (Disk Guard, RAM, watchdog) keeps running. If no time server is reachable, they start anyway 15 minutes after the router started. Make sure the router has internet access and a working NTP setting.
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

- `config.json` (bot token, qBittorrent password, PIN hash, backup key, heartbeat URL, media server token, Prowlarr / Jackett API key) and `state.json` are created with `chmod 600` (their temporary files too) and are **never** committed; keep them private.
- Access is limited to the Telegram IDs in `admin_ids` (full access), `operator_ids` (torrent control) and `user_ids` (read-only). Everyone else is refused and logged. Group chats are ignored unless `telegram.allow_groups` is enabled.
- Messages that contain passwords, PINs, backup passwords, the heartbeat URL, the media server token or the indexer API key are deleted right after they are read, also when they arrive after the 3-minute answer limit (the prompt then says the answer was not used). Tokens and passwords are masked in logs and in `logs/crash.log` (mode 600).
- With **One password** on, critical actions ask for the WebUI password of the person's own account instead of the PIN. In Telegram it is entered only in the Mini App, never in the chat; a password written there by mistake is deleted at once. The key behind a fingerprint is kept on the phone, and qBot stores only a digest of it that becomes worthless when the PIN or password changes.
- PINs have 6–12 digits. Five wrong entries lock the user out for 15 minutes, doubling with each further lock-out up to 24 hours; the lock-out survives restarts and the other admins are told.
- The SSH key qBot uses for your PCs is restricted on the PC to four power commands and to the router's address.
- Watchdog / OOM restart commands are allow-listed; custom commands are possible only by editing `config.json` on the device.
- The Mini App is off by default. Each sign-in is checked against the signature Telegram makes with your bot token and is valid for one hour; sessions live in memory only, critical actions need the PIN or the password (or a fingerprint bound to it), and a strict content policy keeps foreign code out of the page.
- The web server is off until you set `web.enabled` **and** a `web.password`, or make a WebUI account. It binds to `127.0.0.1` (KeenDNS proxies the public domain to it) and, only if you set a private local address, to that one LAN address as well.
- The WebUI keeps passwords only as salted hashes. Its session cookies are HttpOnly and SameSite=Strict, requests from other sites are refused, eight wrong sign-ins lock an address for ten minutes (a browser that signed in before is counted apart, so strangers cannot lock you out), sessions end after two hours without use or 30 days with "Remember me", and the server checks each account's rights on every request. Use a long, unique password and open it through its `https://` address.
- Safe Full Backups contain no secrets. Encrypted backups use format v2:
  - **scrypt** (N=2¹⁷, r=8, p=1 — 128 MiB — sized down to the free RAM along the OWASP parameter sets) or PBKDF2-HMAC-SHA512 (600,000 iterations);
  - a random 32-byte salt and nonce, an HMAC-SHA512 counter-mode stream and encrypt-then-MAC over every header field.

  Older v1 backups still open.
- Updates are verified with an Ed25519 signature check of the release tag (pure Python, RFC 8032) against the keys trusted by the installed version. The bot has no update path without this check; only a file you create on the device yourself can override it in an emergency. Downgrade protection and automatic rollback apply on top.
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
GitHub Actions runs the tests on Python 3.11 / 3.12 / 3.13 / 3.14 / 3.15 for every push, pull request and tag. The same run produces a coverage report and runs **ruff** (bug, security and complexity rules) and **mypy** (type checking). A release is published only when all of them pass. [CONTRIBUTING.md](CONTRIBUTING.md) describes the project layout, the design rules and how to run the checks locally.

```
main.py            entry point          setup.py      autonomous setup wizard     install.sh   one-command installer
handlers/          router (router.py), routing table (routing.py), command registry (commands.py),
                   core screens (router_parts/) and one module per feature panel (features/)
core/              config & settings store, security, backup crypto, automations, notifier, dispatcher, heartbeat, i18n …;
                   the Divoom displays are in core/divoom/
monitor/           system info, disks & S.M.A.R.T., speed test, network, Entware operations, backups, health watcher
api/, telegram/    stdlib HTTP clients for qBittorrent WebUI API v2 and the Telegram Bot API
webapp/            the Mini App page (scripts, styles, icons, 17 languages); its API is in handlers/miniapp/
webui/             the WebUI page, built on the same scripts; its API is in handlers/webui/, webui.py is its console command
android/           the Android app (plain Java, no libraries); build.sh makes the APK
locales/           17 language files      deploy/   S99qbot, systemd unit, safe updater      tests/   automated tests
```

# License

Released under the [MIT License](LICENSE) © 2026 TheDarkRoot.

# Screenshots

### 🖥️ WebUI

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2001.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2001.png" alt="WebUI: home page with live speeds, torrents, disks and system" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2002.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2002.png" alt="WebUI: torrent table with the details at its side" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2003.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2003.png" alt="WebUI: file manager with a photo gallery" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2004.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2004.png" alt="WebUI: goals and rules" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2005.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2005.png" alt="WebUI: speed test, terminal, disk health and light theme" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2006.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20En%2006.png" alt="WebUI: the five screens of a Divoom Times Gate and their settings" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20Mobile%20En%2001.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20WebUI%20Mobile%20En%2001.png" alt="WebUI on a phone: home page, gallery, Times Gate, goals and rules" width="100%"></a></p>

### 🤖 Android app

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Android%20En%2001.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Android%20En%2001.png" alt="Android app: home page, torrents, torrent details and system" width="100%"></a></p>

### 📱 Mini App

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2001.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2001.png" alt="Mini App: home page, torrents and torrent details" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2002.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2002.png" alt="Mini App: disks, photo gallery, viewer and folder sizes" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2003.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2003.png" alt="Mini App: system, disk health, speed test and traffic" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2004.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20MiniApp%20En%2004.png" alt="Mini App: computer, terminal, security and settings" width="100%"></a></p>

### 💬 Chat

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Bot%20En%2001.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Bot%20En%2001.png" alt="qBot: your torrents, your router and your PCs in one Telegram chat" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Bot%20En%2002.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Bot%20En%2002.png" alt="qBot features: torrents and protection" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Bot%20En%2003.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Bot%20En%2003.png" alt="qBot features: system, files and security" width="100%"></a></p>
