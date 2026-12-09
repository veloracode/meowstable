#!/usr/bin/env python3
"""MeowStable v5 regression tests: per-user management (panel <->
Telemt Control API <-> panel-users.json <-> entrypoint merge),
per-user public pages, panel TOTP 2FA, encrypted backup/restore,
and the pinned Telemt checksums.

A fake `telemt` implements the 3.5.17 Control API user surface
(docs/Architecture/API/API.md at tag 3.5.17) with Bearer auth, so the
tests prove the panel really sends the token and really consumes the
envelope — and the restart-survival test runs the real entrypoint.sh
to prove panel-created users come back through telemt.toml.
"""

import base64
import hashlib
import hmac as hmac_mod
import http.client
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request

TREE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE_SECRET = "cd" * 16
PANEL_PASSWORD = "v5-test-password"

FAKE_TELEMT = r'''
import json, os, re, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

config_path = sys.argv[sys.argv.index("-c") + 1]
text = open(config_path).read()
m = re.search(r'\[server\.api\][^\[]*?listen\s*=\s*"127\.0\.0\.1:(\d+)"', text, re.S)
api_port = int(m.group(1))
state_path = config_path + ".fake-users.json"
used_path = config_path + ".fake-used.json"

def load_state():
    if os.path.exists(state_path):
        return json.load(open(state_path))
    users = {}
    sec = re.search(r"\[access\.users\](.*?)(?=\n\[|\Z)", text, re.S)
    if sec:
        for name, secret in re.findall(r'^"?([A-Za-z0-9_.-]+)"?\s*=\s*"([0-9a-f]{32})"',
                                      sec.group(1), re.M):
            users[name] = {"secret": secret, "enabled": True}
    for section, field in (("user_data_quota", "data_quota_bytes"),
                           ("user_quota_periods", "quota_period"),
                           ("user_max_tcp_conns", "max_tcp_conns"),
                           ("user_max_unique_ips", "max_unique_ips")):
        mm = re.search(r"\[access\.%s\](.*?)(?=\n\[|\Z)" % section, text, re.S)
        if mm:
            for name, val in re.findall(r'^"?([A-Za-z0-9_.-]+)"?\s*=\s*"?([^"\n]+)"?\s*$',
                                        mm.group(1), re.M):
                if name in users:
                    users[name][field] = val if field == "quota_period" else int(val)
    dis = re.search(r"\[access\.user_enabled\](.*?)(?=\n\[|\Z)", text, re.S)
    if dis:
        for name in re.findall(r'^"?([A-Za-z0-9_.-]+)"?\s*=\s*false', dis.group(1), re.M):
            if name in users:
                users[name]["enabled"] = False
    return users

def save_state(users):
    with open(state_path, "w") as fh:
        json.dump(users, fh)

def used_map():
    if os.path.exists(used_path):
        return json.load(open(used_path))
    return {}

def links_for(secret):
    ee = "tg://proxy?server=203.0.113.10&port=443&secret=ee%s%s" % (
        secret, "www.microsoft.com".encode().hex())
    return {"classic": "tg://proxy?server=203.0.113.10&port=443&secret=%s" % secret,
            "secure": ["tg://proxy?server=203.0.113.10&port=443&secret=dd%s" % secret],
            "tls": [ee],
            "tls_domains": [{"domain": "www.microsoft.com", "link": ee}]}

def user_info(name, u):
    used = used_map().get(name, 0)
    return {"username": name, "enabled": u.get("enabled", True),
            "data_quota_bytes": u.get("data_quota_bytes"),
            "quota_period": u.get("quota_period"),
            "expiration_rfc3339": u.get("expiration_rfc3339"),
            "max_tcp_conns": u.get("max_tcp_conns"),
            "max_unique_ips": u.get("max_unique_ips"),
            "user_ad_tag": u.get("user_ad_tag"),
            "rate_limit_up_bps": u.get("rate_limit_up_bps"),
            "rate_limit_down_bps": u.get("rate_limit_down_bps"),
            "total_octets": used, "current_connections": 0,
            "active_unique_ips": 0, "links": links_for(u["secret"])}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, status, data):
        body = json.dumps({"ok": 200 <= status < 300, "data": data}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _dispatch(self, method):
        if self.headers.get("Authorization") != "Bearer testtoken":
            return self._reply(401, {"error": "unauthorized"})
        users = load_state()
        path = self.path
        if path == "/v1/health":
            return self._reply(200, {"status": "ok"})
        if path == "/v1/stats":
            return self._reply(200, {"uptime_seconds": 42, "connections_total": 1,
                                     "connections_bad_total": 0,
                                     "configured_users": len(users),
                                     "active_connections": 0, "total_octets": 0,
                                     "users": []})
        if path == "/v1/system/reload" and method == "POST":
            return self._reply(200, {})
        if path == "/v1/users" and method == "GET":
            return self._reply(200, [user_info(n, u) for n, u in users.items()])
        if path == "/v1/users" and method == "POST":
            data = self._body()
            name = data.pop("username")
            users[name] = dict(users.get(name, {}), **data)
            users[name].setdefault("enabled", True)
            save_state(users)
            return self._reply(201, {"user": user_info(name, users[name]),
                                     "secret": users[name]["secret"]})
        if path == "/v1/stats/users/quota" and method == "GET":
            rows = [{"username": n, "used_bytes": used_map().get(n, 0),
                     "quota_bytes": u.get("data_quota_bytes"),
                     "period": u.get("quota_period"),
                     "state": "active", "period_start_epoch": None,
                     "next_reset_epoch": None}
                    for n, u in users.items() if u.get("data_quota_bytes")]
            return self._reply(200, {"users": rows})
        m = re.match(r"^/v1/users/([^/]+)(?:/(rotate-secret|enable|disable|reset-quota))?$", path)
        if m:
            name, action = m.group(1), m.group(2)
            if method == "DELETE" and name in users:
                del users[name]; save_state(users)
                return self._reply(200, {})
            if name not in users:
                return self._reply(404, {"error": "no such user"})
            if method == "GET":
                return self._reply(200, user_info(name, users[name]))
            if method == "PATCH":
                users[name].update(self._body()); save_state(users)
                return self._reply(200, user_info(name, users[name]))
            if method == "POST" and action == "rotate-secret":
                data = self._body()
                users[name]["secret"] = data.get("secret") or os.urandom(16).hex()
                save_state(users)
                return self._reply(200, {"user": user_info(name, users[name]),
                                         "secret": users[name]["secret"]})
            if method == "POST" and action in ("enable", "disable"):
                users[name]["enabled"] = action == "enable"; save_state(users)
                return self._reply(200, user_info(name, users[name]))
            if method == "POST" and action == "reset-quota":
                return self._reply(200, {})
        return self._reply(404, {"error": "not found"})

    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_PATCH(self): self._dispatch("PATCH")
    def do_DELETE(self): self._dispatch("DELETE")

HTTPServer(("127.0.0.1", api_port), H).serve_forever()
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def req(port, method, path, body=None, cookie=None, raw=False):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {}
    payload = None
    if body is not None:
        payload = json.dumps(body)
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    conn.request(method, path, body=payload, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    out_headers = dict(resp.getheaders())
    conn.close()
    if raw:
        return resp.status, data, out_headers
    try:
        return resp.status, json.loads(data or b"null"), out_headers
    except ValueError:
        return resp.status, data, out_headers


class Sandbox:
    def __init__(self, tag):
        self.root = "/tmp/meowstable-v5-%s" % tag
        shutil.rmtree(self.root, ignore_errors=True)
        self.data = os.path.join(self.root, "data")
        os.makedirs(self.data)
        for name in ("entrypoint.sh", "panel.py", "panel_ui.html"):
            shutil.copy(os.path.join(TREE, name), os.path.join(self.root, name))
        shutil.copytree(os.path.join(TREE, "landing"),
                        os.path.join(self.root, "landing"))
        self.bin_dir = os.path.join(self.root, "bin")
        os.makedirs(self.bin_dir)
        with open(os.path.join(self.bin_dir, "telemt"), "w") as fh:
            fh.write("#!/usr/bin/env python3\n" + FAKE_TELEMT)
        os.chmod(os.path.join(self.bin_dir, "telemt"), 0o755)
        with open(os.path.join(self.bin_dir, "curl"), "w") as fh:
            fh.write("#!/bin/sh\nexit 7\n")
        os.chmod(os.path.join(self.bin_dir, "curl"), 0o755)
        self.api_port = free_port()
        self.panel_port = free_port()
        self.procs = []

    def write_config(self):
        cfg = os.path.join(self.root, "fake.toml")
        with open(cfg, "w") as fh:
            fh.write('[server]\nport = 3128\n\n[server.api]\n'
                     'enabled = true\nlisten = "127.0.0.1:%d"\n' % self.api_port)
        return cfg

    def start_engine(self, cfg=None):
        cfg = cfg or self.write_config()
        proc = subprocess.Popen(
            [os.path.join(self.bin_dir, "telemt"), "-c", cfg],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(proc)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                status, _, _ = req(self.api_port, "GET", "/v1/health")
                # the fake demands auth even for health; any HTTP
                # answer means it is up
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("fake engine did not start")

    def start_panel(self, extra_env=None):
        env = dict(os.environ)
        env.update({
            "PATH": self.bin_dir + ":" + os.environ["PATH"],
            "PANEL_PASSWORD": PANEL_PASSWORD,
            "USER_SECRET": CORE_SECRET,
            "PANEL_PORT": str(self.panel_port),
            "DATA_DIR": self.data,
            "PUBLIC_HOST": "example.proxy.rlwy.net",
            "PUBLIC_PORT": "44321",
            "TELEMT_API_PORT": str(self.api_port),
            "TELEMT_API_TOKEN": "testtoken",
            "PANEL_FILE": os.path.join(self.root, "panel.py"),
            "PANEL_UI_FILE": os.path.join(self.root, "panel_ui.html"),
        })
        if extra_env:
            env.update(extra_env)
        proc = subprocess.Popen(
            [sys.executable, os.path.join(self.root, "panel.py")],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(proc)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                status, _, _ = req(self.panel_port, "GET", "/health")
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.1)
        raise RuntimeError("panel did not start")

    def login(self):
        status, body, headers = req(self.panel_port, "POST", "/panel/api/login",
                                    {"password": PANEL_PASSWORD})
        assert status == 200, body
        return headers.get("Set-Cookie", "").split(";")[0]

    def generate_config(self, extra_env=None):
        env = dict(os.environ)
        env.update({
            "PATH": self.bin_dir + ":" + os.environ["PATH"],
            "DATA_DIR": self.data,
            "USER_SECRET": CORE_SECRET,
            "PUBLIC_HOST": "example.proxy.rlwy.net",
            "PUBLIC_PORT": "44321",
            "TELEMT_API_PORT": str(self.api_port),
            "MEOWSTABLE_GENERATE_ONLY": "1",
        })
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", os.path.join(self.root, "entrypoint.sh")],
            env=env, capture_output=True, text=True)

    def stop(self):
        for proc in self.procs:
            proc.terminate()
        for proc in self.procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def totp_code_for(secret_b32, at=None):
    raw = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    counter = int((at if at is not None else time.time()) // 30)
    digest = hmac_mod.new(raw, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return "%06d" % ((struct.unpack(">I", digest[offset:offset + 4])[0]
                      & 0x7FFFFFFF) % 1000000)


def test_users_crud_happy_path():
    sb = Sandbox("crud")
    try:
        sb.start_engine()
        sb.start_panel()
        cookie = sb.login()
        # seed engine-side usage for the quota endpoint
        with open(os.path.join(sb.root, "fake.toml.fake-used.json"), "w") as fh:
            json.dump({"alice": 1048576}, fh)
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/users", {
            "username": "alice", "data_quota_bytes": 10485760,
            "quota_period": "monthly", "max_tcp_conns": 8,
            "max_unique_ips": 4, "rate_limit_down_bps": 8000000,
            "expiration_rfc3339": "2027-01-01T00:00:00Z",
        }, cookie)
        assert status == 200, body
        assert body["applied_via"] == "api" and body["restart_required"] is False, body
        alice = body["user"]
        assert alice["managed"] and alice["page_path"].startswith("/u/"), alice
        secret1 = alice["secret"]
        assert re.fullmatch(r"[0-9a-f]{32}", secret1), secret1

        status, body, _ = req(sb.panel_port, "GET", "/panel/api/users", cookie=cookie)
        assert status == 200 and body["api_available"] is True, body
        row = {u["username"]: u for u in body["users"]}["alice"]
        assert row["used_bytes"] == 1048576, row
        assert row["quota_remaining_bytes"] == 10485760 - 1048576, row
        assert row["links"]["ee"] and "ee" + secret1 in row["links"]["ee"][0]["link"], row

        status, body, _ = req(sb.panel_port, "PATCH", "/panel/api/users/alice",
                              {"max_tcp_conns": 3}, cookie)
        assert status == 200 and body["user"]["max_tcp_conns"] == 3, body

        status, body, _ = req(sb.panel_port, "POST",
                              "/panel/api/users/alice/rotate", {}, cookie)
        assert status == 200 and body["secret"] != secret1, body
        assert body["applied_via"] == "api", body

        status, body, _ = req(sb.panel_port, "POST",
                              "/panel/api/users/alice/disable", cookie=cookie)
        assert status == 200, body
        status, body, _ = req(sb.panel_port, "GET", "/panel/api/users", cookie=cookie)
        row = {u["username"]: u for u in body["users"]}["alice"]
        assert row["enabled"] is False, row

        status, body, _ = req(sb.panel_port, "POST",
                              "/panel/api/users/alice/reset-quota", cookie=cookie)
        assert status == 200, body

        status, body, _ = req(sb.panel_port, "POST",
                              "/panel/api/users/alice/delete", cookie=cookie)
        assert status == 200, body
        status, body, _ = req(sb.panel_port, "GET", "/panel/api/users", cookie=cookie)
        assert "alice" not in {u["username"] for u in body["users"]}, body
        store = json.load(open(os.path.join(sb.data, "panel-users.json")))
        assert "alice" not in store["users"], store
    finally:
        sb.stop()
    print("PASS users CRUD via Control API")


def test_users_validation():
    sb = Sandbox("valid")
    try:
        sb.start_panel()  # engine down: validation must still bite first
        cookie = sb.login()
        bad = [
            {"username": "has space"},
            {"username": "user"},
            {"username": "ok1", "secret": "abc"},
            {"username": "ok2", "quota_period": "monthly"},
            {"username": "ok3", "data_quota_bytes": -5},
            {"username": "ok4", "data_quota_bytes": 10,
             "rate_limit_up_bps": 0, "rate_limit_down_bps": 0},
            {"username": "ok5", "expiration_rfc3339": "next week"},
            {"username": "ok6", "user_ad_tag": "zz"},
        ]
        for payload in bad:
            status, body, _ = req(sb.panel_port, "POST", "/panel/api/users",
                                  payload, cookie)
            assert status == 400, (payload, status, body)
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/users",
                              {"username": "dup"}, cookie)
        assert status == 200, body
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/users",
                              {"username": "dup"}, cookie)
        assert status == 400, body
        # auth is required
        status, _, _ = req(sb.panel_port, "GET", "/panel/api/users")
        assert status == 401
        store = json.load(open(os.path.join(sb.data, "panel-users.json")))
        assert set(store["users"]) == {"dup"}, store
    finally:
        sb.stop()
    print("PASS users validation")


def test_users_restart_survival():
    sb = Sandbox("restart")
    try:
        sb.start_panel()  # no engine: create must fall back to the file
        cookie = sb.login()
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/users", {
            "username": "bob", "data_quota_bytes": 2048, "quota_period": "daily",
        }, cookie)
        assert status == 200, body
        assert body["applied_via"] == "file" and body["restart_required"] is True, body
        sb.stop()
        sb.procs.clear()
        proc = sb.generate_config()
        assert proc.returncode == 0, proc.stderr
        import tomllib
        with open(os.path.join(sb.data, "telemt.toml"), "rb") as fh:
            cfg = tomllib.load(fh)
        assert cfg["access"]["users"]["bob"] == body["user"]["secret"], cfg["access"]
        assert cfg["access"]["user_data_quota"]["bob"] == 2048
        assert cfg["access"]["user_quota_periods"]["bob"] == "daily"
        # boot the engine on the regenerated config: bob is there
        sb.start_engine(os.path.join(sb.data, "telemt.toml"))
        sb.start_panel()
        cookie = sb.login()
        status, body, _ = req(sb.panel_port, "GET", "/panel/api/users", cookie=cookie)
        row = {u["username"]: u for u in body["users"]}["bob"]
        assert row["managed"] and row["data_quota_bytes"] == 2048, row
    finally:
        sb.stop()
    print("PASS users survive restart via panel-users.json + entrypoint merge")


def test_users_entrypoint_quarantine():
    sb = Sandbox("quar")
    try:
        users_file = os.path.join(sb.data, "panel-users.json")
        with open(users_file, "w") as fh:
            json.dump({"users": {"bad": {"secret": "ee" * 16,
                                         "rate_limit_up_bps": 0,
                                         "rate_limit_down_bps": 0}}}, fh)
        proc = sb.generate_config()
        assert proc.returncode == 0, proc.stderr
        assert os.path.exists(users_file + ".invalid")
        assert not os.path.exists(users_file)
        with open(os.path.join(sb.data, "telemt.toml")) as fh:
            assert '"bad"' not in fh.read()
    finally:
        sb.stop()
    print("PASS entrypoint quarantines a corrupt panel-users.json")


def test_user_page():
    sb = Sandbox("page")
    try:
        sb.start_engine()
        sb.start_panel()
        cookie = sb.login()
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/users", {
            "username": "carol", "data_quota_bytes": 10485760,
        }, cookie)
        assert status == 200, body
        page_path = body["user"]["page_path"]
        # public: no cookie
        status, html, _ = req(sb.panel_port, "GET", page_path, raw=True)
        html = html.decode("utf-8")
        assert status == 200, status
        assert "carol" in html and "tg://proxy?server=" in html, html[:400]
        assert CORE_SECRET not in html  # no core secret on a user page
        assert "panel/api" not in html and "alice" not in html
        status, _, _ = req(sb.panel_port, "GET", "/u/definitely-not-a-token")
        assert status == 404
        # rotate the page token: old dies, new works
        status, body, _ = req(sb.panel_port, "POST",
                              "/panel/api/users/carol/page-token", cookie=cookie)
        assert status == 200, body
        status, _, _ = req(sb.panel_port, "GET", page_path)
        assert status == 404
        status, _, _ = req(sb.panel_port, "GET", body["page_path"])
        assert status == 200
    finally:
        sb.stop()
    print("PASS per-user public page (token-gated, no admin data)")


def test_totp_flow():
    sb = Sandbox("totp")
    try:
        sb.start_panel()
        cookie = sb.login()
        status, body, _ = req(sb.panel_port, "GET", "/panel/api/totp", cookie=cookie)
        assert body["enabled"] is False, body
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/totp/setup",
                              cookie=cookie)
        assert status == 200 and body["secret"], body
        secret = body["secret"]
        assert body["otpauth_uri"].startswith("otpauth://totp/"), body
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/totp/enable",
                              {"code": "000000"}, cookie)
        assert status == 401, body
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/totp/enable",
                              {"code": totp_code_for(secret)}, cookie)
        assert status == 200 and len(body["recovery_codes"]) == 8, body
        recovery_codes = body["recovery_codes"]
        # The enable code's counter is now consumed (replay
        # protection), so the first login uses the NEXT window's code.
        login_code = totp_code_for(secret, at=time.time() + 30)

        # fresh login now demands the second factor, without a cookie
        req(sb.panel_port, "POST", "/panel/api/logout", cookie=cookie)
        status, body, headers = req(sb.panel_port, "POST", "/panel/api/login",
                                    {"password": PANEL_PASSWORD})
        assert status == 200 and body.get("totp_required") is True, body
        assert "Set-Cookie" not in headers, headers
        preauth = body["preauth"]
        status, _, _ = req(sb.panel_port, "GET", "/panel/api/status")
        assert status == 401
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/login/totp",
                              {"preauth": preauth, "code": "000000"})
        assert status == 401, body
        # preauth tokens are single-use; get a fresh one
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/login",
                              {"password": PANEL_PASSWORD})
        status, body, headers = req(sb.panel_port, "POST", "/panel/api/login/totp",
                                    {"preauth": body["preauth"], "code": login_code})
        assert status == 200 and "Set-Cookie" in headers, body
        # replay of the same TOTP code in a new login must fail
        cookie2 = headers["Set-Cookie"].split(";")[0]
        req(sb.panel_port, "POST", "/panel/api/logout", cookie=cookie2)
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/login",
                              {"password": PANEL_PASSWORD})
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/login/totp",
                              {"preauth": body["preauth"], "code": login_code})
        assert status == 401, body
        # a recovery code works exactly once
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/login",
                              {"password": PANEL_PASSWORD})
        status, body, headers = req(sb.panel_port, "POST", "/panel/api/login/totp",
                                    {"preauth": body["preauth"],
                                     "code": recovery_codes[0]})
        assert status == 200, body
        cookie3 = headers["Set-Cookie"].split(";")[0]
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/login",
                              {"password": PANEL_PASSWORD})
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/login/totp",
                              {"preauth": body["preauth"],
                               "code": recovery_codes[0]})
        assert status == 401, body
        status, body2, _ = req(sb.panel_port, "GET", "/panel/api/totp", cookie=cookie3)
        assert body2["recovery_codes_left"] == 7, body2
        # the spent recovery code must not disable 2FA either
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/totp/disable",
                              {"password": PANEL_PASSWORD,
                               "code": recovery_codes[0]}, cookie3)
        assert status == 401, body
        # disable with password + a fresh recovery code; login is then
        # password-only again
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/totp/disable",
                              {"password": PANEL_PASSWORD,
                               "code": recovery_codes[1]}, cookie3)
        assert status == 200, body
        status, body, headers = req(sb.panel_port, "POST", "/panel/api/login",
                                    {"password": PANEL_PASSWORD})
        assert status == 200 and "totp_required" not in body, body
        assert "Set-Cookie" in headers, headers
    finally:
        sb.stop()
    print("PASS TOTP login flow (gate, replay protection, recovery codes, disable)")


def test_totp_disable_and_units():
    sb = Sandbox("totpu")
    try:
        sys.path.insert(0, sb.root)
        os.environ["DATA_DIR"] = sb.data
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "panel_v5_unit", os.path.join(sb.root, "panel.py"))
        panel = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(panel)

        secret = panel.totp_new_secret()
        assert panel._b32_decode(secret)
        assert panel._b32_decode("not base32!!") is None
        assert panel._b32_decode("") is None
        state = {}
        t0 = 1_700_000_000
        code = panel.totp_code(secret, at=t0)
        assert panel.totp_verify(secret, code, state, at=t0) is True
        # replay: same code, same window
        assert panel.totp_verify(secret, code, state, at=t0) is False
        # next window's code works
        code2 = panel.totp_code(secret, at=t0 + 30)
        assert panel.totp_verify(secret, code2, state, at=t0 + 30) is True
        # wrong shape never verifies
        assert panel.totp_verify(secret, "12345", state, at=t0) is False
        assert panel.totp_verify("garbage", code, state, at=t0) is False

        # backup crypto round-trip + tamper evidence
        env = panel.backup_encrypt(b'{"hello": "world"}', "a-strong-passphrase")
        assert panel.backup_decrypt(env, "a-strong-passphrase") == b'{"hello": "world"}'
        assert panel.backup_decrypt(env, "wrong-passphrase") is None
        tampered = json.loads(json.dumps(env))
        raw = bytearray(base64.b64decode(tampered["cipher"]["data"]))
        raw[0] ^= 1
        tampered["cipher"]["data"] = base64.b64encode(bytes(raw)).decode()
        assert panel.backup_decrypt(tampered, "a-strong-passphrase") is None
        assert panel.backup_decrypt({"app": "other"}, "a-strong-passphrase") is None
    finally:
        sb.stop()
    print("PASS TOTP + backup crypto units")


def test_backup_roundtrip_between_panels():
    sb = Sandbox("backup1")
    sb2 = Sandbox("backup2")
    try:
        sb.start_engine()
        sb.start_panel()
        cookie = sb.login()
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/users",
                              {"username": "dave", "data_quota_bytes": 4096}, cookie)
        assert status == 200, body
        dave_secret = body["user"]["secret"]
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/settings",
                              {"ad_tag": "ab" * 16, "sponsor_enabled": True,
                               "tls_domain": "www.microsoft.com"}, cookie)
        assert status == 200, body
        status, body, _ = req(sb.panel_port, "POST", "/panel/api/backup/export",
                              {"passphrase": "short"}, cookie)
        assert status == 400, body
        status, envelope, _ = req(sb.panel_port, "POST", "/panel/api/backup/export",
                                  {"passphrase": "correct horse battery"}, cookie)
        assert status == 200 and envelope["app"] == "meowstable-backup", envelope
        blob = json.dumps(envelope)
        assert dave_secret not in blob and CORE_SECRET not in blob

        sb2.start_panel()
        cookie2 = sb2.login()
        status, body, _ = req(sb2.panel_port, "POST", "/panel/api/backup/import",
                              {"passphrase": "wrong horse battery",
                               "bundle": envelope}, cookie2)
        assert status == 400, body
        status, body, _ = req(sb2.panel_port, "POST", "/panel/api/backup/import",
                              {"passphrase": "correct horse battery",
                               "bundle": envelope}, cookie2)
        assert status == 200 and body["users_restored"] == 1, body
        assert body["core_secret_in_backup"] is True, body
        status, body, _ = req(sb2.panel_port, "GET", "/panel/api/users", cookie=cookie2)
        row = {u["username"]: u for u in body["users"]}["dave"]
        assert row["secret"] == dave_secret and row["data_quota_bytes"] == 4096, row
        status, body, _ = req(sb2.panel_port, "GET", "/panel/api/settings",
                              cookie=cookie2)
        assert body["ad_tag"] == "ab" * 16, body
    finally:
        sb.stop()
        sb2.stop()
    print("PASS encrypted backup export/import between panels")


def test_entrypoint_sha_pins():
    src = open(os.path.join(TREE, "entrypoint.sh")).read()
    for digest in (
        "0570762ddcd79530d666b09e955b955bb52c9e134cc8b8ed1a0f50ad28d58a0e",
        "f1591635849e0aad31f147692b21726da2f49499aae3ece79f8760c92925133a",
        "f0d3d06d029f2b21dc66a44069bcc7bd20d32fcb34b5867c5250cee647785de6",
        "c80b0159b41cf410b2a87cf62676d67a16a537bd7207602b60dd9ce56e14d1f6",
    ):
        assert digest in src, digest
    sb = Sandbox("pins")
    try:
        proc = sb.generate_config({"REQUIRE_SHA": "1"})
        assert proc.returncode == 0, proc.stderr
        # blanking a built-in pin must trip the REQUIRE_SHA gate
        broken = os.path.join(sb.root, "entrypoint-nopin.sh")
        with open(broken, "w") as fh:
            fh.write(src.replace(
                'TELEMT_SHA256_X86_64_GNU="0570762ddcd79530d666b09e955b955bb52c9e134cc8b8ed1a0f50ad28d58a0e"',
                'TELEMT_SHA256_X86_64_GNU=""'))
        env = dict(os.environ)
        env.update({"DATA_DIR": sb.data, "USER_SECRET": CORE_SECRET,
                    "MEOWSTABLE_GENERATE_ONLY": "1", "REQUIRE_SHA": "1"})
        proc = subprocess.run(["bash", broken], env=env,
                              capture_output=True, text=True)
        assert proc.returncode != 0, proc.stdout
    finally:
        sb.stop()
    print("PASS Telemt 3.5.17 sha256 pins + REQUIRE_SHA gate")


def main():
    test_users_crud_happy_path()
    test_users_validation()
    test_users_restart_survival()
    test_users_entrypoint_quarantine()
    test_user_page()
    test_totp_flow()
    test_totp_disable_and_units()
    test_backup_roundtrip_between_panels()
    test_entrypoint_sha_pins()
    print("test_v5: all assertions passed")


if __name__ == "__main__":
    main()
