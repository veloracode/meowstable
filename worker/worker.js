// MeowStable — Lane B: Cloudflare Worker WEB bridge.
//
// Telegram Desktop's WEB proxy type talks HTTPS/WSS to this Worker's
// hostname. The Worker is only a TLS terminator + relay: it forwards
// Telemt WEB traffic to the Railway origin (panel.py -> Telemt WEB
// listener) and serves a small decoy site for everything else, so the
// hostname looks like an ordinary blog to a casual visitor or scanner.
//
// No secrets are handled or logged here: WEB capabilities are bearer
// tokens inside the relayed requests themselves, and this code never
// inspects request bodies.

// ---------------------------------------------------------------------------
// CONFIGURE THESE TWO VALUES before deploying (see worker/README.md).
// ORIGIN_HOST: the Railway HTTPS domain of your MeowStable service
//              (the domain that serves $PORT, WITHOUT https://).
// RELAY_ALL:   false = relay only Telemt WEB routes, serve the decoy for
//              the rest. true = relay everything and let Telemt's own
//              decoy answer unauthenticated traffic (the behaviour
//              Telemt's WEB guide prefers; the decoy below then goes
//              unused).
// ---------------------------------------------------------------------------
const ORIGIN_HOST = "REPLACE-ME.up.railway.app";
const RELAY_ALL = false;

const DECOY_HTML = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mira's Field Notes</title>
<style>
  body { font-family: Georgia, serif; max-width: 42rem; margin: 3rem auto; padding: 0 1rem; color: #2b2b2b; line-height: 1.6; }
  h1 { font-size: 1.6rem; } h2 { font-size: 1.15rem; margin-top: 2rem; }
  .meta { color: #777; font-size: .85rem; } a { color: #315c8c; }
</style>
</head>
<body>
<h1>Mira's Field Notes</h1>
<p class="meta">Small observations on gardening, weather, and slow mornings.</p>
<h2>December — first frost</h2>
<p>The rosemary survived the first frost again, which it has no business
doing. I have started bringing the lemon tree in at night. The cat has
opinions about this and expresses them at 5 a.m.</p>
<h2>November — rain ledger</h2>
<p>Rain on the 3rd, 4th, 9th, and most of the 17th. The path to the shed
is a stream again. I keep meaning to fix the gutter above the porch;
the gutter keeps meaning to be fixed next spring.</p>
<h2>October — last tomatoes</h2>
<p>Picked the final tomatoes and made the usual too-sweet sauce. Notes
for next year: fewer plants, more patience, labels that survive rain.</p>
<p class="meta">&copy; Mira — written by hand, published rarely.</p>
</body>
</html>`;

function isWebTraffic(url, request) {
  if (RELAY_ALL) return true;
  // Telemt WEB routes (root base_path): the bridge document at / carries
  // a ?bridge= capability; carrier traffic lives under /api/v1/.
  if (url.pathname.startsWith("/api/v1/")) return true;
  if (url.searchParams.has("bridge")) return true;
  if ((request.headers.get("Upgrade") || "").toLowerCase() === "websocket") {
    return true;
  }
  return false;
}

export default {
  async fetch(request) {
    const url = new URL(request.url);

    if (!isWebTraffic(url, request)) {
      return new Response(DECOY_HTML, {
        status: 200,
        headers: { "Content-Type": "text/html; charset=utf-8" },
      });
    }

    const originUrl = new URL(url.pathname + url.search, `https://${ORIGIN_HOST}`);
    const headers = new Headers(request.headers);
    // Telemt wants exactly one X-Forwarded-For address from its
    // terminator: the real client IP Cloudflare saw.
    const clientIp = request.headers.get("CF-Connecting-IP");
    if (clientIp) headers.set("X-Forwarded-For", clientIp);
    headers.delete("CF-Connecting-IP");
    headers.delete("CF-IPCountry");
    headers.delete("CF-Ray");
    headers.delete("CF-Visitor");

    const init = { method: request.method, headers, redirect: "manual" };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = request.body;
    }
    // Returning the fetch() response directly also pairs WebSocket
    // upgrades (101) end-to-end.
    return fetch(originUrl.toString(), init);
  },
};
