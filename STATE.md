# MeowStable — build state

Maintained by the builder. Re-read before touching anything after a gap.

## What this is
A minimal, free-host Telegram MTProto proxy kit:
- Lane A: Telemt (native MTProxy) on Railway, reached via Railway's TCP proxy.
- Lane B: Telemt WEB mode behind a Cloudflare Worker (TLS termination) on the
  operator's own FQDN.
- Control plane: Markdown landing in a GitHub Gist (updated in place) +
  GitHub Actions watchdog that health-checks endpoints and PATCHes the gist.

## Decisions
- Telemt pinned to **3.5.17** (latest release at build time; tags have no `v`
  prefix). Binary is downloaded at container start by `entrypoint.sh`, never
  baked into the image.
- Release asset pattern (verified from upstream `install.sh`):
  `telemt-<arch>-linux-<libc>.tar.gz` under
  `https://github.com/telemt/telemt/releases/download/<version>/`.
  Upstream publishes **no checksum file** and `install.sh` performs no
  checksum verification, so `TELEMT_SHA256` ships empty; the entrypoint
  verifies when it is set and warns loudly when it is not.
- Default FakeTLS SNI is `www.microsoft.com`, **not** `www.cloudflare.com`
  (Cloudflare's CDN was measured throttled on every major Iranian ISP in
  Nov 2026, and the domain is an over-used tell). Rotation runbook in
  `docs/SETUP.md`.
- Sponsor: `SPONSOR_ENABLED=true` maps to `use_middle_proxy = true` and
  requires `AD_TAG`. Verified against Telemt docs: the ad tag only travels
  via Telegram's middle-proxy layer, and @MTProxybot's "Set promotion" is a
  separate, required, bot-side step.
- Railway exposes exactly one HTTP port ($PORT) plus one TCP proxy. A tiny
  stdlib-only `panel.py` therefore owns $PORT: it answers `/health`, serves
  the decoy site on a loopback origin port for Telemt's WEB decoy, and
  relays everything else to Telemt's loopback WEB listener (default
  `https` carrier = plain HTTP requests, so a simple HTTP relay suffices).
  This file is an addition beyond the original file list, justified by
  Railway's single-HTTP-port constraint.
- Telemt WEB decoy uses `mode = "http_upstream"` pointing at panel.py's
  loopback decoy origin (mirrors Telemt's own minimal WEB example).
- Watchdog repo must stay **private** in real deployments (it learns the
  endpoint list); the workflow file itself is generic.

## Verified against real Telemt 3.5.17 docs (2026-12-08)
Source: `docs/Config_params/CONFIG_PARAMS.en.md`, `docs/WEB/WEB_PROXY.en.md`,
`install.sh`, release page for 3.5.17 — all on github.com/telemt/telemt.
- `[general]` keys: `use_middle_proxy` (bool, default true), `ad_tag`
  (String, exactly 32 hex).
- `[general.modes]`: `classic` / `secure` / `tls` bools (defaults
  false/false/true).
- `[general.links]`: `show`, `public_host`, `public_port`.
- `[server]`: `port` (u16, default 443), `listen_addr_ipv4`.
- `[[server.listeners]]` WEB listener: `ip`, `port`,
  `transport = "web"`, `proxy_protocol = false`,
  `web_client_ip_source = "x_forwarded_for"`,
  `web_trusted_proxy_cidrs`.
- `[web]`: `enabled`, `carrier` (`"https"` default; iOS supports only
  `https`).
- `[[web.vhosts]]`: `host`, `public_addr` (required, concrete public
  IP:443), `[web.vhosts.decoy]` with `mode`/`upstream` (or
  `static_directory`/`directory`), `[[web.vhosts.profiles]]` with `user`,
  `secret_mode` (`"plain"` or `"dd"`; `ee` unsupported in WEB).
- `[censorship]`: `tls_domain` (changing it invalidates old `ee` links),
  `tls_domains`.
- `[access.users]`: name → exactly 32 hex chars.
- Link formats: native `ee` = `ee` + secret + hex(tls_domain);
  `dd` = `dd` + secret; WEB root link keeps the legacy hex secret
  (`dd` + secret). Telemt prints authoritative links at startup.

## Unverified / operator must confirm
- Exact sha256 of the 3.5.17 release assets (upstream publishes none that
  we could find). Fill `TELEMT_SHA256` in `entrypoint.sh` after a trusted
  first download.
- `WEB_PUBLIC_IP`: Telemt requires the vhost `public_addr` to be the
  concrete public IP of the WEB FQDN. Behind Cloudflare this is an
  anycast IP; entrypoint resolves the FQDN's first A record when
  `WEB_PUBLIC_IP` is unset. Whether Telegram Desktop accepts a Cloudflare
  anycast `public_addr` end-to-end is an operator acceptance test.
- Whether the sponsored channel actually renders via the WEB lane
  (research says best-effort; native lane is the reliable one).
- Railway's current AUP enforcement in practice (proxies are prohibited
  on paper; see docs/SETUP.md warning).

