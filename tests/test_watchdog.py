#!/usr/bin/env python3
"""Watchdog test: dummy TCP listener up/down decisions + failure rule.

Starts a local TCP listener as the "native" endpoint, runs the watchdog
main() against a temp landing state, then kills the listener and checks
the 2-consecutive-failures rule: first failed run keeps the old status,
second marks it down.
"""
import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "watchdog_check", os.path.join(ROOT, "watchdog", "check.py")
)
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)

failures = []


def check(cond, label):
    print(("  ok  " if cond else " FAIL ") + label)
    if not cond:
        failures.append(label)


class Listener:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(5)
        self.stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        self.sock.settimeout(0.2)
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
                conn.close()
            except socket.timeout:
                continue
            except OSError:
                break

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop = True
        self.sock.close()


def main():
    tmp = tempfile.mkdtemp()
    state_path = os.path.join(tmp, "landing_state.json")
    watchdog_path = os.path.join(tmp, "watchdog_state.json")

    listener = Listener()
    state = {
        "title": "Test proxy",
        "core_secret": "00112233445566778899aabbccddeeff",
        "native_host": "127.0.0.1",
        "native_port": listener.port,
        "tls_domain": "www.microsoft.com",
        "status": {"native": "unknown"},
    }
    with open(state_path, "w") as fh:
        json.dump(state, fh)
    os.environ["LANDING_STATE"] = state_path
    os.environ["WATCHDOG_STATE"] = watchdog_path
    os.environ.pop("GIST_TOKEN", None)
    os.environ.pop("GIST_ID", None)

    with listener:
        rc = wd.main()
        check(rc == 0, "run 1 (listener up) exits 0")
        with open(state_path) as fh:
            after1 = json.load(fh)
        check(after1["status"]["native"] == "up", "listener up -> status up")
        check(bool(after1.get("last_checked")), "last_checked stamped")

    # Listener is now closed. Closing a listening socket from another
    # thread is not instantaneous (a blocked accept() holds it briefly),
    # so poll until connections are really refused before continuing.
    import time
    deadline = time.time() + 5
    while time.time() < deadline and wd.tcp_check("127.0.0.1", listener.port):
        time.sleep(0.1)
    check(not wd.tcp_check("127.0.0.1", listener.port),
          "listener port refuses connections after close")

    # Port now refuses connections: first failed run must keep "up".
    rc = wd.main()
    check(rc == 0, "run 2 (first failure) exits 0")
    with open(state_path) as fh:
        after2 = json.load(fh)
    check(after2["status"]["native"] == "up",
          "one failure does NOT mark down (2-failure rule)")

    rc = wd.main()
    with open(state_path) as fh:
        after3 = json.load(fh)
    check(rc == 0, "run 3 (second failure) exits 0")
    check(after3["status"]["native"] == "down",
          "two consecutive failures -> status down")

    with open(watchdog_path) as fh:
        counters = json.load(fh)
    check(counters.get("native") == 2, "fail counter persisted = 2")

    print("test_watchdog: regression — http_check over plain HTTP")
    # http_check used to pass context=None to HTTPConnection, which
    # raises TypeError; the blanket except turned that into a permanent
    # "down" for every http:// URL.
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class OkHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    http_srv = HTTPServer(("127.0.0.1", 0), OkHandler)
    http_port = http_srv.server_address[1]
    threading.Thread(target=http_srv.serve_forever, daemon=True).start()
    check(wd.http_check(f"http://127.0.0.1:{http_port}/health", 200) is True,
          "http_check returns True for a live plain-HTTP endpoint")
    http_srv.shutdown()

    print("test_watchdog: regression — Actions mode transition fires once")
    # In the GitHub Actions deployment the landing state file is
    # rewritten from a secret on EVERY run (its status block is stale),
    # while the watchdog state file persists via cache. The transition
    # baseline must come from the persisted file, or the same
    # up->down transition (and Telegram alert) re-fires every run.
    import contextlib
    import io
    import time

    tmp2 = tempfile.mkdtemp()
    state2_path = os.path.join(tmp2, "landing_state.json")
    watchdog2_path = os.path.join(tmp2, "watchdog_state.json")
    listener2 = Listener()
    pristine = {
        "title": "Test proxy",
        "core_secret": "00112233445566778899aabbccddeeff",
        "native_host": "127.0.0.1",
        "native_port": listener2.port,
        "tls_domain": "www.microsoft.com",
        "status": {"native": "up"},
    }

    def actions_run():
        # Simulate the workflow: state rewritten from the "secret".
        with open(state2_path, "w") as fh:
            json.dump(pristine, fh)
        os.environ["LANDING_STATE"] = state2_path
        os.environ["WATCHDOG_STATE"] = watchdog2_path
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            wd.main()
        return buf.getvalue().count("transition native:")

    with listener2:
        total = actions_run()
    deadline = time.time() + 5
    while time.time() < deadline and wd.tcp_check("127.0.0.1", listener2.port):
        time.sleep(0.1)
    total += actions_run()  # 1st failure: keeps "up", no transition
    total += actions_run()  # 2nd failure: -> down, transition fires
    total += actions_run()  # still down: must NOT fire again
    check(total == 1,
          f"transition fires exactly once across Actions runs (got {total})")

    print("test_watchdog: regression — empty GIST_FILENAME falls back")
    # The workflow exports GIST_FILENAME even when the optional secret
    # is unset (present-but-empty). An empty filename must not reach
    # the gist API; the documented default has to apply.
    tmp3 = tempfile.mkdtemp()
    state3_path = os.path.join(tmp3, "landing_state.json")
    with open(state3_path, "w") as fh:
        json.dump({"core_secret": "00112233445566778899aabbccddeeff"}, fh)
    os.environ["LANDING_STATE"] = state3_path
    os.environ["WATCHDOG_STATE"] = os.path.join(tmp3, "watchdog_state.json")
    os.environ["GIST_TOKEN"] = "test-token"
    os.environ["GIST_ID"] = "test-gist"
    os.environ["GIST_FILENAME"] = ""
    captured = {}
    real_patch = wd.patch_gist
    wd.patch_gist = lambda t, g, f, c: captured.update(filename=f) or 200
    try:
        rc = wd.main()
    finally:
        wd.patch_gist = real_patch
        for var in ("GIST_TOKEN", "GIST_ID", "GIST_FILENAME"):
            os.environ.pop(var, None)
    check(rc == 0 and captured.get("filename") == "landing.md",
          "empty GIST_FILENAME -> landing.md is patched")

    if failures:
        print(f"test_watchdog: {len(failures)} FAILURE(S)")
        return 1
    print("test_watchdog: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
