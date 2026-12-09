# Changelog

All notable changes to MeowStable, newest first. Dates are the
publish dates on GitHub (veloracode/meowstable).

## v5.0.0 — 2026-12-09

The "run it for real people" release: individual users, a hardened
panel, and a trust/presentation pass. Driven by a second deep
research round (`research_notes/meowstable-v5-wow-research-20261209-0513`).

### Added
- **Per-user management in the panel** (the round-6 "A2" item,
  un-deferred: its premise was wrong — Telemt 3.5.17's Control API
  *does* expose full user CRUD). A new **Users** screen: create,
  edit, rotate, enable/disable, delete; per-user byte quota (total /
  daily / weekly / monthly), expiry, max connections, max unique
  IPs, up/down rate limits and an optional per-user ad tag. Changes
  go through the Control API (`/v1/users`, `rotate-secret`,
  `reset-quota`, `/v1/stats/users/quota`) and are mirrored into
  `panel-users.json` on the data volume; `entrypoint.sh` re-emits
  that file into `telemt.toml` at every boot (strictly validated —
  a corrupt file is quarantined to `.invalid` with a loud log, never
  booted), so panel users survive restarts. Live per-user traffic
  and quota-remaining come from the API; when the API is down the
  panel says so and works from the file with `restart_required`
  labelling, the same contract as settings.
- **Per-user pages** at `/u/<token>`: a public, no-login page per
  managed user with their ee/dd links, a QR code, quota
  used/remaining and expiry — and nothing else (no admin data, no
  other users, no core secret). The token is 192-bit, per user, and
  can be re-minted from the panel (the old link dies instantly).
- **Panel 2FA (TOTP)**: optional RFC 6238 second factor for the
  panel login, stdlib-only, off by default. Setup/enable/disable in
  Settings; replay protection via the last accepted counter;
  one-time recovery codes (only SHA-256 hashes stored); changing
  the secret requires password + a current code. Lessons from
  3x-ui's TOTP audit (strict base32 validation) are applied.
- **Encrypted full backup/restore**: settings + all panel users +
  the core secret in one passphrase-encrypted envelope
  (PBKDF2-HMAC-SHA256, 200k rounds; HMAC-CTR keystream; encrypt-
  then-MAC tag verified before decryption — a stdlib construction,
  documented honestly in SECURITY.md, *not* a vetted AEAD). Import
  validates everything before writing and live-syncs users to the
  engine best-effort. A **Panic Rebuild** card in Settings points
  at `docs/REDEPLOY.md`.
- **Setup wizard**: the first-run checklist is now a guided
  four-step card sequence — SNI → sponsor → @MTProxybot (with
  copy buttons for the exact `host:port` and plain secret to
  register) → non-subscriber test — reusing the existing settings
  and honesty ticks.
- **Trust pack**: `SECURITY.md` (threat model, secrets inventory,
  honest limits, backup-scheme disclosure); the Telemt 3.5.17
  sha256 pins are now **built in for all four release assets**
  (computed from the official GitHub release files on 2026-12-09;
  the x86_64-gnu binary was executed to confirm `telemt 3.5.17`),
  so downloads are always checksum-verified; `REQUIRE_SHA=1` stays
  opt-in and now trips only on a missing pin.
- **Presentation pack**: README rewritten (Persian first, English
  summary, badges, comparison table vs a generic single-link
  setup, Deploy-on-Railway button); this CHANGELOG.
- **Railway template readiness**: `railway.toml` replaced by
  `railway.json` (same build/healthcheck config, modern format);
  SETUP.md §1b documents publishing a deployment as a Railway
  template in ~5 operator minutes. Nothing was published to
  Railway by the kit itself.

### Changed
- Two v3 test assertions updated for deliberate v5 contract changes
  (REQUIRE_SHA semantics with built-in pins; the checklist tick
  elements became wizard-rendered) — see `tests/test_v3.py`.
- Panel now also answers `PATCH` (user updates).

### Notes
- Screenshots for `docs/img/` were attempted with the sandbox's
  headless Chromium, but that build refuses to render loopback /
  local-network pages (Local Network Access policy), so **no
  screenshots are committed** rather than faking them. Add real
  ones from a normal browser after deployment.

## v4 — 2026-12-09

Audit-and-harden release (hostile audit + final validation research):

- All 8 confirmed bugs fixed with regression tests (decoy-port bind
  killing the panel, non-object JSON hanging request handlers,
  watchdog alert lost on gist PATCH failure, canary clock vs an
  unbounded Telemt download, unbounded curl, watchdog crash on a
  non-numeric port, corrupt panel-settings silently "applied",
  non-atomic watchdog state writes); the flaky v3 supervision test
  fixed at its root cause.
- Watchdog heartbeat commits (defeats GitHub's 60-day
  scheduled-workflow auto-disable), a dead-man's switch that alerts
  after 36 h of watchdog silence, and an optional Railway-credit
  alert at ~80% (silent when unmeasurable, never faked).
- SNI rotation pool in Settings with one-click add; per-ISP guidance
  section on the landing page; Telemt binary cached on the data
  volume (restarts skip the download); panel CSP + nosniff headers;
  expired-session sweep; gist read-back verification after writes;
  `docs/REDEPLOY.md` — the <15-minute rebuild runbook.
- UI polish: AA-contrast tertiary ink, aria-live regions, tab
  roles, visible focus rings, ≥44 px touch targets, single-column
  layout ≤480 px, `prefers-reduced-motion` support.

## v3 — 2026-12-08

- SNI pool (`tls_domains`): several FakeTLS domains served at once,
  one ee link card each — rotation no longer strands old links.
- Control API Bearer token (`TELEMT_API_TOKEN`), loopback-only.
- Canary self-healing: the panel watches Telemt's `/v1/health` and
  exits for a full service restart after repeated failures;
  entrypoint supervises both processes.
- `/health/deep` (booleans only) for the watchdog, flap-damped
  recovery, escalation after 6 down runs; traffic history chart in
  the panel; `Secure` session cookie behind HTTPS edges.
- Persisted core secret on the data volume; `EXTRA_SECRETS`
  per-group links; PWA manifest; first-run sponsor checklist;
  in-panel doctor; printable QR connection sheet; support handle
  on the sheet and the landing; WEB sponsor honesty labels; landing
  onboarding order reworked.

## v2 — 2026-12-08

- Real dashboard numbers from Telemt's Control API (with an honest
  probe fallback), hot-apply of settings via API reload,
  `unknown_sni_mask` for rescuing old ee links after rotation.
- Settings export/import (no core secret in exports), Telemt
  version check badge, the full Persian operator guide inside the
  panel, Railway Free $5/month + sleep behaviour documented.

## v1 — 2026-12-08

- First public release: self-configuring container around pinned
  Telemt 3.5.17 (native ee/dd), Persian RTL panel (password login,
  dashboard, links with QR, sponsor/SNI/WEB settings), Cloudflare
  Worker WEB lane, gist landing page kept fresh by a GitHub Actions
  watchdog, decoy site, sponsor support (ad tag + middle proxy),
  full setup checklist in `docs/SETUP.md`.
