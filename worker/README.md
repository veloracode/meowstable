# Lane B — Cloudflare Worker WEB bridge

Telegram Desktop's **WEB** proxy type cannot talk to Telemt directly:
Telemt's WEB mode expects a TLS terminator in front of it. This Worker is
that terminator. It serves your public WEB hostname on Cloudflare,
relays Telemt WEB traffic to the Railway origin, and shows a small decoy
blog to everyone else.

```
Telegram Desktop --HTTPS/WSS--> Cloudflare Worker (this file)
                                   |  https, X-Forwarded-For = client IP
                                   v
                        Railway HTTPS domain -> panel.py -> Telemt WEB
                        listener (127.0.0.1:18080) -> Telegram
```

## Deploy

You need: Lane A already running on Railway with `WEB_ENABLED=true` and
`WEB_FQDN` set to the hostname you will use here (e.g.
`proxy.example.com`), and that hostname's DNS managed by Cloudflare.

### Option 1 — dashboard paste (simplest)

1. Cloudflare dashboard → Workers & Pages → Create → Worker.
2. Name it something neutral (e.g. `field-notes`), deploy the placeholder.
3. Edit code → delete the placeholder → paste all of `worker.js`.
4. At the top of the file set `ORIGIN_HOST` to your Railway HTTPS domain
   (the `*.up.railway.app` domain of the MeowStable service, no scheme).
5. Save and deploy.
6. Worker → Settings → Domains & Routes → add a **Custom Domain**:
   exactly the `WEB_FQDN` you set on Railway. Cloudflare issues the
   certificate automatically.
7. Restart the Railway service once (Telemt resolves/validates the vhost
   at startup) and take the authoritative `tg://webproxy` link from the
   Telemt startup log.

### Option 2 — wrangler

```bash
npm install -g wrangler
wrangler login
# create wrangler.toml next to worker.js:
#   name = "field-notes"
#   main = "worker.js"
#   compatibility_date = "2026-01-01"
#   routes = [{ pattern = "proxy.example.com", custom_domain = true }]
wrangler deploy
```

(Still edit `ORIGIN_HOST` at the top of `worker.js` first.)

## How routing works

- Requests to `/api/v1/*`, requests carrying a `?bridge=` capability,
  and WebSocket upgrades are relayed to the origin with
  `X-Forwarded-For` set to the real client IP (Telemt requires exactly
  one such address from its terminator).
- Everything else gets the decoy blog embedded in `worker.js`.
- Set `RELAY_ALL = true` in `worker.js` to relay *all* paths instead and
  let Telemt's own decoy (the `decoy/` site, served by panel.py) answer
  unauthenticated traffic. Telemt's WEB guide prefers full-scope routing
  because it keeps authenticated and ordinary behaviour indistinguishable
  at the origin; the split mode exists because it is simpler to reason
  about and the decoy is identical either way.

## Honest limitations

- **Sponsored channel over WEB is best-effort.** The ad tag travels via
  Telegram's middle-proxy layer; operators report the sponsored channel
  reliably appears on the *native* link, while WEB delivery is not
  guaranteed. Do not judge the sponsor setup by the WEB link — test on
  the native link, with an account that is not already subscribed.
- Cloudflare may throttle or block `*.workers.dev` hostnames in some
  networks (measured in Iran, Nov 2026). Use a **custom domain**, never
  the `workers.dev` subdomain, for anything you hand to users.
- The Worker is a relay, not a cache: nothing is stored, and WEB session
  capabilities in relayed requests are never logged by this code.
