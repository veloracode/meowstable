#!/usr/bin/env python3
"""End-to-end tests for the staged MeowStable admin panel.

Starts panel.py on a scratch port with sample env (no Telemt, no
network), then exercises /health, the login flow, /panel/api/status,
/panel/api/links, /panel/api/settings validation + persistence, and the served UI.

Run:  python3 tests/test_panel_ui.py
Exit code 0 = all checks passed.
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
import unittest

STAGING = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL_PY = os.path.join(STAGING, "panel.py")
PANEL_UI = os.path.join(STAGING, "panel_ui.html")

SECRET = "0123456789abcdef0123456789abcdef"
HOST = "example.proxy.rlwy.net"
PORT = "44321"
FQDN = "proxy.example.com"
EE_LINK = ("tg://proxy?server=%s&port=%s&secret=ee%s%s"
           % (HOST, PORT, SECRET, "www.microsoft.com".encode().hex()))
DD_LINK = "tg://proxy?server=%s&port=%s&secret=dd%s" % (HOST, PORT, SECRET)
WEB_LINK = "tg://webproxy?server=%s&secret=dd%s" % (FQDN, SECRET)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class PanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="meowstable-panel-test-")
        decoy_dir = os.path.join(cls.tmp, "decoy")
        os.makedirs(decoy_dir)
        with open(os.path.join(decoy_dir, "index.html"), "w") as fh:
            fh.write("<title>decoy</title>DECOY-BODY")
        cls.panel_port = free_port()
        cls.mtproxy_port = free_port()
        env = dict(os.environ)
        env.update({
            "PANEL_PORT": str(cls.panel_port),
            "PANEL_PASSWORD": "test-password",
            "USER_SECRET": SECRET,
            "PUBLIC_HOST": HOST,
            "PUBLIC_PORT": PORT,
            "TLS_DOMAIN": "www.microsoft.com",
            "WEB_ENABLED": "true",
            "WEB_FQDN": FQDN,
            "WEB_RELAY_PORT": str(free_port()),   # nothing listens there
            "MTPROXY_PORT": str(cls.mtproxy_port),  # engine probe target
            "DECOY_DIR": decoy_dir,
            "DATA_DIR": cls.tmp,
        })
        cls.proc = subprocess.Popen(
            [sys.executable, PANEL_PY], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                status, _ = cls.request("GET", "/health")
                if status == 200:
                    break
            except OSError:
                time.sleep(0.2)
        else:
            out = cls.proc.stdout.read() if cls.proc.stdout else ""
            raise RuntimeError("panel did not come up:\n" + out)
        cls.cookie = None

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    @classmethod
    def request(cls, method, path, body=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", cls.panel_port, timeout=10)
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body)
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        set_cookie = resp.getheader("Set-Cookie")
        conn.close()
        return resp.status, (raw, set_cookie)

    @classmethod
    def request_json(cls, method, path, body=None, cookie=None):
        status, (raw, set_cookie) = cls.request(method, path, body, cookie)
        return status, json.loads(raw.decode("utf-8")), set_cookie

    # -- tests ------------------------------------------------------------
    def test_01_health_is_public(self):
        status, (raw, _) = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(raw, b"ok")

    def test_02_api_requires_login(self):
        for path in ("/panel/api/status", "/panel/api/links", "/panel/api/settings"):
            status, _ = self.request("GET", path)
            self.assertEqual(status, 401, path)

    def test_03_login_wrong_then_right(self):
        status, data, _ = self.request_json(
            "POST", "/panel/api/login", {"password": "nope"})
        self.assertEqual(status, 401)
        status, data, set_cookie = self.request_json(
            "POST", "/panel/api/login", {"password": "test-password"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertIn("ms_session=", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        type(self).cookie = set_cookie.split(";", 1)[0]

    def test_04_status_shape_and_engine_probe(self):
        status, data, _ = self.request_json("GET", "/panel/api/status", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["telemt_version"], "3.5.17")
        self.assertEqual(data["tls_domain"], "www.microsoft.com")
        self.assertEqual(data["public_host"], HOST)
        self.assertEqual(data["public_port"], PORT)
        self.assertTrue(data["web_enabled"])
        self.assertFalse(data["engine_up"])  # nothing on MTPROXY_PORT yet
        self.assertFalse(data["restart_required"])
        # Stand up a dummy listener where Telemt would listen.
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.mtproxy_port))
        listener.listen(1)
        try:
            status, data, _ = self.request_json("GET", "/panel/api/status", cookie=self.cookie)
            self.assertTrue(data["engine_up"])
        finally:
            listener.close()

    def test_05_links_exact(self):
        status, data, _ = self.request_json("GET", "/panel/api/links", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertTrue(data["configured"])
        self.assertEqual(data["ee"], EE_LINK)
        self.assertEqual(data["dd"], DD_LINK)
        self.assertEqual(data["web"], WEB_LINK)

    def test_06_settings_validation(self):
        bad_tag = {"sponsor_enabled": True, "ad_tag": "xyz",
                   "tls_domain": "www.microsoft.com",
                   "web_enabled": False, "web_fqdn": ""}
        status, data, _ = self.request_json(
            "POST", "/panel/api/settings", bad_tag, cookie=self.cookie)
        self.assertEqual(status, 400)
        self.assertIn("ad_tag", data["error"])

        no_tag = dict(bad_tag, ad_tag="")
        status, data, _ = self.request_json(
            "POST", "/panel/api/settings", no_tag, cookie=self.cookie)
        self.assertEqual(status, 400)

        bad_domain = {"sponsor_enabled": False, "ad_tag": "",
                      "tls_domain": "localhost",
                      "web_enabled": False, "web_fqdn": ""}
        status, data, _ = self.request_json(
            "POST", "/panel/api/settings", bad_domain, cookie=self.cookie)
        self.assertEqual(status, 400)
        self.assertIn("tls_domain", data["error"])

        bad_chars = dict(bad_domain, tls_domain="bad domain!.com")
        status, _, _ = self.request_json(
            "POST", "/panel/api/settings", bad_chars, cookie=self.cookie)
        self.assertEqual(status, 400)

        web_no_fqdn = {"sponsor_enabled": False, "ad_tag": "",
                       "tls_domain": "www.microsoft.com",
                       "web_enabled": True, "web_fqdn": ""}
        status, data, _ = self.request_json(
            "POST", "/panel/api/settings", web_no_fqdn, cookie=self.cookie)
        self.assertEqual(status, 400)
        self.assertIn("web_fqdn", data["error"])

    def test_07_settings_save_and_reread(self):
        good = {"sponsor_enabled": True,
                "ad_tag": "AABBCCDDEEFF00112233445566778899",
                "tls_domain": "www.apple.com",
                "web_enabled": True, "web_fqdn": FQDN}
        status, data, _ = self.request_json(
            "POST", "/panel/api/settings", good, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["restart_required"])
        self.assertEqual(data["settings"]["ad_tag"],
                         "aabbccddeeff00112233445566778899")

        saved_path = os.path.join(self.tmp, "panel-settings.json")
        with open(saved_path) as fh:
            saved = json.load(fh)
        self.assertEqual(saved["tls_domain"], "www.apple.com")
        self.assertEqual(oct(os.stat(saved_path).st_mode & 0o777), "0o600")

        status, data, _ = self.request_json("GET", "/panel/api/settings", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["tls_domain"], "www.apple.com")
        self.assertTrue(data["sponsor_enabled"])
        self.assertTrue(data["restart_required"])

        # The ee link must now carry the new SNI domain hex.
        status, data, _ = self.request_json("GET", "/panel/api/links", cookie=self.cookie)
        expected_ee = ("tg://proxy?server=%s&port=%s&secret=ee%s%s"
                       % (HOST, PORT, SECRET, "www.apple.com".encode().hex()))
        self.assertEqual(data["ee"], expected_ee)

    def test_08_ui_served_with_design_tokens(self):
        status, (raw, _) = self.request("GET", "/panel")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        for marker in ("#020409", "Vazirmatn", "data:font/woff2",
                       "font-display: swap",
                       'id="view-login"', 'id="view-app"',
                       'id="screen-dashboard"', 'id="screen-links"',
                       'id="screen-settings"', 'id="screen-help"',
                       "لینک‌های اتصال", "qrcode"):
            self.assertIn(marker, html, marker)

    def test_09_decoy_still_served_on_root(self):
        # WEB is enabled in env, so / would relay; the decoy origin check
        # is covered by the main tree's tests. Here we only assert the
        # panel did not swallow unknown /api paths into the relay.
        status, _ = self.request("GET", "/panel/api/nope", cookie=self.cookie)
        self.assertEqual(status, 404)

    def test_10_logout_invalidates_session(self):
        status, _, _ = self.request_json("POST", "/panel/api/logout", {}, cookie=self.cookie)
        self.assertEqual(status, 200)
        status, _ = self.request("GET", "/panel/api/status", cookie=self.cookie)
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
