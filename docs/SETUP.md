# MeowStable — operator setup checklist

Work top to bottom. Estimated total: 1–2 hours the first time, ~15
minutes for a rebuild (see the rebuild runbook in §8 and
`docs/REDEPLOY.md`).

> ⚠️ **Risk warning first.** Railway's Acceptable Use Policy prohibits
> operating proxies. Enforcement is real and account-level: workspaces
> have been restricted for exactly this workload, with no exception for
> private, single-user, low-traffic proxies. Cloudflare has likewise
> blocked Workers used as relays. This kit assumes you accept that any
> lane can be killed without warning, and is built so the *landing page*
> survives and the rebuild is quick. Do not run this on an account you
> cannot afford to lose.

---

## 0. Before you start

- [ ] A GitHub account (for the gist + watchdog repo).
- [ ] A Railway account you are willing to lose (see warning above).
- [ ] A Cloudflare account, and a domain whose DNS is on Cloudflare
      (Lane B only — skip Lane B entirely if you have no domain).
- [ ] A sponsor channel that is **public** (needed in step 6).
- [ ] Pick your core secret now — 32 hex chars. Generate one locally:
      `od -A n -t x1 -N 16 /dev/urandom | tr -d ' \n'`
      Write it down; it goes into Railway variables *and* the landing
      state file. If the two ever disagree, links break.
      (If you skip this, the entrypoint generates one on first boot and
      **persists it to the volume** (`$DATA_DIR/secret`, 0600), reusing
      it on later boots — read it from the first boot's log. It only
      changes if the volume is wiped.)
- [ ] Pick a **long, random `PANEL_PASSWORD`** (20+ chars, password
      manager). The panel is full control over the proxy; a short or
      reused password is the weakest link in the whole kit.
- [ ] **Enable two-factor authentication (2FA) on every account in
      this chain** — Railway, GitHub and Cloudflare. A taken-over
      account bypasses every other protection in this document.

## 1. Lane A — Railway deploy

- [ ] New Project → Deploy from GitHub repo (this repo) or Empty Service
      → Docker image built from this repo's `Dockerfile`.
- [ ] Service → Variables, set:
  - `USER_SECRET` = your 32-hex core secret from step 0
  - `PANEL_PASSWORD` = the long random password from step 0
  - `TLS_DOMAIN` = `www.microsoft.com` (default; see step 7 for how to
    choose and rotate)
  - `SPONSOR_ENABLED` = `false` for now (turn on in step 6)
  - `WEB_ENABLED` = `false` for now (turn on in step 3 if doing Lane B)
  - optional: `TELEMT_API_TOKEN` = a random Bearer token for Telemt's
    loopback Control API (the panel sends it automatically), and
    `REQUIRE_SHA` = `1` — the Telemt 3.5.17 checksums are pinned in
    `entrypoint.sh` (computed from the official release assets), the
    download is always verified against them, and `REQUIRE_SHA=1`
    additionally refuses to boot if a pin is ever missing.
- [ ] Service → Settings → Networking:
  - **TCP Proxy**: add, target port **3128**. Note the assigned domain
    and port (e.g. `example.proxy.rlwy.net` : `44321`) — these are what
    clients connect to; they stay stable unless you delete/recreate the
    TCP proxy.
  - **Public Networking (HTTPS domain)**: generate a domain for the
    service. Railway routes it to `$PORT`, where `panel.py` answers
    `/health` (the healthcheck in `railway.json` uses it).
- [ ] Set two more variables from the values you just got:
  - `PUBLIC_HOST` = the TCP proxy domain
  - `PUBLIC_PORT` = the TCP proxy port
- [ ] Redeploy. Open the service logs and confirm you see the printed
      `tg://proxy?...` links and no `ERROR` lines.
- [ ] Test from your phone on mobile data: add the **ee** link in
      Telegram and confirm it connects. This in-country test outranks
      every other check in this document.

**Cost & sleep on Railway Free (checked 2026-12-08).** The Free plan
now includes **$5/month** of usage credit (raised from $1 in Railway's
2026-12-04 changelog) — that credit is the whole budget; when it is
spent, services stop until the next month. Free services also **sleep
after ~5–10 minutes without outbound traffic** and wake on the next
request, so a first connection after an idle period can be slow, and
the watchdog's landing status may show wake-up latency. Whether an
inbound **TCP-proxy** connection wakes a sleeping service is
**unverified**: if it does not, Lane A on Free silently fails its
first connect after idle and needs an always-on (paid) plan. Date any
cost assumption — Railway has changed these terms before and can
again.

### 1b. (Optional) Publish your deployment as a Railway template

