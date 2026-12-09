# MeowStable — redeploy runbook (fresh Railway account, < 15 minutes)

Use this when the old Railway account/service is gone (AUP action,
exhausted credit, lost access) and the proxy must come back on a
**fresh** account. The design assumption is that this *will* happen
someday; everything user-facing survives because the gist URL never
changes and the core secret is reused.

**Before you start, have these ready** (from the old deployment):

- [ ] The **persisted core secret** — the `USER_SECRET` variable of
      the old service, or the contents of `$DATA_DIR/secret` from its
      volume. Reusing it is what keeps every distributed `dd` link
      (and the WEB link) working untouched.
- [ ] The **settings export** — panel → Settings → «دریافت خروجی
      تنظیمات» (`panel-settings-export.json`). It carries the SNI
      domain(s), sponsor tag and WEB settings (never the core secret).
- [ ] The old `PUBLIC_HOST:PUBLIC_PORT` is **dead** — do not reuse
      it. The new TCP proxy endpoint is the only thing that changes
      for users, and the landing page absorbs that change.

---

## The 15 minutes

**0:00–2:00 — Account**
1. Create the fresh Railway account (sign up, verify email).
2. Enable **2FA** on it immediately (and keep 2FA on the GitHub and
   Cloudflare accounts in the chain).

**2:00–5:00 — Project + first deploy**
3. New Project → **Deploy from GitHub repo** → your fork of this
   repo (`meowstable`). Railway builds the `Dockerfile`.
4. Service → Variables, set only the two secrets that cannot be
   imported later:
   - `USER_SECRET` = the persisted core secret from above
   - `PANEL_PASSWORD` = the panel password (same as before, or a new
     long random one)

**5:00–8:00 — Networking**
5. Service → Settings → Networking → **TCP Proxy**: add, target port
   **3128**. Note the new assigned domain + port.
6. **Public Networking**: generate an HTTPS domain for the service
   (this is the panel address).
7. Back in Variables, set `PUBLIC_HOST` = the new TCP proxy domain,
   `PUBLIC_PORT` = the new TCP proxy port. Redeploy.

**8:00–11:00 — Restore settings**
8. Open the panel on the new HTTPS domain, log in, go to Settings →
   «واردکردن تنظیمات از فایل» and import `panel-settings-export.json`.
   Save. (This restores `TLS_DOMAIN`, `TLS_DOMAINS`, `AD_TAG`,
   sponsor/WEB switches, support handle.)
9. Open the service logs: confirm the printed `tg://proxy?...` links
   show the **new** host:port and the **same** secret as before, with
   no `ERROR` lines.

**11:00–13:00 — Landing page**
10. In `landing/landing_state.json` (and the `LANDING_STATE_JSON`
    secret in the watchdog repo) update only `native_host` /
    `native_port` to the new endpoint. Secret, SNI and titles stay.
11. Watchdog repo → Actions → `watchdog` → **Run workflow**. Confirm
    the gist now shows the new endpoint and a fresh "Last checked".

**13:00–15:00 — Sponsor + WEB (if used)**
12. The @MTProxybot registration died with the old endpoint. Repeat:
    `/newproxy` → send the **new** `PUBLIC_HOST:PUBLIC_PORT` → send
    the **plain** 32-hex core secret → take the new ad tag → set
    `AD_TAG` in Variables (+ `SPONSOR_ENABLED=true`) → redeploy →
    `/myproxies` → **Set promotion** → your public channel.
    Propagation takes ~1 h; verify later with an account that is
    **not** subscribed to the channel.
13. Lane B only: in the Cloudflare Worker, update `ORIGIN_HOST` to
    the new Railway HTTPS domain. `WEB_FQDN` does not change, so the
    WEB link survives as-is.

## Verify (do not skip)

- [ ] Phone test on **mobile data** (in-country test outranks every
      other check): the old saved **dd** link connects; a fresh ee
      link from the landing page connects.
- [ ] The gist shows the new endpoint, both lanes up, fresh
      "Last checked".
- [ ] The panel doctor (dashboard → «بررسی سلامت») is all ✓.
- [ ] After ~1 h: sponsor visible from a non-subscriber account via
      the native link.
- [ ] Announce in the sponsor channel: «لینک‌ها به‌روز شد — همان
      صفحهٔ همیشگی» (links updated, same page as always).
