# MeowStable — security model and honest limits

This document describes what MeowStable does and does **not**
protect against. It is written for the operator (the person running
the proxy) and for anyone reviewing the kit before trusting it.

## What this kit is

A single-host MTProto proxy kit: the official Telemt binary
(pinned version + pinned sha256, verified at download) behind a
small stdlib-only Python panel. No third-party Python packages, no
build step, no telemetry, no analytics, no phone-home — the only
outbound calls are the ones documented in `docs/SETUP.md` (Telemt
release download, the optional version check, the watchdog's
optional Telegram alerts and gist updates, and whatever Telegram
itself does with proxy traffic).

## Threat model

**In scope — what the design defends:**

- *Network observers on the user's path* see FakeTLS traffic shaped
  like HTTPS to a real, popular domain (the SNI you choose). That is
  Telemt's job and it is the state of the art for MTProto proxies.
- *Casual link sharing:* links are bearer secrets, so the kit gives
  every panel-managed user their own secret, quota, expiry and
  per-user page. A leaked user link can be rotated/killed without
  touching anyone else. A leaked *page* link reveals only that
  user's own links and remaining quota — and can be re-minted.
- *Panel takeover:* the panel requires a password (constant-time
  compare, per-IP rate limit on failures, HttpOnly + SameSite=Strict
  session cookie, `Secure` when behind an HTTPS edge). Optional
  TOTP 2FA (RFC 6238, replay-protected, one-time recovery codes)
  adds a second factor. The engine's Control API is bound to
  loopback and the panel reaches it only from inside the host.
- *Host death:* the encrypted backup (settings + users + core
  secret) is enough to rebuild an equivalent service; the landing
  page indirection means users keep the same bookmark.

**Out of scope — what it does NOT defend:**

- *A compromised host or host account.* Whoever controls the
  Railway account (or the machine) controls the proxy and can read
  every secret on the data volume. Use a strong host password and
  2FA on the host account; there is no way around this.
- *A determined censor with active probing budgets.* FakeTLS raises
  the bar; it does not make a proxy undetectable in principle. SNI
  rotation and the WEB lane are mitigations, not guarantees.
- *Telegram-level metadata.* MTProto proxies do not hide from
  Telegram itself that a user connected, and Telegram voice/video
  calls do not traverse MTProto proxies at all.
- *The sponsor channel seeing connection attempts* — that is how
  MTProxybot promotion works; if you don't want it, don't enable
  the sponsor.

## Secrets inventory (what exists, where it lives)

| Secret | Where | Notes |
|---|---|---|
| `PANEL_PASSWORD` | host env | panel login; never stored on disk by the kit |
| `USER_SECRET` (core) | host env or `secret` file (0600) on the data volume | the original single-user secret |
| Per-user secrets | `panel-users.json` (0600) on the data volume + Telemt config | created/rotated from the panel |
| `TELEMT_API_TOKEN` | host env | Bearer token for the loopback Control API |
| TOTP secret + recovery hashes | `panel-totp.json` (0600) | only SHA-256 hashes of recovery codes are stored |
| Backup passphrase | operator's memory/password manager | never stored anywhere; a lost passphrase = a lost backup |
| Landing/watchdog tokens | watchdog repo secrets | see `docs/SETUP.md` §4 |

## The encrypted backup scheme (honest description)

`POST /panel/api/backup/export` produces a JSON envelope:

- key = PBKDF2-HMAC-SHA256(passphrase, random 16-byte salt,
  200 000 rounds, 32 bytes)
- keystream = HMAC-SHA256(key, nonce ‖ counter₆₄) blocks XORed with
  the plaintext (an HMAC-CTR construction)
- tag = HMAC-SHA256(key, `"meowstable-backup-v1"` ‖ nonce ‖
  ciphertext), verified in constant time **before** decryption

This is a careful stdlib construction, **not** a standardized AEAD
(like AES-GCM or XChaCha20-Poly1305) and it has not had an external
cryptographic review. It is designed so that a wrong passphrase or
any tampering fails closed, and so the file is safe to store in
ordinary cloud storage *provided the passphrase is strong* (the
panel enforces ≥ 10 characters; a passphrase from a password
manager is strongly recommended). If your threat model includes a
well-resourced offline attacker, wrap the envelope in an
established tool (age, gpg) as a second layer.

## Known limitations (read before relying on this)

- The panel is a single-file stdlib server. It has had internal
  review and an extensive local test suite, **not** a professional
  security audit or penetration test.
- Sessions are in-memory: a panel restart logs everyone out, and
  there is no multi-operator account system — one password, one
  operator.
- TOTP replay protection tracks the last accepted counter; an
  attacker who steals the TOTP secret *and* the panel password
  still gets in — 2FA raises the bar, it is not a vault.
- Per-user quotas/expiry are enforced by Telemt from its config and
  Control API state. The panel mirrors them into
  `panel-users.json` for restart survival; if someone edits that
  file by hand with invalid values, the entrypoint quarantines the
  whole file (loudly) rather than booting a broken config.
- The upstream Telemt project publishes no checksum file; the
  sha256 pins in `entrypoint.sh` were computed by the kit
  maintainers from the official release assets (see the comment
  there for URLs and date) and the x86_64 binary was executed to
  confirm its version string. `REQUIRE_SHA=1` remains available.

## Reporting

This is a small open kit, not a product with a security team. If
you find a problem, open an issue on the repository — please do not
include live secrets, ad tags or user links in the report.
