# MeowStable — hostile review log

Review date: 2026-12-08. Scope: `entrypoint.sh`, `panel.py`,
`watchdog/check.py`, `landing/generate_landing.py`, `worker/worker.js`,
`.github/workflows/watchdog.yml`, `Dockerfile`.

Method: an independent review from the Runcrate model
`openai/gpt-oss-120b` (6 of 7 files), attempts to obtain a second
model's review from three further Runcrate models (all
capacity-refused — see "Second-model attempts" below), and a full
self re-read. **Every** finding was verified against the code (and,
where claimed behaviour mattered, by running it) before acting.
Verdicts: CONFIRMED (fixed) / REJECTED (false positive or by design,
with the reason).

---

## Confirmed and fixed

### C1. watchdog: plain-HTTP checks always returned "down" — self
`http_check` passed `context=None` to `http.client.HTTPConnection`,
which raises `TypeError` (verified live); the blanket `except` turned
it into a permanent `False`, so any `http://` panel URL would be
reported down forever and alert. Fixed by constructing the connection
class without `context` for plain HTTP. Regression test: live local
HTTP server in `tests/test_watchdog.py`.

### C2. watchdog: transition alerts re-fired every run in Actions — self
The workflow rewrites `landing_state.json` from a secret on every run,
so its `status` block is stale input, while only the fail counters
were persisted. Comparing transitions against the stale status
re-fired the same up→down transition (and Telegram alert) every
30 minutes for as long as an endpoint stayed down. Fixed: the last
decided status per endpoint is persisted in the watchdog state file
(`_status` key) and used as the transition baseline. Regression test:
simulated Actions runs (state rewritten from a pristine copy each run)
assert the transition fires exactly once.

### C3. watchdog: empty `GIST_FILENAME` broke gist publishing — gpt-oss (workflow F3)
The workflow exports `GIST_FILENAME` even when the optional secret is
unset (present-but-empty); `os.environ.get("GIST_FILENAME", "landing.md")`
then returned `""` and the gist PATCH was rejected. Fixed with
`os.environ.get("GIST_FILENAME") or "landing.md"`. Regression test in
`tests/test_watchdog.py` (stubbed `patch_gist`).

### C4. entrypoint: TOML injection / invalid TOML via env strings — gpt-oss (entrypoint F3/F4/F5) + self
`PUBLIC_HOST` had no validation at all and `TLS_DOMAIN` / `WEB_FQDN`
validation let `"` through. Verified by running the generator:
`PUBLIC_HOST='evil"\n[general]\n…'` injected arbitrary TOML lines, and
`TLS_DOMAIN='a.b"x'` produced `tls_domain = "a.b"x"` (unparseable).
Fixed: a strict `valid_hostname` (ASCII LDH labels) now guards
`TLS_DOMAIN`, `PUBLIC_HOST` and `WEB_FQDN`. Regression tests in
`tests/test_entrypoint.py`.

### C5. entrypoint: ports accepted out of range — gpt-oss (entrypoint F7) + self
Ports were checked numeric-only; `MTPROXY_PORT=99999` generated
`port = 99999`, which Telemt (u16) rejects at startup → crash loop.
Fixed: `check_port` enforces 1–65535 for `MTPROXY_PORT`, `PANEL_PORT`,
`PUBLIC_PORT`, `WEB_PORT`. Regression tests in `tests/test_entrypoint.py`.

### C6. entrypoint: `getent hosts` could return IPv6 first — gpt-oss (entrypoint F8) + self
With `WEB_PUBLIC_IP` unset, the first `getent hosts` answer was used
as the IPv4 `public_addr`; on dual-stack names (e.g. behind
Cloudflare) an AAAA record can sort first, and the IPv4 check then
aborted a valid deployment. Fixed: resolve with `getent ahostsv4`
(verified working in the generate-only flow).

### C7. panel: query string (WEB capabilities) written to the log — gpt-oss (panel F3) + self
`log_message` logged `self.path` verbatim. Demonstrated live: a
request to `/api/v1/bridge?bridge=SECRETTOKEN123` put the token in
stderr, contradicting the module's own no-secrets-in-logs contract.
Fixed: only the query-free path is logged. Regression test in
`tests/test_panel.py`.

### C8. panel: chunked request bodies dropped, keep-alive desynced — self
`_relay` read only `Content-Length`; a `Transfer-Encoding: chunked`
body was forwarded empty and its unread bytes were then parsed as new
request lines on the same connection (demonstrated live: phantom
requests in the log). Fixed: the panel de-chunks chunked bodies
itself and forwards them with a correct `Content-Length`. Regression
test in `tests/test_panel.py`.

