#!/usr/bin/env python3
"""Round-6 tests: Telemt Control API stats + hot reload, the
unknown_sni_mask toggle end to end, settings export/import, the
version badge endpoint, the [server.api] config block, and the full
in-panel guide.

Panel tests run panel.py as a subprocess against a mock Telemt
Control API (a local HTTP server speaking the verified 3.5.17
envelope: {"ok": true, "data": ...}). Entrypoint tests reuse the
MEOWSTABLE_GENERATE_ONLY pattern from test_entrypoint.py.

Run:  python3 tests/test_round6.py
"""
import http.client
import json
import os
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

# Built by concatenation on purpose (see STATE.md build lessons).
SECRET = "00112233445566778899aabb" + "ccddeeff"
TAG = "ffeeddccbbaa998877665544" + "33221100"
HOST = "example.proxy.rlwy.net"
PORT = "44321"
FQDN = "proxy.example.com"

SUMMARY = {
    "uptime_seconds": 3600.0,
    "connections_total": 1234,
    "connections_bad_total": 56,
    "configured_users": 2,
}
USERS = [
    {"username": "user", "current_connections": 3,
     "total_octets": 1000, "active_unique_ips": 2},
    {"username": "guest", "current_connections": 1,
     "total_octets": 250, "active_unique_ips": 1},
]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MockTelemtAPI(BaseHTTPRequestHandler):
    reload_status = 202

    def _json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/stats/summary":
            self._json(200, {"ok": True, "data": SUMMARY, "revision": "x"})
        elif self.path == "/v1/stats/users":
            self._json(200, {"ok": True, "data": USERS, "revision": "x"})
        elif self.path == "/latest":
            self._json(200, {"tag_name": "3.5.18"})
        else:
            self._json(404, {"ok": False, "error": {"code": "not_found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.path == "/v1/system/reload":
            if type(self).reload_status == 202:
                self._json(202, {"ok": True, "data": {"accepted": True}})
            else:
                self._json(500, {"ok": False, "error": {"code": "boom"}})
        else:
            self._json(404, {"ok": False, "error": {"code": "not_found"}})

    def log_message(self, *args):
        pass


def start_panel(env_extra):
    tmp = tempfile.mkdtemp(prefix="meowstable-r6-")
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
        "DECOY_DIR": decoy_dir,
        "DATA_DIR": tmp,
    })
    env.update(env_extra)
    proc = subprocess.Popen(
        [sys.executable, PANEL_PY], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    deadline = time.time() + 15
    while time.time() < deadline:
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


def stop_panel(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


class PanelClient:
    def __init__(self, port):
        self.port = port
        self.cookie = None

    def request(self, method, path, body=None, raw_body=None, cookie="USE"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        data = raw_body
        if body is not None:
            data = json.dumps(body)
            headers["Content-Type"] = "application/json"
        use_cookie = self.cookie if cookie == "USE" else cookie
        if use_cookie:
            headers["Cookie"] = use_cookie
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, raw, resp_headers

    def request_json(self, method, path, body=None, cookie="USE"):
        status, raw, headers = self.request(method, path, body=body, cookie=cookie)
        return status, json.loads(raw.decode("utf-8")), headers

    def login(self):
        status, data, headers = self.request_json(
            "POST", "/panel/api/login", {"password": "test-password"}, cookie=None)
        assert status == 200, data
        self.cookie = headers["set-cookie"].split(";", 1)[0]


class PanelWithApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        MockTelemtAPI.reload_status = 202
        cls.api = ThreadingHTTPServer(("127.0.0.1", 0), MockTelemtAPI)
        cls.api_port = cls.api.server_address[1]
        threading.Thread(target=cls.api.serve_forever, daemon=True).start()
        cls.proc, cls.port, cls.tmp = start_panel({
            "TELEMT_API_PORT": str(cls.api_port),
            "TELEMT_LATEST_URL": "http://127.0.0.1:%d/latest" % cls.api_port,
        })
        cls.client = PanelClient(cls.port)
        cls.client.login()

    @classmethod
    def tearDownClass(cls):
        stop_panel(cls.proc)
        cls.api.shutdown()

    def test_01_status_uses_control_api(self):
        status, data, _ = self.client.request_json("GET", "/panel/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(data["stats_source"], "api")
        self.assertTrue(data["engine_up"])
        self.assertEqual(data["uptime_seconds"], 3600)
        self.assertEqual(data["connections_total"], 1234)
        self.assertEqual(data["connections_bad_total"], 56)
        self.assertEqual(data["configured_users"], 2)
        self.assertEqual(data["active_connections"], 4)
        self.assertEqual(data["total_octets"], 1250)
        self.assertEqual(len(data["users"]), 2)
        self.assertEqual(data["users"][0]["username"], "user")
        self.assertEqual(data["users"][0]["total_octets"], 1000)

    def test_02_settings_save_hot_applies_via_reload(self):
        MockTelemtAPI.reload_status = 202
        payload = {"sponsor_enabled": True, "ad_tag": TAG,
                   "tls_domain": "www.microsoft.com",
                   "web_enabled": True, "web_fqdn": FQDN,
                   "unknown_sni_mask": True}
        status, data, _ = self.client.request_json(
            "POST", "/panel/api/settings", payload)
        self.assertEqual(status, 200)
        self.assertEqual(data["applied_via"], "reload")
        self.assertFalse(data["restart_required"])
        with open(os.path.join(self.tmp, "panel-settings.json")) as fh:
            saved = json.load(fh)
        self.assertTrue(saved["unknown_sni_mask"])
        status, data, _ = self.client.request_json("GET", "/panel/api/settings")
        self.assertTrue(data["unknown_sni_mask"])

    def test_03_reload_failure_keeps_restart_contract(self):
        MockTelemtAPI.reload_status = 500
        try:
            payload = {"sponsor_enabled": False, "ad_tag": "",
                       "tls_domain": "www.microsoft.com",
                       "web_enabled": True, "web_fqdn": FQDN,
                       "unknown_sni_mask": False}
            status, data, _ = self.client.request_json(
                "POST", "/panel/api/settings", payload)
            self.assertEqual(status, 200)
            self.assertTrue(data["restart_required"])
            self.assertIsNone(data["applied_via"])
        finally:
            MockTelemtAPI.reload_status = 202

    def test_04_export_shape_and_no_core_secret(self):
        status, raw, headers = self.client.request(
            "GET", "/panel/api/settings/export")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("content-disposition", ""))
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertNotIn(SECRET.encode(), raw)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["app"], "meowstable-panel-settings")
        self.assertIn("unknown_sni_mask", payload["settings"])
        status, _, _ = self.client.request(
            "GET", "/panel/api/settings/export", cookie=None)
        self.assertEqual(status, 401)

    def test_05_import_round_trip_and_validation(self):
        status, raw, _ = self.client.request("GET", "/panel/api/settings/export")
        exported = json.loads(raw.decode("utf-8"))
        exported["settings"]["tls_domain"] = "www.apple.com"
        status, data, _ = self.client.request_json(
            "POST", "/panel/api/settings/import", exported)
        self.assertEqual(status, 200)
        status, data, _ = self.client.request_json("GET", "/panel/api/settings")
        self.assertEqual(data["tls_domain"], "www.apple.com")

        bad = {"settings": {"sponsor_enabled": True, "ad_tag": "zz",
                            "tls_domain": "www.microsoft.com",
                            "web_enabled": False, "web_fqdn": ""}}
        status, data, _ = self.client.request_json(
            "POST", "/panel/api/settings/import", bad)
        self.assertEqual(status, 400)
        self.assertIn("ad_tag", data["error"])

        status, _, _ = self.client.request(
            "POST", "/panel/api/settings/import", body=exported, cookie=None)
        self.assertEqual(status, 401)

    def test_06_version_endpoint_uses_stubbed_fetch(self):
        status, data, _ = self.client.request_json("GET", "/panel/api/version")
        self.assertEqual(status, 200)
        self.assertEqual(data["current"], "3.5.17")
        self.assertEqual(data["latest"], "3.5.18")
        self.assertTrue(data["update_available"])
        status, _, _ = self.client.request("GET", "/panel/api/version", cookie=None)
        self.assertEqual(status, 401)

    def test_07_ui_has_guide_and_round6_controls(self):
        status, raw, _ = self.client.request("GET", "/panel")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        for marker in ("راهنمای کار با پنل MeowStable",
                       "فعال‌کردن کانال اسپانسر",
                       "تماس صوتی و تصویری",
                       "تلگرامشان باید به‌روز باشد",
                       "نکات امنیتی",
                       'id="set-snimask"', 'id="export-btn"',
                       'id="import-btn"', 'id="ver-check"',
                       'id="st-traffic"', "/panel/api/version"):
            self.assertIn(marker, html, marker)


class PanelFallbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dead = free_port()
        cls.proc, cls.port, cls.tmp = start_panel({
            "TELEMT_API_PORT": str(dead),
            "TELEMT_LATEST_URL": "http://127.0.0.1:%d/latest" % dead,
        })
        cls.client = PanelClient(cls.port)
        cls.client.login()

    @classmethod
    def tearDownClass(cls):
        stop_panel(cls.proc)

    def test_01_status_falls_back_to_probe(self):
        status, data, _ = self.client.request_json("GET", "/panel/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(data["stats_source"], "probe")
        self.assertIsNone(data["connections_total"])
        self.assertIsNone(data["total_octets"])
        self.assertFalse(data["engine_up"])

    def test_02_settings_save_requires_restart_without_api(self):
        payload = {"sponsor_enabled": False, "ad_tag": "",
                   "tls_domain": "www.microsoft.com",
                   "web_enabled": False, "web_fqdn": "",
                   "unknown_sni_mask": False}
        status, data, _ = self.client.request_json(
            "POST", "/panel/api/settings", payload)
        self.assertEqual(status, 200)
        self.assertTrue(data["restart_required"])
        self.assertIsNone(data["applied_via"])

    def test_03_version_unknown_when_fetch_fails(self):
        status, data, _ = self.client.request_json("GET", "/panel/api/version")
        self.assertEqual(status, 200)
        self.assertEqual(data["latest"], "unknown")
        self.assertIsNone(data["update_available"])


def run_entrypoint(env_extra, data_dir):
    env = {"PATH": os.environ["PATH"], "DATA_DIR": data_dir,
           "MEOWSTABLE_GENERATE_ONLY": "1"}
    env.update(env_extra)
    proc = subprocess.run(["bash", ENTRYPOINT], env=env,
                          capture_output=True, text=True, timeout=60)
    config = None
    config_path = os.path.join(data_dir, "telemt.toml")
    if os.path.exists(config_path):
        with open(config_path, "rb") as fh:
            config = tomllib.load(fh)
    return proc, config


class EntrypointRound6Test(unittest.TestCase):
    def test_01_server_api_block_default(self):
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        api = cfg["server"]["api"]
        self.assertTrue(api["enabled"])
        self.assertEqual(api["listen"], "127.0.0.1:9277")
        self.assertEqual(api["whitelist"], ["127.0.0.1/32", "::1/128"])
        self.assertNotIn("unknown_sni_action", cfg["censorship"])

    def test_02_api_port_override_and_validation(self):
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint(
            {"USER_SECRET": SECRET, "TELEMT_API_PORT": "9999"}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(cfg["server"]["api"]["listen"], "127.0.0.1:9999")
        tmp = tempfile.mkdtemp()
        proc, _ = run_entrypoint(
            {"USER_SECRET": SECRET, "TELEMT_API_PORT": "70000"}, tmp)
        self.assertNotEqual(proc.returncode, 0)

    def test_03_unknown_sni_mask_env(self):
        tmp = tempfile.mkdtemp()
        proc, cfg = run_entrypoint(
            {"USER_SECRET": SECRET, "UNKNOWN_SNI_MASK": "true"}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(cfg["censorship"]["unknown_sni_action"], "mask")

    def test_04_unknown_sni_mask_via_panel_settings_file(self):
        tmp = tempfile.mkdtemp()
        settings_path = os.path.join(tmp, "panel-settings.json")
        with open(settings_path, "w") as fh:
            json.dump({"unknown_sni_mask": True}, fh)
        proc, cfg = run_entrypoint({"USER_SECRET": SECRET}, tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(cfg["censorship"]["unknown_sni_action"], "mask")
        self.assertFalse(os.path.exists(settings_path))
        self.assertTrue(os.path.exists(settings_path + ".applied"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
