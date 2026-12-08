#!/usr/bin/env python3
"""MeowStable panel server (stdlib only).

Railway gives a service exactly one public HTTP port ($PORT). This process
owns it and does four small jobs:

  * GET /health            -> 200 "ok" (Railway healthcheck target)
  * decoy origin :18081    -> serves the static decoy site on loopback;
                              Telemt's WEB decoy (http_upstream) points here
  * /panel + /api/*        -> the admin panel (see below)
  * everything else        -> relayed verbatim to Telemt's loopback WEB
                              listener (WEB_RELAY_PORT), adding a single
                              X-Forwarded-For address, as Telemt's WEB
                              guide requires of its TLS terminator.

Admin panel
-----------
Enabled only when PANEL_PASSWORD is set; without it /panel answers 503
and the API is disabled (/health and the relay are unaffected). Login
issues an HttpOnly session cookie (in-memory sessions, simple per-IP
rate limit on failed logins, constant-time password comparison).

The panel reads its effective configuration from the environment, with
one override layer: settings saved through the UI are written to
panel-settings.json in the data dir. entrypoint.sh applies that file
ONCE at container start (before its own validation) and renames it to
panel-settings.applied.json, so:

  * panel-settings.json present  -> changes are pending a restart
  * only .applied.json present   -> changes are live in the engine

The panel never restarts Telemt itself. After a settings save it asks
Telemt's loopback Control API ([server.api], TELEMT_API_PORT) to hot
reload (POST /v1/system/reload) and answers applied_via="reload" when
that succeeds; on any failure it falls back to
{"restart_required": true} and the operator restarts the service.
The same API feeds /panel/api/status with real engine numbers
(/v1/stats/summary + /v1/stats/users); when it is unreachable the
status falls back to a plain TCP probe and says so (stats_source).
Settings can be exported/imported as JSON via
/panel/api/settings/export|import (the export never contains the core
USER_SECRET). /panel/api/version compares the pinned TELEMT_VERSION
with the latest GitHub release — only when the operator clicks the
check button in the UI; nothing polls in the background.

The default Telemt WEB carrier is "https" (plain HTTP requests + long
polling), which this simple relay supports. WebSocket carriers are NOT
relayed here; they would need a terminator that preserves Upgrade headers
end-to-end (see worker/README.md).

Only the method and the query-free path are logged (to stderr): WEB
capabilities and session material travel in query strings and cookies,
so neither is ever logged.
"""
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STARTED_AT = time.time()

PANEL_PORT = int(os.environ.get("PANEL_PORT", os.environ.get("PORT", "8080")))
WEB_RELAY_PORT = int(os.environ.get("WEB_RELAY_PORT", "18080"))
MTPROXY_PORT = int(os.environ.get("MTPROXY_PORT", "3128"))
DECOY_DIR = os.environ.get("DECOY_DIR", "/app/decoy")
DECOY_PORT = 18081

PANEL_PASSWORD = os.environ.get("PANEL_PASSWORD", "")
PANEL_UI_FILE = os.environ.get(
    "PANEL_UI_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel_ui.html"),
)
TELEMT_VERSION = os.environ.get("TELEMT_VERSION", "3.5.17")
USER_SECRET = os.environ.get("USER_SECRET", "").lower()

# Telemt Control API: loopback only (entrypoint.sh binds [server.api]
# to 127.0.0.1 with a loopback whitelist). TELEMT_API_PORT must match
# the port entrypoint.sh wrote into telemt.toml.
TELEMT_API_PORT = int(os.environ.get("TELEMT_API_PORT", "9277"))
TELEMT_API_TIMEOUT = 2.0
# Manual version check only (A9): the operator clicks, we fetch once.
LATEST_RELEASE_URL = os.environ.get(
    "TELEMT_LATEST_URL",
    "https://api.github.com/repos/telemt/telemt/releases/latest")

SESSION_COOKIE = "ms_session"
SESSION_TTL = 8 * 3600
LOGIN_WINDOW = 300          # seconds
LOGIN_MAX_FAILS = 5         # per IP per window

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}

# MTProto carrier frames are small; this cap only stops a client from
# making the relay buffer an unbounded request body in memory.
MAX_BODY_BYTES = 64 * 1024 * 1024
MAX_API_BODY_BYTES = 64 * 1024


def is_true(value):
    return str(value or "").strip().lower() in ("true", "1", "yes")


