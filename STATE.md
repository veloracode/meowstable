# MeowStable — build state

Maintained by the builder. Re-read before touching anything after a gap.

## Canonical home (2026-12-09)
- **Canonical repo: https://github.com/veloracode/meowway** — a real GitHub
  fork of [dianap215/meowway](https://github.com/dianap215/meowway)
  (Meowway by Diana / BlueKnight). MeowStable is the extended edition and
  now lives in the fork; the fork relationship is a repo property and
  survives history replacement on `main`.
- The old repo https://github.com/veloracode/meowstable is kept (not
  deleted) with a "Moved" notice in its README and description pointing
  to the fork. Release v5.0.0 was recreated on the fork.
- Future publishes of this project go to **veloracode/meowway**
  (publisher: `~/workspace/meowstable-publish/publish_fork.py`).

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
  **[CORRECTED in v5, 2026-12-09: the 404 premise was wrong.
  Telemt's own API docs at tag 3.5.17 document the full user CRUD
  surface including `POST /v1/users/{username}/rotate-secret`
  returning the new secret. A2 shipped in v5 — see the Round v5
  section below.]**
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

## Round v4 (2026-12-09, main tree)
Implemented from `~/workspace/meowstable-v4-audit/AUDIT.md` (hostile
audit: 8 confirmed bugs B1–B8 + a flaky supervision test + 5 missing
features + UI list) and
`~/workspace/research_notes/meowstable-final-validation-20261209-0447/report.md`
(Dec 2026 validation research). Full changelog in `V4.md`.

- **B1** panel.py: the panel server binds FIRST; the decoy bind is
  retried briefly, then logged and skipped — a taken decoy port can
  no longer kill /health or the admin panel. `DECOY_PORT` env
  override (default 18081) exists for tests. Doctor reports a dead
  decoy via the new `DECOY_OK` flag.
- **B2** `_json_body`: a valid-JSON non-object body now gets a 400
  ("JSON object required") instead of hanging the request forever.
