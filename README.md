# MeowStable

A small, honest kit for running a **personal Telegram MTProto proxy** on
free hosting — designed to *stay up*, and to be *rebuildable in minutes*
when (not if) a free host kills it.

It wraps [Telemt](https://github.com/telemt/telemt) (pinned to 3.5.17),
the most actively maintained open-source MTProxy implementation, with:

- a container that configures itself from environment variables,
- a Cloudflare Worker that fronts Telemt's WEB mode,
- a landing page in a GitHub Gist that always carries fresh links,
- a watchdog that checks the endpoints and updates that page.

## Architecture

```
                        ┌────────────────────────────────────────────┐
   Telegram apps        │  Railway service (Dockerfile + entrypoint) │
   ── native ee/dd ───► │  TCP proxy ─► Telemt :3128                 │
   (Lane A)             │  HTTPS domain ─► panel.py :$PORT           │
                        └────────────────────────────────────────────┘
   Telegram Desktop     ┌────────────────────────────────────────────┐
   ── WEB (Lane B) ───► │  Cloudflare Worker (TLS termination)       │
                        │    ─► Railway HTTPS domain ─► panel.py     │
                        │    ─► Telemt WEB listener :18080           │
                        └────────────────────────────────────────────┘

   Users always open ONE link: the gist landing page.
   GitHub Actions watchdog (every 30 min) ── PATCH ─► the gist.
```

The one idea that matters: **links die, the landing page must not.**
Hosts get banned, ports change, SNI domains get blocked — the gist URL
is the only thing users bookmark, and the watchdog keeps its contents
fresh.

## Quick start

Follow **[docs/SETUP.md](docs/SETUP.md)** in order. It covers:

1. Railway deploy (env vars, TCP proxy on 3128, HTTPS domain),
2. Cloudflare Worker deploy for the WEB lane,
3. Creating the gist landing page,
4. Watchdog secrets,
5. Registering with @MTProxybot and setting the sponsored channel,
6. Verifying the sponsor actually shows (native link, non-subscriber,
   ~1 hour),
7. SNI choice and rotation, and a rebuild-from-scratch runbook.

## Repository layout

| Path | What |
| --- | --- |
| `Dockerfile`, `entrypoint.sh`, `panel.py` | Lane A image: downloads pinned Telemt, generates `telemt.toml` from env, serves `/health` + WEB relay |
| `telemt.toml.example` | Annotated reference config (Telemt 3.5.17 schema) |
| `railway.toml` | Railway build + healthcheck |
| `worker/` | Lane B Cloudflare Worker + deploy guide |
| `landing/` | Landing-page generator + state file format |
| `watchdog/`, `.github/workflows/watchdog.yml` | Scheduled health checks + gist updates |
| `decoy/` | The believable little website both lanes hide behind |
| `tests/` | Local checks — run `tests/run_all.sh` |

## Honest limits

- **Free tiers are revocable.** Railway's AUP prohibits proxies;
  Cloudflare has blocked Worker relays before; every free plan in this
  design can change or vanish. MeowStable's answer is a fast, rehearsed
  rebuild — not stealth, and not a promise.
- **No longevity guarantee.** We found no published report of *any*
  free-host MTProxy living 3+ months untouched. Expect maintenance.
- **Sponsored channel is a native-lane feature.** Over the WEB lane its
  delivery is best-effort (see `worker/README.md`).
- **Scale is personal.** This is sized for one operator and a handful of
  users, not for public proxy lists.
- A national-level shutdown defeats every design in this class.

## License

The MeowStable kit's own code is **MIT** (see `LICENSE`).

**Telemt itself is NOT MIT.** Telemt is downloaded at deploy time from
its own repository and remains under its own license (see
`LICENSING.md`/`LICENSE` in the Telemt release). Nothing in this kit
redistributes Telemt.
