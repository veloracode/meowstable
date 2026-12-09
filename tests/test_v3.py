#!/usr/bin/env python3
"""Round-v3 tests (rounds 7–12 implementation):

  * S1 tls_domains: entrypoint emission/validation, panel settings,
    one ee link per domain in /panel/api/links.
  * S4 API token: auth_header in the generated config (and NO
    read_only), panel sends the Bearer header on Control API calls.
  * S2 canary: panel exits non-zero (code 3) when the Control API
    stays dead past grace; entrypoint supervision tears Telemt down
    when the panel dies.
  * S3 deep health: /health/deep booleans; watchdog uses it, falls
    back to shallow, damps recovery (2 consecutive ups), escalates
    after 6 consecutive down-runs.
  * S5 traffic history: panel snapshots the mock API into the JSONL
    ring and serves /panel/api/history.
  * S8: session cookie gains Secure behind X-Forwarded-Proto: https;
    REQUIRE_SHA=1 gate in entrypoint.
  * Steal #4 persisted USER_SECRET; #5 EXTRA_SECRETS; #11
    support_handle validation; UI markers for #2 PWA / #3 checklist /
    #6 QR sheet.

Run:  python3 tests/test_v3.py
"""
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL_PY = os.path.join(ROOT, "panel.py")
PANEL_UI = os.path.join(ROOT, "panel_ui.html")
ENTRYPOINT = os.path.join(ROOT, "entrypoint.sh")

SECRET = "00112233445566778899aabb" + "ccddeeff"
EXTRA1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
EXTRA2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
HOST = "example.proxy.rlwy.net"
PORT = "44321"
FQDN = "proxy.example.com"

SUMMARY = {"uptime_seconds": 60.0, "connections_total": 7,
           "connections_bad_total": 1, "configured_users": 3}
USERS = [{"username": "user", "current_connections": 1,
          "total_octets": 500, "active_unique_ips": 1}]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- mock Telemt Control API -------------------------------------------------