### C9. panel: malformed `Content-Length` crashed the handler — gpt-oss (panel F4)
`int(self.headers.get("Content-Length"))` raised `ValueError` on a
non-numeric header, killing the request thread with a traceback
instead of answering. Fixed: invalid/negative lengths get a 400 via
the new `BodyError` path. Regression test in `tests/test_panel.py`.

### C10. panel: unbounded request-body buffering — gpt-oss (panel F5)
The relay buffered the full declared body in memory with no limit; a
public endpoint could be made to allocate attacker-controlled
amounts of RAM. Fixed: 64 MiB cap (far above any MTProto carrier
frame) with a 413 response, applied to both the `Content-Length` and
chunked paths.

### C11. landing: `-o` after/before the state path misparsed — self
The old parser collected every non-flag token as positional, so
`generate_landing.py -o out.md state.json` tried to open `out.md` AS
the state file (verified: `FileNotFoundError`). Fixed with a proper
token walk. Regression tests in `tests/test_landing.py`.

### C12. landing: broken links published silently — self + gpt-oss (landing F1/F2, narrowed)
`build_links` emitted an `ee` link with an empty domain hex when
`tls_domain` was missing, and took host/port verbatim, so an operator
typo (space, `&`, out-of-range port) silently published broken or
misleading links to the gist. Fixed: missing `tls_domain` raises, and
host/port/FQDN values are validated (`valid_host` / `valid_port`)
before any link is built. Regression tests in `tests/test_landing.py`.
(The reviewers' XSS framing is rejected — see R9 — the confirmed
defect is silent breakage, not injection.)

### C13. workflow: overlapping runs could double-decide — self
Two overlapping watchdog runs would restore the same counters, decide
the same transition and double-fire alerts. The workflow now declares
a `concurrency` group (`cancel-in-progress: false` = queue, never
overlap). (gpt-oss's workflow F1 claimed the opposite semantics for
this setting; see R12.)

### C14. entrypoint: /health unavailable during the Telemt download — self
`panel.py` (which owns `/health`) started only after the Telemt
download; a slow or blocked GitHub download left the service without
a health endpoint for Railway's whole check window. Fixed: the panel
starts before the download block. Same design, safer order.

### C15. docs/comment drift — self
`panel_url` was honoured by the watchdog but documented nowhere;
added to the state-schema docstring in `landing/generate_landing.py`.
The Dockerfile header claimed the download is "checksum-verified"
while `TELEMT_SHA256` ships empty; wording corrected to match the
entrypoint's actual behaviour.

---

## Rejected findings (verified false positives / by design)

### From gpt-oss — entrypoint.sh
- **R1 (F1/F2) "USER_SECRET and client links printed to logs = leak."**
  By design, and the kit's documented contract: the entrypoint prints
  the links ONCE so the operator can distribute them; the secret's
  whole purpose is to be shared with the proxy's users, and anyone
  who can read the service's logs can already read its env vars.
- **R2 (F6) libc detection picks the wrong binary.** The shipped image
  is Debian (glibc); the musl branch triggers only if a musl loader is
  actually present. The scenario's Alpine loader path is also wrong
  (Alpine keeps it in `/lib`, which is what is tested).
- **R3 (F9) DATA_DIR fallback logs the wrong path.** Reading the code:
  `CONFIG_PATH` is computed AFTER the fallback reassignment, so the
  logged path is the real one. Premise contradicted by the file.
- **R4 (F10) chmod 600 breaks Telemt under a different UID.** The image
  has no `USER` switch and no telemt user; entrypoint and Telemt run
  as the same user via `exec`.
- **R5 (F11) `find … -name telemt` may run a stray file.** The tarball
  comes from the pinned upstream release over HTTPS, with the
  `TELEMT_SHA256` pinning path documented; a compromised release
  compromises the real binary equally. No added risk from `find`.
- **R6 (F12) panel unsupervised.** Railway's healthcheck on `/health`
  plus `restartPolicyType = ON_FAILURE` (railway.toml) is the
  supervisor; a dead panel fails the healthcheck and the service is
  restarted. (The real ordering issue in this area is C14.)
- **R7 (F13) UTF-8 TLS_DOMAIN breaks the `ee` hex.** `od` hex-encodes
  raw bytes, which is exactly what an `ee` secret carries; and after
  C4, non-ASCII domains are rejected up front anyway.

### From gpt-oss — panel.py
- **R8 (F1) `int(PANEL_PORT)` crashes on non-numeric env.** The
  entrypoint validates all ports numeric before launching the panel;
  in the production path the value cannot be non-numeric, and a loud
  startup crash on a hand-set bad value is acceptable behaviour.
