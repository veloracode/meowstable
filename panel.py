#!/usr/bin/env python3
"""MeowStable panel server (stdlib only).

Railway gives a service exactly one public HTTP port ($PORT). This process
owns it and does three small jobs:

  * GET /health            -> 200 "ok" (Railway healthcheck target)
  * decoy origin :18081    -> serves the static decoy site on loopback;
                              Telemt's WEB decoy (http_upstream) points here
  * everything else        -> relayed verbatim to Telemt's loopback WEB
                              listener (WEB_RELAY_PORT), adding a single
                              X-Forwarded-For address, as Telemt's WEB
                              guide requires of its TLS terminator.

The default Telemt WEB carrier is "https" (plain HTTP requests + long
polling), which this simple relay supports. WebSocket carriers are NOT
relayed here; they would need a terminator that preserves Upgrade headers
end-to-end (see worker/README.md).

No request data is logged beyond method/path/status lines to stderr.
"""
import http.client
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PANEL_PORT = int(os.environ.get("PANEL_PORT", "8080"))
WEB_RELAY_PORT = int(os.environ.get("WEB_RELAY_PORT", "18080"))
WEB_ENABLED = os.environ.get("WEB_ENABLED", "false").lower() in ("true", "1", "yes")
WEB_FQDN = os.environ.get("WEB_FQDN", "")
DECOY_DIR = os.environ.get("DECOY_DIR", "/app/decoy")
DECOY_PORT = 18081

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}


def load_decoy():
    try:
        with open(os.path.join(DECOY_DIR, "index.html"), "rb") as fh:
            return fh.read()
    except OSError:
        return b"<!doctype html><title>Notes</title><p>Under construction.</p>"


DECOY_HTML = load_decoy()


class DecoyHandler(BaseHTTPRequestHandler):
    """Loopback-only decoy origin for Telemt's WEB decoy."""

    def _serve(self):
        body = DECOY_HTML
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = _serve
    do_HEAD = _serve
    do_POST = _serve
    do_PUT = _serve
    do_DELETE = _serve

    def log_message(self, *args):
        pass


class PanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[panel] %s %s\n" % (self.command, self.path))

    def _send(self, status, body, content_type="text/plain; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle(self):
        if self.path == "/health" or self.path == "/health/":
            self._send(200, b"ok")
            return
        if not WEB_ENABLED:
            self._send(200, DECOY_HTML, "text/html; charset=utf-8")
            return
        self._relay()

    def _relay(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP and k.lower() != "host"
        }
        # The Cloudflare Worker (our real TLS terminator) sets
        # X-Forwarded-For to the client IP; keep its first entry. Only
        # fall back to the immediate peer when no header arrived.
        prior = self.headers.get("X-Forwarded-For")
        headers["X-Forwarded-For"] = (
            prior.split(",")[0].strip() if prior else self.client_address[0]
        )
        # Telemt selects the WEB vhost by Host; behind the Railway domain
        # the original Host is lost, so restore the public WEB hostname.
        if WEB_FQDN:
            headers["Host"] = WEB_FQDN
        conn = http.client.HTTPConnection("127.0.0.1", WEB_RELAY_PORT, timeout=300)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except OSError:
            self._send(502, b"Bad Gateway: WEB listener unavailable")
            return
        finally:
            conn.close()
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() not in HOP_BY_HOP and k.lower() != "content-length":
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = _handle
    do_HEAD = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle


def main():
    decoy = ThreadingHTTPServer(("127.0.0.1", DECOY_PORT), DecoyHandler)
    panel = ThreadingHTTPServer(("0.0.0.0", PANEL_PORT), PanelHandler)
    threading.Thread(target=decoy.serve_forever, daemon=True).start()
    sys.stderr.write(
        "[panel] listening on :%d (decoy origin on 127.0.0.1:%d, web=%s)\n"
        % (PANEL_PORT, DECOY_PORT, WEB_ENABLED)
    )
    panel.serve_forever()


if __name__ == "__main__":
    main()