class MockAPI(BaseHTTPRequestHandler):
    last_auth = None
    health_ok = True

    def _json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        type(self).last_auth = self.headers.get("Authorization")
        if self.path == "/v1/health":
            if type(self).health_ok:
                self._json(200, {"ok": True, "data": {"status": "ok"}})
            else:
                self._json(503, {"ok": False, "error": {"code": "dead"}})
        elif self.path == "/v1/stats/summary":
            self._json(200, {"ok": True, "data": SUMMARY})
        elif self.path == "/v1/stats/users":
            self._json(200, {"ok": True, "data": USERS})
        else:
            self._json(404, {"ok": False, "error": {"code": "not_found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        type(self).last_auth = self.headers.get("Authorization")
        if self.path == "/v1/system/reload":
            self._json(202, {"ok": True, "data": {"accepted": True}})
        else:
            self._json(404, {"ok": False, "error": {"code": "not_found"}})

    def log_message(self, *args):
        pass


def start_mock_api():
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockAPI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


# --- panel subprocess harness ---------------------------------------------------

def start_panel(env_extra, wait_health=True):
    tmp = tempfile.mkdtemp(prefix="meowstable-v3-")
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
        # Isolated decoy port per panel: panels used to share the
        # fixed production port 18081, so a sibling test's panel that
        # had not exited yet killed the next one at bind time (B1) —
        # the root cause of the flaky SupervisionTest.
        "DECOY_PORT": str(free_port()),
        "DECOY_DIR": decoy_dir,
        "DATA_DIR": tmp,
        # Canary/history are exercised by dedicated tests; keep them
        # out of the way of the functional ones.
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


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = None

    def request(self, method, path, body=None, cookie="USE", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body)
            hdrs["Content-Type"] = "application/json"
        use_cookie = self.cookie if cookie == "USE" else cookie
        if use_cookie:
            hdrs["Cookie"] = use_cookie
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, raw, resp_headers

    def json(self, method, path, body=None, cookie="USE", headers=None):
        status, raw, hdrs = self.request(method, path, body, cookie, headers)
        return status, json.loads(raw.decode("utf-8")), hdrs

    def login(self, headers=None):
        status, data, hdrs = self.json(
            "POST", "/panel/api/login", {"password": "test-password"},
            cookie=None, headers=headers)
        assert status == 200, data
        self.cookie = hdrs["set-cookie"].split(";", 1)[0]
        return hdrs["set-cookie"]


# --- entrypoint (generate-only) ----------------------------------------------

def run_entrypoint(env_extra, data_dir, generate_only=True):
    env = {"PATH": os.environ["PATH"], "DATA_DIR": data_dir}
    if generate_only:
        env["MEOWSTABLE_GENERATE_ONLY"] = "1"
    env.update(env_extra)
    proc = subprocess.run(["bash", ENTRYPOINT], env=env,
                          capture_output=True, text=True, timeout=60)
    config = None
    config_path = os.path.join(data_dir, "telemt.toml")
    if os.path.exists(config_path):
        with open(config_path, "rb") as fh:
            config = tomllib.load(fh)
    return proc, config


class EntrypointV3Test(unittest.TestCase):
    def test_01_tls_domains_emitted_primary_first(self):
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint({
            "USER_SECRET": SECRET,
            "TLS_DOMAIN": "www.microsoft.com",
            "TLS_DOMAINS": " old.example.com ,www.microsoft.com, backup.example.org, old.example.com ",
        }, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(cfg["censorship"]["tls_domains"],
                         ["www.microsoft.com", "old.example.com",
                          "backup.example.org"])

    def test_02_tls_domains_absent_by_default_and_validated(self):
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("tls_domains", cfg["censorship"])
        tmp = tempfile.mkdtemp()
        proc, _ = run_entrypoint(
            {"USER_SECRET": SECRET, "TLS_DOMAINS": "bad domain!.com"}, tmp)
        self.assertNotEqual(proc.returncode, 0)
        tmp = tempfile.mkdtemp()
        proc, _ = run_entrypoint(
            {"USER_SECRET": SECRET, "TLS_DOMAINS": "nodot"}, tmp)
        self.assertNotEqual(proc.returncode, 0)

    def test_03_tls_domains_via_panel_settings_file(self):
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "panel-settings.json"), "w") as fh:
            json.dump({"tls_domains": ["old.example.com"]}, fh)
        proc, cfg = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(cfg["censorship"]["tls_domains"],
                         ["www.microsoft.com", "old.example.com"])

    def test_04_api_token_auth_header_and_no_read_only(self):
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint(
            {"USER_SECRET": SECRET, "TELEMT_API_TOKEN": "tok-123_ABC.xyz"}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        api = cfg["server"]["api"]
        self.assertEqual(api["auth_header"], "Bearer tok-123_ABC.xyz")
        self.assertNotIn("read_only", api)
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertNotIn("auth_header", cfg["server"]["api"])
        tmp = tempfile.mkdtemp()
        proc, _ = run_entrypoint(
            {"USER_SECRET": SECRET, "TELEMT_API_TOKEN": 'bad"token'}, tmp)
        self.assertNotEqual(proc.returncode, 0)

    def test_05_extra_secrets_emitted(self):
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint({
            "USER_SECRET": SECRET,
            "EXTRA_SECRETS": "family:%s,friends-2:%s"
                             % (EXTRA1.upper(), EXTRA2),
        }, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        users = cfg["access"]["users"]
        self.assertEqual(users["user"], SECRET)
        self.assertEqual(users["family"], EXTRA1)
        self.assertEqual(users["friends-2"], EXTRA2)

    def test_06_extra_secrets_validated(self):
        for bad, label in (
            ("Bad Name:%s" % EXTRA1, "uppercase/space name"),
            ("family:xyz", "short secret"),
            ("family:%s,family:%s" % (EXTRA1, EXTRA2), "duplicate name"),
            ("user:%s" % EXTRA1, "reserved name"),
            ("family%s" % EXTRA1, "missing colon"),
        ):
            tmp = tempfile.mkdtemp()
            proc, _ = run_entrypoint(
                {"USER_SECRET": SECRET, "EXTRA_SECRETS": bad}, tmp)
            self.assertNotEqual(proc.returncode, 0, label)

    def test_07_persisted_secret_reused_across_boots(self):
        tmp = tempfile.mkdtemp()
        proc1, cfg1 = run_entrypoint({}, tmp)
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        secret1 = cfg1["access"]["users"]["user"]
        secret_file = os.path.join(tmp, "secret")
        self.assertTrue(os.path.exists(secret_file))
        self.assertEqual(oct(os.stat(secret_file).st_mode & 0o777), "0o600")
        with open(secret_file) as fh:
            self.assertEqual(fh.read(), secret1)
        proc2, cfg2 = run_entrypoint({}, tmp)
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(cfg2["access"]["users"]["user"], secret1,
                         "second boot must reuse the persisted secret")
        proc3, cfg3 = run_entrypoint({"USER_SECRET": EXTRA1}, tmp)
        self.assertEqual(cfg3["access"]["users"]["user"], EXTRA1,
                         "env still wins over the persisted file")

    def test_08_require_sha_gate(self):
        # v5 supersedes the v3 premise: the 3.5.17 checksums are now
        # pinned in entrypoint.sh (computed from the official release
        # assets), so REQUIRE_SHA=1 no longer trips on a stock tree —
        # the gate now only fails when a pin is missing/blanked, which
        # tests/test_v5.py::test_entrypoint_sha_pins covers.
        tmp = tempfile.mkdtemp()
        proc, _ = run_entrypoint(
            {"USER_SECRET": SECRET, "REQUIRE_SHA": "1"}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("REQUIRE_SHA=1 but", proc.stderr)


# --- panel: token, deep health, doctor, links/settings -------------------------

class PanelV3Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        MockAPI.health_ok = True
        MockAPI.last_auth = None
        cls.api, cls.api_port = start_mock_api()
        cls.proc, cls.port, cls.tmp = start_panel({
            "TELEMT_API_PORT": str(cls.api_port),
            "TELEMT_API_TOKEN": "tok-123_ABC.xyz",
            "EXTRA_SECRETS": "family:%s" % EXTRA1,
            "SUPPORT_HANDLE": "t.me/MySupport_1",
        })
        cls.client = Client(cls.port)
        cls.client.login()

    @classmethod
    def tearDownClass(cls):
        stop_panel(cls.proc)
        cls.api.shutdown()

    def test_01_api_token_sent_as_bearer(self):
        status, data, _ = self.client.json("GET", "/panel/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(data["stats_source"], "api")
        self.assertEqual(MockAPI.last_auth, "Bearer tok-123_ABC.xyz")
        self.assertTrue(data["posture"]["api_token_set"])
        self.assertTrue(data["posture"]["api_loopback"])

    def test_02_health_deep_public_booleans(self):
        status, data, _ = self.client.json("GET", "/health/deep", cookie=None)
        self.assertEqual(status, 200)
        self.assertEqual(data, {"engine_api": True, "web_configured": True,
                                "settings_pending": False})

    def test_03_doctor_checklist(self):
        status, _, _ = self.client.json("GET", "/panel/api/doctor", cookie=None)
        self.assertEqual(status, 401)
        status, data, _ = self.client.json("GET", "/panel/api/doctor")
        self.assertEqual(status, 200)
        by_id = {c["id"]: c for c in data["checks"]}
        self.assertTrue(by_id["engine_api"]["ok"])
        self.assertFalse(by_id["native_tcp"]["ok"])  # nothing listens there
        self.assertIn("web", by_id)
        self.assertTrue(by_id["sni_links"]["ok"])
        self.assertTrue(by_id["settings_pending"]["ok"])
        self.assertFalse(data["ok"])  # native_tcp is down

    def test_04_links_extras_and_handle(self):
        status, data, _ = self.client.json("GET", "/panel/api/links")
        self.assertEqual(status, 200)
        self.assertEqual(data["support_handle"], "@MySupport_1")
        self.assertEqual(len(data["ee_links"]), 1)
        self.assertTrue(data["ee_links"][0]["primary"])
        self.assertEqual(len(data["extras"]), 1)
        extra = data["extras"][0]
        self.assertEqual(extra["name"], "family")
        self.assertIn("secret=ee" + EXTRA1, extra["ee"])
        self.assertIn("secret=dd" + EXTRA1, extra["dd"])

    def test_05_settings_tls_domains_and_handle(self):
        payload = {"sponsor_enabled": False, "ad_tag": "",
                   "tls_domain": "www.microsoft.com",
                   "tls_domains": ["old.example.com", "www.microsoft.com",
                                   "old.example.com"],
                   "web_enabled": True, "web_fqdn": FQDN,
                   "unknown_sni_mask": False,
                   "support_handle": "@HelpDesk_9",
                   "promotion_done": True, "sponsor_tested": False}
        status, data, _ = self.client.json("POST", "/panel/api/settings", payload)
        self.assertEqual(status, 200, data)
        status, data, _ = self.client.json("GET", "/panel/api/settings")
        self.assertEqual(data["tls_domains"], ["old.example.com"])
        self.assertEqual(data["support_handle"], "@HelpDesk_9")
        self.assertTrue(data["promotion_done"])
        status, data, _ = self.client.json("GET", "/panel/api/links")
        self.assertEqual([e["domain"] for e in data["ee_links"]],
                         ["www.microsoft.com", "old.example.com"])
        self.assertTrue(data["ee_links"][0]["primary"])
        self.assertFalse(data["ee_links"][1]["primary"])
        self.assertIn("secret=ee" + SECRET
                      + "old.example.com".encode().hex(),
                      data["ee_links"][1]["link"])

        bad = dict(payload, tls_domains=["bad domain!.com"])
        status, data, _ = self.client.json("POST", "/panel/api/settings", bad)
        self.assertEqual(status, 400)
        self.assertIn("tls_domains", data["error"])
        bad = dict(payload, support_handle="not a handle!!")
        status, data, _ = self.client.json("POST", "/panel/api/settings", bad)
        self.assertEqual(status, 400)
        self.assertIn("support_handle", data["error"])

    def test_06_cookie_secure_only_behind_https_edge(self):
        plain = Client(self.port).login()
        self.assertNotIn("Secure", plain)
        secure = Client(self.port).login(headers={"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", secure)


class DeepHealthDownTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc, cls.port, cls.tmp = start_panel({
            "TELEMT_API_PORT": str(free_port()),  # dead API
        })
        cls.client = Client(cls.port)

    @classmethod
    def tearDownClass(cls):
        stop_panel(cls.proc)

    def test_deep_health_503_when_api_dead(self):
        status, data, _ = self.client.json("GET", "/health/deep", cookie=None)
        self.assertEqual(status, 503)
        self.assertFalse(data["engine_api"])
        self.assertTrue(data["web_configured"])


class HistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        MockAPI.health_ok = True
        cls.api, cls.api_port = start_mock_api()
        cls.proc, cls.port, cls.tmp = start_panel({
            "TELEMT_API_PORT": str(cls.api_port),
            "PANEL_HISTORY_INTERVAL": "1",
        })
        cls.client = Client(cls.port)
        cls.client.login()

    @classmethod
    def tearDownClass(cls):
        stop_panel(cls.proc)
        cls.api.shutdown()

    def test_history_points_accumulate(self):
        deadline = time.time() + 10
        points = []
        while time.time() < deadline:
            status, data, _ = self.client.json("GET", "/panel/api/history")
            self.assertEqual(status, 200)
            points = data["points"]
            if len(points) >= 2:
                break
            time.sleep(0.5)
        self.assertGreaterEqual(len(points), 2)
        self.assertEqual(points[0]["total_octets"], 500)
        self.assertEqual(points[0]["connections_total"], 7)
        ring = os.path.join(self.tmp, "traffic-history.jsonl")
        self.assertTrue(os.path.exists(ring))
        status, _, _ = self.client.json("GET", "/panel/api/history", cookie=None)
        self.assertEqual(status, 401)


class CanaryTest(unittest.TestCase):
    def test_canary_exits_nonzero_when_api_stays_dead(self):
        proc, _, _ = start_panel({
            "TELEMT_API_PORT": str(free_port()),  # dead API
            "PANEL_CANARY": "1",
            "PANEL_CANARY_INTERVAL": "0.2",
            "PANEL_CANARY_GRACE": "0",
            "PANEL_CANARY_STRIKES": "3",
            # B4: the canary clock starts at first engine contact;
            # BOOT_TIMEOUT=0 makes a never-seen engine count strikes
            # immediately, which is what this test exercises.
            "PANEL_CANARY_BOOT_TIMEOUT": "0",
        })
        try:
            rc = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            stop_panel(proc)
            self.fail("canary did not exit the panel within 10s")
        self.assertEqual(rc, 3)


# --- watchdog: deep health, damping, escalation --------------------------------

wd = load_module("watchdog_check_v3", os.path.join(ROOT, "watchdog", "check.py"))


class StubServer:
    """Tiny HTTP stub with per-path (status, body) routes."""

    def __init__(self, routes):
        routes_ = routes

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = routes_.get(self.path, (404, b"nope"))
                if isinstance(body, str):
                    body = body.encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()


def run_watchdog(state, persisted=None):
    tmp = tempfile.mkdtemp()
    state_path = os.path.join(tmp, "landing_state.json")
    watchdog_path = os.path.join(tmp, "watchdog_state.json")
    with open(state_path, "w") as fh:
        json.dump(state, fh)
    if persisted is not None:
        with open(watchdog_path, "w") as fh:
            json.dump(persisted, fh)
    old_env = dict(os.environ)
    os.environ["LANDING_STATE"] = state_path
    os.environ["WATCHDOG_STATE"] = watchdog_path
    os.environ.pop("GIST_TOKEN", None)
    os.environ.pop("GIST_ID", None)
    os.environ.pop("TG_BOT_TOKEN", None)
    os.environ.pop("TG_CHAT_ID", None)
    import contextlib
    import io
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = wd.main()
    finally:
        os.environ.clear()
        os.environ.update(old_env)
    with open(state_path) as fh:
        new_state = json.load(fh)
    with open(watchdog_path) as fh:
        new_persisted = json.load(fh)
    return rc, new_state, new_persisted, buf.getvalue()


class WatchdogV3Test(unittest.TestCase):
    def test_01_panel_check_prefers_deep_health(self):
        stub = StubServer({
            "/health/deep": (503, json.dumps(
                {"engine_api": False, "web_configured": True,
                 "settings_pending": False})),
            "/health": (200, "ok"),
        })
        try:
            state = {"panel_url": f"http://127.0.0.1:{stub.port}"}
            self.assertFalse(wd.check_panel(state),
                             "deep health engine_api=false must win over shallow 200")
        finally:
            stub.stop()
        stub = StubServer({
            "/health/deep": (200, json.dumps(
                {"engine_api": True, "web_configured": False,
                 "settings_pending": False})),
            "/health": (200, "ok"),
        })
        try:
            state = {"panel_url": f"http://127.0.0.1:{stub.port}"}
            self.assertTrue(wd.check_panel(state))
        finally:
            stub.stop()

    def test_02_panel_check_falls_back_to_shallow(self):
        stub = StubServer({"/health": (200, "ok")})  # no deep endpoint
        try:
            state = {"panel_url": f"http://127.0.0.1:{stub.port}"}
            self.assertTrue(wd.check_panel(state))
        finally:
            stub.stop()

    def test_03_recovery_needs_two_consecutive_ups(self):
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        port = listener.getsockname()[1]
        state = {"title": "t", "core_secret": SECRET,
                 "native_host": "127.0.0.1", "native_port": port,
                 "tls_domain": "www.microsoft.com",
                 "status": {"native": "down"}}
        persisted = {"native": 2, "_status": {"native": "down"}}
        try:
            _, state1, persisted1, _ = run_watchdog(state, persisted)
            self.assertEqual(state1["status"]["native"], "down",
                             "one good run must not flip a down endpoint up")
            _, state2, _, _ = run_watchdog(state1, persisted1)
            self.assertEqual(state2["status"]["native"], "up",
                             "second consecutive good run recovers")
        finally:
            listener.close()

    def test_04_escalation_after_six_down_runs(self):
        dead_port = free_port()
        state = {"title": "t", "core_secret": SECRET,
                 "native_host": "127.0.0.1", "native_port": dead_port,
                 "tls_domain": "www.microsoft.com",
                 "status": {"native": "up"}}
        persisted = None
        out = ""
        for _ in range(6):
            _, state, persisted, out = run_watchdog(state, persisted)
        self.assertEqual(state["status"]["native"], "down")
        self.assertIn("native", state.get("long_down", []))
        self.assertIn("native", persisted.get("_escalated", []))
        self.assertIn("escalation native", out)
        self.assertIn("redeploy by hand", out)


# --- supervision: panel death tears the service down ---------------------------

FAKE_TELEMT = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "telemt fake"; exit 0; fi
printf '%s' "$$" > "$FAKE_TELEMT_PIDFILE"
exec sleep 300
"""


class SupervisionTest(unittest.TestCase):
    def test_panel_death_kills_telemt_and_exits_nonzero(self):
        app_dir = "/app"
        created = []
        try:
            os.makedirs(app_dir, exist_ok=True)
            for name, target in (
                ("panel.py", PANEL_PY),
                ("panel_ui.html", PANEL_UI),
                ("decoy", os.path.join(ROOT, "decoy")),
            ):
                link = os.path.join(app_dir, name)
                if not os.path.exists(link):
                    os.symlink(target, link)
                    created.append(link)
        except OSError as exc:
            self.skipTest(f"cannot stage /app layout: {exc}")

        tmp = tempfile.mkdtemp()
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        fake = os.path.join(bin_dir, "telemt")
        with open(fake, "w") as fh:
            fh.write(FAKE_TELEMT)
        os.chmod(fake, 0o755)
        pidfile = os.path.join(tmp, "telemt.pid")
        panel_port = free_port()
        env = {
            "PATH": os.environ["PATH"],
            "DATA_DIR": tmp,
            "MEOWSTABLE_BIN_DIR": bin_dir,
            "FAKE_TELEMT_PIDFILE": pidfile,
            "USER_SECRET": SECRET,
            "PANEL_PORT": str(panel_port),
            "PANEL_PASSWORD": "test-password",
            "PUBLIC_HOST": HOST,
            "PUBLIC_PORT": PORT,
            # Isolated decoy port (B1): never the shared fixed 18081.
            "DECOY_PORT": str(free_port()),
            # The fake Telemt serves no Control API; keep the canary
            # from racing this test — panel death here is manual.
            "PANEL_CANARY": "0",
        }
        proc = subprocess.Popen(["bash", ENTRYPOINT], env=env,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        try:
            deadline = time.time() + 20
            telemt_pid = None
            while time.time() < deadline:
                if os.path.exists(pidfile):
                    with open(pidfile) as fh:
                        telemt_pid = int(fh.read())
                    break
                if proc.poll() is not None:
                    self.fail("entrypoint exited early:\n" + proc.stdout.read())
                time.sleep(0.2)
            self.assertIsNotNone(telemt_pid, "fake telemt never started")
            # Panel is up (entrypoint started it before the download).
            # Poll for readiness instead of a single-shot request: the
            # panel binds a moment after the fake Telemt writes its
            # pidfile, and the old single shot raced that window.
            health_deadline = time.time() + 15
            health_status = None
            while time.time() < health_deadline:
                try:
                    conn = http.client.HTTPConnection(
                        "127.0.0.1", panel_port, timeout=5)
                    conn.request("GET", "/health")
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    health_status = resp.status
                    if health_status == 200:
                        break
                except OSError:
                    time.sleep(0.2)
            self.assertEqual(health_status, 200)
            # Kill the panel: supervision must take everything down.
            subprocess.run(["pkill", "-f", "python3 /app/panel.py"],
                           check=False)
            rc = proc.wait(timeout=15)
            self.assertNotEqual(rc, 0,
                                "entrypoint must exit non-zero on panel death")
            deadline = time.time() + 5
            alive = True
            while time.time() < deadline:
                try:
                    os.kill(telemt_pid, 0)
                except OSError:
                    alive = False
                    break
                time.sleep(0.2)
            self.assertFalse(alive, "fake telemt survived the panel's death")
        finally:
            if proc.poll() is None:
                proc.kill()
            subprocess.run(["pkill", "-f", "python3 /app/panel.py"],
                           check=False)
            for link in created:
                try:
                    os.unlink(link)
                except OSError:
                    pass


# --- UI markers ------------------------------------------------------------------

class UiMarkersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PANEL_UI, encoding="utf-8") as fh:
            cls.html = fh.read()

    def test_pwa_markers(self):
        for marker in ('name="theme-color"', 'rel="manifest"',
                       "apple-mobile-web-app-capable",
                       "apple-touch-icon", "data:application/manifest+json"):
            self.assertIn(marker, self.html, marker)

    def test_v3_component_markers(self):
        for marker in ('id="firstrun-card"', 'id="wizard-body"',
                       'id="wizard-next"', 'id="doctor-btn"',
                       'id="doctor-results"', 'id="history-chart"',
                       'id="qr-sheet"', 'id="qr-sheet-btn"',
                       'id="set-sni-extras"', 'id="set-support"',
                       'id="posture-list"', "@media print",
                       "اسپانسر روی لینک WEB تضمینی نیست",
                       "/panel/api/doctor", "/panel/api/history",
                       "localStorage"):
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
