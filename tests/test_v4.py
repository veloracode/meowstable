#!/usr/bin/env python3
"""Round-v4 tests (bug audit AUDIT.md B1–B8 + final-validation research):

  * B1 panel survives a taken decoy port (health/admin stay up).
  * B2 non-object JSON body gets a 400, never a hung request.
  * B3 watchdog alert survives a failing gist PATCH.
  * B4 canary clock starts at first engine contact (boot window),
    then still exits when a seen engine dies.
  * B5 entrypoint curl is time-bounded (static check).
  * B6 watchdog tcp_check tolerates a non-numeric port.
  * B7 corrupt panel-settings.json is moved to .invalid, never
    renamed to .applied; valid files still apply.
  * B8 watchdog state writes are atomic (no .tmp left behind).
  * Features: Telemt binary cache restore, panel CSP/nosniff
    headers, session sweep, gist read-back verification, watchdog
    dead-man's switch, Railway credit alert hook, SNI pool in the
    status payload, landing per-ISP guidance, v4 UI markers.

Run:  python3 tests/test_v4.py
"""
import http.client
import importlib.util
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL_PY = os.path.join(ROOT, "panel.py")
PANEL_UI = os.path.join(ROOT, "panel_ui.html")
ENTRYPOINT = os.path.join(ROOT, "entrypoint.sh")

SECRET = "00112233445566778899aabb" + "ccddeeff"
HOST = "example.proxy.rlwy.net"
PORT = "44321"
FQDN = "proxy.example.com"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- panel subprocess harness (mirrors test_v3, decoy-isolated) ---------------