- **R9 (F2) DECOY_DIR arbitrary file read.** `load_decoy` only ever
  opens `<DECOY_DIR>/index.html` — a fixed filename under an
  operator-set directory of public decoy content. Not arbitrary read.
- **R10 (F6/F7) CRLF header injection via forwarded headers / Host.**
  Verified live: Python's `http.client.putheader` raises
  `ValueError: Invalid header value` for CR/LF in values, so the
  injected header never reaches the wire; parsed request headers
  cannot contain bare CR/LF by construction.
- **R11 (F8) response body read fully into memory.** The upstream is
  Telemt's WEB listener: responses are MTProto carrier frames and
  small decoy pages, not file downloads. Read-all is the documented
  simple-relay design; the attacker-controlled direction (request
  bodies) is capped by C10.
- **R12 (F9) upstream reason phrase enables response splitting.**
  Verified: `http.client` parses the status line as a single line, so
  `resp.reason` can never contain CR/LF.
- **R13 (F10) Telemt might bind IPv6 loopback.** The config this kit
  generates pins the WEB listener to `127.0.0.1` explicitly.

### From gpt-oss — landing/generate_landing.py
- **R14 (F4) Markdown/status injection → XSS on the gist.** GitHub's
  Markdown pipeline sanitises HTML (`<script>` does not execute), and
  every interpolated field is operator-authored; the watchdog itself
  only writes enum status values. No XSS path.
- **R15 (F5) printing the landing to stdout leaks the secret.** The
  landing page IS the product: a public gist whose links are meant to
  be shared. The watchdog prints it only in its documented dry-run
  mode (no gist credentials set).
- **R16 (F6) uncaught exceptions on a missing/corrupt state file.**
  Failing loudly is the kit's stated pattern for the generator; the
  watchdog (the automated caller) reads state via its own
  error-tolerant `read_json` and exits 1 with a message.
- **R17 (F3/F7/F8/F9).** Bare-IPv6 `server=` links are outside the
  kit's deployment model (Railway assigns DNS names; the entrypoint
  rejects `:` in hosts too). The "≈255-byte Telegram link limit" is
  invented — production `ee` links exceed it routinely. `-o` writing
  where the operator points it is the tool's purpose. And 32 hex
  chars ARE exactly 16 bytes; an all-zero secret is valid hex that
  Telemt accepts (strength is the operator's choice).

### From gpt-oss — worker/worker.js
- **R18 (F1) client Host header forwarded to origin.** The Fetch API
  derives `Host` from the request URL; it is a forbidden header and
  cannot be overridden from a Worker. panel.py additionally restores
  `Host` to `WEB_FQDN` before Telemt sees the request.
- **R19 (F2) `?bridge=` exposes origin admin endpoints.** There is no
  admin surface behind the relay: the origin is panel.py → Telemt's
  WEB listener, which answers unauthenticated paths with its decoy.
  The routing rule mirrors Telemt's own WEB surface.
- **R20 (F3/F4) placeholder / unvalidated ORIGIN_HOST.** A documented
  configure-before-deploy constant in the operator's own file, not
  runtime input; an unedited placeholder fails loudly at deploy time.
- **R21 (F5/F6) forwarded Authorization/Cookie, unsanitised
  CF-Connecting-IP.** The origin is the operator's own Telemt (header
  forwarding is the relay's job; Telemt ignores unknown headers), and
  `CF-Connecting-IP` is set by Cloudflare's edge, not by clients;
  panel.py takes only its first entry.
- **R22 (F7/F8) 30 s truncation, redirect leaks the Railway host.**
  The workload is MTProto carrier frames, not bulk uploads; and the
  `*.up.railway.app` domain is the service's public HTTPS domain (it
  is even an optional published field, `panel_url`), not an internal
  secret.

### From gpt-oss — .github/workflows/watchdog.yml
- **R23 (F1) `cancel-in-progress: false` contradicts the comment.**
  The model has the semantics backwards: a `concurrency` group
  serialises runs either way; `false` queues the newer run instead of
  cancelling the running one. Overlap is impossible within a group.
- **R24 (F2) run_id cache key "never reliably restored".** Key =
  unique per run + `restore-keys` prefix is the standard documented
  pattern for rolling state: restore picks the NEWEST matching entry,
  i.e. the previous run's counters. Entries are a few hundred bytes;
  GitHub evicts unused caches after 7 days, and this one is used
  every 30 minutes.