def is_hex32(value):
    return bool(re.fullmatch(r"[0-9a-fA-F]{32}", value or ""))


def valid_hostname(name):
    """Mirror of entrypoint.sh valid_hostname: ASCII labels of letters,
    digits and hyphens joined by dots; no empty labels; labels may not
    start or end with a hyphen; max 253 chars."""
    if not name or len(name) > 253:
        return False
    if name.startswith(".") or name.endswith(".") or ".." in name:
        return False
    for label in name.split("."):
        if not label or label.startswith("-") or label.endswith("-"):
            return False
        if not re.fullmatch(r"[A-Za-z0-9-]+", label):
            return False
    return True


def data_dir():
    """Mirror of entrypoint.sh: DATA_DIR env, else /data when writable,
    else /app/data."""
    chosen = os.environ.get("DATA_DIR", "/data")
    try:
        os.makedirs(chosen, exist_ok=True)
        if os.access(chosen, os.W_OK):
            return chosen
    except OSError:
        pass
    fallback = "/app/data"
    os.makedirs(fallback, exist_ok=True)
    return fallback


def settings_paths():
    override = os.environ.get("PANEL_SETTINGS_FILE", "")
    if override:
        return override, override + ".applied"
    base = data_dir()
    return (os.path.join(base, "panel-settings.json"),
            os.path.join(base, "panel-settings.applied.json"))


def load_saved_settings():
    """Return (pending, applied): two dicts (possibly empty). Pending
    settings were saved in the UI but not yet consumed by entrypoint.sh;
    applied ones were consumed at the last container start."""
    pending_path, applied_path = settings_paths()
    result = []
    for path in (pending_path, applied_path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            result.append(data if isinstance(data, dict) else {})
        except (OSError, ValueError):
            result.append({})
    return result[0], result[1]


def effective_settings():
    """Environment baseline, overridden by applied settings, overridden
    by pending settings (newest wins). Also reports whether a restart is
    required for the running engine to pick the pending values up."""
    pending, applied = load_saved_settings()
    eff = {
        "sponsor_enabled": is_true(os.environ.get("SPONSOR_ENABLED", "false")),
        "ad_tag": os.environ.get("AD_TAG", "").lower(),
        "tls_domain": os.environ.get("TLS_DOMAIN", "www.microsoft.com"),
        "web_enabled": is_true(os.environ.get("WEB_ENABLED", "false")),
        "web_fqdn": os.environ.get("WEB_FQDN", ""),
        "unknown_sni_mask": is_true(os.environ.get("UNKNOWN_SNI_MASK", "false")),
    }
    for layer in (applied, pending):
        for key in eff:
            if key in layer and layer[key] not in (None, ""):
                eff[key] = layer[key]
    eff["ad_tag"] = str(eff["ad_tag"]).lower()
    eff["restart_required"] = bool(pending)
    return eff


def validate_settings(data):
    """Normalize + validate a settings payload. Shared by the settings
    save endpoint and settings import, so both enforce identical rules.
    Returns (settings, errors); settings is complete only when errors
    is empty."""
    sponsor_enabled = bool(data.get("sponsor_enabled", False))
    web_enabled = bool(data.get("web_enabled", False))
    unknown_sni_mask = bool(data.get("unknown_sni_mask", False))
    ad_tag = str(data.get("ad_tag", "") or "").strip().lower()
    tls_domain = str(data.get("tls_domain", "") or "").strip()
    web_fqdn = str(data.get("web_fqdn", "") or "").strip()

    errors = []
    if ad_tag and not is_hex32(ad_tag):
        errors.append("ad_tag must be exactly 32 hex characters (from @MTProxybot)")
    if sponsor_enabled and not ad_tag:
        errors.append("sponsor_enabled requires ad_tag")
    if not valid_hostname(tls_domain) or "." not in tls_domain:
        errors.append("tls_domain must be a valid domain name containing a dot")
    if web_enabled:
        if not valid_hostname(web_fqdn) or "." not in web_fqdn:
            errors.append("web_enabled requires web_fqdn to be a valid fully qualified domain")
    settings = {
        "sponsor_enabled": sponsor_enabled,
        "ad_tag": ad_tag,
        "tls_domain": tls_domain,
        "web_enabled": web_enabled,
        "web_fqdn": web_fqdn,
        "unknown_sni_mask": unknown_sni_mask,
    }
    return settings, errors


def persist_settings(settings):
    """Atomically write the pending settings file (mode 0600).
    entrypoint.sh consumes it at the next container start."""
    pending_path, _ = settings_paths()
    tmp_path = pending_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, pending_path)