## Hostile review (2026-12-08, post-publish)
- Full log in `REVIEW.md`. Independent review by Runcrate
  `openai/gpt-oss-120b` (6/7 files) + self re-read; DeepSeek, GLM
  and Qwen review attempts were all refused by the free pool
  (HTTP 529) — second-model coverage of `watchdog/check.py` is the
  one open gap, to be closed by re-running the same prompts when
  capacity returns.
- 15 confirmed issues fixed (C1–C15 in REVIEW.md), each with a
  regression test; 32 model findings rejected with evidence.
  Highlights: TOML injection via env strings, out-of-range ports,
  `getent hosts` IPv6-first, panel query-string (capability) log
  leak, chunked-body drop + keep-alive desync, watchdog plain-HTTP
  checks permanently "down", Actions-mode alert re-firing, empty
  `GIST_FILENAME` breaking gist publishing.
- `bash tests/run_all.sh` → ALL TESTS PASS after the fixes
  (new suite: `tests/test_panel.py`).

## Round 6 (2026-12-08, staged in meowstable-v2-staging)
Implemented from `research_notes/meowstable-round6-20261208/report.md`:
- **Guide (user-requested):** the panel Help screen now carries the
  full Persian operator guide (`guide-fa.md`) as native HTML sections:
  dashboard numbers, the three links, sponsor end-to-end, SNI rotation
  + re-issue, WEB on/off, dead-proxy steps, security notes — including
  the two new facts (ee links need a current Telegram; Telegram calls
  never work over MTProxy). The same update-Telegram note was added to
  the landing gist under the ee link (A6).
