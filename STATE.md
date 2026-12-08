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