- **R25 (F4) LANDING_STATE_JSON written to a workspace file.** That is
  the documented design (check.py consumes a state file); the
  workflow header and SETUP both require the watchdog repo to stay
  PRIVATE for exactly this reason. No step prints, commits or uploads
  the file.
- **R26 (F5) empty Telegram vars crash the run.** check.py guards
  with `if transitions and tg_token and tg_chat:` — empty strings are
  falsy and `send_telegram` is never called.
- **R27 (F6) `permissions: contents: read` blocks gist updates.** The
  gist is updated with the `GIST_TOKEN` PAT from secrets, not with
  `GITHUB_TOKEN`; `contents: read` is exactly what checkout needs.

### From gpt-oss — Dockerfile
- **R28 (F2/F3) EXPOSE 3128 conflicts with Railway's $PORT.** The
  model conflates two distinct Railway features: the HTTP domain
  serves `$PORT` (owned by panel.py) and the TCP proxy targets
  Telemt's 3128. `EXPOSE` is documentary and routes nothing.
- **R29 (F5/F6) COPY decoy/ and missing .dockerignore leak secrets.**
  `decoy/` is public content by definition, and only the three named
  paths are copied — build-context files never enter the image.
- **R30 (F7) apt lists not cleaned.** They are: the same RUN line ends
  with `rm -rf /var/lib/apt/lists/*`.
- **R31 (F8) no HEALTHCHECK.** Railway uses `healthcheckPath` from
  railway.toml; a Dockerfile HEALTHCHECK would be ignored there, and
  Telemt runs as PID 1 via `exec`, so its death ends the container
  and Railway's ON_FAILURE policy restarts it.
- **R32 (F1/F4) runs as root; unpinned apt packages.** Accepted
  trade-offs for this kit: the entrypoint must install the binary to
  /usr/local/bin and write the (root-owned) Railway volume, and the
  container is single-purpose with no internal privilege boundary.
  Debian version pinning rots (pinned versions vanish from the
  archive and break the build); the base image tag is the pin.

---

## Second-model attempts (DeepSeek / GLM / Qwen) — capacity-refused

The task called for reviews from at least two different models.
`openai/gpt-oss-120b` completed full reviews of 6 of the 7 files
(all but `watchdog/check.py`). The other three free Runcrate models —
`deepseek-ai/DeepSeek-V4.1-Flash`, `zai-org/GLM-5.3-Flash` and
`Qwen/Qwen3.8-Flash` — were each attempted on every file with 8
retries per file across several runs on 2026-12-08 (evening, Tehran).
**Every** request was refused with HTTP 529 ("Free capacity is full
right now") from the free pool; not one produced a review. The
gpt-oss attempt on `watchdog/check.py` hit the same wall, so that
file's external coverage is the gpt-oss review of the workflow that
drives it (which produced C3) plus the self re-read (which produced
C1 and C2). This is recorded as an open gap, not papered over: a
re-run of the same per-file review prompts when the free pool has
capacity closes it. No finding in this log depends on the missing
reviews.

Note on the gpt-oss workflow review: it ran against the workflow
file AFTER the C13 concurrency block was added, and its F1 (logged
as R23) is a misreading of that block.

## Subtraction pass (after fixes)

Re-checked every addition for removability: `valid_hostname` /
`check_port` (entrypoint), `BodyError` + de-chunker + body cap
(panel), the `_status` baseline (watchdog), `valid_host` /
`valid_port` (landing), the concurrency block (workflow) and the
new `tests/test_panel.py` are all load-bearing for a confirmed fix
or its regression test. Nothing else was added. Nothing removable
found.

## Test evidence after fixes

`bash tests/run_all.sh` → **ALL TESTS PASS**, including new
regression coverage:

- `tests/test_entrypoint.py` — TOML-injection values for
  `PUBLIC_HOST` / `TLS_DOMAIN` / `WEB_FQDN` rejected; out-of-range
  `MTPROXY_PORT` / `PUBLIC_PORT` rejected (C4, C5).
- `tests/test_landing.py` — missing `tls_domain` raises; bad host /
  port / FQDN values raise; `-o` works in both positions (C11, C12).
- `tests/test_watchdog.py` — plain-HTTP `http_check` returns True
  against a live local server (C1); simulated Actions runs fire the
  down-transition exactly once (C2); empty `GIST_FILENAME` falls back
  to `landing.md` (C3).
- `tests/test_panel.py` (new) — `/health` 200; relay reaches the
  upstream with `Host` restored; chunked body arrives de-chunked and
  intact; malformed `Content-Length` gets a 400 and the panel stays
  healthy; the logged path never contains the query string (C7–C10).
