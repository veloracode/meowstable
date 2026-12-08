#!/usr/bin/env python3
"""Panel server test: runs panel.py as a subprocess against a dummy
upstream and checks the relay behaviors the review pinned down:

  * /health answers 200 "ok".
  * The access log never contains the query string (WEB capabilities
    travel in it and must not reach the logs).
  * A chunked request body is de-chunked and relayed intact (dropping
    it also desynchronised the keep-alive connection).
  * A malformed Content-Length gets a 400, not a crashed handler.
"""
import http.client
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "panel.py")

failures = []


def check(cond, label):
    print(("  ok  " if cond else " FAIL ") + label)
    if not cond:
        failures.append(label)


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Upstream(BaseHTTPRequestHandler):
    last = {}

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        Upstream.last = {
            "method": self.command,
            "path": self.path,
            "body": self.rfile.read(length) if length else b"",
            "host": self.headers.get("Host"),
        }
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b"ok")

    do_GET = _handle
    do_POST = _handle

    def log_message(self, *args):
        pass


def wait_for_health(port, proc, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status == 200:
                return True
        except OSError:
            time.sleep(0.1)
    return False


def main():
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    upstream_port = upstream.server_address[1]
    threading.Thread(target=upstream.serve_forever, daemon=True).start()

    panel_port = free_port()
    log_file = tempfile.NamedTemporaryFile(
        mode="w+b", suffix=".log", delete=False
    )
    env = dict(os.environ)
    env.update({
        "PANEL_PORT": str(panel_port),
        "WEB_RELAY_PORT": str(upstream_port),
        "WEB_ENABLED": "true",
        "WEB_FQDN": "web.example.com",
        "DECOY_DIR": os.path.join(ROOT, "decoy"),
    })
    proc = subprocess.Popen(
        [sys.executable, PANEL], env=env,
        stdout=log_file, stderr=log_file,
    )
    try:
        check(wait_for_health(panel_port, proc), "panel /health answers 200")

        # 1. Relay works and the query string stays out of the log.
        conn = http.client.HTTPConnection("127.0.0.1", panel_port, timeout=5)
        conn.request("GET", "/api/v1/bridge?bridge=SECRETTOKEN123")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        check(resp.status == 200, "relay GET reaches upstream")
        check(Upstream.last.get("host") == "web.example.com",
              "Host restored to WEB_FQDN for vhost selection")

        # 2. Chunked request body arrives de-chunked and intact.
        payload = b"chunked-carrier-payload-0123456789"
        conn = http.client.HTTPConnection("127.0.0.1", panel_port, timeout=5)
        conn.putrequest("POST", "/api/v1/carrier")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        conn.send(b"%x\r\n" % len(payload))
        conn.send(payload + b"\r\n")
        conn.send(b"0\r\n\r\n")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        check(resp.status == 200, "chunked POST relayed")
        check(Upstream.last.get("body") == payload,
              "chunked body de-chunked intact")

        # 3. Malformed Content-Length -> 400, handler survives.
        raw = socket.create_connection(("127.0.0.1", panel_port), timeout=5)
        raw.sendall(b"POST /api/v1/x HTTP/1.1\r\nHost: a\r\n"
                    b"Content-Length: abc\r\n\r\n")
        reply = raw.recv(4096).decode("latin-1")
        raw.close()
        check(" 400 " in reply.split("\r\n", 1)[0],
              "malformed Content-Length answered 400")
        check(wait_for_health(panel_port, proc, timeout=3),
              "panel still healthy after malformed request")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        upstream.shutdown()
        log_file.close()

    with open(log_file.name, "rb") as fh:
        log_text = fh.read().decode("utf-8", "replace")
    check("SECRETTOKEN123" not in log_text,
          "query-string capability never reaches the panel log")
    check("/api/v1/bridge" in log_text, "path (without query) is logged")

    if failures:
        print(f"test_panel: {len(failures)} FAILURE(S)")
        return 1
    print("test_panel: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