Once Lane A works end-to-end, you can freeze it into a one-click
template so the *next* deployment (yours, or a friend's) skips most
of step 1. This is an operator step in Railway's dashboard — a repo
cannot publish a template by itself. About five minutes:

- [ ] In the Railway project from step 1, open the project's
      template creation flow (project menu → create/publish a
      template from this project).
- [ ] In the template editor, keep the service as-is (it builds
      from `railway.json`: Dockerfile + `/health` healthcheck) and
      review the variables. Keep `USER_SECRET` and `PANEL_PASSWORD`
      as **required** variables the deployer fills in — never bake
      real values into a template. Mark `SPONSOR_ENABLED` and
      `WEB_ENABLED` as `false` defaults, matching step 1.
- [ ] Publish the template. Railway gives it a template page URL
      (`https://railway.com/template/<code>`). The template is
      effectively unlisted until you share that URL.
- [ ] Swap the README's Deploy button target from the repo-import
      link to your template URL, so future deploys start from the
      template instead.
- [ ] Still manual after a template deploy (Railway cannot define
      these repo-side): adding the TCP Proxy (target 3128), noting
      its domain/port into `PUBLIC_HOST`/`PUBLIC_PORT`, and the
      phone test. The template removes the build/variable typing,
      not the networking steps.

## 2. Landing gist

- [ ] Create a **public** gist containing one file named `landing.md`
      with any placeholder text. Note the gist id (the hex string in
      the URL).
- [ ] Copy `landing/landing_state.example.json` to
      `landing/landing_state.json` and fill in your real values:
      `core_secret`, `native_host` (= `PUBLIC_HOST`), `native_port`
      (= `PUBLIC_PORT`), `tls_domain`, `sponsor_channel`,
      `web_fqdn` (or `""` without Lane B), and `support_handle` (the
      Telegram handle users should ask for help — shown on the page).
      **This file contains the core secret — it is git-ignored; never
      commit it.**
- [ ] Render once locally and paste the result into the gist manually:
      `python3 landing/generate_landing.py landing/landing_state.json`
- [ ] Bookmark the gist URL. **This URL is the only thing you ever give
      to users.**

## 3. Lane B — Cloudflare Worker (optional, needs a domain)

- [ ] Choose the WEB hostname, e.g. `proxy.example.com`, DNS on
      Cloudflare.
- [ ] On Railway, set: `WEB_ENABLED` = `true`,
      `WEB_FQDN` = `proxy.example.com`. Redeploy.
      (The entrypoint resolves the hostname's public IP for Telemt's
      `public_addr`; if your DNS is not live yet, set `WEB_PUBLIC_IP`
      explicitly to the IP the name will resolve to.)
- [ ] Deploy the Worker exactly as in `worker/README.md` (dashboard
      paste is fine): set `ORIGIN_HOST` to the Railway HTTPS domain
      from step 1, add the Custom Domain = `WEB_FQDN`.
- [ ] Restart the Railway service, read the authoritative
      `tg://webproxy?...` link from the Telemt startup log, and put it
      in the landing state (`web_fqdn` is already there — the generator
      builds the standard root link; if Telemt's printed link differs,
      trust Telemt's).
- [ ] Test in Telegram by adding the WEB proxy (Desktop, or
      Android/iOS with an up-to-date Telegram app).

## 4. Watchdog

- [ ] Create a **private** GitHub repository containing this kit (the
      workflow needs to read `LANDING_STATE_JSON`, which contains the
      core secret — private is not optional).
- [ ] Repo → Settings → Secrets and variables → Actions, add:
  - `LANDING_STATE_JSON` — the full contents of your
    `landing/landing_state.json`
  - `GIST_TOKEN` — a GitHub token with **gist** scope
  - `GIST_ID` — the gist id from step 2
  - optional: `GIST_FILENAME` (default `landing.md`),
    `TG_BOT_TOKEN` + `TG_CHAT_ID` for down/up alerts
  - optional (Railway credit watch): `RAILWAY_API_TOKEN` +
    `RAILWAY_PROJECT_ID` + `RAILWAY_CREDIT_LIMIT_USD` (e.g. `5` on the
    free plan) — the watchdog then alerts once per month when the
    month's estimated usage crosses ~80% of the limit. If the usage
    cannot be measured, it stays silent rather than guessing.
- [ ] Actions tab → `watchdog` → Run workflow. Confirm the run succeeds
      and the gist now shows a fresh "Last checked" time.
- [ ] The schedule (every 30 min) takes it from there. An endpoint is
      only marked down after **2 consecutive** failed runs.
- [ ] Survival note: GitHub disables scheduled workflows after 60
      days without *repository* activity, and a gist-only watchdog
      creates none — so the workflow commits a `watchdog/heartbeat.txt`
      timestamp to its own repo whenever the last one is ~a week old.
      The watchdog also dead-man-alerts via Telegram if a run finds
      the previous run's heartbeat older than 36 h. Do not disable the
      heartbeat step.

## 5. Take stock

At this point you should have: a working native proxy, a landing gist
that self-updates, and (optionally) a WEB lane. Everything after this
is the sponsor.

## 6. Sponsored channel (@MTProxybot)

Read this carefully — it is the step everyone gets wrong.

1. [ ] Open **@MTProxybot** → `/newproxy`.
2. [ ] When it asks for the address, send the host:port **exactly as
       clients use it**: `PUBLIC_HOST:PUBLIC_PORT` (the Railway TCP
       proxy endpoint, e.g. `example.proxy.rlwy.net:44321`).
3. [ ] When it asks for the secret, send the **plain 32-char core
       secret** — NOT the `ee…` FakeTLS secret from the client link.
       Sending the ee secret is the most common failure.
4. [ ] The bot returns an **ad tag** (32 hex). On Railway set:
       `AD_TAG` = that tag, `SPONSOR_ENABLED` = `true`. Redeploy.
       (This flips Telemt's `use_middle_proxy` on — the tag only
       travels via Telegram's middle-proxy layer.)
5. [ ] Back in @MTProxybot: `/myproxies` → select this proxy →
       **Set promotion** → send the sponsor channel as `@channel` or
       `t.me/channel`. The channel must be **public**. This bot-side
       step is separate from the tag and is **required** — a tag alone
       promotes nothing. (You can change the channel here later without
       touching the server.)
6. [ ] Wait **~1 hour** for Telegram to propagate the promotion.

### Verify the sponsor (do not skip)

- [ ] Use a Telegram account that is **not subscribed** to the sponsor
      channel — the sponsored channel is never shown to existing
      subscribers, so testing with your own account proves nothing.
- [ ] Connect through the **native** link (Lane A). Reconnecting is
      enough; the tag is server-side, the link does not change.
- [ ] The channel should appear pinned at the top of the chat list,
      labelled as sponsored, while the proxy is on.
- [ ] Judge WEB-lane sponsor delivery separately: it is best-effort
      and may never render. That is expected, not a misconfiguration.

## 7. SNI (FakeTLS domain) — choosing and rotating

The `ee` link embeds `TLS_DOMAIN` as its SNI. Pick a domain that:

- serves TLS 1.3 with a real, valid certificate,
- does **not** redirect to another domain,
- is not a bank / government / payment site,
- is reachable and unremarkable on your users' ISPs,
- is **not** `www.cloudflare.com` — Cloudflare's CDN was measured
  throttled on every major Iranian ISP through Nov 2026, and the domain
  is an over-used tell whose IPs are published CDN ranges.

There is no published per-ISP safe list; treat SNI choice as
test-and-rotate:

**Rotation runbook** (when ee links die on an ISP):

1. Pick the next candidate domain by the criteria above.
2. **First, preserve the old domain:** add the current `TLS_DOMAIN` to
   `TLS_DOMAINS` (Railway variable, or the panel's «دامنه‌های SNI
   اضافه» field). Telemt then serves ee links for both domains at
   once (`[censorship] tls_domains`), so existing ee links keep
   working after the primary changes — this is the soft landing;
   `unknown_sni_action = "mask"` is only the second net.
3. Set `TLS_DOMAIN` on Railway, redeploy.
4. Update `tls_domain` in `landing/landing_state.json` **and** in the
   `LANDING_STATE_JSON` secret.
5. Run the watchdog once manually — the gist now carries fresh ee
   links. (Without step 2, old ee links are dead by design; `dd`
   links and the WEB link are unaffected either way.)
6. Re-test in-country on the affected ISP before announcing.

## 8. Rebuild-from-scratch runbook (host killed the service)

The design assumption: this *will* happen. The gist URL never changes.

1. [ ] New Railway account/project (or another Docker host with one
       public TCP port + one HTTP port).
2. [ ] Deploy this repo; set the **same** variables as before —
       crucially the same `USER_SECRET` and `TLS_DOMAIN`, so existing
       `dd` links survive. Only `PUBLIC_HOST`/`PUBLIC_PORT` change.
3. [ ] Update `native_host`/`native_port` in the landing state + the
       `LANDING_STATE_JSON` secret; run the watchdog once. The gist now
       points at the new endpoint.
4. [ ] If the public host:port changed, the @MTProxybot registration
       died with the old endpoint: repeat step 6 (new `/newproxy`, new
       tag, update `AD_TAG`, Set promotion again).
5. [ ] Announce via the sponsor channel: "links updated, same page."

## 9. Ongoing duties (the whole list)

- Check the watchdog is running (Actions tab) every week or two.
- If you add any spare lane or extra host with a renewal or login
  requirement, calendar it — silent expiry is the top killer.
- After any Telemt version bump (edit the two pinned lines at the top
  of `entrypoint.sh`), re-run `tests/run_all.sh` and re-test in-country
  before announcing.

## Troubleshooting quick table

| Symptom | Likely cause |
| --- | --- |
| Sponsor never shows | Tested as a subscriber; Set promotion skipped; ee secret sent to the bot; < 1 h elapsed; tested only via WEB link |
| ee links dead, dd works | SNI blocked on that ISP → rotate (step 7) |
| All links dead after restart | The volume was wiped or `USER_SECRET` changed → the persisted/generated secret no longer matches the distributed links; restore the original secret (step 0) |
| Telemt exits at startup | Bad env value — the entrypoint prints `ERROR:` with the reason |
| WEB link fails, native fine | Worker `ORIGIN_HOST` wrong, or Custom Domain ≠ `WEB_FQDN`, or service not restarted after enabling WEB |
| Gist not updating | Watchdog secrets missing/expired; check the Actions run log |
