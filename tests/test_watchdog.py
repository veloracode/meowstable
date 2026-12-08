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

    if failures:
        print(f"test_watchdog: {len(failures)} FAILURE(S)")
        return 1
    print("test_watchdog: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