- **B3** watchdog: Telegram alerts are sent BEFORE the gist PATCH
  and the PATCH is wrapped in try/except — a transient GitHub
  failure can no longer swallow a transition alert. The PATCH is
  also read back and compared (missing-feature #5).
- **B4** canary clock anchored to the FIRST successful engine
  contact (+ `PANEL_CANARY_GRACE` after it); a never-seen engine
  only counts strikes after `PANEL_CANARY_BOOT_TIMEOUT` (default
  900 s), so an unbounded Telemt download cannot trip the canary.
- **B5** entrypoint curl: `--connect-timeout 15 --max-time 600`.
- **B6** watchdog `tcp_check` catches `ValueError` (non-numeric
  port in a hand-edited state file = failed probe, not a crash).
- **B7** entrypoint: a panel-settings.json that fails to parse (or
  is not a JSON object) is renamed to `panel-settings.json.invalid`
  with a loud ERROR and boot continues on env values; it is never
  renamed to `.applied`, so the UI can no longer show unapplied
  values as live.
- **B8** watchdog `write_json` is atomic (tmp file + os.replace),
  matching panel.py's `persist_settings`.
- **Flaky SupervisionTest fixed at the root:** the test panels
  shared the fixed decoy port 18081 (B1's collision) and the
  supervision test did a single-shot /health read with no readiness
  poll. Tests now pass an isolated `DECOY_PORT` per panel and poll
  /health until ready; the canary test pins
  `PANEL_CANARY_BOOT_TIMEOUT=0` for the never-seen-engine case.
- **Binary cache (missing-feature #1):** after a verified download
  the entrypoint stores the Telemt binary at
  `$DATA_DIR/bin/telemt-<version>-<arch>-<libc>`; later boots
  restore it with no download. Restarts no longer depend on GitHub.
- **Security headers (missing-feature #2):** all panel `_send`
  responses carry `X-Content-Type-Options: nosniff`; the panel UI
  additionally gets a strict CSP (the page is fully self-contained:
  inline script/style, data: fonts/icons/manifest, same-origin
  fetch). The WEB relay is untouched.
- **Session sweep (missing-feature #4):** `_sweep_state()` prunes
  expired sessions and stale login-fail entries; called from the
  canary and history loops.
- **Watchdog survival (research change #3):** the workflow commits
  `watchdog/heartbeat.txt` to its own repo whenever the last
  heartbeat is ~a week old, so GitHub's 60-day scheduled-workflow
  auto-disable (which counts *repository* activity, and a gist-only
  watchdog creates none) never triggers; permissions gained
  `contents: write` for that commit only. check.py records a
  `_heartbeat` in its state each run and dead-man-alerts once via
  Telegram when the previous heartbeat is older than
  `WATCHDOG_DEADMAN_SECONDS` (default 36 h). Optional Railway
  credit watch: `RAILWAY_API_TOKEN` + `RAILWAY_PROJECT_ID` +
  `RAILWAY_CREDIT_LIMIT_USD` → the month's estimated usage is
  fetched from Railway's GraphQL API; at ≥80% an alert fires once
  per month. Unmeasurable usage stays silent — no number is ever
  invented.
- **SNI rotation pool (research change #5):** `SNI_POOL` in
  panel.py (microsoft/apple/amazon/dl.google.com/wikipedia/github)
  is exposed via `/panel/api/status` (`sni_pool`) and rendered in
  Settings with one-click "add to tls_domains" buttons (state-aware:
  primary/active badges). Notes stay generic on purpose — no SNI
  can be validated from outside Iran.
- **Landing per-ISP guidance:** new collapsed section «کدام لینک
  برای اینترنت من بهتر است؟» — native ee first, dd second, WEB
  last (Cloudflare CDN is throttled on every ISP per MahsaNet Nov
  2026), with per-ISP notes: RST on MCI/TCI/Shatel, non-TLS replies
  + IPv6 silent drops on Irancell, Cloudflare timeouts on Asiatech
  (WEB weakest there), silent drops on Rightel.
- **UI polish (audit §5, same design language):** `--ink3` raised
  #5f7099 → #7d90b8 (≈AA on the navy bg); `aria-live` on toast +
  restart banner; tabs gained tablist/tab/tabpanel roles and
  `aria-selected`; visible `:focus-visible` rings incl. switch
  tracks; ≥44px touch targets (buttons, tabs, switch hit area —
  visual size unchanged); ≤480px single-column breakpoint; 12px
  floor for Persian microtype (`.card .k`, `.tag`); text summary
  fallback for the history chart (`#history-summary`); link rows
  expand on tap; `prefers-reduced-motion` disables transitions and
  backdrop blur.
- **Redeploy runbook (research change #9):** `docs/REDEPLOY.md` —
  BPB-style timed (<15 min) runbook to a fresh Railway account,
  reusing the persisted secret + the panel settings export.

### Considered and deferred (v4)
- **Direct-Worker WEB lane rewrite (research changes #1/#2) —
  DEFERRED to a deployment-side follow-up.** Replacing
  "Worker → Telemt WEB" with a ProxyGosha-style direct Worker WEB
  proxy is an architecture change to Lane B, not a code fix: it
  needs its own worker implementation, end-to-end acceptance tests
  (Desktop + Android WebView + iOS) and an operator decision,
  because the current lane works and Telemt WEB in the shipped
  3.5.17 binary is itself unverified. Not in v4 code.
- **Wispbyte third lane (research change #1) — DEFERRED to a
  deployment-side follow-up.** It is a deployment (an account, a
  panel-host install, a separate @MTProxybot registration), not
  code; whether Wispbyte permits/supports raw-TCP MTProxy is still
  unverified in the research. The landing page already tolerates
  extra lanes when a deployment adds one.
- **Per-user quotas/expiry (research change #4, MTProxyMax
  pattern) — DEFERRED** (unchanged from A2/S10): the Control API's
  rotate-secret endpoint is documented 404 in the current runtime,
  and the new Railway credit alert covers the budget-exhaustion
  warning that quotas would mitigate.
  **[CORRECTED in v5, 2026-12-09: premise wrong, see the A2
  correction in the round-6 section. Shipped in v5.]**
- **Sleep-policy decision (research change #6) — operator test,
  not code:** whether an inbound TCP-proxy connection wakes a
  slept Railway service (and survives to Telemt) cannot be settled
  from documentation; it needs a real deployment measurement.

## Test evidence — round v4 (2026-12-09, local, main tree)
- `tests/test_v4.py` → 27 tests OK: B1 decoy collision (panel up,
  doctor flags the dead decoy), B2 non-object JSON → 400 on login
  and settings, B3 alert survives a raising patch_gist, B4 canary
  boot window (no exit while never-seen; exit 3 after a seen engine
  dies), B5 curl flags, B6 bad port, B7 corrupt/non-dict settings →
  .invalid (valid settings still apply), B8 atomic writes, binary
  cache restore executed end-to-end via a fake Telemt, CSP/nosniff
  headers, session sweep, gist read-back match + mismatch, dead-man
  once-only, credit alert once-per-month + silent-when-unmeasurable,
  landing per-ISP guidance, v4 UI markers + node --check.
- Full suite after v4: `bash tests/run_all.sh` → **ALL TESTS PASS,
  3 consecutive runs** (the v3 supervision flake is gone), plus
  `python3 tests/test_panel_ui.py` → 10/10 OK.

## Round v5 (2026-12-09, main tree)
Implemented from `~/workspace/research_notes/meowstable-v5-wow-research-20261209-0513/report.md`.
Full changelog in `V5.md` and `CHANGELOG.md`.

- **Per-user management (A2 un-deferred — premise corrected).**
  The research's correction was verified against Telemt's own
  `docs/Architecture/API/API.md` + `docs/Telemt/Telemt API.yaml` at
  tag 3.5.17 (fetched from the repo): full user CRUD exists,
  including `rotate-secret` (200/202 + the new secret) and
  `/v1/stats/users/quota`. Panel: `_telemt_api_call` (status-aware
  sibling of `_telemt_api_request`), Users screen (CRUD, quota/
  period/expiry/conns/IPs/rates/ad-tag, per-user ee/dd cards from
  `UserInfo.links`, live traffic + quota remaining), and the
  durability pair: `panel-users.json` (panel-owned store) +
  entrypoint emitter into the `[access]` maps (strict validation,
  `.invalid` quarantine — same contract as B7). Mutations are
  API-first with the settings-style `applied_via`/`restart_required`
  honesty when the engine is down.
- **Per-user pages** `/u/<token>` (192-bit tokens, constant-time
  compare, no admin data — asserted in tests; QR reuses the panel's
  embedded Arase library, extracted at runtime).
- **Panel TOTP 2FA** (stdlib RFC 6238, default off): two-step login
  via single-use pre-auth tokens, replay protection by persisted
  last counter, one-time recovery codes (hashes only), disable
  requires password + code. 3x-ui audit lessons applied (strict
  base32 — a malformed secret can never silently disable 2FA).
- **Encrypted backup/restore** (settings + users + core secret;
  PBKDF2-HMAC-SHA256 200k + HMAC-CTR + encrypt-then-MAC, disclosed
  as a stdlib construction in SECURITY.md) + Panic Rebuild card.
- **Trust pack:** `SECURITY.md`; Telemt 3.5.17 sha256 pins built in
  for all four assets — x86_64-gnu `0570762ddcd79530d666b09e955b955bb52c9e134cc8b8ed1a0f50ad28d58a0e`,
  x86_64-musl `f1591635849e0aad31f147692b21726da2f49499aae3ece79f8760c92925133a`,
  aarch64-gnu `f0d3d06d029f2b21dc66a44069bcc7bd20d32fcb34b5867c5250cee647785de6`,
  aarch64-musl `c80b0159b41cf410b2a87cf62676d67a16a537bd7207602b60dd9ce56e14d1f6`
  (downloaded from `github.com/telemt/telemt/releases/download/3.5.17/`
  on 2026-12-09; the gnu binary was executed: `telemt 3.5.17`).
  REQUIRE_SHA stays opt-in; its gate semantics updated and the v3
  gate test updated with a pointer comment.
- **Presentation pack:** README rewritten (FA-first + English
  summary, badges, comparison table, Deploy button); CHANGELOG.md
  (v1→v5). **Screenshots NOT shipped**: the sandbox Chromium is a
  hardened build that blocks loopback/local rendering
  (ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS); four workarounds
  tried, none worked — documented in V5.md rather than faked.
- **Railway:** `railway.toml` → `railway.json` (same semantics);
  SETUP.md §1b template-publishing steps. Nothing published to
  Railway (operator step by design).
- **Setup wizard:** the first-run checklist became a guided
  SNI → sponsor → MTProxybot → test sequence with per-step bodies
  and registration copy buttons (`core_secret` added to the
  session-gated links payload for that step).

### Build lessons (v5, per code-craft Gate 2)
- The v4-era mental model of panel.py was stale in four places
  (build_links shape, settings keys, session internals, `_send`
  conventions) — every one surfaced by reading the code before
  editing, and the one edit written from memory failed cleanly
  against a wrong anchor. Read-then-edit is not optional on a
  2.5k-line file.
- `panel.py` silently lacked `base64`/`hashlib`/`struct`/
  `urllib.parse` imports for the new code — the first TOTP request
  crashed the handler thread (RemoteDisconnected in tests). The
  test suite caught it in minutes; a handler-crash is exactly the
  failure mode a smoke request per new endpoint exists for.
- The panel had no `do_PATCH` — BaseHTTPRequestHandler answered
  501. New HTTP verbs need the do_* binding checked, not assumed.
- TOTP replay protection interacts with the enable step: the
  confirmation code's counter is consumed, so the first login
  needs the *next* window's code. Real authenticator users hit
  this too — it is correct behaviour, and the test now encodes it.
- A merged rate-limit pair of (0, absent) normalizes to "no rate
  limit" in the store; without that, entrypoint's emitter would
  have quarantined the whole users file over one user's edit.
- The entrypoint users emitter runs inside `$( )` with a heredoc —
  the same proven pattern as the B7 settings emitter; the config
  it produces parses under `tomllib` with real datetime/bool/int
  types (asserted in the smoke test before panel work began).

### Considered and deferred (v5)
- **Screenshots** — environment-blocked, see above. Add real ones
  from a normal browser after the first deployment.
- v4's deployment-side deferrals stand (direct-Worker WEB lane,
  Wispbyte lane, sleep-policy measurement).

## Test evidence — round v5 (2026-12-09, local, main tree)
- `tests/test_v5.py` → 9 groups PASS: user CRUD via a fake 3.5.17
  user API (Bearer-checked; quota-remaining math; engine-derived
  links), validation battery (8 bad payloads + duplicate + auth),
  restart survival through the real entrypoint and regenerated
  TOML, corrupt-users quarantine, public user page (token gate,
  core-secret/other-user absence, token rotation), TOTP over HTTP
  (gate, single-use pre-auth, replay rejection, recovery single
  use, disable), TOTP/backup units (fixed-clock windows, tamper),
  backup round-trip between two panels, sha pins + REQUIRE_SHA.
- Two v3 assertions updated for deliberate v5 contract changes
  (REQUIRE_SHA with built-in pins; wizard-rendered checklist
  ticks) — both carry pointer comments in `tests/test_v3.py`.
- Full suite: `bash tests/run_all.sh` → ALL TESTS PASS ×3
  consecutive runs (final gate, after all tree changes).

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
- [x] Round v4 (2026-12-09) — B1–B8 fixes, watchdog survival
      (heartbeat + dead-man), SNI pool, binary cache, UI polish,
      docs/REDEPLOY.md; tests/test_v4.py added (27 tests).
- [x] Round v5 (2026-12-09) — per-user management + pages, TOTP
      2FA, encrypted backup, SECURITY.md, built-in sha256 pins,
      setup wizard, README/CHANGELOG, railway.json; V5.md;
      tests/test_v5.py added (9 groups). Screenshots deferred
      (sandbox Chromium blocks local rendering — see V5.md).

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
- (v4, 2026-12-09) The v3 supervision test flaked because test
  panels shared the FIXED production decoy port 18081 and the test
  read /health single-shot. Rule: any process a test starts gets
  isolated ports for EVERY socket it binds (not just its main one),
  and every readiness check polls. The same collision was a real
  production bug (B1) — a flaky test is a bug report, not noise.
- (v4, 2026-12-09) The applied-settings filename is
  `panel-settings.json.applied` (suffix on the full name), not
  `panel-settings.applied.json` — a v4 regression test initially
  asserted the wrong name and failed against correct code. Rule:
  copy identifiers from the code, never from memory of the audit
  text.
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
