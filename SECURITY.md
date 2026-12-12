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
git tag -v v2.28.0     # Good "git" signature for … with ED25519 key SHA256:L8+Z+pQ6hG5c6rY4693fS/x2u82YSJo2JnmovC2KLoQ
awk '!/^#/ && NF {print $3" "$4}' deploy/allowed_signers | ssh-keygen -lf -     # fingerprints of the trusted keys
```

The **Update** panel in the bot also shows whether verification is active and which key is trusted.

### Recovery key (maintainers)

To keep updates possible if the primary key is ever lost, a second **offline recovery key** can be trusted next to it:

1. On an offline machine: `ssh-keygen -t ed25519 -C "qBot recovery" -f qbot_recovery`. Store `qbot_recovery` (the private key) offline, for example on two USB sticks in separate places, and never upload it.
2. Add its public key to `deploy/allowed_signers` (`<email> namespaces="git" ssh-ed25519 AAAA…`) and publish a release **signed with the primary key**. From then on, installed copies trust both keys.
3. If the primary key is lost, sign the next release with the recovery key. In that release, add a new primary key and remove the lost one.

Every rotation must be signed by a key the installed version already trusts; `tests/test_release_verify.py` and `tests/test_updater.py` cover this.

### Emergency override (device owner only)

`touch /opt/share/qbot/.allow_unsigned_update` on the router turns a signature failure into a warning for updates. Use it only if you understand why verification failed, and delete the file afterwards. It cannot be set from Telegram.

## Data protection in the bot

- `config.json` and `state.json` are written atomically with `chmod 600`. Messages containing passwords, PINs, backup passwords or the heartbeat URL are deleted after reading, and secrets are masked in logs.
- Access is limited to the IDs listed as admins, operators or read-only users. Private chats only by default, an optional **PIN** (PBKDF2) for critical actions with lockout, and an audit log of critical actions.
- Watchdog / OOM restart commands are allow-listed. My Computer sends only four fixed commands over key-based SSH, and the terminal is off by default and PIN-protected per session.
- **Encrypted backups (format v2):**
  - key derivation with **scrypt** N=2¹⁷, r=8, p=1 (128 MiB). On devices with less free memory it uses the equivalent OWASP sets (2¹⁶/p2, 2¹⁵/p3, 2¹⁴/p5, 2¹³/p10); without scrypt support it falls back to **PBKDF2-HMAC-SHA512** with 600,000 iterations;
  - a 64-byte master key and a random 32-byte salt, with separate encryption and MAC keys (HMAC-SHA512 with distinct labels);
  - an HMAC-SHA512 counter-mode keystream with a random 32-byte nonce;
  - encrypt-then-MAC (HMAC-SHA512) over every length-prefixed header field and the ciphertext, checked in constant time before decryption;
  - passwords are Unicode-normalized (NFC), and parameters are bounded when decrypting.

  The weekly automatic backup keeps only the derived master key on the router, never the password.
- The project has **no third-party runtime dependencies**. CI actions are pinned by commit SHA and kept current by Dependabot.