def start_panel(env_extra, wait_health=True):
    tmp = tempfile.mkdtemp(prefix="meowstable-v4-")
    decoy_dir = os.path.join(tmp, "decoy")
    os.makedirs(decoy_dir)
    with open(os.path.join(decoy_dir, "index.html"), "w") as fh:
        fh.write("<title>decoy</title>DECOY")
    panel_port = free_port()
    env = dict(os.environ)
    env.update({
        "PANEL_PORT": str(panel_port),
        "PANEL_PASSWORD": "test-password",
        "USER_SECRET": SECRET,
        "PUBLIC_HOST": HOST,
        "PUBLIC_PORT": PORT,
        "TLS_DOMAIN": "www.microsoft.com",
        "WEB_ENABLED": "true",
        "WEB_FQDN": FQDN,
        "WEB_RELAY_PORT": str(free_port()),
        "MTPROXY_PORT": str(free_port()),
        "DECOY_PORT": str(free_port()),
        "DECOY_DIR": decoy_dir,
        "DATA_DIR": tmp,
        "PANEL_CANARY": "0",
    })
    env.update(env_extra)
    proc = subprocess.Popen(
        [sys.executable, PANEL_PY], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if wait_health:
        deadline = time.time() + 15
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                conn = http.client.HTTPConnection("127.0.0.1", panel_port, timeout=2)
                conn.request("GET", "/health")
                resp = conn.getresponse()
                resp.read()
                conn.close()
                if resp.status == 200:
                    return proc, panel_port, tmp
            except OSError:
                time.sleep(0.2)
        out = proc.stdout.read() if proc.stdout else ""
        raise RuntimeError("panel did not come up:\n" + out)
    return proc, panel_port, tmp


def stop_panel(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def raw_request(port, method, path, raw_body=None, cookie=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {}
    if raw_body is not None:
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    conn.request(method, path, body=raw_body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, data, hdrs


def login_cookie(port):
    status, raw, hdrs = raw_request(
        port, "POST", "/panel/api/login",
        json.dumps({"password": "test-password"}))
    assert status == 200, raw
    return hdrs["set-cookie"].split(";", 1)[0]


# --- B2: non-object JSON must be answered, not hung -----------------------------

class JsonBodyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc, cls.port, cls.tmp = start_panel({})

    @classmethod
    def tearDownClass(cls):
        stop_panel(cls.proc)

    def test_non_object_bodies_get_400(self):
        for body in ("[1,2,3]", "null", "123", '"x"', "true"):
            status, raw, _ = raw_request(self.port, "POST",
                                         "/panel/api/login", body)
            self.assertEqual(status, 400, body)
            self.assertIn(b"JSON object required", raw)

    def test_object_body_still_works(self):
        status, _, _ = raw_request(self.port, "POST", "/panel/api/login",
                                   '{"password": "nope"}')
        self.assertEqual(status, 401)

    def test_non_object_settings_body_get_400(self):
        cookie = login_cookie(self.port)
        status, raw, _ = raw_request(self.port, "POST",
                                     "/panel/api/settings", "123", cookie)
        self.assertEqual(status, 400)
        self.assertIn(b"JSON object required", raw)


# --- B1: decoy port collision must not kill the panel --------------------------

class DecoyCollisionTest(unittest.TestCase):
    def test_panel_survives_taken_decoy_port(self):
        blocker = socket.socket()
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        taken = blocker.getsockname()[1]
        try:
            proc, port, _ = start_panel({"DECOY_PORT": str(taken)})
            try:
                status, _, _ = raw_request(port, "GET", "/health")
                self.assertEqual(status, 200)
                status, _, _ = raw_request(port, "GET", "/panel")
                self.assertEqual(status, 200)
                cookie = login_cookie(port)
                status, raw, _ = raw_request(port, "GET",
                                             "/panel/api/doctor", cookie=cookie)
                self.assertEqual(status, 200)
                checks = {c["id"]: c
                          for c in json.loads(raw.decode())["checks"]}
                self.assertFalse(checks["web"]["ok"],
                                 "doctor must report the dead decoy")
            finally:
                stop_panel(proc)
        finally:
            blocker.close()


# --- B4: canary boot window -----------------------------------------------------

class MockAPI(BaseHTTPRequestHandler):
    health_ok = True

    def do_GET(self):
        if self.path == "/v1/health" and type(self).health_ok:
            body = b'{"ok": true, "data": {"status": "ok"}}'
            self.send_response(200)
        else:
            body = b'{"ok": false}'
            self.send_response(503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class CanaryBootWindowTest(unittest.TestCase):
    def test_no_exit_while_engine_never_seen_within_boot_window(self):
        proc, _, _ = start_panel({
            "TELEMT_API_PORT": str(free_port()),  # dead API
            "PANEL_CANARY": "1",
            "PANEL_CANARY_INTERVAL": "0.2",
            "PANEL_CANARY_GRACE": "0",
            "PANEL_CANARY_STRIKES": "2",
            "PANEL_CANARY_BOOT_TIMEOUT": "60",
        })
        try:
            time.sleep(2.0)
            self.assertIsNone(
                proc.poll(),
                "canary killed the panel during the boot/download window")
        finally:
            stop_panel(proc)

    def test_exit_after_seen_engine_dies(self):
        MockAPI.health_ok = True
        server = ThreadingHTTPServer(("127.0.0.1", 0), MockAPI)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            proc, _, _ = start_panel({
                "TELEMT_API_PORT": str(server.server_address[1]),
                "PANEL_CANARY": "1",
                "PANEL_CANARY_INTERVAL": "0.2",
                "PANEL_CANARY_GRACE": "0.5",
                "PANEL_CANARY_STRIKES": "2",
                "PANEL_CANARY_BOOT_TIMEOUT": "60",
            })
            try:
                time.sleep(1.2)  # let the canary see the engine once
                MockAPI.health_ok = False
                rc = proc.wait(timeout=10)
                self.assertEqual(rc, 3)
            finally:
                stop_panel(proc)
        finally:
            server.shutdown()


# --- session sweep ----------------------------------------------------------------

class SessionSweepTest(unittest.TestCase):
    def test_sweep_prunes_expired_state(self):
        tmp = tempfile.mkdtemp()
        os.environ["DATA_DIR"] = tmp
        panel = load_module("panel_v4_sweep", PANEL_PY)
        now = time.time()
        panel._sessions["expired-token"] = now - 10
        panel._sessions["fresh-token"] = now + 1000
        panel._login_fails["1.2.3.4"] = [now - 100000, now - 5]
        panel._login_fails["5.6.7.8"] = [now - 100000]
        panel._sweep_state()
        self.assertNotIn("expired-token", panel._sessions)
        self.assertIn("fresh-token", panel._sessions)
        self.assertEqual(len(panel._login_fails["1.2.3.4"]), 1)
        self.assertNotIn("5.6.7.8", panel._login_fails)


# --- security headers + SNI pool ---------------------------------------------------

class PanelHeadersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc, cls.port, cls.tmp = start_panel({})

    @classmethod
    def tearDownClass(cls):
        stop_panel(cls.proc)

    def test_panel_ui_has_csp_and_nosniff(self):
        _, _, hdrs = raw_request(self.port, "GET", "/panel")
        self.assertIn("default-src 'none'",
                      hdrs.get("content-security-policy", ""))
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")

    def test_health_has_nosniff(self):
        _, _, hdrs = raw_request(self.port, "GET", "/health")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")

    def test_status_exposes_sni_pool(self):
        cookie = login_cookie(self.port)
        status, raw, _ = raw_request(self.port, "GET", "/panel/api/status",
                                     cookie=cookie)
        self.assertEqual(status, 200)
        pool = json.loads(raw.decode())["sni_pool"]
        domains = [entry["domain"] for entry in pool]
        self.assertIn("www.microsoft.com", domains)
        self.assertGreaterEqual(len(pool), 4)
        for entry in pool:
            self.assertTrue(entry["note"])


# --- entrypoint: B7 settings handling, binary cache, B5 ----------------------------

def run_entrypoint(env_extra, data_dir, generate_only=True):
    env = {"PATH": os.environ["PATH"], "DATA_DIR": data_dir}
    if generate_only:
        env["MEOWSTABLE_GENERATE_ONLY"] = "1"
    env.update(env_extra)
    return subprocess.run(["bash", ENTRYPOINT], env=env,
                          capture_output=True, text=True, timeout=60)


class EntrypointSettingsV4Test(unittest.TestCase):
    def test_corrupt_settings_moved_aside_not_applied(self):
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "panel-settings.json"), "w") as fh:
            fh.write("{not json")
        proc = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.exists(
            os.path.join(tmp, "panel-settings.json.invalid")))
        self.assertFalse(os.path.exists(
            os.path.join(tmp, "panel-settings.json.applied")))
        self.assertFalse(os.path.exists(
            os.path.join(tmp, "panel-settings.json")))
        self.assertIn("ERROR", proc.stderr)
        self.assertTrue(os.path.exists(os.path.join(tmp, "telemt.toml")),
                        "boot must continue with env values")

    def test_non_dict_settings_moved_aside(self):
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "panel-settings.json"), "w") as fh:
            fh.write("[1,2,3]")
        proc = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.exists(
            os.path.join(tmp, "panel-settings.json.invalid")))
        self.assertFalse(os.path.exists(
            os.path.join(tmp, "panel-settings.json.applied")))

    def test_valid_settings_still_applied(self):
        import tomllib
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "panel-settings.json"), "w") as fh:
            json.dump({"tls_domain": "www.apple.com"}, fh)
        proc = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.exists(
            os.path.join(tmp, "panel-settings.json.applied")))
        with open(os.path.join(tmp, "telemt.toml"), "rb") as fh:
            cfg = tomllib.load(fh)
        self.assertEqual(cfg["censorship"]["tls_domain"], "www.apple.com")