def public_endpoint():
    host = (os.environ.get("RAILWAY_TCP_PROXY_DOMAIN", "")
            or os.environ.get("PUBLIC_HOST", ""))
    port = (os.environ.get("RAILWAY_TCP_PROXY_PORT", "")
            or os.environ.get("PUBLIC_PORT", ""))
    return host, port


def build_links(eff):
    host, port = public_endpoint()
    links = {"configured": bool(USER_SECRET and host and port)}
    if USER_SECRET:
        domain_hex = eff["tls_domain"].encode("ascii").hex()
        links["ee"] = ("tg://proxy?server=%s&port=%s&secret=ee%s%s"
                       % (host, port, USER_SECRET, domain_hex)) if host and port else None
        links["dd"] = ("tg://proxy?server=%s&port=%s&secret=dd%s"
                       % (host, port, USER_SECRET)) if host and port else None
        links["web"] = ("tg://webproxy?server=%s&secret=dd%s"
                        % (eff["web_fqdn"], USER_SECRET)) if eff["web_fqdn"] else None
    else:
        links.update({"ee": None, "dd": None, "web": None})
    return links


def engine_up():
    try:
        with socket.create_connection(("127.0.0.1", MTPROXY_PORT), timeout=1.5):
            return True
    except OSError:
        return False


# --- Telemt Control API (loopback) -------------------------------------------
# Verified against Telemt 3.5.17's API reference
# (docs/Architecture/API/API.md): responses use a success envelope
# {"ok": true, "data": ...}; GET /v1/stats/summary returns
# uptime_seconds / connections_total / connections_bad_total /
# configured_users; GET /v1/stats/users returns per-user rows with
# username / current_connections / total_octets / active_unique_ips;
# POST /v1/system/reload answers 202. Schemas vary across versions, so
# every field is treated as optional and parsing never raises.