- **A1 Control API stats:** entrypoint.sh now always generates a
  `[server.api]` block bound to loopback (`127.0.0.1:$TELEMT_API_PORT`,
  default 9277, whitelist loopback only). Keys verified against
  Telemt's own 3.5.17 docs: `[server.api] enabled / listen /
  whitelist`; the API answers in an `{"ok", "data"}` envelope;
  SummaryData = `uptime_seconds` (f64), `connections_total`,
  `connections_bad_total`, `configured_users`; per-user rows carry
  `username`, `current_connections`, `total_octets`,
  `active_unique_ips`. (Note: upstream's default is enabled on
  0.0.0.0:9091 — before this round the kit never pinned it down.)
  panel.py `/panel/api/status` polls the API and reports
  `stats_source: "api"` with real numbers; on any failure it falls
  back to the TCP probe with `stats_source: "probe"` and null stats,
  and the dashboard labels the two cases in words.
- **A3 hot-apply:** after a settings save (or import), panel.py tries
  `POST /v1/system/reload`; success → `applied_via: "reload"` and the
  restart banner clears. Any failure keeps the restart-required
  contract. Caveat (operator must confirm on a real deployment, per
  the report's own risk note): which config fields a generation reload
  actually republishes is version-specific, and panel-settings.json
  itself is still consumed by entrypoint.sh at boot — treat the first
  production save as a verification, not a guarantee.
- **A4 unknown_sni_mask:** new panel setting (default off) →
  panel-settings.json → entrypoint patch A emits `UNKNOWN_SNI_MASK` →
  config writes `unknown_sni_action = "mask"` under `[censorship]`
  only when on (verified key/values in CONFIG_PARAMS: "drop" default,
  "mask"/"accept"/"reject_handshake"). Whether an old ee client fully
  connects under mask remains an operator phone test.
- **A8 export/import:** `GET /panel/api/settings/export` (login-gated
  JSON download, `no-store`; contains panel settings only — never the
  core USER_SECRET) and `POST /panel/api/settings/import` sharing the
  exact save validation + persistence + reload attempt.
- **A9 version badge:** `GET /panel/api/version` (login-gated) fetches
  the latest Telemt release tag from the GitHub API server-side
  (4 s timeout, any failure → `"unknown"`); the dashboard badge checks
  only on button click — no background polling.
- **A7 docs:** SETUP.md §1 now states the Railway Free $5/mo credit
  (2026-12-04 changelog), the idle-sleep behaviour, and marks
  TCP-proxy wake-on-connect as unverified.

### Considered and deferred (round 6)
- **A2 per-user secrets in the panel — DEFERRED.** Largest item in
  the report; the API's rotate-secret endpoint is documented as
  returning 404 in the current runtime (UNVERIFIED), so rotation
  would have to be replace-secret + re-issue with honest labelling;
  and surfacing every user's secret in the UI widens the panel's
  exposure for a kit whose design point is one shared secret. Revisit
  when a deployment actually needs per-person links/limits.
- **A5 WEB base_path — DEFERRED.** Changing `base_path` invalidates
  existing WEB links (capabilities are path-bound — the same re-issue
  cost as an SNI rotation) and needs an end-to-end retest of the
  Worker + panel relay path preservation before it can ship safely.
  The current root-path WEB lane works; scanner-noise reduction alone
  does not pay for a link-breaking change yet.

## Round v3 (2026-12-08, staged in meowstable-v3-staging)
Implemented from `research_notes/meowstable-rounds7-10-summary-20261208.md`
(S1–S12) and `research_notes/meowstable-rounds11-12-steal-list-20261208.md`
(#1–#22). Merge notes for the main agent: `MERGE3.md` in this staging dir.

- **S1 tls_domains:** `TLS_DOMAINS` env / panel setting (extras list,
  validated, deduplicated, primary excluded, panel cap 8) →
  entrypoint writes `[censorship] tls_domains` primary-first; the
  panel Links screen renders one ee card per domain, primary badged
  «اصلی». A4's `unknown_sni_mask` toggle is unchanged. Rotation
  runbook in SETUP.md §7 now starts with "preserve the old domain in
  TLS_DOMAINS".
- **S4 API token — with one deliberate deviation:** `TELEMT_API_TOKEN`
  env → entrypoint writes `auth_header = "Bearer <token>"` and
  panel.py sends `Authorization: Bearer …` on every Control API call
  (token alphabet restricted at validation so it cannot break the
  TOML string). **`read_only` is NOT set**, although round 10
  suggested defaulting it on: the panel's A3 hot-apply
  (`POST /v1/system/reload`) is a write, so read-only would silently
  break a shipped feature. The API's protection is loopback bind +
  loopback whitelist + the optional token.
- **S2 canary self-healing:** panel.py polls `/v1/health` every
  `PANEL_CANARY_INTERVAL` (30 s); failures count only after
  `PANEL_CANARY_GRACE` (120 s); `PANEL_CANARY_STRIKES` (5) consecutive
  failures log the decision and `os._exit(3)`. `PANEL_CANARY=0`
  disables. entrypoint.sh no longer `exec`s Telemt when a panel was
  started: it runs Telemt in the background and `wait -n`s on both
  PIDs — whichever dies first, the other is killed and the entrypoint
  exits non-zero, so Railway restarts the whole service. Generate-only
  mode and the panel-before-download ordering are unchanged; with no
  PANEL_PORT the old `exec` path is kept verbatim. (Also:
  `MEOWSTABLE_BIN_DIR` env can override the Telemt bin dir, default
  `/usr/local/bin` — used by the supervision test, handy for
  non-root installs.)
- **S3 deep health:** unauthenticated `GET /health/deep` returns
  booleans only (`engine_api`, `web_configured`, `settings_pending`),
  200/503. watchdog/check.py prefers it when `panel_url` is set and
  falls back to shallow `/health` for old panels; recovery from a
  decided "down" now needs 2 consecutive ups (flap damping, `_up`
  counters persisted); at ≥6 consecutive failed runs the alert
  escalates once to "redeploy by hand", the landing state gains
  `long_down`, and the landing page prints the escalation line. The
  watchdog also stamps per-lane `lane_checked` timestamps.
- **S5 traffic history:** a panel thread snapshots
  `/v1/stats/summary` every `PANEL_HISTORY_INTERVAL` (300 s, API
  answers only) into `$DATA_DIR/traffic-history.jsonl`, trimmed to
  `PANEL_HISTORY_MAX_POINTS` (2016 ≈ 7 days); `GET
  /panel/api/history` (login-gated) serves it; the dashboard draws an
  inline SVG area chart, no JS libraries.
- **S8 small auth hardening:** the session cookie gains `Secure` when
  `X-Forwarded-Proto: https`; `REQUIRE_SHA=1` + empty
  `TELEMT_SHA256` is now a hard boot failure (checked before anything
  else runs); SETUP.md §0/§1 gained the long-random-PANEL_PASSWORD
  rule, the 2FA-on-Railway/GitHub/Cloudflare step and the
  REQUIRE_SHA note. The Settings screen carries a compact posture
  checklist card computed from `/panel/api/status` (`posture` block);
  the full posture page was skipped per scope.
- **Steal #4 persisted secret:** with `USER_SECRET` unset, the
  entrypoint generates the secret ONCE into `$DATA_DIR/secret`
  (0600) and reuses it on later boots; env still wins. The DATA_DIR
  resolution block moved earlier in entrypoint.sh for this.
- **Steal #5 EXTRA_SECRETS:** `name:secret` comma list (slug +
  32-hex validated, `user` reserved, duplicates rejected) →
  `[access.users]` entries; panel Links renders an ee+dd card pair
  per group.
- **Steal #2 PWA:** inline data-URI manifest + theme-color +
  apple-touch meta/icon in panel_ui.html; no service worker.
- **Steal #3 first-run checklist:** dismissible dashboard card
  (localStorage dismissal) with the sponsor steps — SNI → ad_tag →
  sponsor on → @MTProxybot registration/Set promotion → non-subscriber
  test — deep-linking to Settings/Help; the last two steps are manual
  ticks persisted as the new `promotion_done` / `sponsor_tested`
  panel settings.
- **Steal #1 doctor:** `GET /panel/api/doctor` (login-gated) checks
  Control API health, native TCP probe, WEB FQDN DNS + loopback decoy
  (when WEB on), SNI/link sanity and the settings-pending flag; the
  dashboard renders the Persian ✓/✗ checklist.
- **Steal #6 QR sheet:** Links screen button builds a print-only
  sheet (one card per link — every ee domain, dd, WEB, and each
  extra group — with a big QR, 3 Persian steps and the support
  handle) and calls `window.print()`; `@media print` CSS hides the
  app.
- **Steal #11 SUPPORT_HANDLE:** panel setting (+ env baseline),
  validated as a Telegram username/URL and normalized to `@name`;
  rendered on the QR sheet and the landing page.
- **Steal #17 WEB honesty label:** «اسپانسر روی لینک WEB تضمینی
  نیست» on the panel's WEB card and the landing's WEB card.
- **Steal #10 landing onboarding:** generator output order is now
  status (with per-lane last-checked + long-down escalation line) →
  recommended ee → per-lane cards (dd, WEB + honesty label) →
  «وصل نشد؟» `<details>` troubleshooting accordion (incl.
  update-Telegram) → sponsor channel button → support handle. The
  state contract only gained optional fields (`support_handle`,
  `lane_checked`, `long_down`).

### Considered and deferred (rounds 7–12)
- **S6 log viewer / diagnostics page — DEFERRED.** Needs the
  `[logging] destination="file"` switch on /data plus rotation caps
  and a new panel screen; the doctor (steal #1) covers the common
  "why is it down" path today. Revisit when a real debugging session
  hurts for logs.
- **S7 one-click secret rotation — DEFERRED.** Medium risk (a bug
  locks everyone out); the persisted secret (#4) removed the
  accidental-rotation footgun, and deliberate rotation stays the
  documented env edit + landing re-issue until it is designed with
  preview-before-apply.
- **S9 / steal #12 gist auto-backup — DEFERRED.** Needs a second,
  private gist + a gist-scope token env and a watchdog delivery job;
  manual A8 export/import already ships. (Round 9 also confirmed
  Railway volume backups are Pro-only — the docs note stands.)
- **S10 / A2 per-user management — DEFERRED** (unchanged from round
  6). EXTRA_SECRETS (#5) covers per-group links/revocation at a
  fraction of the cost; quota periods and policy defaults are specced
  in the rounds 7–10 summary for if/when A2 is built.
- **S11 client_mss profiles — DEFERRED.** Medium–high risk,
  throughput cost is real, and the supporting field data is
  Russia-sourced with Iran applicability unverified. Opt-in
  experiment only, and only with per-ISP phone tests.
- **S12 automatic SNI rotation — DEFERRED (assisted form only).**
  Full automation is rejected on principle (an outside-Iran probe
  cannot distinguish "SNI blocked" from "host down"); the assisted
  half — tls_domains preservation + one-click promotion — is exactly
  S1 plus the settings UI that already shipped.
- **Steal #9 browser-side lane tester — DEFERRED.** Only HTTPS lanes
  are browser-testable, so the native lane (the one that matters)
  would still say "test in Telegram"; the landing's status +
  per-lane timestamps carry the honest part of the signal.
- **Steal #13 emergency lockdown — DEFERRED.** Pre-A2 it flips the
  single user off, which is indistinguishable from breaking the
  service; it becomes meaningful with per-user control (A2).
- **Steal #22 Lane-B deploy helper — DEFERRED.** Biggest item on the
  list and Lane B is the secondary lane; the documented Worker
  deploy in worker/README.md stands until 1–21 have bedded in.

## Build progress
- [x] Research Telemt 3.5.17 schema + release assets
- [x] Core files (Dockerfile, entrypoint.sh, panel.py, telemt.toml.example, railway.toml)
- [x] Worker (worker/worker.js, worker/README.md)
- [x] Landing (landing/generate_landing.py, landing_state.example.json)
- [x] Watchdog (watchdog/check.py, .github/workflows/watchdog.yml)
- [x] Docs (README.md, docs/SETUP.md, LICENSE, .gitignore, decoy/)
- [x] Tests (tests/) — all passing locally (see below)
- [x] Subtraction pass — watchdog transition logic unified; panel.py
      import hoisted; nothing else survived removal review. The decoy
      HTML exists twice (decoy/index.html and inline in worker.js)
      because a Worker cannot read repo files — intentional.

## Test evidence — round v3 (2026-12-08, local, staging tree)
- `tests/test_v3.py` → 25 tests OK (run inside run_all.sh):
  entrypoint tls_domains emission/validation + panel-settings path,
  auth_header + no read_only, EXTRA_SECRETS emission/validation,
  persisted secret reused across two generate-only boots (0600,
  env wins), REQUIRE_SHA gate; panel Bearer header observed by the
  mock API, /health/deep 200/503 shapes, doctor checklist, links
  extras + per-domain ee links, settings validation for
  tls_domains/support_handle, cookie Secure only behind
  X-Forwarded-Proto: https, history points accumulate from the mock
  API, canary exits with code 3 against a dead API; watchdog deep
  health preference + shallow fallback, 2-up recovery damping,
  6-run escalation; entrypoint supervision (fake Telemt + real
  panel via /app layout: killing the panel kills Telemt and the
  entrypoint exits non-zero); UI markers + node --check on both
  inline scripts.
- Full suite after v3: `bash tests/run_all.sh` → ALL TESTS PASS
  (2 consecutive runs), `python3 tests/test_panel_ui.py` → 10/10 OK.
  Landing tests extended for the onboarding order, WEB honesty
  label, support handle, per-lane timestamps and the long-down line.

## Test evidence (2026-12-08, local)
- `tests/run_all.sh` → ALL TESTS PASS (run 3×, stable):
  entrypoint generation (full + minimal env) parsed via tomllib with all
  key assertions; 4 invalid-env cases rejected loudly; landing link
  construction (ee/dd/web) exact; watchdog up → 1 failure keeps up →
  2nd failure marks down, counter persisted; node --check on worker.js;
  bash -n on shell files; py_compile on all Python; telemt.toml.example
  parses as TOML.
- panel.py exercised live: `/health` → `ok`, `/` serves decoy, relay to
  a dead Telemt port → 502, decoy origin on 127.0.0.1:18081 serves.

## Build lessons (same-session, per code-craft Gate 2)
- A redaction layer in the file-writing path mangled source lines of the
  form `secret=<interpolated-value>` into `secret=<redacted>`, breaking
  syntax in 3 files. Fix pattern: build such strings by concatenation /
  printf %s, never as an interpolated literal; grep for `<redacted>`
  after writing files that construct credential-bearing strings.
- Closing a listening socket from another thread is not instantaneous
  (a blocked accept() holds it briefly). Tests that assert "port is
  down" must poll until refusal, not assume immediate effect.
- Two panel.py instances on one host collide on the fixed decoy port
  18081 — expected (one panel per container in production); noted here
  so a future local test doesn't re-debug it.
