# Security Policy

## Supported versions

Only the **latest release** receives fixes. `/update` installs it safely (signature check, pre-flight test, automatic rollback), so please update before reporting.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Report them privately:

- GitHub: **Security → Report a vulnerability** on [TheDarkRoot/qBot](https://github.com/TheDarkRoot/qBot/security/advisories/new), or
- Telegram: [@TheDarkRoot](https://t.me/TheDarkRoot).

Include the qBot version, your platform (Entware / OpenWrt / Linux / Windows) and steps to reproduce. Remove tokens, passwords and personal IDs from logs before sending them. You will get an answer as soon as possible; fixes are released as a signed version and credited in the [changelog](CHANGELOG.md) unless you prefer otherwise.

## Release signing

Every release tag is signed with an SSH Ed25519 key. The updater (`deploy/qbot_update.sh` + `core/release_verify.py`, pure Python, RFC 8032) refuses a release unless its tag is signed by a key listed in `deploy/allowed_signers` **of the version already installed**. A compromised GitHub account or a tampered download therefore cannot push code to your router.

| | |
|---|---|
| Key type | `ssh-ed25519` |
| Fingerprint | `SHA256:L8+Z+pQ6hG5c6rY4693fS/x2u82YSJo2JnmovC2KLoQ` |
| Namespace | `git` |

Verify a release yourself:

```sh
git clone https://github.com/TheDarkRoot/qBot.git && cd qBot
git config gpg.ssh.allowedSignersFile deploy/allowed_signers
git tag -v v2.47.0     # Good "git" signature for … with ED25519 key SHA256:L8+Z+pQ6hG5c6rY4693fS/x2u82YSJo2JnmovC2KLoQ
awk '!/^#/ && NF {print $3" "$4}' deploy/allowed_signers | ssh-keygen -lf -     # fingerprints of the trusted keys
```

The **Update** panel in the bot also shows whether verification is active and which key is trusted. There is no update path without this check: an installation without git is asked to install git (and re-run the installer) instead of downloading an unverified archive.

### Recovery key (maintainers)

To keep updates possible if the primary key is ever lost, a second **offline recovery key** can be trusted next to it:

1. On an offline machine: `ssh-keygen -t ed25519 -C "qBot recovery" -f qbot_recovery`. Store `qbot_recovery` (the private key) offline, for example on two USB sticks in separate places, and never upload it.
2. Add its public key to `deploy/allowed_signers` (`<email> namespaces="git" ssh-ed25519 AAAA…`) and publish a release **signed with the primary key**. From then on, installed copies trust both keys.
3. If the primary key is lost, sign the next release with the recovery key. In that release, add a new primary key and remove the lost one.

Every rotation must be signed by a key the installed version already trusts; `tests/test_release_verify.py` and `tests/test_updater.py` cover this.

### Emergency override (device owner only)

`touch /opt/share/qbot/.allow_unsigned_update` on the router turns a signature failure into a warning for updates. Use it only if you understand why verification failed, and delete the file afterwards. It cannot be set from Telegram.

## Data protection in the bot

- `config.json` and `state.json` are written atomically with `chmod 600`: the temporary file is created with mode 600 too, so the data is never readable by others, not even for a moment. A `.bak` copy of the last good version is used if a power cut damages a file. Messages containing passwords, PINs, backup passwords, the heartbeat URL, the media server token, the Prowlarr / Jackett API key or the ntfy / Gotify address and token are deleted after reading, and secrets are masked in logs and in `logs/crash.log` (written with mode 600).
- Access is limited to the IDs listed as admins, operators or read-only users. Private chats only by default, and an audit log of critical actions.
- **PIN** (PBKDF2-HMAC-SHA256, 6–12 digits for new PINs) for critical actions. Five wrong entries lock the user out for 15 minutes, doubling with every further lock-out up to 24 hours; the lock-out is kept in `state.json`, so restarting the bot does not reset it, and the other admins are notified. Power schedules that shut down or suspend a PC also need the PIN.
- Watchdog / OOM restart commands are allow-listed. The terminal is off by default and PIN-protected per session.
- **My Computer:** qBot sends only four fixed commands over key-based SSH. On the PC the key is installed with `restrict`, `from="<router address>"` and a forced command (`C:\ProgramData\qBot\qbot-power.ps1`, writable only by administrators and SYSTEM) that runs nothing but shutdown, restart, sleep and `whoami`. A copy of the private key taken from the router can therefore neither open a shell nor be used from another machine.
- After a wrong password qBot stops logging in to qBittorrent for an hour (five minutes after an IP ban), so it never keeps a ban going.
- Button presses and commands that arrived while qBot was offline are not run on start-up (they could repeat an old deletion).
- **Requests and visibility:** when read-only users may not add torrents, their links and files reach the admins as requests and are added only after an admin approves them (at most five open requests per user, closed after a week). A person can withdraw only their own requests. With *Users see only their own torrents* on, other torrents are hidden from them in lists, searches, direct links by hash and the dashboard counts. The daily limits (torrents and GB, global or per person) apply to everyone but admins; every link counts and the limit is checked again when the add is confirmed. A category an admin assigns to a person cannot be changed by that person.
- **Disk Guard cleanup offers** delete torrents with their files only after a tap that needs the PIN; each offer is single-use, expires after 24 hours and is written to the audit log.
- **Indexer links:** search results from Prowlarr / Jackett without a magnet link are added through the indexer's download link, which contains the API key; it is never shown in the chat. Jackett accepts its key only as a URL parameter, so the key is part of the request address; it is masked in every log line and in `logs/crash.log`, and Prowlarr gets it in the `X-Api-Key` header.
- **Second notification channel (ntfy / Gotify):** only the alert text is sent, as plain text, from a background thread. On the public ntfy server anyone who knows the topic can read it, so the panel asks for a long, unguessable topic (or an access token). The address and token are excluded from safe backups.
- **Setup from Telegram (`/setup`):** only admins, and with the PIN when one is set. It installs `qbittorrent`, `openssh-client` and `openssh-keygen` and nothing else. The new qBittorrent password is written as a salted hash (PBKDF2, the form qBittorrent uses) before its first start, shown once to the admin who started it, removed from the message after five minutes and masked in the logs. A qBittorrent that already has a password is never changed.
- **Installing packages from Telegram:** the *Install Now* button of the missing-package notice needs the PIN, is written to the audit log and runs only `opkg install` (and `opkg update` once if that fails) with package names checked against a strict pattern and passed as separate arguments, never through a shell.
- **Updates are one at a time and survive power cuts:** the updater's lock holds its PID (a lock left by a killed updater is taken over, a running one is never disturbed), and `.update_journal` lets `S99qbot` return to the previous, already verified commit when the router lost power while files were being switched. Nothing unverified is ever checked out by that recovery: it only goes back to the commit that ran before.
- **Automatic qBittorrent restart** (off by default) runs only the configured restart command, which passes the same allow-list as the watchdog button, at most once an hour; every automatic restart is reported to the admins.
- **Self-restart when stuck:** the stack dump written to `logs/crash.log` contains code locations only (no variables, so no tokens or passwords); the file is created with mode 600.
- **Beta channel:** test releases (`vX.Y.Z-beta.N`) are signed and verified exactly like stable ones; they are offered only to users who choose the beta channel.
- **Encrypted backups (format v2):**
  - key derivation with **scrypt** N=2¹⁷, r=8, p=1 (128 MiB). On devices with less free memory it uses the equivalent OWASP sets (2¹⁶/p2, 2¹⁵/p3, 2¹⁴/p5, 2¹³/p10); without scrypt support it falls back to **PBKDF2-HMAC-SHA512** with 600,000 iterations;
  - a 64-byte master key and a random 32-byte salt, with separate encryption and MAC keys (HMAC-SHA512 with distinct labels);
  - an HMAC-SHA512 counter-mode keystream with a random 32-byte nonce;
  - encrypt-then-MAC (HMAC-SHA512) over every length-prefixed header field and the ciphertext, checked in constant time before decryption;
  - passwords are Unicode-normalized (NFC), and parameters are bounded when decrypting.

  The weekly automatic backup keeps only the derived master key on the router, never the password.
- The project has **no third-party runtime dependencies**. CI actions are pinned by commit SHA and kept current by Dependabot.