FAKE_TELEMT = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "telemt fake"; exit 0; fi
printf 'ran' > "$FAKE_MARKER"
exit 0
"""


class EntrypointCacheTest(unittest.TestCase):
    def test_binary_restored_from_volume_cache(self):
        with open(ENTRYPOINT) as fh:
            version = re.search(r'TELEMT_VERSION="([^"]+)"', fh.read()).group(1)
        arch = {"x86_64": "x86_64", "amd64": "x86_64",
                "aarch64": "aarch64", "arm64": "aarch64"}[platform.machine()]
        libc = "musl" if (os.path.exists("/lib/ld-musl-x86_64.so.1")
                          or os.path.exists("/lib/ld-musl-aarch64.so.1")) \
            else "gnu"
        tmp = tempfile.mkdtemp()
        cache_dir = os.path.join(tmp, "bin")
        os.makedirs(cache_dir)
        cached = os.path.join(
            cache_dir, f"telemt-{version}-{arch}-{libc}")
        with open(cached, "w") as fh:
            fh.write(FAKE_TELEMT)
        os.chmod(cached, 0o755)
        install_dir = os.path.join(tmp, "install")
        os.makedirs(install_dir)
        marker = os.path.join(tmp, "marker")
        proc = run_entrypoint({
            "USER_SECRET": SECRET,
            "MEOWSTABLE_BIN_DIR": install_dir,
            "FAKE_MARKER": marker,
        }, tmp, generate_only=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("restored from the data-volume cache", proc.stdout)
        self.assertTrue(os.path.exists(os.path.join(install_dir, "telemt")))
        self.assertTrue(os.path.exists(marker),
                        "the restored binary was executed")

    def test_curl_is_time_bounded(self):
        with open(ENTRYPOINT) as fh:
            text = fh.read()
        self.assertIn("--connect-timeout 15", text)
        self.assertIn("--max-time 600", text)


# --- watchdog v4 ---------------------------------------------------------------------

wd = load_module("watchdog_check_v4", os.path.join(ROOT, "watchdog", "check.py"))


def run_watchdog_v4(state, persisted=None, env_extra=None, stubs=None):
    tmp = tempfile.mkdtemp()
    state_path = os.path.join(tmp, "landing_state.json")
    watchdog_path = os.path.join(tmp, "watchdog_state.json")
    with open(state_path, "w") as fh:
        json.dump(state, fh)
    if persisted is not None:
        with open(watchdog_path, "w") as fh:
            json.dump(persisted, fh)
    old_env = dict(os.environ)
    for var in ("GIST_TOKEN", "GIST_ID", "GIST_FILENAME", "TG_BOT_TOKEN",
                "TG_CHAT_ID", "RAILWAY_API_TOKEN", "RAILWAY_PROJECT_ID",
                "RAILWAY_CREDIT_LIMIT_USD", "WATCHDOG_DEADMAN_SECONDS"):
        os.environ.pop(var, None)
    os.environ["LANDING_STATE"] = state_path
    os.environ["WATCHDOG_STATE"] = watchdog_path
    for key, value in (env_extra or {}).items():
        os.environ[key] = value
    patched = {}
    for name, fn in (stubs or {}).items():
        patched[name] = getattr(wd, name)
        setattr(wd, name, fn)
    import contextlib
    import io
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), \
                contextlib.redirect_stderr(buf):
            rc = wd.main()
    finally:
        for name, fn in patched.items():
            setattr(wd, name, fn)
        os.environ.clear()
        os.environ.update(old_env)
    with open(watchdog_path) as fh:
        new_persisted = json.load(fh)
    return rc, new_persisted, buf.getvalue()


BASE_STATE = {"title": "t", "core_secret": SECRET,
              "tls_domain": "www.microsoft.com", "status": {}}
TG_ENV = {"TG_BOT_TOKEN": "tok", "TG_CHAT_ID": "42"}


class WatchdogV4Test(unittest.TestCase):
    def test_b6_non_numeric_port_is_a_failed_probe(self):
        self.assertFalse(wd.tcp_check("127.0.0.1", "abc"))
        self.assertFalse(wd.check_native(
            {"native_host": "127.0.0.1", "native_port": "abc"}))

    def test_b8_state_writes_are_atomic(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "state.json")
        wd.write_json(path, {"a": 1})
        wd.write_json(path, {"a": 2})
        with open(path) as fh:
            self.assertEqual(json.load(fh), {"a": 2})
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_b3_alert_survives_gist_patch_failure(self):
        sent = []
        dead = free_port()
        state = dict(BASE_STATE, native_host="127.0.0.1", native_port=dead,
                     status={"native": "up"})
        persisted = {"native": 5, "_status": {"native": "up"}}

        def boom(*args):
            raise RuntimeError("github is down")

        rc, _, out = run_watchdog_v4(
            state, persisted,
            env_extra={**TG_ENV, "GIST_TOKEN": "t", "GIST_ID": "g"},
            stubs={"patch_gist": boom,
                   "send_telegram": lambda t, c, text: sent.append(text)
                   or 200})
        self.assertEqual(rc, 0)
        self.assertTrue(any("native up -> down" in text for text in sent),
                        f"transition alert was lost: {sent!r}")
        self.assertIn("gist patch failed", out)

    def test_gist_readback_mismatch_is_reported(self):
        sent = []
        rc, _, out = run_watchdog_v4(
            dict(BASE_STATE), None,
            env_extra={"GIST_TOKEN": "t", "GIST_ID": "g"},
            stubs={"patch_gist": lambda *a: 200,
                   "fetch_gist_file": lambda *a: "stale content",
                   "send_telegram": lambda t, c, text: sent.append(text)
                   or 200})
        self.assertEqual(rc, 0)
        self.assertIn("read-back mismatch", out)

    def test_gist_readback_match_is_verified(self):
        captured = {}

        def fake_patch(token, gist_id, filename, content):
            captured["content"] = content
            return 200

        rc, _, out = run_watchdog_v4(
            dict(BASE_STATE), None,
            env_extra={"GIST_TOKEN": "t", "GIST_ID": "g"},
            stubs={"patch_gist": fake_patch,
                   "fetch_gist_file":
                       lambda *a: captured.get("content")})
        self.assertEqual(rc, 0)
        self.assertIn("read-back verified", out)

    def test_deadman_alerts_once_after_long_silence(self):
        sent = []
        old = (datetime.now(timezone.utc) - timedelta(hours=48)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        stubs = {"send_telegram": lambda t, c, text: sent.append(text)
                 or 200}
        rc, persisted, _ = run_watchdog_v4(
            dict(BASE_STATE), {"_heartbeat": old},
            env_extra=TG_ENV, stubs=stubs)
        self.assertEqual(rc, 0)
        self.assertTrue(any("no completed run" in text for text in sent),
                        f"dead-man alert missing: {sent!r}")
        self.assertTrue(persisted["_deadman_alerted"])
        self.assertNotEqual(persisted["_heartbeat"], old)
        # Next run: heartbeat is fresh — no repeat alert.
        rc, persisted2, _ = run_watchdog_v4(
            dict(BASE_STATE), persisted, env_extra=TG_ENV, stubs=stubs)
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertFalse(persisted2["_deadman_alerted"])

    def test_deadman_quiet_when_heartbeat_fresh(self):
        sent = []
        fresh = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rc, _, _ = run_watchdog_v4(
            dict(BASE_STATE), {"_heartbeat": fresh}, env_extra=TG_ENV,
            stubs={"send_telegram": lambda t, c, text: sent.append(text)
                   or 200})
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])

    def test_credit_alert_fires_once_per_month(self):
        sent = []
        env = {**TG_ENV, "RAILWAY_API_TOKEN": "rt",
               "RAILWAY_PROJECT_ID": "proj",
               "RAILWAY_CREDIT_LIMIT_USD": "5"}
        stubs = {"railway_credit_used_usd": lambda: 4.5,
                 "send_telegram": lambda t, c, text: sent.append(text)
                 or 200}
        rc, persisted, _ = run_watchdog_v4(
            dict(BASE_STATE), None, env_extra=env, stubs=stubs)
        self.assertEqual(rc, 0)
        self.assertTrue(any("Railway credit" in text for text in sent),
                        f"credit alert missing: {sent!r}")
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        self.assertEqual(persisted["_credit_alert"], month)
        rc, _, _ = run_watchdog_v4(
            dict(BASE_STATE), persisted, env_extra=env, stubs=stubs)
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1, "credit alert must not repeat")

    def test_credit_unmeasurable_stays_silent(self):
        sent = []
        env = {**TG_ENV, "RAILWAY_API_TOKEN": "rt",
               "RAILWAY_PROJECT_ID": "proj",
               "RAILWAY_CREDIT_LIMIT_USD": "5"}
        rc, _, _ = run_watchdog_v4(
            dict(BASE_STATE), None, env_extra=env,
            stubs={"railway_credit_used_usd": lambda: None,
                   "send_telegram": lambda t, c, text: sent.append(text)
                   or 200})
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])


# --- landing: per-ISP guidance --------------------------------------------------------

class LandingV4Test(unittest.TestCase):
    def test_per_isp_guidance_present(self):
        lg = load_module("landing_v4", os.path.join(
            ROOT, "landing", "generate_landing.py"))
        state = {"title": "t", "core_secret": SECRET,
                 "native_host": HOST, "native_port": 44321,
                 "tls_domain": "www.microsoft.com", "web_fqdn": FQDN,
                 "status": {"native": "up", "web": "up"}}
        text = lg.render(state)
        for marker in ("همراه اول", "ایرانسل", "مخابرات", "شاتل",
                       "آسیاتک", "رایتل", "اول لینک نیتیو",
                       "WEB آخرین انتخاب"):
            self.assertIn(marker, text, marker)
        # Native-first ordering: the ISP guidance must not outrank
        # the recommended link.
        self.assertLess(text.index("Recommended"), text.index("همراه اول"))


# --- UI v4 markers -----------------------------------------------------------------------

class UiV4MarkersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PANEL_UI, encoding="utf-8") as fh:
            cls.html = fh.read()

    def test_v4_ui_markers(self):
        for marker in ("#7d90b8", 'aria-live="polite"', 'role="tablist"',
                       'role="tab"', 'aria-selected="true"',
                       'role="tabpanel"', ":focus-visible",
                       "prefers-reduced-motion", "@media(max-width:480px)",
                       'id="history-summary"', 'id="sni-pool"',
                       "min-height:44px", "renderSniPool",
                       "history-summary"):
            self.assertIn(marker, self.html, marker)

    def test_inline_scripts_parse(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        scripts = re.findall(r"<script>(.*?)</script>", self.html, re.S)
        self.assertGreaterEqual(len(scripts), 2)
        for i, script in enumerate(scripts):
            path = os.path.join(tempfile.mkdtemp(), f"s{i}.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(script)
            proc = subprocess.run([node, "--check", path],
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0,
                             f"script {i}: {proc.stderr[:300]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