def _telemt_api_request(method, path, timeout=TELEMT_API_TIMEOUT):
    """One Control API call; returns the unwrapped `data` member (or {}
    for an accepted empty-body response), None on any failure."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", TELEMT_API_PORT,
                                          timeout=timeout)
        conn.request(method, path)
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read()
        conn.close()
    except OSError:
        return None
    if status not in (200, 201, 202):
        return None
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(payload, dict):
        if payload.get("ok") is False:
            return None
        data = payload.get("data")
        return data if data is not None else payload
    return payload


def telemt_api_reload():
    """Ask Telemt to hot-reload its config. True only when the API
    accepted the request; the caller keeps the restart fallback."""
    return _telemt_api_request("POST", "/v1/system/reload") is not None


def telemt_stats():
    """Real engine numbers from the Control API, or None when the API
    is unreachable (the caller then falls back to the TCP probe)."""
    summary = _telemt_api_request("GET", "/v1/stats/summary")
    if not isinstance(summary, dict):
        return None
    stats = {
        "uptime_seconds": summary.get("uptime_seconds"),
        "connections_total": summary.get("connections_total"),
        "connections_bad_total": summary.get("connections_bad_total"),
        "configured_users": summary.get("configured_users"),
        "active_connections": None,
        "total_octets": None,
        "users": None,
    }
    users = _telemt_api_request("GET", "/v1/stats/users")
    if isinstance(users, list):
        rows = []
        total_octets = 0
        active = 0
        seen_octets = False
        seen_active = False
        for row in users:
            if not isinstance(row, dict) or not row.get("username"):
                continue
            entry = {"username": row["username"]}
            for key in ("current_connections", "total_octets",
                        "active_unique_ips"):
                if isinstance(row.get(key), (int, float)):
                    entry[key] = row[key]
            rows.append(entry)
            if "total_octets" in entry:
                total_octets += entry["total_octets"]
                seen_octets = True
            if "current_connections" in entry:
                active += entry["current_connections"]
                seen_active = True
        stats["users"] = rows
        if seen_octets:
            stats["total_octets"] = total_octets
        if seen_active:
            stats["active_connections"] = active
    return stats


def fetch_latest_telemt_version(url=None):
    """Latest Telemt release tag from the GitHub API, or None on any
    failure (offline, rate-limited, malformed). Manual checks only."""
    try:
        req = urllib.request.Request(
            url or LATEST_RELEASE_URL,
            headers={"Accept": "application/vnd.github+json",
                     "User-Agent": "MeowStable-panel"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag, str) or not tag:
        return None
    return tag[1:] if tag.startswith("v") else tag


def _version_tuple(value):
    try:
        return tuple(int(part) for part in str(value).split("."))
    except ValueError:
        return None


# --- sessions --------------------------------------------------------------
_sessions = {}            # token -> expiry epoch
_login_fails = {}         # ip -> [epoch, ...]
_state_lock = threading.Lock()


def session_valid(token):
    if not token:
        return False
    with _state_lock:
        expiry = _sessions.get(token)
        if expiry is None:
            return False
        if expiry < time.time():
            _sessions.pop(token, None)
            return False
        return True


def login_rate_limited(ip):
    now = time.time()
    with _state_lock:
        recent = [t for t in _login_fails.get(ip, []) if now - t < LOGIN_WINDOW]
        _login_fails[ip] = recent
        return len(recent) >= LOGIN_MAX_FAILS


def login_failed(ip):
    with _state_lock:
        _login_fails.setdefault(ip, []).append(time.time())


def load_ui():
    try:
        with open(PANEL_UI_FILE, "rb") as fh:
            return fh.read()
    except OSError:
        return None


PANEL_UI_HTML = load_ui()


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


class BodyError(Exception):
    """The request body cannot be accepted; carries the HTTP status."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class PanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Never log the query string: WEB capabilities (bridge tokens,
        # session ids) travel in it.
        path = (self.path or "").split("?", 1)[0]
        sys.stderr.write("[panel] %s %s\n" % (self.command, path))

    # -- low-level senders --------------------------------------------------
    def _send(self, status, body, content_type="text/plain; charset=utf-8",
              extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra_headers or []):
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status, obj, extra_headers=None):
        body = json.dumps(obj).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra_headers)

    # -- request body --------------------------------------------------------
    def _read_chunked(self):
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline(65536)
            if not line:
                raise BodyError(400, b"Bad Request: truncated chunked body")
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                raise BodyError(400, b"Bad Request: invalid chunk size")
            if size == 0:
                # Consume any trailer headers up to the blank line.
                while True:
                    trailer = self.rfile.readline(65536)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            total += size
            if total > MAX_BODY_BYTES:
                raise BodyError(413, b"Request body too large")
            data = self.rfile.read(size)
            self.rfile.read(2)  # trailing CRLF after the chunk
            chunks.append(data)
        return b"".join(chunks)

    def _request_body(self):
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer_encoding:
            return self._read_chunked()
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return None
        try:
            length = int(raw_length)
        except ValueError:
            raise BodyError(400, b"Bad Request: invalid Content-Length")
        if length < 0:
            raise BodyError(400, b"Bad Request: invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise BodyError(413, b"Request body too large")
        return self.rfile.read(length) if length else None

    def _json_body(self):
        try:
            body = self._request_body()
        except BodyError as exc:
            self.close_connection = True
            self._send(exc.status, exc.message)
            return None
        if body is None:
            return {}
        if len(body) > MAX_API_BODY_BYTES:
            self._send_json(413, {"error": "request body too large"})
            return None
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid JSON body"})
            return None
        return data if isinstance(data, dict) else None

    # -- auth -----------------------------------------------------------------
    def _session_token(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return ""
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _require_auth(self):
        if not PANEL_PASSWORD:
            self._send_json(503, {"error": "panel disabled: PANEL_PASSWORD is not set"})
            return False
        if not session_valid(self._session_token()):
            self._send_json(401, {"error": "login required"})
            return False
        return True

    # -- API handlers -----------------------------------------------------------
    def _api_login(self):
        if not PANEL_PASSWORD:
            self._send_json(503, {"error": "panel disabled: PANEL_PASSWORD is not set"})
            return
        ip = self.client_address[0]
        if login_rate_limited(ip):
            self._send_json(429, {"error": "too many failed attempts; try again later"})
            return
        data = self._json_body()
        if data is None:
            return
        password = data.get("password", "")
        if not isinstance(password, str) or not hmac.compare_digest(
                password.encode("utf-8"), PANEL_PASSWORD.encode("utf-8")):
            login_failed(ip)
            self._send_json(401, {"error": "wrong password"})
            return
        token = secrets.token_urlsafe(32)
        with _state_lock:
            _sessions[token] = time.time() + SESSION_TTL
            _login_fails.pop(ip, None)
        cookie = "%s=%s; HttpOnly; Path=/; SameSite=Strict; Max-Age=%d" % (
            SESSION_COOKIE, token, SESSION_TTL)
        self._send_json(200, {"ok": True}, [("Set-Cookie", cookie)])

    def _api_logout(self):
        token = self._session_token()
        with _state_lock:
            _sessions.pop(token, None)
        cookie = "%s=; HttpOnly; Path=/; SameSite=Strict; Max-Age=0" % SESSION_COOKIE
        self._send_json(200, {"ok": True}, [("Set-Cookie", cookie)])

    def _api_status(self):
        if not self._require_auth():
            return
        eff = effective_settings()
        host, port = public_endpoint()
        stats = telemt_stats()
        body = {
            "telemt_version": TELEMT_VERSION,
            "uptime_seconds": int(time.time() - STARTED_AT),
            "sponsor_enabled": bool(eff["sponsor_enabled"]),
            "ad_tag_set": bool(eff["ad_tag"]),
            "tls_domain": eff["tls_domain"],
            "web_enabled": bool(eff["web_enabled"]),
            "web_fqdn": eff["web_fqdn"],
            "unknown_sni_mask": bool(eff["unknown_sni_mask"]),
            "public_host": host,
            "public_port": port,
            "restart_required": eff["restart_required"],
            # "api" = numbers below come from Telemt's Control API;
            # "probe" = API unreachable, only the TCP probe ran and the
            # stat fields are null. The UI labels the two honestly.
            "stats_source": "api" if stats is not None else "probe",
            "connections_total": None,
            "connections_bad_total": None,
            "configured_users": None,
            "active_connections": None,
            "total_octets": None,
            "users": None,
        }
        if stats is not None:
            body["engine_up"] = True
            if isinstance(stats["uptime_seconds"], (int, float)):
                body["uptime_seconds"] = int(stats["uptime_seconds"])
            for key in ("connections_total", "connections_bad_total",
                        "configured_users", "active_connections",
                        "total_octets", "users"):
                body[key] = stats[key]
        else:
            body["engine_up"] = engine_up()
        self._send_json(200, body)

    def _api_version(self):
        if not self._require_auth():
            return
        latest = fetch_latest_telemt_version()
        if latest is None:
            self._send_json(200, {"current": TELEMT_VERSION,
                                  "latest": "unknown",
                                  "update_available": None})
            return
        current_t = _version_tuple(TELEMT_VERSION)
        latest_t = _version_tuple(latest)
        if current_t is not None and latest_t is not None:
            update = latest_t > current_t
        else:
            update = latest != TELEMT_VERSION
        self._send_json(200, {"current": TELEMT_VERSION,
                              "latest": latest,
                              "update_available": update})

    def _api_links(self):
        if not self._require_auth():
            return
        self._send_json(200, build_links(effective_settings()))

    def _api_settings_get(self):
        if not self._require_auth():
            return
        eff = effective_settings()
        self._send_json(200, {
            "sponsor_enabled": bool(eff["sponsor_enabled"]),
            "ad_tag": eff["ad_tag"],
            "tls_domain": eff["tls_domain"],
            "web_enabled": bool(eff["web_enabled"]),
            "web_fqdn": eff["web_fqdn"],
            "unknown_sni_mask": bool(eff["unknown_sni_mask"]),
            "restart_required": eff["restart_required"],
        })

    def _api_settings_post(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        settings, errors = validate_settings(data)
        if errors:
            self._send_json(400, {"error": "; ".join(errors)})
            return
        self._save_settings_and_respond(settings)

    def _api_settings_export(self):
        if not self._require_auth():
            return
        eff = effective_settings()
        payload = {
            "app": "meowstable-panel-settings",
            "version": 1,
            # Panel settings ONLY. The core USER_SECRET is deliberately
            # not part of this export (it is an env var, not a panel
            # setting) — the file still carries the ad_tag, so the UI
            # warns the operator to keep it private.
            "settings": {
                "sponsor_enabled": bool(eff["sponsor_enabled"]),
                "ad_tag": eff["ad_tag"],
                "tls_domain": eff["tls_domain"],
                "web_enabled": bool(eff["web_enabled"]),
                "web_fqdn": eff["web_fqdn"],
                "unknown_sni_mask": bool(eff["unknown_sni_mask"]),
            },
        }
        body = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8", [
            ("Content-Disposition",
             'attachment; filename="panel-settings-export.json"'),
            ("Cache-Control", "no-store"),
        ])

    def _api_settings_import(self):
        if not self._require_auth():
            return
        data = self._json_body()
        if data is None:
            return
        candidate = data.get("settings")
        if not isinstance(candidate, dict):
            candidate = data
        settings, errors = validate_settings(candidate)
        if errors:
            self._send_json(400, {"error": "; ".join(errors)})
            return
        self._save_settings_and_respond(settings)

    def _save_settings_and_respond(self, settings):
        try:
            persist_settings(settings)
        except OSError as exc:
            self._send_json(500, {"error": "could not save settings: %s" % exc})
            return
        # Hot-apply attempt: entrypoint.sh regenerates telemt.toml only
        # at container start, but Telemt also watches/reloads its
        # config; a successful Control API reload clears the restart
        # banner. Any failure keeps the restart-required contract.
        if telemt_api_reload():
            self._send_json(200, {"ok": True, "restart_required": False,
                                  "applied_via": "reload",
                                  "settings": settings})
        else:
            self._send_json(200, {"ok": True, "restart_required": True,
                                  "applied_via": None,
                                  "settings": settings})

    # -- panel UI ---------------------------------------------------------------
    def _serve_panel(self):
        if self.command not in ("GET", "HEAD"):
            self._send(405, b"Method Not Allowed")
            return
        if not PANEL_PASSWORD:
            self._send(503, b"Panel disabled: set PANEL_PASSWORD to enable the admin panel.")
            return
        if PANEL_UI_HTML is None:
            self._send(500, b"Panel UI file (panel_ui.html) not found.")
            return
        self._send(200, PANEL_UI_HTML, "text/html; charset=utf-8")

    # -- main dispatch ------------------------------------------------------------
    def _handle(self):
        path = (self.path or "").split("?", 1)[0]
        if path in ("/health", "/health/"):
            self._send(200, b"ok")
            return
        if path in ("/panel", "/panel/"):
            self._serve_panel()
            return
        if path == "/panel/api/login" and self.command == "POST":
            self._api_login()
            return
        if path == "/panel/api/logout" and self.command == "POST":
            self._api_logout()
            return
        if path == "/panel/api/status" and self.command == "GET":
            self._api_status()
            return
        if path == "/panel/api/links" and self.command == "GET":
            self._api_links()
            return
        if path == "/panel/api/settings" and self.command == "GET":
            self._api_settings_get()
            return
        if path == "/panel/api/settings" and self.command == "POST":
            self._api_settings_post()
            return
        if path == "/panel/api/settings/export" and self.command == "GET":
            self._api_settings_export()
            return
        if path == "/panel/api/settings/import" and self.command == "POST":
            self._api_settings_import()
            return
        if path == "/panel/api/version" and self.command == "GET":
            self._api_version()
            return
        if path.startswith("/panel/api/") or path.startswith("/panel"):
            self._send_json(404, {"error": "not found"})
            return
        if not effective_settings()["web_enabled"]:
            self._send(200, DECOY_HTML, "text/html; charset=utf-8")
            return
        self._relay()

    # -- WEB relay (unchanged behaviour) -------------------------------------------
    def _relay(self):
        eff = effective_settings()
        try:
            body = self._request_body()
        except BodyError as exc:
            self.close_connection = True
            self._send(exc.status, exc.message)
            return
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP
            and k.lower() not in ("host", "content-length")
        }
        # http.client sets Content-Length from the (possibly de-chunked)
        # body itself, so the forwarded length always matches the body.
        # The Cloudflare Worker (our real TLS terminator) sets
        # X-Forwarded-For to the client IP; keep its first entry. Only
        # fall back to the immediate peer when no header arrived.
        prior = self.headers.get("X-Forwarded-For")
        headers["X-Forwarded-For"] = (
            prior.split(",")[0].strip() if prior else self.client_address[0]
        )
        # Telemt selects the WEB vhost by Host; behind the Railway domain
        # the original Host is lost, so restore the public WEB hostname.
        if eff["web_fqdn"]:
            headers["Host"] = eff["web_fqdn"]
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
    eff = effective_settings()
    sys.stderr.write(
        "[panel] listening on :%d (decoy origin on 127.0.0.1:%d, web=%s, admin=%s)\n"
        % (PANEL_PORT, DECOY_PORT, eff["web_enabled"], bool(PANEL_PASSWORD))
    )
    panel.serve_forever()


if __name__ == "__main__":
    main()
