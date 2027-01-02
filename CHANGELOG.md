# Changelog

All notable changes to qBot are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## [2.49.0] — 2027-01-02

### Added
- **Divoom Times Gate** (Settings → Extras, off at first): qBot's figures on the five small screens. There are 17 things to choose from for each screen, among them torrents, disks, system, traffic, the internet, the next episodes, a calendar, and the wolf and the time in turning rings. qBot draws the pictures itself and sends them only when something changed.
- **The wolf and the time:** the wolf, the time, both at once or both in turns, with or without seconds and in five digit styles. The display fetches the moving picture from qBot once, so the loading sign that came with every part of it is gone, and keeps it in motion by itself. The time is qBot's: it puts the display right, and a display that does not keep it asks qBot every second. A correction to the second is on the page, and one touch matches it with the clock of the device in your hand.
- **One colour for screens and lights:** eight ready ones or your own. With [TDRainmeter](https://github.com/TheDarkRoot/TDRainmeter) they take the colour of its theme as soon as it changes. Choosing a colour by hand switches this off.
- **Signals with the lights** of the Times Gate: green for a finished download, red for an important alert or when the internet is cut.
- **Divoom Times Frame** (Settings → Extras, off at first): all of it on one page of 800×1280, renewed every half minute. It follows Divoom's own description of the device and has not been tried on a real one yet.
- **Night mode** for both displays: darker, or off, at the hours you choose.
- **Screen on and off** for each display, and whether it may stay on when the power comes back.
- Each display has its own address and Local Token. The address must be one of the home network, and the token is kept like a password.
- **Speed history in steps of ten minutes** for the last 12 hours.

### Changed
- The page of the WebUI and the Mini App is 13 KB smaller: lines that only hold a comment are not sent any more.

## [2.48.0] — 2026-12-29

### Added
- **One password** (Settings → Security, off at first): critical actions and the terminal ask for the WebUI password of the person's own account instead of the PIN. The Android app and the Mini App ask for the fingerprint first. In the Telegram chat a Confirm button opens the Mini App; a password is never written in the chat. People without a WebUI account go on with the PIN.
- The terminal can be opened with the fingerprint.
- **The Android app tells you when there is a new version of it.** qBot looks among its releases once a day, together with its own update check. A phone with an older version gets a notification, and the app shows where to download the new one. Android installs it only when it is signed with the same key.
- **WebUI accounts in encrypted backups** (Settings → Backups, off at first). They are never in a backup without a password, and restoring them is a separate choice.
- **An Android app** (`android/`): the whole WebUI in a window of its own. It uses the home address on the home Wi-Fi and the outside address elsewhere, tells of alerts while it is closed without any push service, opens magnet links and .torrent files, takes shared links, downloads to the phone, opens videos in VLC and can be locked with the fingerprint or the screen lock.
- **qBittorrent 5.2 and newer:** the sign-in works again (it answers in another way since 5.2), and an API key can be entered instead of the password.
- Buttons in the chat that delete are red, those that confirm are green.
- **Goals and rules** (`/flows`, Settings → Automations → Goals and Rules): four ready goals (follow my series, keep the disk from filling up, look after stuck downloads, upkeep at night) and rules of one's own from when, if and then. Each only tells, asks or acts; whatever deletes, updates or turns something off is asked about until it was approved three times. With a trial mode, a daily limit, a history that says why, and questions with buttons in the chat and on the home page.
- **Installation in the browser.** One command shows an address, a QR code and a one-time code for the home network. After choosing a user name and a password, qBot looks at the device and proposes one plan (qBittorrent, download folder, protections, weekly summary, a swap file on small devices); "Set it all up" carries it out, shows the progress and goes on after a power cut. A KeenDNS address is tested before it is saved, a Telegram bot is connected by scanning, a backup of an older qBot can be restored.
- **Telegram is optional.** qBot starts and works without a bot token when the WebUI has an account.
- **WebUI:** qBot in the browser, for the big screen and the phone, in all 17 languages. It can do everything the chat and the Mini App can, including the bot's own settings, and has its own accounts with user name and password. If the web server is already on, open your address and choose an account with the present web password; otherwise run `python3 webui.py` on the device.
- **qBot runs without Telegram.** When Telegram cannot be reached at the start, everything else starts after a short wait and the connection is made as soon as it is possible. The WebUI can change the bot token.
- Sortable torrent table with details at the side, right-click menus, multiple selection, drag and drop, keyboard shortcuts, search from anywhere (Ctrl+K).
- Appearance per account: theme, accent colour, list layout, animated progress bars and circles, amount of motion.
- Alerts are kept in the WebUI: a bell with history, a box on the screen, desktop notifications and an optional sound.
- WebUI accounts with sections of their own, a list of open sessions, and an alert when somebody signs in from a new browser.
- Speed test with a needle that shows the download and the upload while they are measured, in the WebUI and the Mini App. An upload that could not be measured says so instead of showing 0.
- Terminal: coloured output, search in the output, text size, favourites, a suggestion from the history (right arrow accepts it), Ctrl+C, Ctrl+L and Ctrl+U. On wide screens ready commands, favourites and history stand at the side.
- Files: hidden items can be left out of the list. Traffic: the amounts of a day appear when pointing at its bar.
- **Memory page** (System → Who is using the memory?): what every program uses in memory and swap, and one button that moves idle programs to a compressed swap earlier, or spares a disk swap. It fits the device it finds, and can be undone.
- WebUI: right-click menus on every button, with the latest facts and quick actions (press and hold on a phone).
- WebUI: a page with all notifications, by day and kind; they can be cleared for one's own account and brought back.
- WebUI: a sign-in page made for phones, also when the browser asks for the desktop site; an animated logo.
- **Two-step sign-in for the WebUI:** a code from any authenticator app after the password, backup codes, and a fingerprint, face or security key instead of the code.
- **One switch for everything automatic** (`/hold`, and Settings → Automations → Pause all): for an hour, 8 or 24 hours, or until you resume. Alerts, backups and Disk Guard go on.
- **"What is happening now?" card** on the home page: running copies, searches, tests and updates with their progress, and what comes next by schedule.
- A message when a search, a file copy or a speed test has ended and the page is no longer open.
- `/webui` shows the WebUI's addresses and accounts, and notifications have a button that opens the right page of the WebUI.
- Mini App: all notifications in one place, and press-and-hold menus on torrents, pages and buttons.
- The cards of the home page are put in order by dragging.
- `webui.py`, a console command for the first account, a forgotten password and switching the WebUI off or on.
- **The WebUI as an app.** It can be installed on a phone or computer, and notifications arrive while it is closed (Web Push, https only). The push service gets an empty message; the device itself fetches the text from qBot. Links and magnets can be shared to it from other apps.
- **Extras** (Settings → Extras), all off at first: my series with the dates of new episodes (TVmaze), a film library of the disks with covers (Wikipedia, TVmaze), opening archives (also as a step of a rule), and making videos playable with ffmpeg. Their code is loaded only while they are on.
- **Arrange the home page in place:** the cards wobble and are dragged with the mouse or a finger, a dashed box of the right size shows where they land, the page scrolls at its edges. Cards can be hidden and, on wide screens, made wider or narrower; the others in the row take the space that is left, so no row has gaps.
- A torrent's Files tab: download over the internet or the home network, open in VLC, play here, rename a file. Also new for a torrent: removing a tracker, a sharing limit of its own, and downloading in order after it was added.
- **Open in VLC** for videos and music, on phones and computers. Subtitles lying beside a video are shown in the player.
- The speed chart of the home page also shows the last 30 days.
- "Yes to all" for the open questions of the automations; whatever deletes files is still answered one by one.
- The last four weekly backups stay on the device, and can be downloaded, restored or deleted there.

### Removed
- The old web file page (`/`, `/login`, `/api/...`). The WebUI's Files page takes its place at the same address. Download links and the Mini App stay as they are.

### Changed
- The settings `web.session_ttl_min` and `web.max_login_attempts` have no use any more and are ignored.
- Logs show who did something by name instead of by number, and join similar lines.
- A torrent search goes on in the bot when the connection breaks, and shows how many sources have answered.
- Requests cut off or refused by a proxy in between (KeenDNS) are sent again; the bot carries out each only once. The pages say what really went wrong, and "This Device" lists the last interruptions.
- The home page asks for news and running jobs together with the speeds, which makes fewer requests.
- The pages are kept compressed and sent only when they have changed. All HTTPS requests share one set of certificates; with little free memory, search engines are asked two at a time.
- The console installer asks its questions only with `QBOT_SETUP=console` or when `QBOT_TOKEN` is given.
- The external IP address is hidden until it is asked for.
- One name for one thing in the chat, the Mini App and the WebUI: Slow Mode (was Turtle), Memory Protection (OOM Guardian), Activity Log (Audit Log), Scheduled Tasks (Auto Tasks), Temperature & Disk (Health Thresholds).
- The activity log names the part and the person instead of codes and numbers.
- Emptying the trash and deleting from it need the PIN.
- WebUI: rows outside the visible part of the list stand still, which saves the processor with many torrents.
- **The WebUI on a phone looks like the Mini App:** the same bottom menu, headers and lists, with everything the desktop can do. The order of the menu is the same everywhere.
- Torrents that finish shortly after one another come in one notification.
- The dial of the speed test starts at zero and shows the result until the page is left.
- Decorations rest when nobody touches the page, which saves the battery.

### Fixed
- With qBittorrent 5.2 and newer every password was called wrong, and a torrent's sharing limit could not be saved.
- Opening a rar or 7z archive could stop half-way when the program had much to say.
- My series: without a connection the page kept asking.
- Texts that did not fit on a phone in Russian, Ukrainian, Spanish, Portuguese, Indonesian, German and Polish; "Always day" and "Always night" in the week's speed profile.
- Mini App: "Clear" under notifications did nothing, and people who only open the app were shown by number instead of name.
- A weekly backup that could not be sent was called sent.
- Terminal: the ready command for processes was refused as interactive.
- WebUI: behind KeenDNS the sign-in alert named the device itself as the address.
- WebUI on the phone: long torrent names pushed the cards out of the screen.
- WebUI: some texts had too little contrast in the light theme, and the bell did not say its number to screen readers.
- Weekday buttons showed the same short name for two days in some languages.
- The chat offered to stop qBot itself, after which it could not be started from the chat.

### Security
- The Android app opens the plain-http address at home only after the device there has proved with the app's own key that it is this qBot. Signing out ends that key.
- **Operators** can move a torrent only to the storage disks, the download folder and the folders of the categories, not into the system.
- **WebUI accounts other than the owner's** reach only the storage disks, or the folders the owner chooses for them. The system, `/opt`, qBot's own files, the terminal, backups, users, servers and packages are the owner's alone.
- qBot's own files (`config.json`, `webui.json`) need the PIN, also in the chat and the Mini App.

## [2.47.1] — 2026-12-25

### Removed
- **Disk Cleanup** (`/cleanup`, its shortcut and its button under notifications), the chat screen that listed files not belonging to any torrent. The File Manager deletes to a trash instead. Disk Guard's cleanup offers stay.

### Changed
- CI uses `actions/checkout` 7.0.1 and `actions/setup-python` 7.1.0.

## [2.47.0] — 2026-12-25

### Added
- **Setup from Telegram** (`/setup`, and Settings → Setup in the Mini App). On Entware the bot installs qBittorrent, sets its password before the first start, starts it and connects. The download folder, the SSH packages for My Computer and the protection pack take one tap each.
- The console installer no longer asks for a qBittorrent address when qBittorrent is not installed; the first message in Telegram has a Setup button instead.

### Changed
- About 190 chat texts that were still English are translated in 15 languages. A test keeps new texts from being left in English.
- The console installer also finds the settings file of Entware's own qBittorrent package.

### Fixed
- Mini App: after entering the PIN from an open form, the action was sometimes not carried out.

## [2.46.0] — 2026-12-25

### Added
- **Mini App:** qBot as an app inside Telegram, in all 17 languages. Torrents, files, system, computers, terminal and every setting, served by your own device. Off until you turn it on (Settings → Security & Access → Security & Connection → Download links → Mini App); it needs an https address such as KeenDNS.
- Home page with live speeds, disks, memory and temperature, an alerts card, and cards you order and hide yourself.
- Photo gallery with thumbnails, full-screen viewer, HEIC photos, video and music, and folder sizes.
- Fingerprint or face instead of the PIN, search across pages, settings and torrents, full screen and a home screen shortcut.
- Memory and temperature of the last 24 hours.
- "Open in the app" button under notifications in private chats.

### Security
- The web server's sign-in form accepts at most 64 KB. Before, a very large request could fill the memory of the device without knowing the password. If your web server is on, please update.
- Silent connections to the web server are closed after two minutes, and an upload that breaks off leaves no half file behind.

## [2.45.0] — 2026-12-23

First release of this repository. What qBot can do is described in the [README](README.md).

### Added
- Speed test with four sources (Cloudflare, Speedtest.net, CacheFly, OVH), use ratings, records and an automatic test.
- Disks & S.M.A.R.T.: self-tests with reports, history, automatic tests, and only the actions a disk really supports.
- File Manager: copy, move, trash with restore, properties, EXIF (also HEIC), and time-limited download links for files and folders.
- Download links over the internet (KeenDNS) or the home network; the web server is set up from Telegram and starts at once.

### Changed
- Shorter main menu: My Computer · System / Terminal · Torrents / File Manager / Refresh · Settings.
- qBot works with qBittorrent only; settings left over from the former Transmission support are removed from `config.json`.

### Removed
- Active Tasks screen and compact mode. The features it listed keep their own panels in Settings and System.

### Fixed
- One unreadable disk no longer takes the whole storage screen down.
- Back buttons return to the screen you came from.
