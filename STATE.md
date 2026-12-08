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
